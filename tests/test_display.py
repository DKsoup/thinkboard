#!/usr/bin/env python3
"""Offline checks of hogp-display.py, run on the ThinkPad:

    python3 test_display.py share/hogp-display.py

The widgets are rendered onto canvases for both layouts and printed as text, and the program is
run on a pty of 85 by 24 while a stand-in for hogp-kbd.py owns org.x230.Hogp on the session bus
and changes the mode, so that the program's own log shows whether it follows."""
import importlib.util
import os
import pty
import subprocess
import select
import struct
import fcntl
import termios
import sys
import time
from unittest.mock import Mock, call, patch

import gi
gi.require_version("GLib", "2.0")
gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib

os.environ["THINKBOARD_LANG"] = "en"
path = sys.argv[1]
spec = importlib.util.spec_from_file_location("hogp_display", path)
display = importlib.util.module_from_spec(spec)
spec.loader.exec_module(display)

passed = failed = 0


def check(name, condition, detail=None):
    global passed, failed
    if condition:
        passed += 1
        print("ok   %s" % name)
    else:
        failed += 1
        print("FAIL %s%s" % (name, ": %s" % (detail,) if detail is not None else ""))


def rows(canvas):
    return ["".join(cell[0] for cell in row).rstrip() for row in canvas.cells]


def status(mode, pairing_until=0.0):
    state = display.Status()
    state.mode, state.pairing_until, state.name = mode, pairing_until, "ThinkPad X230"
    state.bluetooth = "on"
    state.devices = {"/org/bluez/hci0/dev_1": {"alias": "Mac", "address": "02:00:00:00:00:01", "connected": True},
                     "/org/bluez/hci0/dev_2": {"alias": "Phone", "address": "AA:BB:CC:DD:EE:FF", "connected": False}}
    return state


supply = {"capacity": 97, "status": "Not charging", "power": 0.0, "energy": 54.56, "external": True}
now = time.mktime((2026, 12, 29, 14, 32, 7, 0, 0, -1))

print("---- wide layout, normal mode, 24 rows x 85 columns")
canvas = display.render(status(display.NORMAL), now, 24, 85, supply)
for line in rows(canvas):
    print("|%s|" % line)
text = rows(canvas)
check("the heading names the mode under an orange mark, the name at the right",
      text[1].startswith("   * BLUETOOTH KEYBOARD OFF") and text[1].endswith("ThinkPad X230")
      and canvas.cells[1][3] == ("*", display.ACCENT), text[1])
def slot(character, row):
    glyph = display.big(character)[row]
    pad = (display.WIDE - len(glyph)) // 2
    return " " * pad + glyph + " " * (display.WIDE - len(glyph) - pad)

check("the clock is big, with square pixels, and the colon is off on an odd second",
      all(text[3 + row][3:43].rstrip() == "".join(slot(ch, row) for ch in "14 32").rstrip()
          for row in range(5))
      and canvas.cells[4][22] == (" ", display.INK) and canvas.cells[3][6] == ("█", display.INK),
      [text[3 + row][3:43] for row in range(5)])
even = display.render(status(display.NORMAL), now - 1, 24, 85, supply)
check("the colon is orange on an even second and centred between the digits",
      even.cells[4][22] == ("█", display.ACCENT) and even.cells[5][22] == (" ", display.ACCENT)
      and even.cells[4][21] == (" ", display.ACCENT) and even.cells[4][24] == (" ", display.ACCENT),
      even.cells[4][20:26])
busy = display.Surface()
busy.energy = 1.0
busy.phase = 1.2
covered = display.render(status(display.NORMAL), now, 24, 85, supply, busy)
spilled = [(y, x, covered.cells[y][x][0]) for y in range(3, 8) for x in range(3, 43)
           if covered.cells[y][x][0] in "·░"]
check("the current stays out of the clock, including around the colon", spilled == [], spilled[:8])
check("the date is under the clock, in English", text[8].startswith("   Tuesday 29 December 2026"), text[8])
check("battery, power and devices are shown", text[4][44:] == "Battery  97%" and text[5][44:] == "█" * 37 + "░"
      and text[6][44:] == "AC power, not charging" and text[11].startswith("   DEVICES")
      and "adapter on, 2 known, 1 connected" in text[11] and "December" in text[11], text[3:12])
