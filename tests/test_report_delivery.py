"""Verify actual PropertiesChanged delivery over an isolated test session bus.
No BlueZ registration, real input devices, signal probes or live input are used.
Run with DBUS_SYSTEM_BUS_ADDRESS=unix:path=/dev/null dbus-run-session --
python3 -B tests/test_report_delivery.py share/hogp-kbd.py
"""
import importlib.util
import os
import sys
from gi.repository import Gio, GLib

if os.environ.get("DBUS_SYSTEM_BUS_ADDRESS") != "unix:path=/dev/null":
    raise SystemExit("Run with an isolated bus as described in the module header.")
spec = importlib.util.spec_from_file_location("hogp", sys.argv[1])
hogp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hogp)
bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
kbd = hogp.HogpKeyboard(bus, "test", "")
kbd.mode = kbd.advertised = hogp.BLUETOOTH
kbd.leave_gui = False
kbd.notified.update([kbd.keyboard_path, kbd.mouse_path])
host = "/org/bluez/hci0/dev_TEST"
kbd.receiver = host
kbd.bluez_owner = bus.get_unique_name()
kbd.devices[host] = {"Bonded": True}
loop = GLib.MainLoop()
reports = []


def receive(conn, sender, path, iface, signal, args, data):
    name, changed, invalidated = args.unpack()
    if name == "test.end":
        reports.append(None)
        loop.quit()
    else:
        reports.append(bytes(changed["Value"]))


def link(connected):
    props = {key: GLib.Variant("b", connected) for key in ("Connected", "ServicesResolved")}
    kbd.on_device_changed(None, None, host, None, None, GLib.Variant(
        "(sa{sv}as)", ("org.bluez.Device1", props, [])))


def send(code, *values):
    for value in values:
        kbd.key_event(hogp.EV_KEY, code, value)


props_iface = "org.freedesktop.DBus.Properties"
sub = bus.signal_subscribe(bus.get_unique_name(), props_iface, "PropertiesChanged",
                           kbd.keyboard_path, None, Gio.DBusSignalFlags.NONE, receive, None)
up = bytes(8)
down = bytes([0, 0, 4, 0, 0, 0, 0, 0])
shift = bytes([2]) + bytes(7)
shift_a = bytes([2, 0, 4]) + bytes(5)
expected = [down, up] * 23 + [shift, shift_a, shift, up, None]
for i in range(3):
    reports.clear()
    link(False)
    send(30, 1, 0)  # nothing sent while disconnected
    link(True)
    for _ in range(20):
        send(30, 1, 0)
    send(30, 1, 0, 1, 0)  # rapid double tap
    send(30, 1, 1, 2, 2, 0, 0)  # hold, kernel repeat and duplicate edges
    send(42, 1)
    send(30, 1, 0)
    send(42, 0)
    # An ordered end marker also catches an extra report after the last release.
    bus.emit_signal(None, kbd.keyboard_path, props_iface, "PropertiesChanged",
                    GLib.Variant("(sa{sv}as)", ("test.end", {}, [])))
    timer = GLib.timeout_add(2000, loop.quit)
    loop.run()
    if reports != expected or kbd.held or kbd.value[kbd.keyboard_path] != up:
        raise SystemExit(f"Round {i+1} failed: {len(reports)} messages incl. marker")
    GLib.source_remove(timer)
    print(f"Round {i+1}: 50/50 reports in order, neutral at end")
bus.signal_unsubscribe(sub)
