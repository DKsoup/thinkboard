"""Exercise system setup against a synthetic filesystem. Never elevate or use real devices."""
import importlib.util
import os
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("access", Path(__file__).resolve().parents[1] / "share/access.py")
a = importlib.util.module_from_spec(spec)
spec.loader.exec_module(a)


class TestAccess(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.nodes = [self.dir / str(n) for n in range(3)]
        for p in self.nodes:
            p.touch()
        for attr in ("LEDGER", "RULE", "PANEL", "KEYS", "HOOK", "HOTKEY", "BRIGHT"):
            setattr(a, attr, self.dir / attr)
        a.LEDGER.mkdir()
        self.state = a.LEDGER / "state.json"
        self.fake("hardware",return_value=self.nodes)
        self.commands = self.fake("run",return_value=0)
        self.fake_chown = patch.object(os, "chown").start()
        self.addCleanup(patch.stopall)

    @staticmethod
    def fake(name, **kwargs):
        return patch.object(a,name,**kwargs).start()

    def install(self):
        a.install(os.getuid(),SimpleNamespace(pw_dir=str(self.dir),pw_name="test"),[], "fake")

    def test_permissions(self):
        self.install()
        data = a.json.loads(self.state.read_text())
        self.assertEqual(len(a.RULE.read_text().splitlines()),3)
        self.assertNotIn('MODE=',a.RULE.read_text())
        self.assertEqual(self.fake_chown.call_count,3)
        self.assertFalse(a.PANEL.exists())
        a.remove(data)
        self.assertFalse(a.RULE.exists())
        self.assertFalse(self.state.exists())

    def test_rollback(self):
        self.commands.side_effect = [OSError("mock failure"), 0, 0]
        with self.assertRaises(OSError):
            self.install()
        self.assertFalse(self.state.exists())
        self.assertFalse(a.RULE.exists())

    def test_manual_changes_preserved(self):
        self.install()
        a.RULE.write_text("manual change")
        with self.assertRaises(ValueError):
            a.remove(a.json.loads(self.state.read_text()))
        self.assertEqual(a.RULE.read_text(),"manual change")

    def test_conflict(self):
        a.RULE.write_text("old")
        with self.assertRaises(ValueError):
            self.install()
        self.commands.assert_not_called()

    def test_console_template(self):
        data = dict(uid=1234,home="/home/test",dedicated=True,mask=0x780000)
        units = a.templates(data)
        self.assertIn("/home/test/.local/share/thinkboard/share/hogp-display.py", units[a.PANEL])
        self.assertIn("User=1234",units[a.PANEL])
        self.assertIn("PAMName=login",units[a.PANEL])
        self.assertNotIn("autologin",units[a.PANEL])
        self.assertIn("0x798004",units[a.KEYS])


if __name__ == "__main__":
    unittest.main()
