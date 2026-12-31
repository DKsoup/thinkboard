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

    def test_interrupted_removal_recovers_once(self):
        for failure in ("daemon-reload", "udevadm", "owners", "disable-linger"):
            with self.subTest(failure=failure):
                self.install()
                data = a.json.loads(self.state.read_text())
                data["linger"] = True
                def fail(program, *args):
                    if failure in (program, args[0]):
                        raise OSError("interrupted")
                self.commands.side_effect = fail
                if failure == "owners":
                    self.fake_chown.side_effect = OSError("interrupted")
                with self.assertRaises(OSError):
                    a.remove(data)
                self.assertFalse(a.RULE.exists())
                self.commands.side_effect = self.fake_chown.side_effect = None
                a.managed_action(a.json.loads(self.state.read_text()), "restore")
                self.commands.reset_mock()
                restored = a.json.loads(self.state.read_text())
                a.managed_action(restored, "restore")
                self.commands.assert_not_called()
                self.assertEqual(restored["phase"], "ready")
                a.verify(restored, strict=True)
                a.remove(restored)

    def test_recovery_keeps_external_changes(self):
        self.install()
        data = a.json.loads(self.state.read_text())
        a.RULE.unlink()
        with self.assertRaises(ValueError):
            a.restore(data)
        data.update(phase="deleting", deleting=[a.RULE.name])
        a.RULE.write_text("manual")
        with self.assertRaises(ValueError):
            a.restore(data)
        self.assertEqual(a.RULE.read_text(), "manual")

    def test_missing_middle_node_preserves_owner_alignment(self):
        self.install()
        data = a.json.loads(self.state.read_text())
        data["owners"] = [10, 20, 30]
        self.fake_chown.reset_mock()
        a.hardware.return_value = [self.nodes[0], None, self.nodes[2]]
        a.remove(data)
        self.assertFalse(self.state.exists())
        self.assertEqual([c.args[1] for c in self.fake_chown.call_args_list], [10, 30])

    def test_refresh_old_panel_checks_templates(self):
        data = dict(uid=1234, home="/home/test", dedicated=True, mask=0)
        for path, body in a.templates(data).items():
            path.write_text(body)
        a.managed_action(data, "refresh-panel")
        self.commands.assert_called_once_with("systemctl", "try-restart", a.PANEL.name)
        a.managed_action(data, "restore-panel")
        self.commands.assert_called_with("systemctl", "restart", a.PANEL.name)
        self.commands.reset_mock()
        a.PANEL.write_text("edited")
        with self.assertRaises(ValueError):
            a.managed_action(data, "refresh-panel")
        self.commands.assert_not_called()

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
