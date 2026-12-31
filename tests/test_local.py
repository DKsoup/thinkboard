#!/usr/bin/env python3
"""Offline checks of hogp-kbd.py's local half: the report format on the wire, the keyboard
report, the TrackPoint translation, the evdev forwarding, what happens on (un)subscribe, the
mode key with its three modes, the pairing agent's decisions, what every
mode change registers, reads and inhibits, the mode on the session bus for the status console,
and the dedicated Bluetooth mode (sound, desktop logout, status console) against stand-ins for
logind, the session manager and the sound. Only the session bus is real; run it on the ThinkPad
(needs PyGObject):

    DBUS_SYSTEM_BUS_ADDRESS=unix:path=/dev/null dbus-run-session -- python3 -B tests/test_local.py share/hogp-kbd.py
"""
import importlib.util
import json
import os
import pathlib
import signal
import struct
import sys
import tempfile
import time

from gi.repository import Gio, GLib


def load(path):
    spec = importlib.util.spec_from_file_location("hogp", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def records(*events):
    """Raw bytes as the kernel writes them: 16 bytes of time stamp, then type, code, value."""
    return b"".join(b"\0" * 16 + struct.pack("HHi", *event) for event in events)


def mouse(buttons, x, y, wheel=0, pan=0):
    """The mouse report as the descriptor lays it out, without the report id the host adds:
    buttons, X, Y, wheel, pan, one byte each, then three constant padding bytes."""
    return bytes([buttons, x & 0xFF, y & 0xFF, wheel & 0xFF, pan & 0xFF, 0, 0, 0])


class Reply:
    """What a D-Bus invocation means to the program under test: it can be answered or refused."""

    def return_value(self, value):
        self.value, self.error = value, None

    def return_dbus_error(self, name, message):
        self.value, self.error = None, name


def check(name, got, want):
    if got != want:
        sys.exit("FAIL %s: got %s, want %s" % (name,
                 got.hex(" ") if isinstance(got, bytes) else got,
                 want.hex(" ") if isinstance(want, bytes) else want))
    print("ok   %s -> %s" % (name, got.hex(" ") if isinstance(got, bytes) else got))


def keyboard(value=""):
    """A program instance with both reports subscribed and the host's link up, send_report
    recorded, and the sleep inhibitor and the desktop notification recorded instead of done (no
    bus here). The dedicated Bluetooth mode is off: it has its own test with stand-ins for the
    buses."""
    kbd = mod.HogpKeyboard(None, "test", value)
    kbd.notified.update((kbd.keyboard_path, kbd.mouse_path))
    kbd.receiver = HOST
    kbd.devices[HOST] = dict(Connected=True, ServicesResolved=True, Bonded=True)
    kbd.links.add(HOST)
    kbd.send_report = lambda path, report: sent.append((path, bytes(report)))
    def ready_agent():
        kbd.agent_registered_now = kbd.mode == mod.PAIRING
        if kbd.agent_registered_now:
            kbd.begin_pairing()
    kbd.sync_agent = ready_agent
    kbd.leave_gui = False
    kbd.local_fn = False

    def hold_awake(wanted):
        if not awake or awake[-1] != wanted:        # every change of the inhibitor, once
            awake.append(wanted)

    kbd.hold_awake = hold_awake
    kbd.announce = lambda: announced.append(kbd.mode)
    sent.clear()
    awake.clear()
    announced.clear()
    return kbd


class FakeBus:
    """Stands in for a D-Bus connection: every call_sync is recorded as (path, interface, method)
    and answered by a function of the same three; an exception is raised instead of a reply. A
    signal sent on it is recorded as (path, interface, signal)."""

    def __init__(self, answer):
        self.answer, self.calls, self.signals = answer, [], []

    def call_sync(self, bus_name, path, iface, method, params, *rest):
        self.calls.append((path, iface, method))
        result = self.answer(path, iface, method)
        if isinstance(result, Exception):
            raise result
        return result

    def emit_signal(self, bus_name, path, iface, signal, params):
        self.signals.append((path, iface, signal))


class Recorded:
    """Stands in for a module inside the program under test: the named functions are recorded
    instead of done (each gives back an id), everything else is the real module."""

    def __init__(self, real, *names):
        self.real, self.names, self.done = real, names, {}

    def __getattr__(self, name):
        if name not in self.names:
            return getattr(self.real, name)

        def instead(*args):
            self.done.setdefault(name, []).append(args)
            return 1000 + len(self.done[name])
        return instead


def settle(milliseconds=150):
    """Runs the main loop for a while, so a double-press timer fires or does not."""
    loop = GLib.MainLoop()
    GLib.timeout_add(milliseconds, loop.quit)
    loop.run()


def test_wire_format():
    """The value of a Report characteristic is the report without its id (HOGP v1.0, 4.8.1):
    BlueZ and macOS add the id of the Report Reference descriptor themselves."""
    check("neutral mouse report is eight zero bytes", mod.mouse_report(0, 0, 0), bytes(8))
    check("neutral keyboard report is eight zero bytes", bytes(keyboard().keyboard_report()), bytes(8))
    kbd = keyboard()
    kbd.key_event(mod.EV_KEY, 30, 1)
    kbd.key_event(mod.EV_KEY, 30, 0)
    check("typed key: modifiers, reserved, key code, no id", [v for _, v in sent], [bytes([0, 0, 0x04, 0, 0, 0, 0, 0]),
                                                                   bytes(8)])


def test_keyboard():
    kbd = keyboard()
    for event in ((mod.EV_SYN, 4, 0x1E), (mod.EV_KEY, 42, 1), (mod.EV_KEY, 30, 1), (mod.EV_KEY, 30, 2),
                  (mod.EV_KEY, 30, 0), (mod.EV_KEY, 42, 0)):
        kbd.key_event(*event)
    # Left Shift down, a down (auto-repeat ignored), a up, Shift up: four reports, no id.
    check("keyboard", [report for _, report in sent],
          [bytes([0x02, 0, 0, 0, 0, 0, 0, 0]), bytes([0x02, 0, 0x04, 0, 0, 0, 0, 0]),
           bytes([0x02, 0, 0, 0, 0, 0, 0, 0]), bytes(8)])


def test_key_transitions():
    """Count reports at the daemon boundary, without sending any input to the host."""
    down = bytes([0, 0, 4, 0, 0, 0, 0, 0])
    up = bytes(8)
    for label, values, expected in (
        ("one tap", (1, 0), [down, up]),
        ("duplicate edges", (1, 1, 0, 0), [down, up]),
        ("held key with kernel repeats", (1, 2, 2, 0), [down, up]),
        ("two quick taps", (1, 0, 1, 0), [down, up, down, up]),
    ):
        kbd = keyboard()
        for value in values:
            kbd.key_event(mod.EV_KEY, 30, value)
        check(label, sent, [(kbd.keyboard_path, report) for report in expected])


def test_subscribe():
    """Subscribing again starts from nothing held: the host gets eight zero bytes and the keys
    that were down before are forgotten; unsubscribing forgets them too."""
    kbd = keyboard()
    kbd.key_event(mod.EV_KEY, 30, 1)
    kbd.mouse_event(mod.EV_KEY, mod.BTN_LEFT, 1)
    kbd.mouse_event(mod.EV_SYN, mod.SYN_REPORT, 0)
    sent.clear()
    kbd.stop_notify(None, None, kbd.keyboard_path, None, Reply())
    kbd.stop_notify(None, None, kbd.mouse_path, None, Reply())
    check("unsubscribed: nothing is notified", sorted(kbd.notified), [])
    check("unsubscribed: held keys forgotten", kbd.held, [])
    check("unsubscribed: reported buttons forgotten", kbd.trackpoint.reported, 0)
    check("unsubscribed: stale physical state cleared", kbd.trackpoint.buttons, 0)
    check("unsubscribed: neutral on remaining channel", sent, [(kbd.mouse_path, bytes(8))])
    sent.clear()
    kbd.start_notify(None, None, kbd.keyboard_path, None, Reply())
    kbd.start_notify(None, None, kbd.mouse_path, None, Reply())
    check("subscribed: one all-clear per report", sent,
          [(kbd.keyboard_path, bytes(8)), (kbd.mouse_path, bytes(8))])
    # Left is still down from before, but the host was just told that nothing is held: letting go
    # of it needs no report, pressing it again does.
    count = len(sent)
    kbd.mouse_event(mod.EV_KEY, mod.BTN_LEFT, 0)
    kbd.mouse_event(mod.EV_SYN, mod.SYN_REPORT, 0)
    check("release of a button the host never heard of: no report", len(sent), count)
    kbd.mouse_event(mod.EV_KEY, mod.BTN_LEFT, 1)
    kbd.mouse_event(mod.EV_SYN, mod.SYN_REPORT, 0)
    check("press after resubscribing is sent", sent[-1], (kbd.mouse_path, mouse(1, 0, 0)))


def test_trackpoint():
    trackpoint = mod.TrackPoint()
    sync = (mod.EV_SYN, mod.SYN_REPORT, 0)
    step = lambda kind, code, value: trackpoint.event(kind, code, value)

    check("move right 5, up 3", step(mod.EV_REL, mod.REL_X, 5) or step(mod.EV_REL, mod.REL_Y, -3)
          or step(*sync), mouse(0, 5, -3))
    check("left down", step(mod.EV_KEY, mod.BTN_LEFT, 1) or step(*sync), mouse(1, 0, 0))
    check("left up", step(mod.EV_KEY, mod.BTN_LEFT, 0) or step(*sync), mouse(0, 0, 0))
    check("middle down", step(mod.EV_KEY, mod.BTN_MIDDLE, 1) or step(*sync), mouse(4, 0, 0))
    # Up by 13 and 11 counts: two notches up (13 -> 1 notch and 1 left, 1 + 11 -> 1 more).
    check("scroll up 13", step(mod.EV_REL, mod.REL_Y, -13) or step(*sync), mouse(4, 0, 0, wheel=1))
    check("scroll up 11", step(mod.EV_REL, mod.REL_Y, -11) or step(*sync), mouse(4, 0, 0, wheel=1))
    check("scroll right 25", step(mod.EV_REL, mod.REL_X, 25) or step(*sync), mouse(4, 0, 0, pan=2))
    check("sub-notch: no report", step(mod.EV_REL, mod.REL_Y, -5) is not None or step(*sync), None)
    check("middle up", step(mod.EV_KEY, mod.BTN_MIDDLE, 0) or step(*sync), mouse(0, 0, 0))
    check("pointer moves again", step(mod.EV_REL, mod.REL_Y, -5) or step(*sync), mouse(0, 0, -5))
    check("clamped to 8 bits", step(mod.EV_REL, mod.REL_X, 3000) or step(*sync), mouse(0, 127, 0))
    check("no change: no report", step(*sync), None)


def test_report_map():
    """Walks the report descriptor the way a host does and compares every report's length with
    what the program really sends; a host drops a report of the wrong length without a word."""
    sizes = {}
    data, i, g = mod.REPORT_MAP, 0, {"id": 0, "size": 0, "count": 0}
    while i < len(data):
        item = data[i]
        n = (0, 1, 2, 4)[item & 3]
        value = int.from_bytes(data[i + 1:i + 1 + n], "little")
        i += 1 + n
        kind, tag = (item >> 2) & 3, item >> 4
        if kind == 1:                           # global item
            g[{0: "page", 1: "min", 2: "max", 7: "size", 8: "id", 9: "count"}[tag]] = value
        elif kind == 0 and tag in (8, 9):       # input or output report
            key = (g["id"], "input" if tag == 8 else "output")
            sizes[key] = sizes.get(key, 0) + g["size"] * g["count"]      # in bits
    check("exact report widths", [sizes[(r, direction)] for r, direction in (
        (mod.KEYBOARD_REPORT_ID, "input"), (mod.MOUSE_REPORT_ID, "input"),
        (mod.KEYBOARD_REPORT_ID, "output"))], [64, 64, 8])
    whole_bytes = lambda key: (sizes[key] + 7) // 8
    check("report map: mouse input is as long as the reports sent",
          whole_bytes((mod.MOUSE_REPORT_ID, "input")), len(mod.mouse_report(0, 0, 0)))
    check("report map: keyboard input is as long as the reports sent",
          whole_bytes((mod.KEYBOARD_REPORT_ID, "input")), len(keyboard().keyboard_report()))
    check("report map: keyboard output (LED) is one byte",
          whole_bytes((mod.KEYBOARD_REPORT_ID, "output")), 1)
    check("report map: every report has an id", sorted(key[0] for key in sizes),
          [mod.KEYBOARD_REPORT_ID, mod.KEYBOARD_REPORT_ID, mod.CONSUMER_REPORT_ID,
           mod.SYSTEM_REPORT_ID, mod.MOUSE_REPORT_ID])
    check("report map: the microphone key is one byte",
          whole_bytes((mod.SYSTEM_REPORT_ID, "input")), 1)
    check("report map: the fn keys that follow the keyboard are one byte",
          whole_bytes((mod.CONSUMER_REPORT_ID, "input")), 1)
    check("fn+f3 is lock, fn+f4 is do not disturb, f10-f12 are the player",
          [mod.host_fn(code, None) for code in (152, 236, 142, 475, 476, 205)], [3, 3, 4, 0, 1, 2])
    check("a scan code names the physical key", mod.host_fn(0, 0x02), 3)
    check("brightness stays here, mute and volume are host consumer keys",
          mod.host_fn(224, None) is None and mod.VOLUME_BIT == {113: 5, 114: 6, 115: 7}
          and 113 not in mod.HID_USAGE, True)
    check("one consumer bit is one byte", [mod.consumer_report(bit) for bit in (None, 0, 3, 5, 7)],
          [b"\x00", b"\x01", b"\x08", b"\x20", b"\x80"])
    check("brightness never goes out and stays inside the scale",
          (mod.brightness_step(100, 1600, -1), mod.brightness_step(1600, 1600, 1),
           mod.brightness_step(0, 1600, -1)), (50, 1600, 50))


def test_forwarding():
    """The real path through open_inputs: a readable node, GLib's watch, the parser, the
    handler, send_report; then close_inputs closes the nodes again."""
    kbd = keyboard()
    loop = GLib.MainLoop()
    GLib.timeout_add(300, loop.quit)
    nodes, writers = [], []
    for handle, data in ((kbd.key_event, records((mod.EV_KEY, 30, 1), (mod.EV_SYN, mod.SYN_REPORT, 0))),
                         (kbd.mouse_event, records((mod.EV_REL, mod.REL_X, 5), (mod.EV_REL, mod.REL_Y, -3),
                                                   (mod.EV_SYN, mod.SYN_REPORT, 0)))):
        read_end, write_end = os.pipe()
        os.write(write_end, data)
        writers.append(write_end)
        nodes.append(("/proc/self/fd/%d" % read_end, "test input", handle))
    kbd.input_nodes = nodes
    kbd.open_inputs()
    kbd.open_inputs()
    check("the nodes are opened once", len(kbd.inputs), 2)
    for node, _, _ in nodes:                    # the program holds its own descriptors now
        os.close(int(node.rsplit("/", 1)[1]))
    loop.run()
    check("forwarded", sent, [(kbd.keyboard_path, bytes([0, 0, 0x04, 0, 0, 0, 0, 0])),
                              (kbd.mouse_path, mouse(0, 5, -3))])
    opened = [fd for fd, _ in kbd.inputs]
    kbd.close_inputs()
    for fd in writers:
        os.close(fd)
    closed = []
    for fd in opened:
        try:
            os.fstat(fd)
            closed.append(False)
        except OSError:
            closed.append(True)
    check("close_inputs closes the nodes", closed, [True, True])
    check("close_inputs forgets the nodes", (kbd.inputs, kbd.input_open), ([], set()))


def changed(kbd, props):
    """BlueZ announces a change of the stand-in host's Device1 properties."""
    kbd.on_device_changed(None, None, HOST, None, None,
                          GLib.Variant("(sa{sv}as)", ("org.bluez.Device1", props, [])))


def test_grab_follows_subscription():
    """The nodes are taken only once a host has its GATT link up and has subscribed to both
    reports. A host that never subscribed, or whose link is down, leaves them here. What a
    bonded host subscribed to outlives its link, as it does in BlueZ: macOS comes straight back
    after a drop of the link without writing its subscription again (2026-12-30), and the keys
    must flow again the moment its services are resolved."""
    kbd = keyboard()
    kbd.mode = mod.BLUETOOTH
    # Model an active advertisement. Otherwise the disconnect below queues a
    # BlueZ registration on a nonexistent bus during a later test's main loop.
    # The deferred registration path has its own test_advertisement_failure.
    kbd.advertised = mod.BLUETOOTH
    kbd.notified.clear()
    ends, nodes = [], []
    for handle, what in ((kbd.key_event, "test keys"), (kbd.mouse_event, "test pointer")):
        read_end, write_end = os.pipe()
        ends.extend((read_end, write_end))
        nodes.append(("/proc/self/fd/%d" % read_end, what, handle))
    kbd.input_nodes = nodes
    kbd.sync_inputs()
    check("no subscription: the keyboard stays here", kbd.input_open, set())
    check("no subscription: it will be given back", kbd.give_back_timer is not None, True)
    kbd.notified.add(kbd.keyboard_path)
    kbd.sync_inputs()
    check("keyboard alone: still not taken", kbd.input_open, set())
    kbd.notified.add(kbd.mouse_path)
    kbd.links.clear()
    kbd.sync_inputs()
    check("both reports subscribed, no link: still not taken", kbd.input_open, set())
    changed(kbd, {"ServicesResolved": GLib.Variant("b", True)})
    check("both reports subscribed, link up: both nodes taken", kbd.input_open, {nodes[0][0], nodes[1][0]})
    check("both reports subscribed: it is no longer given back", kbd.give_back_timer is None, True)
    kbd.key_event(1, 30, 1)                                     # the physical a is down
    changed(kbd, {"ServicesResolved": GLib.Variant("b", False)})
    check("link gone: the nodes are back and nothing stays pressed",
          (kbd.input_open, kbd.inputs, kbd.held, kbd.give_back_timer is not None), (set(), [], [], True))
    check("link gone: what the bonded host subscribed to is kept", sorted(kbd.notified),
          sorted([kbd.keyboard_path, kbd.mouse_path]))
    changed(kbd, {"ServicesResolved": GLib.Variant("b", True)})
    check("link back: taken again without another word from the host",
          (kbd.input_open, kbd.give_back_timer), ({nodes[0][0], nodes[1][0]}, None))
    changed(kbd, {"Connected": GLib.Variant("b", False)})
    check("disconnected: the same as a link gone", (kbd.links, kbd.input_open), (set(), set()))
    changed(kbd, {"Bonded": GLib.Variant("b", False)})
    check("host unbonded: subscriptions forgotten", (sorted(kbd.notified), kbd.links), ([], set()))
    changed(kbd, {"ServicesResolved": GLib.Variant("b", True)})
    check("host back without a bond: it has to subscribe again", kbd.input_open, set())
    kbd.start_notify(None, None, kbd.keyboard_path, None, Reply())
    kbd.start_notify(None, None, kbd.mouse_path, None, Reply())
    check("subscriptions cannot replace a bond", kbd.input_open, set())
    changed(kbd, {"Bonded": GLib.Variant("b", True), "Connected": GLib.Variant("b", True),
                  "ServicesResolved": GLib.Variant("b", True)})
    kbd.start_notify(None, None, kbd.keyboard_path, None, Reply())
    kbd.start_notify(None, None, kbd.mouse_path, None, Reply())
    check("after bonding, the nodes are taken", kbd.input_open, {nodes[0][0], nodes[1][0]})
    kbd.cancel_give_back()
    kbd.close_inputs()
    for fd in ends:
        os.close(fd)


def test_scan_links():
    """At a start, and when a subscription arrives before any change of a host was seen, the
    hosts whose GATT link is up are read from BlueZ once, through the call every BlueZ call of
    this program goes by; after that runs whatever was waiting for the answer."""
    kbd = keyboard()
    kbd.notified.clear()
    kbd.links.clear()
    kbd.mode = mod.BLUETOOTH
    kbd.bus = FakeBus({})                      # a bus, so that BlueZ is asked; call is replaced below
    calls, after = [], []

    def device(address, connected, resolved):
        return {"org.bluez.Device1": {"Bonded": GLib.Variant("b", True), "Address": GLib.Variant("s", address),
                                      "Connected": GLib.Variant("b", connected),
                                      "ServicesResolved": GLib.Variant("b", resolved)}}

    objects = {HOST: device("AA:BB:CC:DD:EE:FF", True, True),
               "/org/bluez/hci0/dev_BB": device("BB:BB:CC:DD:EE:FF", True, False)}

    def call(obj, iface, method, params, on_done=None, on_error=None):
        calls.append((obj, iface, method))
        on_done(GLib.Variant("(a{oa{sa{sv}}})", (objects,)))    # GetManagedObjects' shape

    kbd.call = call
    kbd.scan_links(lambda: after.append("after"))
    check("asked BlueZ for its objects, the way every BlueZ call goes", calls,
          [("/", "org.freedesktop.DBus.ObjectManager", "GetManagedObjects")])
    check("two connected peers are ambiguous", kbd.links, set())
    kbd.advertised = mod.BLUETOOTH
    kbd.update_device("/org/bluez/hci0/dev_BB", {"Connected": False})
    check("only the bonded receiver remains", kbd.links, {HOST})
    check("what was waiting runs after the links are known", after, ["after"])
    kbd.bus = None


def test_production():
    kbd = keyboard()
    for hook in ("type_text", "send_next", "test_pointer"):
        check("production has no " + hook, hasattr(kbd, hook), False)


def test_mode_key():
    """The ThinkVantage key gives one pulse per press (press and release at once). A single press
    toggles between the normal device and the Bluetooth keyboard once the double-press time has
    passed without a second pulse; two presses within it open the pairing window, from the normal
    device too; the rest of such a burst is ignored; a single press ends the window; so does the
    window running out, and a host that pairs during it."""
    kbd = keyboard()
    kbd.double_ms = 40
    kbd.reconcile = lambda *unused: None          # BlueZ and the nodes are not part of this
    pulse = lambda code=148: kbd.mode_key_event(mod.EV_KEY, code, 1) or kbd.mode_key_event(mod.EV_KEY, code, 0)
    kbd.enter_mode(mod.NORMAL, "test")
    check("start in the normal device", kbd.mode, mod.NORMAL)
    pulse()
    check("a single press waits for a second one", kbd.mode, mod.NORMAL)
    settle()
    check("single press from the normal device: Bluetooth keyboard", kbd.mode, mod.BLUETOOTH)
    pulse()
    settle()
    check("single press from the Bluetooth keyboard: normal device", kbd.mode, mod.NORMAL)
    pulse()
    pulse()
    pulse()                                      # a triple press is one double press
    settle()
    check("double press from the normal device: pairing window", kbd.mode, mod.PAIRING)
    check("the pairing window has a timer", kbd.pairing_timer is not None, True)
    kbd.mode_key_event(mod.EV_KEY, 248, 1)       # another hotkey of the same node
    kbd.mode_key_event(mod.EV_KEY, 148, 0)       # a release record alone
    settle()
    check("other keys and lone releases do nothing", kbd.mode, mod.PAIRING)
    pulse()
    settle()
    check("single press during the window: Bluetooth keyboard", kbd.mode, mod.BLUETOOTH)
    check("ending the window clears its timer", kbd.pairing_timer is None, True)
    pulse(360)
    pulse(360)
    settle()
    check("KEY_VENDOR is the same key", kbd.mode, mod.PAIRING)
    kbd.pairing_over()
    check("the window running out: Bluetooth keyboard", kbd.mode, mod.BLUETOOTH)
    kbd.mode = mod.PAIRING
    kbd.candidate = HOST
    kbd.on_device_changed(None, None, "/org/bluez/hci0/dev_AA", None, None,
                          GLib.Variant("(sa{sv}as)", ("org.bluez.Device1", {"Paired": GLib.Variant("b", True)}, [])))
    check("a host pairing during the window ends it", kbd.mode, mod.BLUETOOTH)
    check("every change was announced", announced,
          [mod.NORMAL, mod.BLUETOOTH, mod.NORMAL, mod.PAIRING, mod.BLUETOOTH, mod.PAIRING,
           mod.BLUETOOTH, mod.BLUETOOTH])
    check("the key is known under both kernel names", sorted(mod.MODE_KEY_CODES), [148, 360])


def test_discovery():
    """Use a private connection to check actual GATT and advertising properties."""
    kbd = keyboard()
    kbd.exporter = mod.Exporter(Gio.bus_get_sync(Gio.BusType.SESSION, None))
    try:
        kbd.export_gatt()
        kbd.export_advertisement()
        tree = kbd.exporter.tree
        adv = tree[kbd.adv_path]["org.bluez.LEAdvertisement1"]
        check("advertised profile", adv["ServiceUUIDs"].unpack(), [mod.uuid16(0x1812)])
        check("keyboard appearance", adv["Appearance"].unpack(), 0x03C1)
        for pairing in (False, True):
            kbd.discoverable = pairing
            check("discoverability follows pairing mode", adv["Discoverable"]().unpack(), pairing)
        services = [obj["org.bluez.GattService1"] for obj in tree.values()
                    if "org.bluez.GattService1" in obj]
        check("one HID and one Battery primary, DIS supplied by BlueZ",
              sorted((s["UUID"].unpack(), s["Primary"].unpack()) for s in services),
              [(mod.uuid16(0x180F), True), (mod.uuid16(0x1812), True)])
        for path, props in tree.items():
            if "org.bluez.GattCharacteristic1" in props:
                flags = props["org.bluez.GattCharacteristic1"]["Flags"].unpack()
                ops = {op for op in ("read", "write", "notify") if op in flags}
                if "write-without-response" in flags:
                    ops.add("write")
                check("encryption flags for " + path,
                      all("encrypt-" + op in flags for op in ops), True)
        check("battery is still readable", "read" in tree[mod.BASE + "/battery/level"][
              "org.bluez.GattCharacteristic1"]["Flags"].unpack(), True)
    finally:
        kbd.exporter.forget_everything()


def test_reconcile():
    """What every mode registers, reads and inhibits: the normal device has no advertisement
    and reads nothing; the Bluetooth keyboard advertises, not discoverable; the pairing window
    advertises discoverable. A change between the two Bluetooth modes releases the old
    advertisement before the new one is registered; the inhibitor follows the mode."""
    kbd = keyboard()
    calls, state = [], {"registered": None}
    kbd.enter_mode(mod.NORMAL, "test")           # with the stubbed hold_awake from keyboard()

    def call(obj, iface, method, params, on_done=None, on_error=None):
        calls.append(method)
        if method == "RegisterAdvertisement":
            state["registered"] = "pairing" if kbd.discoverable else "bluetooth"
        elif method == "UnregisterAdvertisement":
            state["registered"] = None
        on_done(None)

    kbd.call = call
    awake.clear()
    kbd.enter_mode(mod.NORMAL, "test again")
    check("normal device: nothing registered", (calls, state["registered"]), ([], None))
    kbd.enter_mode(mod.BLUETOOTH, "test")
    check("Bluetooth keyboard: one registration, not discoverable",
          (calls, state["registered"], kbd.discoverable), (["RegisterAdvertisement"], "bluetooth", False))
    kbd.enter_mode(mod.PAIRING, "test")
    check("pairing window: released, then registered discoverable",
          (calls[1:], state["registered"], kbd.discoverable),
          (["UnregisterAdvertisement", "RegisterAdvertisement"], "pairing", True))
    kbd.enter_mode(mod.NORMAL, "test")
    check("back to the normal device: released only",
          (calls[3:], state["registered"]), (["UnregisterAdvertisement"], None))
    check("default profile leaves sleep alone", awake, [False])
    kbd.enter_mode(mod.PAIRING, "test")
    check("normal device to pairing window: registered discoverable",
          (calls[4:], state["registered"]), (["RegisterAdvertisement"], "pairing"))
    kbd.pairing_over()
    check("window over: released, then registered plain",
          (calls[5:], state["registered"], kbd.mode),
          (["UnregisterAdvertisement", "RegisterAdvertisement"], "bluetooth", mod.BLUETOOTH))


def test_advertisement_failure():
    """The X230's controller refuses a connectable advertisement while a host is connected.
    Without a host a refused registration counts as an attempt and is tried again; with a host
    subscribed it is deferred, and the host's disconnect is what starts the registration again."""
    kbd = keyboard()
    state = {"refuse": True, "calls": 0}

    class Refused:
        message = "Failed to register advertisement"

    def call(obj, iface, method, params, on_done=None, on_error=None):
        state["calls"] += 1
        if method == "RegisterAdvertisement" and state["refuse"]:
            on_error(method, Refused())
        else:
            on_done(None)

    kbd.call = call
    kbd.notified.clear()                         # no host yet
    kbd.links.clear()
    kbd.enter_mode(mod.BLUETOOTH, "test")
    check("no host: a refused registration counts as an attempt",
          (state["calls"], kbd.advertised, kbd.advertisement_failures, kbd.advertisement_busy),
          (1, None, 1, False))
    kbd.notified.add(kbd.keyboard_path)          # a host is subscribed now ...
    kbd.links.add(HOST)                          # ... and its link is up
    kbd.reconcile()
    check("host connected: a refused registration is deferred",
          (state["calls"], kbd.advertised, kbd.advertisement_failures), (2, None, 1))
    state["refuse"] = False
    kbd.notified.clear()                         # the host is gone altogether
    changed(kbd, {"Connected": GLib.Variant("b", False)})
    settle(2500)                                 # the registration comes a second later, on a whole second
    check("host disconnected: the advertisement is registered",
          (state["calls"], kbd.advertised, kbd.advertisement_failures), (3, mod.BLUETOOTH, 0))


def test_link_race():
    kbd = keyboard()
    kbd.mode = mod.BLUETOOTH
    kbd.key_event(mod.EV_KEY, 30, 1)
    kbd.value[kbd.keyboard_path] = sent[-1][1]
    kbd.on_device_changed(None, None, "/org/bluez/hci0/dev_BB", None, None,
                          GLib.Variant("(sa{sv}as)", ("org.bluez.Device1",
                          {"Connected": GLib.Variant("b", False)}, [])))
    kbd.key_event(mod.EV_KEY, 30, 1)
    check("other device goes away: key not re-armed", len(sent), 1)
    changed(kbd, {"Connected": GLib.Variant("b", False)})
    check("bonded read after disconnect is neutral", kbd.value[kbd.keyboard_path], bytes(8))
    check("disconnect keeps both subscriptions", len(kbd.notified), 2)
    kbd.key_event(mod.EV_KEY, 30, 1)
    kbd.mouse_event(mod.EV_KEY, mod.BTN_LEFT, 1)
    kbd.mouse_event(mod.EV_SYN, mod.SYN_REPORT, 0)
    check("no late events on a disconnected bond", (len(sent), kbd.held, kbd.trackpoint.buttons),
          (1, [], 0))
    changed(kbd, {"Connected": GLib.Variant("b", True)})
    calls = []

    class RecordingBus:
        def call(self, *args):
            calls.append(args[3])

    kbd.bus = RecordingBus()
    kbd.advertisement_failed("RegisterAdvertisement", GLib.Error("busy"))
    check("unresolved link is not probed for forced disconnect", calls, [])
    check("only a delayed retry remains", kbd.adv_retry is not None, True)
    changed(kbd, {"ServicesResolved": GLib.Variant("b", True)})
    settle(3100)
    check("quick reconnect cancels advertising work", (calls, kbd.adv_retry), ([], None))
    check("reconnect never repeats held key", (len(sent), kbd.held), (1, []))
    kbd.key_event(mod.EV_KEY, 30, 0)
    kbd.key_event(mod.EV_KEY, 30, 1)
    kbd.key_event(mod.EV_KEY, 30, 0)
    check("first fresh tap after reconnect", [v[1][2] for v in sent], [4, 4, 0])
    kbd.retry_advertisement(2)
    kbd.enter_mode(mod.NORMAL, "test")
    check("normal mode cancels pending retry", kbd.adv_retry, None)


def test_agent():
    kbd = keyboard()
    kbd.receiver = None

    def ask(device):
        reply = Reply()
        kbd.authorize(None, None, None, GLib.Variant("(o)", (device,)), reply)
        return reply.error or "accepted"

    kbd.mode = mod.PAIRING
    kbd.agent_registered_now = True
    check("first candidate in window", ask(HOST), "accepted")
    check("no second candidate", ask(HOST + "_BB"), "org.bluez.Error.Rejected")
    for mode in (mod.BLUETOOTH, mod.NORMAL):
        kbd.mode = mode
        check("no pairing outside window", ask(HOST), "org.bluez.Error.Rejected")


def test_normal_releases():
    """Back in the normal device nothing stays pressed on the host: both reports go out with
    all bits clear and what was reported is forgotten, while the keys that are physically down
    stay known; from then on nothing is forwarded, whatever happens on the nodes."""
    kbd = keyboard()
    kbd.reconcile = lambda *unused: None
    kbd.mode = mod.BLUETOOTH
    kbd.key_event(mod.EV_KEY, 30, 1)
    kbd.mouse_event(mod.EV_KEY, mod.BTN_LEFT, 1)
    kbd.mouse_event(mod.EV_SYN, mod.SYN_REPORT, 0)
    sent.clear()
    kbd.enter_mode(mod.NORMAL, "test")
    check("normal device: all-clear on both reports", sent,
          [(kbd.keyboard_path, bytes(8)), (kbd.mouse_path, bytes(8))])
    check("normal device: nothing remembered as reported", (kbd.held, kbd.trackpoint.reported), ([], 0))
    check("normal device: stale buttons cleared", kbd.trackpoint.buttons, 0)
    kbd.key_event(mod.EV_KEY, 42, 1)
    kbd.mouse_event(mod.EV_KEY, mod.BTN_RIGHT, 1)
    kbd.mouse_event(mod.EV_SYN, mod.SYN_REPORT, 0)
    check("normal device: nothing is forwarded", sent,
          [(kbd.keyboard_path, bytes(8)), (kbd.mouse_path, bytes(8))])


def test_inhibitor():
    """The logind inhibitor of a Bluetooth mode holds sleep, the lid switch and the power key
    (once the desktop is gone nothing else deals with them), and it ends with the mode."""
    fd = os.open(os.devnull, os.O_RDONLY)
    asked = []
    kbd = keyboard()
    kbd.bus = FakeBus(lambda path, iface, method: None)
    kbd.bus.call_with_unix_fd_list_sync = lambda *args: asked.append(
        (args[0], args[1], args[2], args[4].unpack())) or (None, Holders([fd]))
    kbd.hold_awake = mod.HogpKeyboard.hold_awake.__get__(kbd)
    kbd.mode = mod.BLUETOOTH
    kbd.hold_awake(True)
    kbd.hold_awake(True)
    check("a Bluetooth mode holds one inhibitor", asked,
          [(mod.LOGIND, mod.LOGIND_PATH, mod.LOGIND_MANAGER,
            ("sleep:handle-lid-switch:handle-power-key", "ThinkBoard", "Bluetooth keyboard in use", "block"))])
    check("the inhibitor is asked once while one is held", len(asked), 1)
    kbd.hold_awake(False)
    try:
        os.fstat(fd)
        closed = False
    except OSError:
        closed = True
    check("the inhibitor ends with the mode: its descriptor is closed", (closed, kbd.sleep_lock), (True, None))


class Holders:
    def __init__(self, fds):
        self.fds = fds

    def steal_fds(self):
        return self.fds


def test_mode_on_the_bus():
    """The status console reads the mode from the session bus: export_mode offers the three
    properties to any client, and every mode change is announced as a PropertiesChanged."""
    kbd = keyboard()
    kbd.reconcile = lambda *unused: None
    kbd.export_mode()
    check("the mode is exported on the session bus", kbd.mode_exporter is not None, True)
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    seen = []
    bus.signal_subscribe(bus.get_unique_name(), "org.freedesktop.DBus.Properties", "PropertiesChanged",
                         mod.HOGP_PATH, None, Gio.DBusSignalFlags.NONE, lambda *args: seen.append(args[5]), None)

    def read(name):
        """A property as the console reads it: answered while the loop runs, because the console
        and the program share this connection in the test."""
        done = []
        loop = GLib.MainLoop()

        def replied(conn, result, user_data):
            done.append(conn.call_finish(result).unpack()[0])
            loop.quit()

        bus.call(bus.get_unique_name(), mod.HOGP_PATH, "org.freedesktop.DBus.Properties", "Get",
                 GLib.Variant("(ss)", (mod.HOGP_NAME, name)), None, Gio.DBusCallFlags.NONE, 2000, None,
                 replied, None)
        GLib.timeout_add(3000, loop.quit)
        loop.run()
        return done[0]

    kbd.enter_mode(mod.BLUETOOTH, "test")
    check("the properties are there for the console", [read("Mode"), read("PairingUntil"), read("Name")],
          [mod.BLUETOOTH, 0.0, "test"])
    settle()
    check("the change is announced", [value.unpack() for value in seen],
          [(mod.HOGP_NAME, {"Mode": mod.BLUETOOTH, "PairingUntil": 0.0}, [])])
    kbd.enter_mode(mod.PAIRING, "test")
    check("the pairing window's end is a number of seconds",
          abs(read("PairingUntil") - time.time() - mod.PAIRING_SECONDS) < 2, True)
    GLib.source_remove(kbd.pairing_timer)
    kbd.mode = mod.NORMAL
    kbd.bus = FakeBus(lambda path, iface, method: GLib.Variant("(v)", (GLib.Variant("s", "AA:BB:CC:DD:EE:FF"),)))
    kbd.stop()
    check("stopping gives the name up", (kbd.mode_exporter, kbd.mode_name), (None, 0))


def sandbox():
    """A fresh directory under the temporary one, for files a test lets the program read."""
    base = pathlib.Path(tempfile.mkdtemp(prefix="hogp-test-")).resolve()
    assert base.is_relative_to(pathlib.Path(tempfile.gettempdir()).resolve()), base
    return base


def test_dedicated_mode():
    """Entering a Bluetooth mode from the normal device leaves the desktop: the sound is muted
    (and whether it was muted before is kept), the status console comes in front at once, and the
    session manager is asked to log out. Once the desktop's target is gone (or after
    LOGOUT_SECONDS, by stopping it) the processes of the console VT's session get a hang-up.
    Back in the normal device the sound is as it was, the file is gone and the repeat timer with
    it. Without a status console the desktop is kept, a session that is the user's only one is
    kept, and a start in the normal device restores a sound an earlier run left off."""
    base = sandbox()
    # The program reads <CGROUP_ROOT>/user.slice/user-<uid>.slice/<scope>/cgroup.procs, where
    # the scope is what logind names (as below).
    scope = "session-%d.scope" % os.getuid()
    directory = base / "user.slice" / ("user-%d.slice" % os.getuid()) / scope
    assert directory.resolve().is_relative_to(base) and ".." not in scope.split("/")
    directory.mkdir(parents=True)
    procs = directory / "cgroup.procs"
    procs.write_text("740\n1193\n%d\n" % os.getpid(), encoding="utf-8")
    keep = mod.CGROUP_ROOT, mod.STATE_DIRECTORY, mod.os, mod.GLib
    mod.CGROUP_ROOT, mod.STATE_DIRECTORY = str(base), str(base / "state")
    mod.os, mod.GLib = Recorded(os, "kill"), Recorded(GLib, "timeout_add_seconds", "source_remove")
    sound, mutes = {"muted": False}, []

    def set_mute(muted, target):
        mutes.append(muted)
        sound["muted"] = muted
        return True

    mod.default_sink = lambda: ("1", "mock")
    mod.sink_is_muted = lambda target: sound["muted"]
    mod.mute_sink = set_mute
    desktop = {"state": "active"}
    objects = {"1": ("tty1", scope), "2": ("tty2", "session-%d.scope" % (os.getuid() + 1)),
               "3": ("pts/0", "session-%d.scope" % (os.getuid() + 2))}
    active, denied = {"2": False}, {"now": False}
    paths = {sid: "/org/freedesktop/login1/session/_%d" % (30 + int(sid)) for sid in objects}
    ids = {path: sid for sid, path in paths.items()}
    unit = "/org/freedesktop/systemd1/unit/graphical_2dsession_2etarget"
    console = (paths["2"], mod.LOGIND_SESSION, "Activate")
    logout = ("/KSMServer", mod.KSM_IFACE, "closeSession")
    request = [(mod.HOGP_PATH, mod.HOGP_IFACE, "RequestConsole")]
    look = [("/org/freedesktop/systemd1", "org.freedesktop.systemd1.Manager", "LoadUnit"),
            (unit, "org.freedesktop.DBus.Properties", "Get")]        # is the desktop up?
    stop = (unit, "org.freedesktop.systemd1.Unit", "Stop")
    hangups = [(740, signal.SIGHUP), (1193, signal.SIGHUP)]

    def logind(path, iface, method):
        if method == "ListSessions":
            return GLib.Variant("(a(susso))", ([(sid, os.getuid(), "tester", "seat0", paths[sid]) for sid in objects],))
        if method == "GetAll":
            tty, scope_of = objects[ids[path]]
            return GLib.Variant("(a{sv})", ({"TTY": GLib.Variant("s", tty), "Scope": GLib.Variant("s", scope_of),
                                           "State": GLib.Variant("s", "active"),
                                           "Active": GLib.Variant("b", active.get(ids[path], False))},))
        if method == "Activate" and denied["now"]:
            return GLib.Error("Access denied")   # what logind says without a seat's session
        if method == "Activate":
            active["2"] = True
        return GLib.Variant("()", ())                 # Activate

    def manager(path, iface, method):
        if method == "LoadUnit":
            return GLib.Variant("(o)", (unit,))
        if method == "Get":
            return GLib.Variant("(v)", (GLib.Variant("s", desktop["state"]),))
        return GLib.Variant("(b)", (True,)) if method == "closeSession" else GLib.Variant("()", ())

    kbd = keyboard()
    kbd.leave_gui, kbd.reconcile = True, lambda *unused: None
    kbd.display_owner = lambda: ":1.7"
    system, session = FakeBus(logind), FakeBus(manager)
    kbd.bus, kbd.session, kbd.mode_exporter = system, session, object()     # the mode is exported
    killed = mod.os.done.setdefault("kill", [])
    timers = mod.GLib.done.setdefault("timeout_add_seconds", [])
    removed = mod.GLib.done.setdefault("source_remove", [])

    def fresh():
        del killed[:], mutes[:], system.calls[:], session.calls[:], session.signals[:], timers[:], removed[:]
        desktop["state"], active["2"], denied["now"] = "active", False, False

    activations = lambda: [call for call in system.calls if call[2] == "Activate"]
    requests = lambda: [sent for sent in session.signals if sent[2] == "RequestConsole"]

    kbd.enter_mode(mod.NORMAL, "test")
    fresh()
    kbd.enter_mode(mod.BLUETOOTH, "single press")
    check("entering: the sound is muted and its state before is kept", (mutes, json.loads(mod.audio_state().read_text())),
          ([True], {"muted": False, "node": "mock"}))
    check("entering: the session manager is asked to log out", session.calls, look + [logout])
    check("entering: the status console comes in front at once and nothing is ended",
          (killed, activations(), requests()), ([], [console], request))
    check("entering: the mute is repeated and the desktop watched",
          sorted(entry[0] for entry in timers), [1, mod.MUTE_SECONDS])
    check("the desktop still there: the watcher goes on", kbd.desktop_gone(), True)
    check("the desktop still there: nothing is ended", (killed, activations()), ([], [console]))
    desktop["state"] = "inactive"
    check("the desktop gone: the watcher ends", kbd.desktop_gone(), False)
    check("the desktop gone: the console session's processes get a hang-up", killed, hangups)
    check("the desktop gone: no redundant activation", activations(), [console])
    check("the desktop gone: no redundant request", requests(), request)
    check("the desktop gone: the logout was asked once, the desktop looked at twice", session.calls,
          look + [logout] + look + look)
    check("the sound stays off while the desktop went", kbd.keep_muted(), True)
    kbd.enter_mode(mod.NORMAL, "single press")
    check("back in the normal device: the sound is as it was", (mutes[-1], sound["muted"]), (False, False))
    check("back: the state file and the repeat timer are gone", (mod.audio_state().exists(), removed),
          (False, [(1001,)]))

    fresh()
    kbd.enter_mode(mod.BLUETOOTH, "single press")
    kbd.logout_started = time.monotonic() - mod.LOGOUT_SECONDS - 1
    check("no logout in time: the desktop's target is stopped, then the same as above",
          (kbd.desktop_gone(), session.calls, killed, activations()),
          (False, look + [logout] + look + look[:1] + [stop], hangups, [console]))
    kbd.enter_mode(mod.NORMAL, "single press")

    fresh()
    kbd.enter_mode(mod.BLUETOOTH, "single press")
    kbd.enter_mode(mod.NORMAL, "single press at once")
    check("back before the desktop went: the watcher stops and nothing is ended", (kbd.desktop_gone(), killed),
          (False, []))
    check("back before the desktop went: the sound is as it was", (mutes, sound["muted"]), ([True, False], False))

    fresh()
    denied["now"] = True
    kbd.enter_mode(mod.BLUETOOTH, "single press")
    generation = kbd.console_generation
    for n in range(1, mod.FRONT_TRIES + 1):
        kbd.leave_desktop(n, generation)
    check("activation failed: bounded attempts", (len(requests()), len(activations())),
          (mod.FRONT_TRIES, mod.FRONT_TRIES))
    check("activation failed: local control without muting or ending a session",
          (kbd.mode, mutes, killed, session.calls), (mod.NORMAL, [], [], []))
    fresh()
    kbd.enter_mode(mod.BLUETOOTH, "new mode")
    before = list(session.calls)
    kbd.leave_desktop(1, generation)
    check("stale retries do nothing", session.calls, before)
    kbd.enter_mode(mod.NORMAL, "test")
    fresh()
    del objects["2"]
    fresh()
    kbd.enter_mode(mod.BLUETOOTH, "single press")
    check("no status console: the desktop and the sound are kept", (mutes, session.calls), ([], []))
    objects["2"] = ("tty2", "session-%d.scope" % (os.getuid() + 1))

    fresh()
    desktop["state"] = "inactive"
    kbd.enter_mode(mod.NORMAL, "test")
    del mutes[:]
    kbd.enter_mode(mod.BLUETOOTH, "single press")
    check("no desktop: the console session ends at once and the console comes in front",
          (session.calls, killed, activations()), (look, hangups, [console]))
    kbd.enter_mode(mod.NORMAL, "single press")

    fresh()
    del objects["2"], objects["3"]
    kbd.end_console_session()
    check("the user's only session is kept", (killed, mod.audio_state().exists()), ([], False))
    mod.audio_state().parent.mkdir(parents=True, exist_ok=True)
    mod.audio_state().write_text(json.dumps({"muted": True}), encoding="utf-8")
    sound["muted"] = True
    fresh()
    kbd.mode = None                             # as at a start
    kbd.enter_mode(mod.NORMAL, "start")
    check("a start in the normal device restores what an earlier run left off",
          (mutes, mod.audio_state().exists()), ([True], False))
    sound["muted"] = False
    mod.audio_state().write_text(json.dumps({"muted": False}), encoding="utf-8")
    fresh()
    kbd.mode = None
    kbd.enter_mode(mod.NORMAL, "start")
    check("... and turns the sound on when it was on", (mutes[-1], sound["muted"]), (False, False))
    mod.CGROUP_ROOT, mod.STATE_DIRECTORY, mod.os, mod.GLib = keep


callback_errors = []


def record_exception(kind, value, traceback):
    # PyGObject reports exceptions to this hook and resumes the main loop.
    callback_errors.append(kind.__name__)
    sys.__excepthook__(kind, value, traceback)


sys.excepthook = record_exception
mod = load(sys.argv[1] if len(sys.argv) > 1 else "share/hogp-kbd.py")
assert mod.EVENT_SIZE == 24, mod.EVENT_SIZE
sent, awake, announced = [], [], []
HOST = "/org/bluez/hci0/dev_AA"           # the stand-in host on the stand-in bus
test_wire_format()
test_report_map()
test_keyboard()
test_key_transitions()
test_trackpoint()
test_subscribe()
from unittest.mock import patch
# Real GLib watches on pipes, mock only the evdev-exclusive ioctl.
with patch.object(mod.fcntl, "ioctl", return_value=0):
    test_forwarding()
    test_grab_follows_subscription()
test_scan_links()
test_production()
test_mode_key()
test_discovery()
test_reconcile()
test_advertisement_failure()
test_link_race()
test_agent()
test_normal_releases()
test_inhibitor()
test_mode_on_the_bus()
test_dedicated_mode()
if callback_errors:
    sys.exit("FAIL uncaught exceptions in callbacks: " + ", ".join(callback_errors))
print("all checks passed")
