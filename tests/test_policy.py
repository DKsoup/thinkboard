"""Synthetic BlueZ policy checks. No physical inputs, no system bus."""
import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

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

    def test_partial_unsubscribe(self):
        k = self.k
        for _ in range(3):
            k.key_event(h.EV_KEY, 29, 1)
            k.key_event(h.EV_KEY, 30, 1)
            k.bus.emit_signal.reset_mock()
            k.stop_notify(None, None, k.mouse_path, None, Mock())
            k.key_event(h.EV_KEY, 30, 0)
            self.assertFalse(k.held)
            self.assertEqual(k.value[k.keyboard_path], bytes(8))
            self.assertEqual(k.bus.emit_signal.call_args.args[1], k.keyboard_path)
            k.start_notify(None, None, k.mouse_path, None, Mock())
            k.bus.emit_signal.reset_mock()
            for _ in range(20):
                for value in (1, 2, 0):
                    k.key_event(h.EV_KEY, 30, value)
            self.assertEqual(k.bus.emit_signal.call_count, 40)
            states = [bool(any(call.args[4].unpack()[1]["Value"]))
                      for call in k.bus.emit_signal.call_args_list]
            self.assertEqual(states, [True, False] * 20)
            self.assertFalse(k.held)
            k.mouse_event(h.EV_KEY, h.BTN_LEFT, 1)
            k.mouse_event(h.EV_SYN, h.SYN_REPORT, 0)
            k.stop_notify(None, None, k.keyboard_path, None, Mock())
            self.assertEqual(k.value[k.mouse_path], bytes(8))
            self.assertEqual(k.bus.emit_signal.call_args.args[1], k.mouse_path)
            self.assertEqual(k.trackpoint.buttons, 0)
            k.start_notify(None, None, k.keyboard_path, None, Mock())
            k.update_device(A, dict(Connected=False))
            k.update_device(A, READY)
            self.assertTrue(k.host_listening())

    def test_panel_must_be_active_and_host_ready(self):
        k = self.k
        k.leave_gui = True
        k.session = Mock()
        k.display_owner = Mock(return_value=":1.8")
        k.session_on = Mock(return_value={"active": False})
        k.show_console = Mock()
        k.desktop_running = Mock(return_value=True)
        k.mute_audio = Mock()
        k.graphical_unit = Mock()
        k.end_console_session = Mock()
        k.enter_mode = Mock()
        with patch.object(h.GLib, "timeout_add_seconds", return_value=7):
            k.leave_desktop()
            k.logout_started = -100
            k.desktop_gone()
            k.session_on.return_value = {"active": True}
            k.mode = h.PAIRING
            k.leave_desktop()
            k.mode = h.BLUETOOTH
            k.notified.clear()
            k.leave_desktop()
        self.assertFalse(any(c.args[3] == "closeSession" for c in k.session.call_sync.call_args_list))
        k.graphical_unit.assert_not_called()
        k.end_console_session.assert_not_called()
        k.mute_audio.assert_not_called()

    def test_agent_failure_and_early_cancel(self):
        k = self.k
        k.call = Mock()
        k.mode, k.advertised = h.NORMAL, None
        k.enter_mode(h.PAIRING, "test")
        self.assertEqual([c.args[2] for c in k.call.call_args_list], ["RegisterAgent"])
        self.assertIsNone(k.pairing_timer)
        k.call.call_args.args[4](None)
        self.assertEqual(k.call.call_args.args[2], "RequestDefaultAgent")
        k.call.call_args.args[5]("RequestDefaultAgent", None)
        self.assertEqual(k.mode, h.NORMAL)
        self.assertEqual(k.call.call_args.args[2], "UnregisterAgent")
        k.call.call_args.args[4](None)
        k.enter_mode(h.PAIRING, "test")
        done = k.call.call_args.args[4]
        k.enter_mode(h.NORMAL, "cancel")
        done(None)
        self.assertEqual(k.call.call_args.args[2], "UnregisterAgent")
        self.assertIsNone(k.pairing_timer)
        self.assertFalse(k.agent_registered_now)

    def test_panel_exit_cancels_forced_logout(self):
        k = self.k
        k.leave_gui = k.panel_ready = True
        k.panel_owner = ":1.8"
        k.logout_started = -100
        k.session_on = Mock(return_value={"active": True})
        k.display_owner = Mock(return_value=None)
        k.graphical_unit = Mock()
        k.end_console_session = Mock()
        k.restore_audio = Mock()
        k.call = Mock()
        k.panel_changed(None, None, None, None, None, V("(sss)", ("org.x230.Hogp.Display", ":1.8", "")))
        self.assertEqual(k.mode, h.NORMAL)
        self.assertFalse(k.desktop_gone())
        k.graphical_unit.assert_not_called()
        k.end_console_session.assert_not_called()

    def test_no_forced_stop_after_cancelled_save_dialog(self):
        k = self.k
        k.leave_gui = True
        k.session = Mock()
        k.session.call_sync.return_value = V("(b)", (False,))
        k.session_on = Mock(return_value={"active": True})
        k.display_owner = Mock(return_value=":1.5")
        k.desktop_running = Mock(return_value=True)
        k.mute_audio = k.restore_audio = Mock()
        k.graphical_unit = k.end_console_session = Mock()
        k.call = Mock()
        k.leave_desktop()
        self.assertEqual(k.mode, h.NORMAL)
        self.assertFalse(k.desktop_gone())
        k.graphical_unit.assert_not_called()

    def test_local_grabs_return_before_audio(self):
        k = self.k
        k.leave_gui = True
        k.call = Mock()
        k.close_inputs = Mock()
        k.restore_audio = lambda: k.close_inputs.assert_called_once()
        k.enter_mode(h.NORMAL, "test")
        self.assertEqual(k.mode, h.NORMAL)

    def test_audio_retry_and_output_change(self):
        k = self.k
        with tempfile.TemporaryDirectory() as tmp, patch.object(h, "STATE_DIRECTORY", tmp), \
                patch.object(h, "default_sink", return_value=("1", "speaker")) as sink, \
                patch.object(h, "sink_is_muted", return_value=None) as read, \
                patch.object(h, "mute_sink", return_value=True) as write, \
                patch.object(h.GLib, "timeout_add_seconds", return_value=7):
            k.keep_muted()
            write.assert_not_called()
            read.return_value = False
            with patch.object(h.os, "replace", side_effect=OSError):
                k.keep_muted()
                write.assert_not_called()
            k.keep_muted()
            write.assert_called_once_with(True, "1")
            sink.return_value = ("2", "headphones")
            k.keep_muted()
            k.mode = h.NORMAL
            k.restore_audio()
            self.assertEqual(write.call_count, 1)
            self.assertTrue(h.audio_state().exists())
            sink.return_value = ("3", "speaker")
            write.return_value = False
            k.retry_audio()
            self.assertTrue(h.audio_state().exists())
            write.return_value = True
            k.retry_audio()
            write.assert_called_with(False, "3")
            self.assertFalse(h.audio_state().exists())

    def test_agent_success_opens_one_timed_window(self):
        k = self.k
        k.mode, k.advertised = h.NORMAL, None
        k.call = Mock()
        k.enter_mode(h.PAIRING, "test")
        self.assertEqual(k.pairing_until, 0)
        k.call.call_args.args[4](None)
        self.assertIsNone(k.pairing_timer)
        k.call.call_args.args[4](None)
        self.assertEqual(k.call.call_args.args[2], "RegisterAdvertisement")
        self.assertTrue(k.discoverable)
        self.assertAlmostEqual(k.pairing_until - h.time.time(), 120, delta=2)
        timer = k.pairing_timer
        k.sync_agent()
        self.assertEqual(k.pairing_timer, timer)
        k.agent_cancelled(None, None, None, None, Mock())
        self.assertEqual(k.mode, h.NORMAL)
        self.assertIsNone(k.pairing_timer)

    def test_battery_and_led(self):
        k = self.k
        with tempfile.TemporaryDirectory() as tmp:
            bat = Path(tmp) / "BAT0"
            bat.mkdir()
            (bat / "type").write_text("Battery")
            for percent, wanted in (("62", 62), ("0", 0), ("101", None), ("bad", None)):
                (bat / "capacity").write_text(percent)
                self.assertEqual(h.battery_level(tmp), wanted)
        with patch.object(h, "battery_level", side_effect=[63, 63, 62, None]):
            k.notified.add(k.battery_path)
            k.refresh_battery()
            k.poll_battery()
            k.poll_battery()
            self.assertEqual(k.bus.emit_signal.call_count, 2)
            self.assertEqual(k.value[k.battery_path], bytes([62]))
            reply = Mock()
            k.read_value(None, None, k.battery_path, V("(a{sv})", ({},)), reply)
            reply.return_dbus_error.assert_called_once()
        reply = Mock()
        k.write_value(None, None, k.led_path, V("(aya{sv})", ([2], {"device": V("o", A)})), reply)
        self.assertEqual(k.value[k.led_path], bytes([2]))

    def test_no_stir_broadcast(self):
        k = self.k
        k.mode_exporter = k.session = Mock()
        k.note_stir(taps=1)
        self.assertIsNone(k.stir_timer)
        k.leave_gui = k.panel_ready = True
        k.panel_owner = ":1.13"
        with patch.object(h.GLib, "timeout_add", return_value=1):
            k.note_stir(taps=1)
            k.flush_stir()
            self.assertEqual(k.session.emit_signal.call_args.args[0], k.panel_owner)
            k.note_stir(taps=1)
            k.panel_owner = None
            k.flush_stir()
            self.assertEqual(k.session.emit_signal.call_count, 1)

    def test_agent_registration_failure_restores_previous_receiver(self):
        k = self.k
        k.call = Mock()
        k.enter_mode(h.PAIRING, "test")
        register = next(c for c in k.call.call_args_list if c.args[2] == "RegisterAgent")
        register.args[5]("RegisterAgent", None)
        self.assertEqual(k.mode, h.BLUETOOTH)
        self.assertIsNone(k.pairing_timer)
        self.assertTrue(k.host_listening())

    def test_transport_loss_releases_input_before_restart(self):
        k = self.k
        k.key_event(h.EV_KEY, 30, 1)
        k.close_inputs = Mock()
        k.on_error = Mock()
        k.removed(None, None, None, None, None, V("(oas)", (h.ADAPTER, ["org.bluez.Adapter1"])))
        self.assertFalse(k.held or k.notified or k.links)
        k.close_inputs.assert_called_once()
        k.on_error.assert_called_once()
        k.update_device(A, READY)
        self.assertFalse(k.host_listening())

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
            k.agent_registered_now = mode == h.PAIRING
            reply = Mock()
            k.authorize_service(None, None, None, V("(os)",(device,h.uuid16(service))),reply)
            self.assertEqual(reply.return_value.called,grant)

    def test_agent_lifetime(self):
        calls = []
        k = self.k
        k.reconcile = Mock()
        def call(obj, iface, method, params, done, failed):
            calls.append(method)
            done(None)
        k.call = call
        for mode in (h.NORMAL,h.BLUETOOTH,h.PAIRING,h.PAIRING,h.BLUETOOTH,h.NORMAL):
            k.mode = mode
            k.sync_agent()
        h.GLib.source_remove(k.pairing_timer)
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