check("the devices stay left of the month",
      text[12].startswith("   • Mac") and "02:00:00:00:00:01" in text[12] and text[12].index("│") < text[12].index("Mo")
      and text[13].startswith("   · Phone") and "not connected" in text[13] and "│" in text[13], text[12:14])
check("the connected host comes first, its bullet orange, the other muted",
      canvas.cells[12][3] == ("•", display.ACCENT) and canvas.cells[13][3] == ("·", display.MUTED)
      and ("c", display.OK) in canvas.cells[12], (canvas.cells[12][3], canvas.cells[13][3]))
check("light rules part the screen and the hint sits under the last", text[10] == "   " + "─" * 79
      and canvas.cells[10][4] == ("─", display.RULE) and text[20] == "   " + "─" * 79
      and text[22] == "   A single press of the ThinkVantage key starts the Bluetooth keyboard.", text[20:23])
check("every line fits", all(len(line) <= 85 for line in text))

print("---- wide layout, Bluetooth keyboard mode, on battery")
canvas = display.render(status("Bluetooth keyboard"), now, 24, 85,
                        {"capacity": 12, "status": "Discharging", "power": 8.5, "energy": 9.0, "external": False})
text = rows(canvas)
for line in text[:9] + text[-5:]:
    print("|%s|" % line)
check("the heading names the Bluetooth mode in the accent", text[1].startswith("   * BLUETOOTH KEYBOARD MODE")
      and canvas.cells[1][5] == ("B", display.ACCENT), text[1])
check("a nearly empty battery is the alert, its bar short", text[4][44:] == "Battery  12%"
      and text[5][44:] == "█" * 5 + "░" * 33 and canvas.cells[4][53] == ("1", display.ALERT), text[4:6])
check("time left is worked out from watts and watt hours", text[7][44:] == "Time left 1:03 at 8.5 W"
      and canvas.cells[7][44] == ("T", display.WARN), text[7])
check("the hint describes both presses", "single press" in text[22] and "double press" in text[22]
      and text[19] == "   " + "─" * 79, text[19:23])
check("every line fits", all(len(line) <= 85 for line in text))

print("---- wide layout, pairing mode")
canvas = display.render(status(display.PAIRING, now + 95), now, 24, 85, supply)
text = rows(canvas)
check("the heading names pairing", text[1].startswith("   * PAIRING MODE"), text[1])
check("the pairing hint counts down", "within 1:35" in text[22] and "ThinkPad X230" in text[22], text[22])

print("---- wide layout, hogp-kbd.py gone")
canvas = display.render(status(display.LOST), now, 24, 85, supply)
text = rows(canvas)
check("the heading says the service is not running, as an alert", text[1].startswith("   * HOGP-KBD.PY IS NOT RUNNING")
      and canvas.cells[1][5] == ("H", display.ALERT), text[1])
check("the way back to a login prompt is told", "Ctrl+Alt+F1" in text[21], text[21:23])

print("---- compact layout, 12 rows x 78 columns")
text = rows(display.render(status("Bluetooth keyboard"), now, 12, 78, supply))
for line in text:
    print("|%s|" % line)
check("the compact layout keeps the clock, the mode and the battery", text[0] == "14 32 07  2026-12-29 Tue"
      and text[1] == "* BLUETOOTH KEYBOARD MODE" and text[2] == "Battery 97%, AC power, not charging", text[:3])
check("the compact layout keeps the devices and the hints", text[3].startswith("• Mac") and "single press" in text[-1]
      and all(len(line) <= 78 for line in text), text[3:])

print("---- the widgets take what they are given")
canvas = display.render(status(display.NORMAL), now, 24, 85, None)
text = rows(canvas)
check("no battery", text[4][44:] == "Battery  --" and text[6][44:] == "no battery found"
      and text[5][44:] == "░" * 38, text[4:7])
