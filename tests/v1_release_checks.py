"""Offline release checks for the reviewed ThinkBoard Python engine.

Run on Linux with PyGObject. Only synthetic data and pipes are used.
Pass the path to hogp-kbd.py as the first argument. Exit 1 means a check failed.
"""
import importlib.util
import io
import logging
import os
import sys
import unittest
import xml.etree.ElementTree as ET
from unittest.mock import patch

if __name__ != "__main__" or len(sys.argv) != 2:
    raise SystemExit("Run as python3 -B v1_release_checks.py path/to/hogp-kbd.py")
os.environ["DBUS_SYSTEM_BUS_ADDRESS"] = "unix:path=/dev/null"
os.environ["DBUS_SESSION_BUS_ADDRESS"] = "unix:path=/dev/null"
spec = importlib.util.spec_from_file_location("engine", sys.argv.pop())
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


class FakeBus:
    def __init__(self):
        self.count = 0

    def emit_signal(self, *args):
        self.count += 1


class ReleaseChecks(unittest.TestCase):
    def setUp(self):
        self.k = k = m.HogpKeyboard(FakeBus(), "test", "")
        k.mode = m.BLUETOOTH
        k.local_fn = k.leave_gui = False
        k.notified.update([k.keyboard_path, k.mouse_path])
        k.links.add("/org/bluez/hci0/dev_HOST")
        # Keep mode changes local to this object.
        k.reconcile = k.announce = k.publish_mode = k.restore_audio = lambda: None
        self.addCleanup(k.close_inputs)

    def link(self, device, connected):
        props = {name: m.GLib.Variant("b", connected)
                 for name in ("Connected", "ServicesResolved")}
        params = m.GLib.Variant("(sa{sv}as)", ("org.bluez.Device1", props, []))
        self.k.on_device_changed(None, None, "/org/bluez/hci0/dev_" + device,
                                 None, None, params)

    def test_edges_control(self):
        for state in (1, 1, 2, 0, 0):
            self.k.key_event(m.EV_KEY, 30, state)
        self.assertEqual(self.k.bus.count, 2)
        self.assertFalse(self.k.held)

    def test_no_per_key_usage_in_info(self):
        buf = io.StringIO()
        handler = logging.StreamHandler(buf)
        logger = m.log
        self.addCleanup(logger.setLevel, logger.level)
        self.addCleanup(logger.removeHandler, handler)
        logger.setLevel(logging.INFO)
        logger.addHandler(handler)
        for state in (1, 0):
            self.k.key_event(m.EV_KEY, 30, state)
        self.assertEqual(buf.getvalue().count("-> usage"), 0)

    def test_unrelated_link_cannot_reuse_cached_subscriptions(self):
        self.assertTrue(self.k.host_listening())
        self.link("HOST", False)
        self.assertFalse(self.k.host_listening())
        self.link("OTHER", True)
        self.assertFalse(self.k.host_listening())

    def test_missing_input_falls_back(self):
        self.k.input_nodes = [("dummy", "dummy", self.k.key_event)]
        with patch.object(m.os, "open", side_effect=FileNotFoundError("dummy")):
            self.k.open_inputs()
        self.assertEqual(self.k.mode, m.NORMAL)
        self.assertFalse(self.k.input_open)

    def open_pipe(self, fail):
        read_fd, write_fd = os.pipe()
        self.addCleanup(os.close, read_fd)
        self.write_fd = write_fd
        self.addCleanup(self.close_writer)
        self.k.input_nodes = [(f"/proc/self/fd/{read_fd}", "pipe", self.k.key_event)]
        error = OSError("simulated grab failure") if fail else None
        with patch.object(m.fcntl, "ioctl", side_effect=error, return_value=0):
            self.k.open_inputs()

    def close_writer(self):
        if self.write_fd is not None:
            os.close(self.write_fd)
            self.write_fd = None

    def test_grab_failure_does_not_register_input(self):
        self.open_pipe(True)
        self.assertFalse(self.k.input_open or self.k.inputs)

    def test_hangup_removes_input(self):
        self.open_pipe(False)
        self.assertTrue(self.k.input_open)
        self.close_writer()
        ctx = m.GLib.main_context_default()
        for _ in range(10):
            ctx.iteration(False)
        self.assertFalse(self.k.input_open or self.k.inputs)

    def test_agent_contract(self):
        root = ET.fromstring(m.XML_AGENT)
        for method, signature in (("DisplayPasskey", "ouq"), ("AuthorizeService", "os")):
            with self.subTest(method=method):
                args = root.findall(f".//method[@name='{method}']/arg[@direction='in']")
                self.assertEqual("".join(arg.attrib["type"] for arg in args), signature)


# Allow INFO to reach the in-memory log check without printing it to the terminal.
logging.getLogger().addHandler(logging.NullHandler())
unittest.main(verbosity=2)
