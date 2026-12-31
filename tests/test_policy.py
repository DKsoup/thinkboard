"""Synthetic BlueZ policy checks. No physical inputs, no system bus."""
import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

if os.environ.get("DBUS_SYSTEM_BUS_ADDRESS") != "unix:path=/dev/null":
    raise SystemExit("use scripts/check-engine.sh")

spec = importlib.util.spec_from_file_location("hid", sys.argv[1])
h = importlib.util.module_from_spec(spec)
spec.loader.exec_module(h)
V = h.GLib.Variant
A = h.ADAPTER + "/dev_02_00_00_00_00_01"
B = h.ADAPTER + "/dev_02_00_00_00_00_02"
READY = dict(Connected=True, Bonded=True, ServicesResolved=True)


class Policy(unittest.TestCase):
    def setUp(self):
        self.k = k = h.HogpKeyboard(Mock(), "fixture", "")
        k.mode = k.advertised = h.BLUETOOTH
        k.receiver = A
        k.notified = {k.keyboard_path, k.mouse_path}
        k.update_device(A, READY)
        k.announce = k.publish_mode = k.hold_awake = Mock()
        k.bluez_owner = ":1.99"
        self.addCleanup(k.cancel_give_back)

    def test_unrelated_device(self):
        k = self.k
        k.key_event(h.EV_KEY, 30, 1)
        self.assertEqual(k.bus.emit_signal.call_args.args[0], ":1.99")
        k.update_device(B, READY)
        self.assertFalse(k.host_listening())
        self.assertFalse(k.held)
        n = k.bus.emit_signal.call_count
        k.key_event(h.EV_KEY, 30, 1)
        self.assertEqual(n, k.bus.emit_signal.call_count)
        k.update_device(B, dict(Connected=False, Bonded=False))
        self.assertTrue(k.host_listening())
        k.update_device(A, dict(Connected=False))
        k.update_device(B, READY)
        self.assertFalse(k.host_listening())

    def test_invalidated_bond(self):
        self.k.update_device(A, {}, ["Bonded"])
        self.assertFalse(self.k.host_listening())

    def test_receiver_subscription(self):
        k = self.k
        k.update_device(A, {"Bonded":False})
        reply = Mock()
        k.start_notify(None, None, k.keyboard_path, None, reply)
        reply.return_dbus_error.assert_called_once()
        self.assertFalse(k.notified)

    def test_pairing_persistence(self):
        k = self.k
        k.mode = h.PAIRING
        k.receiver = None
        k.candidate = A
        k.enter_mode = Mock()
        with tempfile.TemporaryDirectory() as tmp:
            k.receiver_file = Path(tmp) / "target"
            k.update_device(A, READY)
            self.assertEqual(k.receiver_file.read_text(), A)
            self.assertEqual(k.receiver_file.stat().st_mode & 0o777, 0o600)
            k.enter_mode.assert_called_once()

    def test_service_restrictions(self):
        k = self.k
        for mode, device, service, grant in [
            (h.PAIRING, A, 0x1812, True), (h.PAIRING, B, 0x1812, False),
            (h.PAIRING, A, 0x1101, False), (h.NORMAL, A, 0x1812, False)
        ]:
            k.mode = mode
            reply = Mock()
            k.authorize_service(None, None, None, V("(os)",(device,h.uuid16(service))),reply)
            self.assertEqual(reply.return_value.called,grant)

    def test_agent_lifetime(self):
        calls = []
        k = self.k
        def call(obj, iface, method, params, done):
            calls.append(method)
            done(None)
        k.call = call
        for mode in (h.NORMAL,h.BLUETOOTH,h.PAIRING,h.PAIRING,h.BLUETOOTH,h.NORMAL):
            k.mode = mode
            k.sync_agent()
        self.assertEqual(calls, ["RegisterAgent","RequestDefaultAgent","UnregisterAgent"])

    def test_reject_other_report_reader(self):
        k = self.k
        reply = Mock()
        k.key_event(h.EV_KEY,30,1)
        k.read_value(None,None,k.keyboard_path,V("(a{sv})",({"device":V("o",B)},)),reply)
        reply.return_dbus_error.assert_called_once()
        reply.return_value.assert_not_called()

    def test_default_mode_preserves_desktop(self):
        k = self.k
        k.leave_desktop = k.grab_hotkeys = k.restore_audio = Mock()
        k.mode = h.NORMAL
        k.reconcile = Mock()
        k.enter_mode(h.BLUETOOTH, "test")
        k.enter_mode(h.NORMAL, "test")
        k.leave_desktop.assert_not_called()


if __name__ == "__main__":
    unittest.main(argv=sys.argv[:1])