check("a pixel is two cells wide", display.big("1") == ["  ██  ", "████  ", "  ██  ", "  ██  ", "██████"], display.big("1"))
check("a name the font cannot draw keeps the Latin words",
      display.console_name("Office的Mac mini", 18) == "Office Mac mini",
      display.console_name("Office的Mac mini", 18))
check("the power line names the source", display.power_line({"external": False, "status": "Charging", "power": 0, "energy": 0}) == "battery, charging")
check("daylight is ivory, slate and Crail", (display.PALETTE_LIGHT[0], display.PALETTE_LIGHT[7], display.PALETTE_LIGHT[6])
      == ("F0EEE6", "141413", "D97757") and len(display.PALETTE_LIGHT) == 16, display.PALETTE_LIGHT)
check("night is a dark field, ivory ink and the same accent",
      (display.PALETTE_DARK[0], display.PALETTE_DARK[7], display.PALETTE_DARK[6]) == ("1C1B19", "F0EEE6", "D97757")
      and all(len(colour) == 6 for colour in display.PALETTE_DARK), display.PALETTE_DARK)
check("dark from 19:00 until 07:00",
      [display.night(time.struct_time((2026, 12, 29, hour, 0, 0, 0, 0, 0))) for hour in (6, 7, 18, 19)],
      [True, False, False, True])
print("---- theme repaint and terminal background")
with patch.object(display, "curses") as terminal:
    terminal.has_colors.return_value = True
    terminal.color_pair.side_effect = lambda pair: pair << 8
    screen = Mock()
    theme = display.Theme()
    for dark, force, reason in ((False, False, "initial light"), (True, False, "sunset"),
                                (True, True, "return to foreground"), (False, False, "sunrise")):
        screen.reset_mock()
        terminal.reset_mock()
        changed = theme.prepare(screen, dark, force)
        bg = 1 if dark else 0
        check(reason + ": all pairs use the current background",
              changed and terminal.init_pair.call_count == 8 and
              all(item.args[2] == bg for item in terminal.init_pair.call_args_list))
        check(reason + ": set the erase colour before clearing the whole window",
              screen.mock_calls == [call.bkgdset(" ", display.FIELD << 8), call.clear()])
        screen.reset_mock()
        check(reason + ": ordinary tick does not clear the screen",
              not theme.prepare(screen, dark) and not screen.mock_calls)
    screen.reset_mock()
    terminal.has_colors.return_value = False
    theme.prepare(screen, True)
    check("monochrome screen can still repaint",
          screen.mock_calls == [call.bkgdset(" ", 0), call.clear()])
block = display.month_block(time.localtime(now))
check("December, Monday first, today marked on its two digits",
      block[0] == ("December", None) and block[1][0].startswith("Mo Tu")
      and any(line[mark:mark + 2] == "29" for line, mark in block if mark is not None), block)
marked = [(y, x) for y, row in enumerate(canvas.cells) for x, cell in enumerate(row)
          if cell == ("2", display.ACCENT) and x + 1 < len(row) and row[x + 1] == ("9", display.ACCENT)]
check("the month sits on the right and the 29th is the accent", len(marked) == 1 and marked[0][1] >= 60, marked)

quiet = display.Canvas(1, 1)
quiet.put(0, 0, "A")
display.Surface().dress(quiet, now)
check("a settled surface leaves the text alone", quiet.cells[0][0], ("A", 0))
levels = [display._wave(4, 3, phase, 1.0, 1.0, 0.0, [], now, 1.0) for phase in (i * 0.15 for i in range(24))]
fronts = [display._wave(4, 3, phase, 1.0, 1.0, 0.0, [], now, 0.4) for phase in (i * 0.15 for i in range(24))]
check("keeping on changes the picture, it does not hold the first frame",
      max(levels) - min(levels) > 1.2 and max(levels) > 1.2, (min(levels), max(levels)))
check("the field and the text are not on the same crest", levels != fronts, (levels[0], fronts[0]))

