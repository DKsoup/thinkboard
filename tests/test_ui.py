"""Offline panel and notification tests. No console or desktop access."""
import ctypes as ct
import importlib.util
import os
from pathlib import Path
import struct
import time
import tempfile
import unittest
from unittest.mock import Mock, patch

SHARE = Path(__file__).resolve().parents[1] / "share"


def load(name):
    spec = importlib.util.spec_from_file_location(name, SHARE / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ui = load("ui_text")
vt = load("vt_font")
with patch.dict(os.environ, {"THINKBOARD_ZH_BETA": "1", "THINKBOARD_LANG": "zh"}):
    panel = load("hogp-display")
    kbd = load("hogp-kbd")

now = time.mktime((2026, 12, 29, 14, 32, 7, 0, 0, -1))
power = dict(capacity=73, status="Discharging", power=12, energy=18, external=False)


class Messages(unittest.TestCase):
    def test_default_is_english_on_chinese_systems(self):
        env = dict(LC_ALL="zh_CN.UTF-8", THINKBOARD_LANG="zh")
        self.assertFalse(ui.chinese(env))
        for value in ("", "0", "true", "on", "01", " 1"):
            self.assertFalse(ui.chinese(dict(env, THINKBOARD_ZH_BETA=value)))
        with patch.dict(os.environ, env, clear=True):
            self.assertFalse(load("hogp-display").CHINESE)
            self.assertFalse(load("hogp-kbd").CHINESE)

    def test_locale(self):
        for value in ("zh", "Zh-Hant", "zh_TW.UTF-8", "zh@Hans", " zh_CN:en "):
            self.assertTrue(ui.chinese({"LANGUAGE": value, "THINKBOARD_ZH_BETA": "1"}))
        for value in ("", "C", "en:zh", "zhx", "ja_JP.UTF-8", "en_ZH"):
            self.assertFalse(ui.chinese({"LANGUAGE": value, "THINKBOARD_ZH_BETA": "1"}))
        env = dict(THINKBOARD_LANG="en", LC_ALL="zh", LC_MESSAGES="en", LANGUAGE="zh:en", LANG="C")
        for key, want in zip(list(env), (False, True, False, True, False)):
            self.assertEqual(ui.chinese(dict(env, THINKBOARD_ZH_BETA="1")), want)
            env[key] = " "
        self.assertFalse(ui.chinese({}))
        self.assertTrue(kbd.CHINESE and panel.CHINESE)

    def test_notify(self):
        device = kbd.HogpKeyboard(None, "ThinkPad X230", "")
        with patch.object(kbd.Gio, "bus_get_sync") as bus:
            for mode, en, zh in ((kbd.NORMAL, "Normal mode", "正常模式"),
                                 (kbd.BLUETOOTH, "Bluetooth keyboard mode", "蓝牙键盘模式"),
                                 (kbd.PAIRING, "Pairing mode", "配对模式")):
                device.mode = mode
                for chinese, title in ((True, zh), (False, en)):
                    with patch.object(kbd, "CHINESE", chinese):
                        device.announce()
                    args = bus.return_value.call.call_args.args
                    self.assertEqual(args[3], "Notify")
                    data = args[4].unpack()
                    self.assertEqual(data[:4], ("ThinkBoard", 0, "input-keyboard", title))
                    self.assertEqual(data[5:], ([], {}, 6000))
                    self.assertEqual(any("\u4e00" <= c <= "\u9fff" for c in data[4]), chinese)
                    if mode == kbd.PAIRING:
                        self.assertIn(str(kbd.PAIRING_SECONDS), data[4])
                        self.assertIn(device.name, data[4])
                    else:
                        self.assertIn("ThinkVantage", data[4])
            self.assertEqual(bus.return_value.call.call_count, 6)


class Screen(unittest.TestCase):
    def setUp(self):
        self.status = state = panel.Status()
        state.bluetooth, state.discoverable = "on", True
        state.pairing_until = now + 90
        state.devices = {"a": dict(alias="Mac", address="02:00:00:00:00:01", connected=True),
                         "b": dict(alias="手机", address="02:00:00:00:00:02", connected=False)}

    def test_layout(self):
        for mode, title, hint in ((panel.NORMAL, "蓝牙键盘已关闭", "开启"),
                                  (kbd.BLUETOOTH, "蓝牙键盘模式", "双击配对"),
                                  (panel.PAIRING, "配对模式", "1:30"),
                                  (panel.LOST, "未运行", "Ctrl+Alt+F1")):
            self.status.mode = mode
            for h, w in ((24, 85), (20, 80), (12, 78), (20, 79), (19, 80)):
                canvas = panel.render(self.status, now, h, w, power)
                rows = ["".join(ch for ch, _ in row) for row in canvas.cells]
                self.assertTrue(all(panel.columns(row) == w for row in rows))
                self.assertIn(title, rows[1])
                self.assertIn(hint, "".join(rows[-3:]))
                self.assertIn("未连接", "".join(rows))
                if w < 80 or h < 20:
                    self.assertIn("2026-12-29 周二", rows[0])
                    self.assertIn("电池 73%", rows[2])
                    self.assertEqual(canvas.cells[4][23][0], "未")
                else:
                    self.assertIn("2026年12月29日 星期二", rows[8])
                    self.assertIn("蓝牙开 可发现  已知 2  已连接 1", rows[11])
                    self.assertIn("一 二 三 四 五 六 日", rows[12])
                    self.assertIn("剩余 1:30  功耗 12.0 W", rows[7])
                    self.assertEqual(canvas.cells[12][w - 25][0], "│")
                    self.assertEqual(canvas.cells[4][w - 32][0], "7")
                    if h == 24:  # The shorter panel clips weeks at the hint separator.
                        self.assertEqual(canvas.cells[17][w - 20], ("2", panel.ACCENT))
                    else:
                        self.assertIn("─", rows[h - 3 - len(panel.hints_of(self.status, now))])
                    self.assertTrue(rows[1].endswith("ThinkPad X230   "))

    def test_power_and_missing_devices(self):
        self.status.devices.clear()
        canvas = panel.render(self.status, now, 24, 85, None)
        text = "".join(ch for row in canvas.cells for ch, _ in row)
        self.assertIn("暂无设备", text)
        self.assertIn("未检测到电池", text)
        for state, label in (("Full", "已充满"), ("Charging", "充电中"),
                             ("Not charging", "未充电"), ("Unknown", "状态未知")):
            self.assertEqual(panel.power_line(dict(status=state, external=True)), "外接电源  " + label)

    def test_wide_cells(self):
        canvas = panel.Canvas(1, 5)
        canvas.put(0, 0, "中文啊")
        self.assertEqual([a for a, _ in canvas.cells[0]], ["中", "", "文", "", " "])
        canvas.put(0, 1, "AB")
        self.assertEqual([a for a, _ in canvas.cells[0]], [" ", "A", "B", " ", " "])
        surface = panel.Surface()
        surface.stir(3, 2, 1, now)
        canvas.put(0, 0, "测试")
        surface.dress(canvas, now)
        self.assertEqual([a for a, _ in canvas.cells[0]][:4], ["测", "", "试", ""])

    def test_idle_adapter_refresh(self):
        bus = Mock()
        reply = bus.call_sync.return_value
        reply.unpack.return_value = ({},)
        status = panel.Status(bus)
        for tick in range(50):
            status.refresh(2000 + tick / 5)
        self.assertEqual(bus.call_sync.call_count, 5)
        self.assertEqual(status.bluetooth, "off")
        status.adapter = "/org/bluez/hci1"
        reply.unpack.return_value = ({
            "/org/bluez/hci0": {panel.ADAPTER_IFACE: {"Powered": True}},
            "/org/bluez/hci0/dev_a": {panel.DEV_IFACE: {"Connected": True}},
            "/org/bluez/hci1": {panel.ADAPTER_IFACE: {"Powered": False, "Discoverable": True}},
            "/org/bluez/hci1/dev_b": {panel.DEV_IFACE: {"Alias": "selected"}},
        },)
        status.bluetooth_changed()
        status.refresh(2009.9)
        self.assertEqual(status.bluetooth, "off")
        self.assertFalse(status.discoverable)
        self.assertEqual([d["alias"] for d in status.hosts()], ["selected"])
        reply.unpack.return_value[0][status.adapter][panel.ADAPTER_IFACE]["Powered"] = True
        status.refresh(2012)
        self.assertEqual(status.bluetooth, "on")
        self.assertTrue(status.discoverable)
        bus.call_sync.side_effect = panel.GLib.Error("offline")
        status.refresh(2015)
        status.refresh(2015.1)
        self.assertEqual(bus.call_sync.call_count, 8)
        self.assertFalse(status.dirty)
        self.assertEqual(status.bluetooth, "off")

    def test_font_permission_and_missing_glyph(self):
        with patch.object(vt.fcntl, "ioctl", side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                vt.PanelFont(-1)
        original = (16, 32, 256, bytes(16384))
        with patch.object(vt, "_font", return_value=original) as op, \
                patch.object(vt, "_slots", return_value=[250, 251]), \
                patch.object(vt, "_rasterize", side_effect=ValueError("no font")):
            font = vt.PanelFont(-1)
            with self.assertRaises(ValueError):
                font.prepare([[("测", 0), ("", 0)]])
            font.restore()
            self.assertEqual(op.call_count, 1)

    def test_panel_restart_restores_keyboard_and_palette(self):
        mode = 3
        original = palette = bytes(range(48))

        def ioctl(fd, request, value, *args):
            nonlocal mode, palette
            self.assertEqual(fd, -1)
            if request == panel.KDGKBMODE:
                value[:] = mode.to_bytes(4, "little")
            elif request == panel.KDSKBMODE:
                mode = value
            elif request == panel.GIO_CMAP:
                value[:] = palette
            elif request == panel.PIO_CMAP:
                palette = bytes(value)

        with tempfile.TemporaryDirectory() as tmp, patch.object(panel.fcntl, "ioctl", ioctl):
            path = Path(tmp) / "test.json"
            first = panel.Console(-1, 1)
            first.snapshot = panel.ConsoleState(path)
            first.palette(panel.PALETTE)
            first.keyboard(True)
            self.assertNotEqual(palette, original)
            self.assertEqual(mode, panel.K_OFF)
            again = panel.Console(-1, 1)
            again.snapshot = panel.ConsoleState(path)
            again.snapshot.resume(again)
            self.assertEqual(mode, 3)
            again.palette(panel.PALETTE)
            again.palette(None)
            self.assertEqual(palette, original)

    def test_vt_font(self):
        # Simulate the 256-slot ter-132b font via byte buffers only.
        original = bytes(range(256)) * 64
        data = original

        def ioctl(fd, request, buf, mutate):
            nonlocal data
            self.assertEqual(fd, -1)
            if request == vt.GIO_UNIMAP:
                _, ptr = struct.unpack("@HP", buf)
                pairs = b"".join(struct.pack("@HH", ord(ch), i) for i, ch in enumerate("─│█░•·", 250))
                ct.memmove(ptr, pairs, len(pairs))
                struct.pack_into("@H", buf, 0, 6)
                return
            self.assertEqual(request, vt.KDFONTOP)
            op, _, width, height, count, ptr = struct.unpack("@IIIIIP", buf)
            if op == vt.GET:
                ct.memmove(ptr, data, len(data))
                struct.pack_into("@III", buf, 8, 16, 32, 256)
            else:
                self.assertEqual((width, height, count), (16, 32, 256))
                data = ct.string_at(ptr, len(data))

        def raster(chars, width, height):
            return {ch: (bytes(64), bytes([255]) * 64) for ch in chars}

        with patch.object(vt.fcntl, "ioctl", ioctl), patch.object(vt, "_rasterize", raster):
            font = vt.PanelFont(-1)
            for mode in (panel.NORMAL, kbd.BLUETOOTH, panel.PAIRING, panel.LOST):
                self.status.mode = mode
                canvas = panel.render(self.status, now, 24, 85, power)
                codes = font.prepare(canvas.cells)
                self.assertIs(font.prepare(canvas.cells), codes)
                self.assertTrue(codes)
                self.assertEqual(len(set("".join(codes.values()))), len(codes) * 2)
                self.assertNotEqual(data, original)
                self.assertEqual(data[32*64:127*64], original[32*64:127*64])
                self.assertEqual(data[250*64:], original[250*64:])
            font.restore()
            self.assertEqual(data, original)
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "state.json"
                crashed = vt.PanelFont(-1, panel.ConsoleState(path))
                crashed.prepare(canvas.cells)
                self.assertNotEqual(data, original)
                vt.recover_font(-1, panel.ConsoleState(path))
                self.assertEqual(data, original)
                crashed = vt.PanelFont(-1, panel.ConsoleState(path))
                crashed.prepare(canvas.cells)
                data = bytes(len(data))
                vt.recover_font(-1, panel.ConsoleState(path))
                self.assertEqual(data, bytes(len(data)))
                data = original
            font.prepare(canvas.cells)
            data = bytes(len(data))
            font.restore()
            self.assertEqual(data, bytes(len(data)))


if __name__ == "__main__":
    unittest.main()
