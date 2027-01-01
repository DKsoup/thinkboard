"""Separate app, BlueZ stand-in and observer connections on an isolated session bus."""
import importlib.util
import os
import sys
from gi.repository import Gio, GLib

if os.environ.get("DBUS_SYSTEM_BUS_ADDRESS") != "unix:path=/dev/null":
    raise SystemExit("use scripts/check-engine.sh")
spec = importlib.util.spec_from_file_location("hid",sys.argv[1])
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


def connection():
    return Gio.DBusConnection.new_for_address_sync(
        os.environ["DBUS_SESSION_BUS_ADDRESS"],
        Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION,
        None, None)


app, bluez, observer = connection(), connection(), connection()
kbd = m.HogpKeyboard(app, "test", "")
kbd.bluez_owner = kbd.exporter.owner = bluez.get_unique_name()
kbd.mode = m.BLUETOOTH
kbd.receiver = m.ADAPTER + "/dev_02_00_00_00_00_01"
kbd.update_device(kbd.receiver, dict(Connected=True, Bonded=True, ServicesResolved=True))
kbd.export_gatt()
loop = GLib.MainLoop()
seen = {"bluez": [], "observer": []}
for name, conn in [("bluez",bluez), ("observer",observer)]:
    conn.signal_subscribe(app.get_unique_name(), "org.freedesktop.DBus.Properties", "PropertiesChanged",
                          kbd.keyboard_path, None, Gio.DBusSignalFlags.NONE,
                          lambda *args, name=name: seen[name].append(args[5].unpack()[1]["Value"]), None)


def ask(conn, path, iface, method, denied=False):
    result = []
    def answered(bus, reply, _):
        try:
            result.append(bus.call_finish(reply).unpack())
        except GLib.Error as e:
            result.append(Gio.DBusError.get_remote_error(e))
        loop.quit()
    conn.call(app.get_unique_name(), path, iface, method, None, None,
              Gio.DBusCallFlags.NONE, 2000, None, answered, None)
    loop.run()
    if denied:
        assert result == ["org.freedesktop.DBus.Error.AccessDenied"], result
    else:
        assert isinstance(result[0],tuple), result
    return result[0]


try:
    manager = "org.freedesktop.DBus.ObjectManager"
    iface = "org.bluez.GattCharacteristic1"
    ask(observer, m.BASE, manager, "GetManagedObjects", True)
    assert kbd.keyboard_path in ask(bluez, m.BASE, manager, "GetManagedObjects")[0]
    ask(observer,kbd.keyboard_path,iface,"StartNotify",True)
    assert not kbd.notified
    for path in (kbd.keyboard_path,kbd.mouse_path):
        ask(bluez,path,iface,"StartNotify")
    for state in (1,0):
        kbd.key_event(m.EV_KEY,30,state)
    # Round trips on both connections act as barriers for prior messages.
    ask(bluez,m.BASE,manager,"GetManagedObjects")
    ask(observer,m.BASE,manager,"GetManagedObjects",True)
    assert [bytes(r) for r in seen["bluez"]] == [bytes(8),bytes([0,0,4,0,0,0,0,0]),bytes(8)]
    assert not seen["observer"]
    received = []
    for name, conn in (("panel", bluez), ("other", observer)):
        conn.signal_subscribe(app.get_unique_name(), m.HOGP_IFACE, "Stir", m.HOGP_PATH,
                              None, Gio.DBusSignalFlags.NONE,
                              lambda *args, name=name: received.append(name))
    kbd.session = app
    kbd.mode_exporter = object()
    kbd.panel_owner = bluez.get_unique_name()
    kbd.leave_gui = kbd.panel_ready = True
    kbd.stir_taps = 1
    kbd.flush_stir()
    ask(bluez, m.BASE, manager, "GetManagedObjects")
    ask(observer, m.BASE, manager, "GetManagedObjects", True)
    assert received == ["panel"]
    print("PASS private bus: authorized reports, directed panel updates, foreign methods rejected")
finally:
    kbd.exporter.forget_everything()
    for conn in (app,bluez,observer):
        conn.close_sync(None)