print("---- a run on a pty with a stand-in for hogp-kbd.py on the session bus")
XML = """<node><interface name="org.x230.Hogp">
  <property name="Mode" type="s" access="read"/>
  <property name="PairingUntil" type="d" access="read"/>
  <property name="Name" type="s" access="read"/>
</interface></node>"""
state = {"Mode": "normal", "PairingUntil": 0.0, "Name": "ThinkPad X230"}


def get_property(conn, sender, path, iface, name):
    return GLib.Variant({"Mode": "s", "PairingUntil": "d", "Name": "s"}[name], state[name])


session = Gio.bus_get_sync(Gio.BusType.SESSION, None)
session.register_object(display.HOGP_PATH, Gio.DBusNodeInfo.new_for_xml(XML).interfaces[0],
                        None, get_property, None)
owner_id = Gio.bus_own_name(Gio.BusType.SESSION, display.HOGP, Gio.BusNameOwnerFlags.NONE, None, None, None)

master, slave = pty.openpty()
fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 24, 85, 0, 0))
chinese_pty = "--zh" in sys.argv
child = subprocess.Popen([sys.executable, "-I", "-B", path, "--seconds", "3", "--log", "-"],
                         stdin=slave, stdout=slave, stderr=slave, start_new_session=True,
                         env={**os.environ, "TERM": "linux", "THINKBOARD_LANG": "",
                              "LC_ALL": "zh_CN.UTF-8", "THINKBOARD_ZH_BETA": "1" if chinese_pty else "0"})
os.close(slave)
os.set_blocking(master, False)
output = bytearray()
loop = GLib.MainLoop()
events = []


def set_mode(mode, until=0.0):
    state["Mode"], state["PairingUntil"] = mode, until
    session.emit_signal(None, display.HOGP_PATH, display.PROPS_IFACE, "PropertiesChanged", GLib.Variant(
        "(sa{sv}as)", (display.HOGP_IFACE, {"Mode": GLib.Variant("s", mode),
                                            "PairingUntil": GLib.Variant("d", until)}, [])))
    events.append(mode)


def vanish():
    # The stand-in leaves the bus: the program must then treat the mode as lost.
    Gio.bus_unown_name(owner_id)
    events.append("vanished")


def request():
    # hogp-kbd.py asks the console to come in front (on this machine's test login that is a
    # session without a seat, so logind says no and the program must just say so).
    session.emit_signal(None, display.HOGP_PATH, display.HOGP_IFACE, "RequestConsole", None)
    events.append("request")


GLib.timeout_add(600, set_mode, "Bluetooth keyboard")
GLib.timeout_add(1300, set_mode, display.PAIRING, time.time() + 90)
GLib.timeout_add(1800, request)
GLib.timeout_add(2200, vanish)


def pump():
    try:
        output.extend(os.read(master, 65536))
    except BlockingIOError:
        pass
    except OSError:
        # The program has gone: the end of the pty can come before it is waited for.
        events.append("exit %d" % (child.wait(timeout=2)))
        loop.quit()
        return False
    status_code = child.poll()
    if status_code is not None:
        events.append("exit %d" % status_code)
        loop.quit()
        return False
    return True


GLib.timeout_add(100, pump)
loop.run()
os.close(master)
text = output.decode("utf-8", "replace")
check("the program followed the mode changes", "mode: normal -> Bluetooth keyboard" in text
      and "mode: Bluetooth keyboard -> pairing" in text and "mode: pairing -> lost" in text, text)
check("the console is asked to come in front and copes with a session logind will not switch",
      "asked to come in front" in text and "Traceback" not in text, text)
check("the stand-in's own record", events == ["Bluetooth keyboard", "pairing", "request", "vanished", "exit 0"], events)
expected = ("蓝牙键盘模式", "配对模式") if chinese_pty else ("BLUETOOTH KEYBOARD MODE", "PAIRING MODE")
check("the screen showed the boxes and the mode", "─" in text and all(title in text for title in expected), text[-600:])
check("no console keyboard on a pty is reported, not fatal", "no console keyboard mode" in text and "Traceback" not in text)
check("the program left by itself with the stand-in gone", "signal" not in text and events[-1:] == ["exit 0"], events)

print("%d checks passed, %d failed" % (passed, failed))
sys.exit(1 if failed else 0)
