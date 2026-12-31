#!/usr/bin/env python3
"""ThinkBoard HOGP keyboard and TrackPoint for BlueZ on the ThinkPad X230.
One authorized receiver, encrypted HID characteristics and exclusive evdev input.
The optional dedicated console profile leaves the desktop on explicit request.

The value of a Report characteristic is the report without its report id. HOGP v1.0, 4.8.1 makes
the host prepend the id of the Report Reference descriptor before it hands a report to its HID
driver, and remove the id from what the driver sends back; BlueZ (src/shared/uhid.c) and macOS
(BTLEServer) both do exactly that. A value that starts with its own id is therefore read one byte
early: on 2026-12-28 that turned the keyboard's id 0x01 into a stuck Control key, which makes
macOS take every click for a right click, and the mouse's id into a held button.

"""
import argparse
import fcntl
import json
import logging
import os
import pathlib
import re
import runpy
import signal
import struct
import subprocess
import sys
import tempfile
import time

import gi
gi.require_version("GLib", "2.0")
gi.require_version("GLibUnix", "2.0")
gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib, GLibUnix

# -I excludes the script directory from the import path.
CHINESE = runpy.run_path(str(pathlib.Path(__file__).resolve().with_name("ui_text.py")))["CHINESE"]

BLUEZ = "org.bluez"
ADAPTER = "/org/bluez/hci0"
AGENT_MANAGER = "/org/bluez"
BASE = "/org/x230/hogp"            # GATT application root; the advertisement and the agent sit beside it

log = logging.getLogger("hogp")


def uuid16(value):
    return "%08x-0000-1000-8000-00805f9b34fb" % value


def ay(data):
    return GLib.Variant("ay", bytes(data))


def mouse_report(buttons, x, y, wheel=0, pan=0):
    """The mouse report as bytes, without its report id: buttons, X, Y, the wheel, the horizontal
    wheel and three constant padding bytes."""
    return bytes([buttons, x & 0xFF, y & 0xFF, wheel & 0xFF, pan & 0xFF, 0, 0, 0])


def battery_level(root="/sys/class/power_supply"):
    try:
        supplies = sorted(pathlib.Path(root).glob("BAT*"))
    except OSError:
        return None
    for supply in supplies:
        try:
            if (supply / "type").read_text().strip() != "Battery":
                continue
            level = int((supply / "capacity").read_text())
            if 0 <= level <= 100:
                return level
        except (OSError, ValueError):
            continue
    return None


def audio_state():
    """The file with the mute state to restore, as a path object: a fixed name in this program's
    state directory under the home directory, resolved and checked to lie in exactly that
    directory (the tests point STATE_DIRECTORY somewhere else)."""
    directory = pathlib.Path(STATE_DIRECTORY).resolve()
    path = (directory / AUDIO_STATE).resolve()
    if path.parent != directory or path.name != AUDIO_STATE:
        raise ValueError("%s is not a file in %s" % (AUDIO_STATE, directory))
    return path


def default_sink():
    """Identify the node as well as the temporary numeric PipeWire ID."""
    try:
        result = subprocess.run(["/usr/bin/wpctl", "inspect", "@DEFAULT_AUDIO_SINK@"],
                                check=True, capture_output=True, text=True, timeout=3, env=RUNTIME_ENV)
        number = re.search(r"^\s*id\s+(\d+),", result.stdout, re.M)
        node = re.search(r'^\s*\*?\s*node\.name\s*=\s*"([^"]+)"', result.stdout, re.M)
        if number and node:
            return number[1], node[1]
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def sink_is_muted(target):
    try:
        done = subprocess.run(["/usr/bin/wpctl", "get-volume", target], check=True,
                              capture_output=True, text=True, timeout=3, env=RUNTIME_ENV)
    except (OSError, subprocess.SubprocessError):
        return None
    if not re.match(r"^Volume:\s*\d", done.stdout.strip()):
        return None
    return "[MUTED]" in done.stdout


def mute_sink(muted, target):
    try:
        done = subprocess.run(["/usr/bin/wpctl", "set-mute", target, "1" if muted else "0"],
                              check=False, capture_output=True, text=True, timeout=3, env=RUNTIME_ENV)
        return done.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


KEYBOARD_REPORT_ID = 0x01
MOUSE_REPORT_ID = 0x08
CONSUMER_REPORT_ID = 0x03
SYSTEM_REPORT_ID = 0x04
# The report ids live in the Report Map and in the Report Reference descriptors only; the values
# on the wire never carry them (see the module docstring). Three top-level collections. Report id 1
# is the standard USB HID keyboard: eight modifier bits, one reserved byte, six key codes, plus a
# one-byte LED output report. Report id 8 is a mouse: three buttons, eight-bit relative X and Y, a
# wheel and a horizontal wheel. Eight bits is the range Apple's own pointing devices declare: with
# twelve bits (measured on 2026-12-28) macOS moved the pointer 244 px for a five-count report
# instead of a few pixels. Report id 3 is one byte of consumer and telephony buttons: the five Fn
# keys that follow the keyboard (previous, play/pause, next, lock, do not disturb). Once one
# report has an id, every report needs one.
def report_map(keyboard_id, mouse_id, consumer_id=CONSUMER_REPORT_ID, system_id=SYSTEM_REPORT_ID):
    """The Report Map: three top-level collections with one report id each."""
    return bytes([
    0x05, 0x01, 0x09, 0x06, 0xA1, 0x01,        # Generic Desktop page, Keyboard, Application
    0x85, keyboard_id,
    0x05, 0x07, 0x19, 0xE0, 0x29, 0xE7,        # Keyboard page, LeftCtrl .. RightGUI
    0x15, 0x00, 0x25, 0x01, 0x75, 0x01, 0x95, 0x08, 0x81, 0x02,
    0x95, 0x01, 0x75, 0x08, 0x81, 0x01,        # reserved byte
    0x95, 0x06, 0x75, 0x08, 0x15, 0x00, 0x25, 0x65,
    0x19, 0x00, 0x29, 0x65, 0x81, 0x00,        # six key codes
    0x05, 0x08, 0x95, 0x05, 0x75, 0x01, 0x19, 0x01, 0x29, 0x05, 0x91, 0x02,  # LED bits
    0x95, 0x01, 0x75, 0x03, 0x91, 0x01,        # padding
    0xC0,
    0x05, 0x01, 0x09, 0x02, 0xA1, 0x01,        # Generic Desktop page, Mouse, Application
    0x85, mouse_id,
    0x09, 0x01, 0xA1, 0x00,                    # Pointer, Physical
    0x05, 0x09, 0x19, 0x01, 0x29, 0x03,        # Button page, buttons 1 .. 3 (left, right, middle)
    0x15, 0x00, 0x25, 0x01, 0x75, 0x01, 0x95, 0x03, 0x81, 0x02,
    0x95, 0x01, 0x75, 0x05, 0x81, 0x03,        # padding
    0x05, 0x01, 0x15, 0x81, 0x25, 0x7F, 0x75, 0x08, 0x95, 0x01,    # Generic Desktop page, -127 .. 127
    0x09, 0x30, 0x81, 0x06,                        # X, relative
    0x09, 0x31, 0x81, 0x06,                        # Y, relative
    0x09, 0x38, 0x81, 0x06,                        # Wheel, relative
    0x05, 0x0C, 0x0A, 0x38, 0x02, 0x81, 0x06,      # Consumer page, AC Pan (horizontal wheel), relative
    0x95, 0x03, 0x81, 0x03,                        # three constant bytes: as long as the keyboard report
    0xC0, 0xC0,
    0x05, 0x0C, 0x09, 0x01, 0xA1, 0x01,            # Consumer page, Consumer Control, Application
    0x85, consumer_id,
    0x15, 0x00, 0x25, 0x01, 0x75, 0x01, 0x95, 0x01,
    0x09, 0xB6, 0x81, 0x02,                        # Scan Previous Track (Fn+F10)
    0x09, 0xCD, 0x81, 0x02,                        # Play/Pause (Fn+F11)
    0x09, 0xB5, 0x81, 0x02,                        # Scan Next Track (Fn+F12)
    0x0A, 0x9E, 0x01, 0x81, 0x02,                  # AL Terminal Lock/Screensaver (Fn+F3)
    0x05, 0x0B, 0x09, 0x72, 0x81, 0x02,            # Telephony page, Do Not Disturb (Fn+F4)
    0x05, 0x0C,                                    # Consumer page again
    0x09, 0xE2, 0x81, 0x02,                        # Mute
    0x09, 0xEA, 0x81, 0x02,                        # Volume Decrement
    0x09, 0xE9, 0x81, 0x02,                        # Volume Increment
    0xC0,
    0x05, 0x01, 0x09, 0x80, 0xA1, 0x01,            # Generic Desktop, System Control
    0x85, system_id,
    0x15, 0x00, 0x25, 0x01, 0x75, 0x01, 0x95, 0x01,
    0x09, 0xA9, 0x81, 0x02,                        # System Microphone Mute (HUTRR110)
    0x95, 0x07, 0x81, 0x03,                        # padding to a byte
    0xC0,
    ])


REPORT_MAP = report_map(KEYBOARD_REPORT_ID, MOUSE_REPORT_ID)

KEYBOARD_NODE = "/dev/input/by-path/platform-i8042-serio-0-event-kbd"
EV_KEY = 0x01
# struct input_event on a 64-bit system: a 16-byte time stamp, then type, code, value.
EVENT = struct.Struct("16xHHi")
EVENT_SIZE = EVENT.size
# Linux key codes (linux/input-event-codes.h) to HID keyboard usages: navigation cluster,
# number pad, F1-F12 and three volume keys. The letter rows follow below.
HID_USAGE = {1: 0x29, 12: 0x2D, 13: 0x2E, 14: 0x2A, 15: 0x2B, 26: 0x2F, 27: 0x30, 28: 0x28,
             39: 0x33, 40: 0x34, 41: 0x35, 43: 0x31, 51: 0x36, 52: 0x37, 53: 0x38, 57: 0x2C,
             58: 0x39, 86: 0x64, 96: 0x58, 69: 0x53, 70: 0x47, 55: 0x55, 74: 0x56, 78: 0x57,
             82: 0x62, 83: 0x63, 98: 0x54, 71: 0x5F, 72: 0x60, 73: 0x61, 99: 0x46, 102: 0x4A,
             103: 0x52, 104: 0x4B, 105: 0x50, 106: 0x4F, 107: 0x4D, 108: 0x51, 109: 0x4E,
             110: 0x49, 111: 0x4C, 119: 0x48, 127: 0x65, 87: 0x44, 88: 0x45}
# Mute and volume are not keyboard usages here. They go out on the consumer report (VOLUME_BIT),
# which is what a host uses for its own volume keys.
HID_USAGE.update({code: 0x3A + code - 59 for code in range(59, 69)})    # F1 .. F10
HID_USAGE.update({code: 0x5C + code - 75 for code in range(75, 78)})    # keypad 4, 5, 6
HID_USAGE.update({code: 0x59 + code - 79 for code in range(79, 82)})    # keypad 1, 2, 3
# HID numbers the letters alphabetically (a..z = 0x04..0x1D) and the digits 1..9,0 = 0x1E..0x27,
# while Linux numbers the keys by their place on the keyboard; hence the rows as text.
def _usage(char):
    if char.isdigit():
        return 0x1E + (int(char) - 1) % 10
    return 0x04 + ord(char) - ord("a")


for _code, _row in ((2, "1234567890"), (16, "qwertyuiop"), (30, "asdfghjkl"), (44, "zxcvbnm")):
    HID_USAGE.update({_code + _i: _usage(_char) for _i, _char in enumerate(_row)})
# Modifiers as the user wants them for the Mac: the X230's Ctrl is Control, its Alt keys are
# Command and its Windows keys are Option. With --plain-modifiers every key stays itself.
MODIFIERS_MAC = {29: 0xE0, 42: 0xE1, 56: 0xE3, 97: 0xE4, 54: 0xE5, 100: 0xE7, 125: 0xE2, 126: 0xE6}
MODIFIERS_PLAIN = {29: 0xE0, 42: 0xE1, 56: 0xE2, 97: 0xE4, 54: 0xE5, 100: 0xE6, 125: 0xE3, 126: 0xE7}
MODIFIER_BIT = {0xE0: 0x01, 0xE1: 0x02, 0xE2: 0x04, 0xE3: 0x08,
                0xE4: 0x10, 0xE5: 0x20, 0xE6: 0x40, 0xE7: 0x80}

# The TrackPoint and its three buttons: one evdev node, also only read.
TRACKPOINT_NODE = "/dev/input/by-path/platform-i8042-serio-2-event-mouse"
EV_SYN, EV_REL = 0x00, 0x02
SYN_REPORT, REL_X, REL_Y = 0x00, 0x00, 0x01
BTN_LEFT, BTN_RIGHT, BTN_MIDDLE = 0x110, 0x111, 0x112
# Linux button codes to the bits of the mouse report (HID buttons 1, 2, 3).
BUTTON_BIT = {BTN_LEFT: 0x01, BTN_RIGHT: 0x02, BTN_MIDDLE: 0x04}
BUTTON_NAME = {0x01: "left", 0x02: "right", 0x04: "middle"}
# TrackPoint counts per wheel notch while the middle button is held. libinput does the same
# conversion for the local session; the Mac has nothing like it for a third-party mouse.
SCROLL_STEP = 12

# The mode key: the ThinkVantage key right of the microphone mute, read like the other nodes.
# thinkpad_acpi hands every hotkey to the input core with autorelease, so the kernel reports press
# and release with the same time stamp (measured on 2026-12-28: a 3 s hold is one pulse): each
# press is one pulse and two presses within DOUBLE_SECONDS are a double press. The kernel calls
# the key KEY_PROG1; newer kernels call it KEY_VENDOR.
MODE_KEY_NODE = "/dev/input/by-path/platform-thinkpad_acpi-event"
MODE_KEY_CODES = frozenset((148, 360))
EV_MSC, MSC_SCAN = 0x04, 0x04
# Fn keys that follow the keyboard, as the bit of the consumer report. On this X230 (Lenovo map)
# Read off this X230: scan 1 is Fn+F2, the lock glyph (KEY_SCREENLOCK 152); scan 2 is Fn+F3
# (KEY_BATTERY); scan 3 is Fn+F4 (KEY_SLEEP); scans 9, 10 and 11 are Fn+F10/F11/F12 and come
# out as 475, 476 and KEY_SUSPEND, not the generic KEY_FN_F10 numbers. Lock and do-not-disturb
# follow the keyboard; every other Fn key stays here.
HOST_FN_CODE = {152: 3, 236: 3, 142: 4, 475: 0, 476: 1, 205: 2}
HOST_FN_SCAN = {0x01: 3, 0x1002: 3, 0x02: 3, 0x1003: 3, 0x03: 4, 0x1004: 4,
                0x09: 0, 0x100A: 0, 0x0A: 1, 0x100B: 1, 0x0B: 2, 0x100C: 2}
BRIGHTNESS_DOWN, BRIGHTNESS_UP = 224, 225
VOLUME_MUTE, VOLUME_DOWN, VOLUME_UP, MIC_MUTE = 113, 114, 115, 248
# Consumer-report bits: 0 previous, 1 play/pause, 2 next, 3 lock, 4 do not disturb,
# 5 mute, 6 volume down, 7 volume up.
VOLUME_BIT = {VOLUME_MUTE: 5, VOLUME_DOWN: 6, VOLUME_UP: 7}
EVIOCGRAB = 0x40044590                 # exclusive access to the hotkey node while it is ours
BACKLIGHT = "/sys/class/backlight/intel_backlight"
DOUBLE_SECONDS = 0.4
# How long a Bluetooth mode may hold the screen before a host has subscribed. Past this the
# keyboard comes back here: a classic connection is not a HID link, and the console has already
# turned its own keys off.
GIVE_BACK_SECONDS = 20


def host_fn(code, scan):
    """The consumer-report bit of an Fn key that follows the keyboard, or None when the key
    stays on this computer. A scan code from the same event wins over the key's usual name."""
    if scan in HOST_FN_SCAN:
        return HOST_FN_SCAN[scan]
    return HOST_FN_CODE.get(code)


def consumer_report(bit):
    """One byte: the given bit set, or none. Bit 0 previous, 1 play/pause, 2 next, 3 lock, 4
    do not disturb, 5 mute, 6 volume down, 7 volume up."""
    return bytes([0 if bit is None else 1 << bit])


def brightness_step(current, maximum, direction, steps=16):
    """The backlight after one Fn press. One step is a sixteenth of the scale, and it never
    reaches 0: a black panel cannot be turned back up by looking at it."""
    step = max(1, maximum // steps)
    floor = max(1, maximum // 32)
    return max(floor, min(maximum, current + direction * step))
PAIRING_SECONDS = 120
NORMAL, BLUETOOTH, PAIRING = "normal", "Bluetooth keyboard", "pairing"
# logind gives an inhibitor to whoever calls Inhibit, as an open file descriptor: it lasts as long
# as the descriptor does, so it ends by itself when this process dies.
LOGIND = "org.freedesktop.login1"
LOGIND_PATH = "/org/freedesktop/login1"
LOGIND_MANAGER = "org.freedesktop.login1.Manager"

# The dedicated Bluetooth mode. This program tells the status console (hogp-display.py, alone on
# its own VT) the mode over the session bus; the name is fixed so that the console can watch for it.
HOGP_NAME = "org.x230.Hogp"
HOGP_PATH = "/org/x230/hogp"
HOGP_IFACE = "org.x230.Hogp"
XML_MODE = """<node><interface name="org.x230.Hogp">
  <property name="Mode" type="s" access="read"/>
  <property name="Adapter" type="s" access="read"/>
  <property name="PairingUntil" type="d" access="read"/>
  <property name="Name" type="s" access="read"/>
  <signal name="RequestConsole"/>
  <signal name="Stir">
    <arg name="dx" type="i"/>
    <arg name="dy" type="i"/>
    <arg name="taps" type="i"/>
  </signal>
</interface></node>"""
CONSOLE_TTY = "tty1"            # where the desktop session runs, started by hand after login
STATUS_TTY = "tty2"             # where hogp-display.py runs in the place of a shell
LOGOUT_SECONDS = 3              # the screen has already changed; how long the desktop may take to log out
# The status console is asked for every FRONT_SECONDS until its VT is in front, at most this often.
FRONT_SECONDS, FRONT_TRIES = 2, 5
# KDE's session manager logs the Plasma session out properly; the systemd user target is what
# every Plasma 6 component hangs on to, so stopping it is the way when logging out gets stuck.
KSM_SERVER, KSM_PATH, KSM_IFACE = "org.kde.ksmserver", "/KSMServer", "org.kde.KSMServerInterface"
GRAPHICAL_SESSION = "graphical-session.target"
USER_MANAGER = ("org.freedesktop.systemd1", "/org/freedesktop/systemd1", "org.freedesktop.systemd1.Manager")
LOGIND_SESSION = "org.freedesktop.login1.Session"
# logind names the scope unit of a session's processes ("session-1.scope"); only a name of this
# shape is turned into a path under CGROUP_ROOT, in this user's slice where logind puts them.
SESSION_SCOPE = re.compile(r"session-[0-9]+\.scope\Z")
CGROUP_ROOT = "/sys/fs/cgroup"
# The sound: PipeWire's default sink is muted through wpctl while in a Bluetooth mode (again
# every MUTE_SECONDS, so a sink that becomes the default is silent too soon); whether the sink was
# muted before is kept in AUDIO_STATE under STATE_DIRECTORY until the normal device is back.
MUTE_SECONDS = 10
STATE_DIRECTORY = os.path.join(os.path.expanduser("~"), ".local", "state", "thinkboard")
AUDIO_STATE = "audio.json"
# wpctl finds PipeWire through the user's runtime directory.
RUNTIME_ENV = {"XDG_RUNTIME_DIR": "/run/user/%d" % os.getuid(), "PATH": "/usr/bin"}


class TrackPoint:
    """Translates the TrackPoint's evdev records into HID mouse reports (report id 8, which the
    host adds itself).

    The kernel delivers movement as REL_X and REL_Y records ended by SYN_REPORT, and a button
    as one EV_KEY record with a SYN_REPORT of its own; one report goes out per packet that
    changed anything. While the middle button is down the movement becomes wheel notches and
    the pointer stays put."""

    def __init__(self, scroll_step=SCROLL_STEP):
        self.scroll_step = scroll_step
        self.buttons = 0                        # bits of the buttons that are down
        self.reported = 0                       # button bits of the last report sent
        self.dx = self.dy = 0                   # counts since the last SYN_REPORT
        self.scroll_x = self.scroll_y = 0       # counts that did not make a notch yet

    def event(self, kind, code, value):
        """One struct input_event; returns the report to send, or None."""
        if kind == EV_REL:
            if code == REL_X:
                self.dx += value
            elif code == REL_Y:
                self.dy += value
        elif kind == EV_KEY and code in BUTTON_BIT:
            bit = BUTTON_BIT[code]
            self.buttons = self.buttons | bit if value else self.buttons & ~bit
            if bit == BUTTON_BIT[BTN_MIDDLE] and not value:
                self.scroll_x = self.scroll_y = 0
        elif kind == EV_SYN and code == SYN_REPORT:
            return self.packet()
        return None

    def packet(self):
        scrolling = self.buttons & BUTTON_BIT[BTN_MIDDLE]
        if scrolling:
            # The TrackPoint moved up (negative Y) scrolls up, which is a positive wheel value.
            self.scroll_y, wheel = self.notches(self.scroll_y + self.dy)
            self.scroll_x, pan = self.notches(self.scroll_x + self.dx)
            wheel = -wheel
            x = y = 0
        else:
            wheel = pan = 0
            x, y = self.clamp(self.dx), self.clamp(self.dy)
        self.dx = self.dy = 0
        if self.buttons == self.reported and not (x or y or wheel or pan):
            return None
        self.reported = self.buttons
        return mouse_report(self.buttons, x, y, wheel, pan)

    def notches(self, counts):
        """Whole notches in counts and what is left of them; toward zero, as libinput scrolls."""
        notches = int(counts / self.scroll_step)
        return counts - notches * self.scroll_step, notches

    def reset(self):
        """Forgets what was reported, for a host that subscribes again or has let go: it knows
        nothing is held, while the buttons that are physically down stay as they are."""
        self.reported = 0
        self.dx = self.dy = 0
        self.scroll_x = self.scroll_y = 0

    @staticmethod
    def clamp(counts):
        return max(-127, min(127, counts))


XML_SERVICE = """<node><interface name="org.bluez.GattService1">
  <property name="UUID" type="s" access="read"/>
  <property name="Primary" type="b" access="read"/>
</interface></node>"""

XML_CHRC = """<node><interface name="org.bluez.GattCharacteristic1">
  <method name="ReadValue"><arg direction="in" name="options" type="a{sv}"/><arg direction="out" type="ay"/></method>
  <method name="WriteValue"><arg direction="in" name="value" type="ay"/><arg direction="in" name="options" type="a{sv}"/></method>
  <method name="StartNotify"/>
  <method name="StopNotify"/>
  <property name="UUID" type="s" access="read"/>
  <property name="Service" type="o" access="read"/>
  <property name="Flags" type="as" access="read"/>
  <property name="Value" type="ay" access="read"/>
</interface></node>"""

XML_DESC = """<node><interface name="org.bluez.GattDescriptor1">
  <method name="ReadValue"><arg direction="in" name="options" type="a{sv}"/><arg direction="out" type="ay"/></method>
  <method name="WriteValue"><arg direction="in" name="value" type="ay"/><arg direction="in" name="options" type="a{sv}"/></method>
  <property name="UUID" type="s" access="read"/>
  <property name="Characteristic" type="o" access="read"/>
  <property name="Value" type="ay" access="read"/>
  <property name="Flags" type="as" access="read"/>
</interface></node>"""

XML_ADV = """<node><interface name="org.bluez.LEAdvertisement1">
  <method name="Release"/>
  <property name="Type" type="s" access="read"/>
  <property name="ServiceUUIDs" type="as" access="read"/>
  <property name="Discoverable" type="b" access="read"/>
  <property name="DiscoverableTimeout" type="q" access="read"/>
  <property name="LocalName" type="s" access="read"/>
  <property name="Appearance" type="q" access="read"/>
</interface></node>"""

XML_AGENT = """<node><interface name="org.bluez.Agent1">
  <method name="Release"/>
  <method name="RequestPinCode"><arg direction="in" type="o"/><arg direction="out" type="s"/></method>
  <method name="DisplayPinCode"><arg direction="in" type="o"/><arg direction="in" type="s"/></method>
  <method name="RequestPasskey"><arg direction="in" type="o"/><arg direction="out" type="u"/></method>
  <method name="DisplayPasskey"><arg direction="in" type="o"/><arg direction="in" type="u"/><arg direction="in" type="q"/></method>
  <method name="RequestConfirmation"><arg direction="in" type="o"/><arg direction="in" type="u"/></method>
  <method name="RequestAuthorization"><arg direction="in" type="o"/></method>
  <method name="AuthorizeService"><arg direction="in" type="o"/><arg direction="in" type="s"/></method>
  <method name="Cancel"/>
</interface></node>"""

XML_OBJECT_MANAGER = """<node><interface name="org.freedesktop.DBus.ObjectManager">
  <method name="GetManagedObjects"><arg direction="out" type="a{oa{sa{sv}}}"/></method>
</interface></node>"""


class Exporter:
    """Registers objects on the system bus: named properties and optional method handlers.

    A property is a GLib.Variant or a callable returning one; a method handler has the
    signature (connection, sender, object_path, parameters, invocation) and answers the
    invocation itself."""

    def __init__(self, bus):
        self.bus = bus
        self.owner = None
        self.ids = []
        self.tree = {}     # object path -> {interface name: properties}, for the object manager

    def object(self, path, xml, props, methods=None):
        node = Gio.DBusNodeInfo.new_for_xml(xml)

        def get_property(conn, sender, obj_path, iface, name):
            if self.owner and sender != self.owner:
                raise PermissionError("BlueZ only")
            if name not in props:
                raise KeyError("no property %s on %s" % (name, obj_path))
            value = props[name]
            log.debug("property %s on %s", name, obj_path)
            return value() if callable(value) else value

        def method_call(conn, sender, obj_path, iface, method, params, invocation):
            if self.owner and sender != self.owner:
                invocation.return_dbus_error("org.freedesktop.DBus.Error.AccessDenied", "BlueZ only")
                return
            if methods is None or method not in methods:
                invocation.return_dbus_error("org.freedesktop.DBus.Error.UnknownMethod", method)
                return
            methods[method](conn, sender, obj_path, params, invocation)

        for info in node.interfaces:
            self.tree.setdefault(path, {})[info.name] = props
            self.ids.append(self.bus.register_object(path, info, method_call, get_property, None))

    def object_manager(self, root):
        """org.freedesktop.DBus.ObjectManager at root: BlueZ reads the whole application with it."""
        def get_managed_objects(conn, sender, path, params, invocation):
            objects = {}
            for obj_path, ifaces in self.tree.items():
                if obj_path != root and not obj_path.startswith(root + "/"):
                    continue
                entry = {}
                for iface, props in ifaces.items():
                    if iface.startswith("org.bluez."):
                        entry[iface] = {name: value() if callable(value) else value
                                        for name, value in props.items()}
                if entry:
                    objects[obj_path] = entry
            invocation.return_value(GLib.Variant("(a{oa{sa{sv}}})", (objects,)))

        self.object(root, XML_OBJECT_MANAGER, {}, {"GetManagedObjects": get_managed_objects})

    def forget_everything(self):
        for reg_id in self.ids:
            self.bus.unregister_object(reg_id)
        self.owner = None
        self.ids = []
        self.tree = {}


class HogpKeyboard:
    def __init__(self, bus, name, text, plain_modifiers=False, scroll_step=SCROLL_STEP):
        self.bus = bus
        self.name = name
        self.exporter = Exporter(bus)
        self.value = {}            # object path -> current bytes of every characteristic and descriptor
        self.notified = set()      # characteristics the host has subscribed to; see host_listening
        self.receiver = None
        self.receiver_file = None
        self.candidate = None
        self.devices = {}
        self.bluez_owner = None
        self.panel_owner = None
        self.panel_ready = False
        self.audio_retry = None
        self.console_generation = 0
        self.agent_attached = False
        self.battery_path = BASE + "/battery/level"
        self.battery_timer = None
        self.agent_registered_now = False
        self.agent_busy = False
        self.pairing_origin = NORMAL
        self.links = set()         # BlueZ paths of the hosts whose GATT link is up right now
        self.held = []             # HID usages of the physical keys that are down, oldest first
        self.usage = dict(HID_USAGE)
        self.usage.update(MODIFIERS_PLAIN if plain_modifiers else MODIFIERS_MAC)
        self.trackpoint = TrackPoint(scroll_step)
        self.keyboard_path = BASE + "/hid/report"
        self.led_path = BASE + "/hid/report_led"
        self.mouse_path = BASE + "/hid/report_mouse"
        self.consumer_path = BASE + "/hid/report_consumer"
        self.system_path = BASE + "/hid/report_system"
        self.adv_path = BASE + "_adv0"
        self.agent_path = BASE + "_agent0"
        self.input_nodes = []              # (node, what, handle) to read while in a Bluetooth mode
        self.input_open = set()            # the nodes among them that are being read
        self.inputs = []                   # (fd, watch) of those nodes
        self.mode = None                   # NORMAL, BLUETOOTH or PAIRING; set by enter_mode
        self.advertised = None             # the mode the registered advertisement was made for
        self.advertisement_busy = False    # a registration step is in flight
        self.advertisement_failures = 0
        self.discoverable = False          # what the next registration will ask for
        self.sleep_lock = None             # file descriptor of the logind inhibitor
        self.single_timer = None           # waiting for a second press of the mode key
        self.quiet_until = 0.0             # presses before this time belong to a burst that counted
        self.pairing_timer = None
        self.pairing_until = 0.0         # wall-clock time the pairing window ends; 0 without one
        self.double_ms = int(DOUBLE_SECONDS * 1000)
        self.on_error = self.report_error
        # The dedicated Bluetooth mode: the status console, the sound and the desktop session.
        self.session = None              # the session bus, where the status console reads the mode
        self.mode_exporter = None
        self.mode_name = 0             # the ownership of HOGP_NAME on the session bus
        self.leave_gui = False            # False: leave the desktop and the sound alone
        self.local_fn = True             # False in tests: do not touch the backlight or the mixer
        self.hotkey_fd = None            # the ThinkPad hotkey node, grabbed while a mode is on
        self.scan = None                 # MSC_SCAN that came with the key being handled
        self.consumer_timer = None       # releases a tapped consumer key
        self.audio_user = False          # the user took the mixer; keep_muted stops forcing it
        self.audio_at = {}               # last time a local audio key was acted on
        self.stir_dx = self.stir_dy = self.stir_taps = 0
        self.stir_timer = None           # one Stir signal at a time, not one per event
        self.lock_timer = None           # releases the lock-screen chord
        self.mic_timer = None
        self.give_back_timer = None    # returns the keyboard here if no host subscribes
        self.adv_retry = None          # a single delayed retry across link flaps
        self.console_tty = CONSOLE_TTY
        self.status_tty = STATUS_TTY
        self.logout_started = 0.0       # when the desktop was asked to log out
        self.mute_timer = None          # keeps the sink muted while in a Bluetooth mode

    def report_error(self, what, error):
        log.error("%s: %s", what, error)

    # Every BlueZ call is asynchronous: BlueZ calls back into this program while a
    # registration is in progress, so a blocking call on the main thread would deadlock. A step
    # that may fail harmlessly passes its own on_error; otherwise the program is stopped.
    def call(self, obj, iface, method, params, on_done=None, on_error=None):
        def replied(conn, result, user_data):
            try:
                reply = conn.call_finish(result)
            except GLib.Error as error:
                log.error("%s failed: %s", method, error.message)
                (on_error or self.on_error)(method, error)
                return
            if on_done:
                on_done(reply)

        self.bus.call(BLUEZ, obj, iface, method, params, None, Gio.DBusCallFlags.NONE, -1, None,
                     replied, None)

    # ---- GATT application ----------------------------------------------------------
    def characteristic(self, path, service, uuid, flags, initial, descriptors=()):
        flags = list(flags)
        for op in ("read", "write", "notify"):
            if op in flags or (op == "write" and "write-without-response" in flags):
                flags.append("encrypt-" + op)
        self.value[path] = bytes(initial)
        self.exporter.object(path, XML_CHRC, {
            "UUID": GLib.Variant("s", uuid),
            "Service": GLib.Variant("o", service),
            "Flags": GLib.Variant("as", list(flags)),
            "Value": lambda: ay(self.value[path]),
        }, {
            "ReadValue": self.read_value,
            "WriteValue": self.write_value,
            "StartNotify": self.start_notify,
            "StopNotify": self.stop_notify,
        })
        for d_uuid, d_value in descriptors:
            dpath = path + "/desc" + d_uuid[4:8]
            self.value[dpath] = bytes(d_value)
            self.exporter.object(dpath, XML_DESC, {
                "UUID": GLib.Variant("s", d_uuid),
                "Characteristic": GLib.Variant("o", path),
                "Value": lambda dpath=dpath: ay(self.value[dpath]),
                "Flags": GLib.Variant("as", ["read", "encrypt-read"]),
            }, {"ReadValue": self.read_value, "WriteValue": self.write_value})

    def export_gatt(self):
        # BlueZ already publishes Device Information (USB VID 0x1D6B, PID 0x0246).
        # HOGP requires a single primary DIS. Keep the primary Battery Service here.
        hid, bas = BASE + "/hid", BASE + "/battery"
        for path, uuid in ((hid, uuid16(0x1812)), (bas, uuid16(0x180F))):
            self.exporter.object(path, XML_SERVICE, {
                "UUID": GLib.Variant("s", uuid), "Primary": GLib.Variant("b", True)})
        self.characteristic(hid + "/report_map", hid, uuid16(0x2A4B), ["read"], REPORT_MAP)
        # One characteristic per report, each holding nothing pressed. The Report Reference
        # descriptor names the report id and its direction (1 input, 2 output); the value itself
        # never contains the id, the host adds it for its HID driver (HOGP v1.0, 4.8.1).
        self.characteristic(self.keyboard_path, hid, uuid16(0x2A4D), ["read", "notify"], [0] * 8,
                            descriptors=[(uuid16(0x2908), [KEYBOARD_REPORT_ID, 0x01])])
        self.characteristic(self.led_path, hid, uuid16(0x2A4D),
                            ["read", "write", "write-without-response"], [0],
                            descriptors=[(uuid16(0x2908), [KEYBOARD_REPORT_ID, 0x02])])
        self.characteristic(self.mouse_path, hid, uuid16(0x2A4D), ["read", "notify"], [0] * 8,
                            descriptors=[(uuid16(0x2908), [MOUSE_REPORT_ID, 0x01])])
        self.characteristic(self.consumer_path, hid, uuid16(0x2A4D), ["read", "notify"], [0],
                            descriptors=[(uuid16(0x2908), [CONSUMER_REPORT_ID, 0x01])])
        self.characteristic(self.system_path, hid, uuid16(0x2A4D), ["read", "notify"], [0],
                            descriptors=[(uuid16(0x2908), [SYSTEM_REPORT_ID, 0x01])])
        self.characteristic(hid + "/information", hid, uuid16(0x2A4A), ["read"],
                            [0x11, 0x01, 0x00, 0x02])      # HID 1.11, no country, normally connectable
        self.characteristic(hid + "/protocol_mode", hid, uuid16(0x2A4E),
                            ["read", "write-without-response"], [0x01])   # report protocol
        self.characteristic(hid + "/control_point", hid, uuid16(0x2A4C), ["write-without-response"], [0x00])
        level = battery_level()
        self.characteristic(self.battery_path, bas, uuid16(0x2A19), ["read", "notify"],
                            [] if level is None else [level])
        self.exporter.object_manager(BASE)

    def refresh_battery(self):
        level = battery_level()
        if level is None:
            self.value[self.battery_path] = b''
            return None
        value = bytes([level])
        if self.value.get(self.battery_path) != value:
            self.value[self.battery_path] = value
            if self.battery_path in self.notified and self.links == {self.receiver}:
                self.emit_value(self.battery_path, value)
        return level

    def poll_battery(self):
        self.refresh_battery()
        return True

    def read_value(self, conn, sender, path, params, invocation):
        if path == self.battery_path and self.refresh_battery() is None:
            invocation.return_dbus_error("org.bluez.Error.Failed", "battery unavailable")
            return
        # A method reply is always a tuple holding the out arguments. A value longer than
        # the ATT MTU arrives at the host in pieces: BlueZ asks for each piece by offset.
        options = params.unpack()[0]
        offset, mtu = options.get("offset", 0), options.get("mtu", 0)
        if path in (self.keyboard_path, self.mouse_path, self.consumer_path, self.system_path):
            if not self.host_listening() or self.mode != BLUETOOTH:
                # Some hosts probe report sizes before enabling notifications.
                value = bytes(len(self.value[path]))
                invocation.return_value(GLib.Variant("(ay)", (value[offset:],)))
                return
            if options.get("device") != self.receiver:
                invocation.return_dbus_error("org.bluez.Error.NotAuthorized", "receiver not active")
                return
        if offset > len(self.value[path]):
            invocation.return_dbus_error("org.bluez.Error.InvalidOffset", "offset beyond the value")
            return
        invocation.return_value(GLib.Variant("(ay)", (self.value[path][offset:],)))

    def write_value(self, conn, sender, path, params, invocation):
        payload, options = params.unpack()
        if options.get("device") != self.receiver or self.receiver is None:
            invocation.return_dbus_error("org.bluez.Error.NotAuthorized", "unknown receiver")
            return
        if len(payload) != 1 or options.get("offset", 0) != 0:
            invocation.return_dbus_error("org.bluez.Error.InvalidValueLength", "one byte required")
            return
        self.value[path] = bytes(payload)
        invocation.return_value(None)

    def start_notify(self, conn, sender, path, params, invocation):
        if self.bluez_owner and not self.connected_peers():
            # BlueZ can call before Connected arrives. Re-read once, never guess.
            self.scan_links(lambda: self.accept_notify(path, invocation))
            return
        self.accept_notify(path, invocation)

    def accept_notify(self, path, invocation):
        # StartNotify carries no device path. Accept only an unambiguous link.
        peers = self.connected_peers()
        if (len(peers) != 1 or not peers.intersection({self.receiver, self.candidate})
                or not (self.devices[next(iter(peers))].get("Bonded")
                        or (self.mode == PAIRING and self.candidate in peers))):
            invocation.return_dbus_error("org.bluez.Error.NotAuthorized", "ambiguous receiver")
            return
        if path in self.notified:
            invocation.return_value(None)
            return
        self.notified.add(path)
        if path == self.battery_path:
            self.battery_timer = GLib.timeout_add_seconds(60, self.poll_battery)
            self.refresh_battery()
        log.info("host subscribed to %s", path.rsplit("/", 1)[-1])
        invocation.return_value(None)
        # A report with every bit clear first: nothing may stay pressed from before the
        # subscription, and all-zero bytes read as nothing pressed however a host takes them.
        if path == self.keyboard_path:
            self.held = []
            self.send_report(path, [0] * 8)
        elif path == self.mouse_path:
            self.trackpoint.reset()
            self.send_report(path, [0] * 8)
        elif path == self.consumer_path:
            self.send_report(path, b"\x00")
        elif path == self.system_path:
            self.send_report(path, b"\x00")
        self.sync_inputs()

    def stop_notify(self, conn, sender, path, params, invocation):
        subscribed = path in self.notified
        self.notified.discard(path)
        invocation.return_value(None)
        if subscribed and path in (self.keyboard_path, self.mouse_path):
            # Both grabs stop together. A physical release may never reach us.
            self.release_reports()
        if path == self.battery_path:
            self.stop_battery()
        self.sync_inputs()

    def stop_battery(self):
        if self.battery_timer is not None:
            GLib.source_remove(self.battery_timer)
            self.battery_timer = None

    # ---- advertisement -------------------------------------------------------------
    def export_advertisement(self):
        # BlueZ reads the properties when it registers the advertisement, so a change means
        # unregistering and registering again (see reconcile). Discoverable makes the ThinkPad
        # show up in other devices' scans as ready to pair, which only the pairing window wants;
        # without it a host that is bonded reconnects as before.
        self.exporter.object(self.adv_path, XML_ADV, {
            "Type": GLib.Variant("s", "peripheral"),
            # Advertise only the profile used to find this keyboard. BAS and DIS
            # remain discoverable on the GATT connection (HOGP 3.1.3, 3.2, 3.3).
            "ServiceUUIDs": GLib.Variant("as", [uuid16(0x1812)]),
            "Discoverable": lambda: GLib.Variant("b", self.discoverable),
            "DiscoverableTimeout": lambda: GLib.Variant("q", PAIRING_SECONDS if self.discoverable else 0),
            "LocalName": GLib.Variant("s", self.name),
            "Appearance": GLib.Variant("q", 0x03C1),          # keyboard
        }, {"Release": self.advertisement_released})

    def advertisement_released(self, conn, sender, path, params, invocation):
        log.info("BlueZ released the advertisement")
        self.advertised = None
        invocation.return_value(None)
        GLib.idle_add(self.reconcile)

    # ---- pairing agent -------------------------------------------------------------
    def export_agent(self):
        self.exporter.object(self.agent_path, XML_AGENT, {}, {
            "Release": self.agent_released,
            "RequestPinCode": self.reject, "RequestPasskey": self.reject,
            "RequestConfirmation": self.reject,
            "DisplayPinCode": self.display, "DisplayPasskey": self.display,
            "RequestAuthorization": self.authorize,
            "AuthorizeService": self.authorize_service,
            "Cancel": self.agent_cancelled,
        })

    def agent_released(self, conn, sender, path, params, invocation):
        self.agent_attached = self.agent_registered_now = False
        if self.mode == PAIRING and not self.agent_busy:
            self.cancel_pairing("pairing agent released")
        invocation.return_value(None)

    def reject(self, conn, sender, path, params, invocation):
        log.info("agent: %s refused (this device has no input or display)", invocation.get_method_name())
        invocation.return_dbus_error("org.bluez.Error.Rejected", "no input or display on this device")

    def display(self, conn, sender, path, params, invocation):
        invocation.return_value(None)

    def authorize(self, conn, sender, path, params, invocation):
        device = params.unpack()[0]
        if (self.mode != PAIRING or not self.agent_registered_now or not device.startswith(ADAPTER + "/dev_")
                or self.candidate not in (None, device) or self.receiver not in (None, device)):
            invocation.return_dbus_error("org.bluez.Error.Rejected", "pairing restricted")
            return
        self.candidate = device
        invocation.return_value(None)

    def authorize_service(self, conn, sender, path, params, invocation):
        device, uuid = params.unpack()
        if (self.mode == PAIRING and self.agent_registered_now and device in (self.candidate, self.receiver)
                and uuid.lower() in (uuid16(0x1812), uuid16(0x180F), uuid16(0x180A))):
            invocation.return_value(None)
        else:
            invocation.return_dbus_error("org.bluez.Error.Rejected", "outside HID pairing")

    def agent_cancelled(self, conn, sender, path, params, invocation):
        if self.mode == PAIRING:
            self.cancel_pairing("pairing cancelled")
        invocation.return_value(None)

    # ---- what BlueZ reports about the peer -----------------------------------------
    def watch_devices(self):
        self.bus.signal_subscribe(BLUEZ, "org.freedesktop.DBus.ObjectManager", "InterfacesAdded",
                                  None, None, Gio.DBusSignalFlags.NONE, self.added)
        self.bus.signal_subscribe(BLUEZ, "org.freedesktop.DBus.Properties", "PropertiesChanged",
                                  None, "org.bluez.Device1", Gio.DBusSignalFlags.NONE,
                                  self.on_device_changed)

    def added(self, conn, sender, path, iface, signal_name, params):
        device, interfaces = params.unpack()
        if "org.bluez.Device1" in interfaces:
            self.update_device(device, interfaces["org.bluez.Device1"])

    def on_device_changed(self, conn, sender, path, iface, signal_name, params):
        _, changed, invalid = params.unpack()
        self.update_device(path, changed, invalid)

    def connected_peers(self):
        return {path for path, dev in self.devices.items() if dev.get("Connected")}

    def remember_receiver(self, path):
        if self.receiver_file:
            self.receiver_file.parent.mkdir(mode=0o700, exist_ok=True, parents=True)
            with tempfile.NamedTemporaryFile("w", dir=self.receiver_file.parent, delete=False) as f:
                f.write(path)
            os.replace(f.name, self.receiver_file)
        self.receiver = path

    def update_device(self, path, changed, invalid=()):
        if not path.startswith(ADAPTER + "/dev_"):
            return
        dev = self.devices.setdefault(path, {})
        for key in invalid:
            dev.pop(key, None)
        dev.update({k: v for k, v in changed.items() if k in
                    ("Connected", "ServicesResolved", "Bonded", "Paired")})
        if changed.get("Connected") is False:
            dev["ServicesResolved"] = False
            if self.mode != NORMAL and self.advertised is None:
                self.advertisement_failures = 0
                self.retry_advertisement(1)
        if path == self.receiver and (changed.get("Bonded") is False or changed.get("Paired") is False):
            dev["Bonded"] = False
            self.drop_subscriptions()
        if (self.mode == PAIRING and path == self.candidate and dev.get("Bonded")
                and self.connected_peers() == {path}):
            try:
                self.remember_receiver(path)
            except OSError:
                log.error("cannot persist receiver selection")
                self.enter_mode(NORMAL, "receiver storage failed")
                return
            self.enter_mode(BLUETOOTH, "receiver bonded")
        self.refresh_link()

    def refresh_link(self):
        # BlueZ retains CCC subscriptions across reconnect for a bonded host.
        # Never transfer that cache to another device, even on the same adapter.
        peers = self.connected_peers()
        host = self.devices.get(self.receiver, {})
        ready = (self.receiver is not None and peers == {self.receiver}
                 and host.get("Bonded") and host.get("ServicesResolved"))
        if self.links and not ready:
            self.release_reports(notify=self.receiver in peers)
        self.links = {self.receiver} if ready else set()
        self.sync_inputs()

    # ---- input reports -------------------------------------------------------------
    def send_report(self, path, report):
        if any(report) and (not self.host_listening() or self.mode != BLUETOOTH):
            return
        self.value[path] = bytes(report)
        self.emit_value(path, report)

    def emit_value(self, path, report):
        self.bus.emit_signal(self.bluez_owner or BLUEZ, path, "org.freedesktop.DBus.Properties",
                             "PropertiesChanged", GLib.Variant("(sa{sv}as)",
                             ("org.bluez.GattCharacteristic1", {"Value": ay(report)}, [])))

    # ---- the ThinkPad's own devices: evdev in, one report per change out ---------------
    def forward(self, node, what, handle, on_error=None):
        """Reads an evdev node and hands every record to handle(kind, code, value). Returns
        (fd, watch) for close_inputs, or None when the node cannot be read."""
        try:
            fd = os.open(node, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
        except OSError as error:
            (on_error or self.on_error)("open %s" % node, error)
            return None

        def on_input(source, condition):
            try:
                if condition & (GLib.IO_ERR | GLib.IO_HUP | GLib.IO_NVAL):
                    raise OSError("input disconnected")
                data = os.read(source, EVENT_SIZE * 32)
                if not data or len(data) % EVENT_SIZE:
                    raise OSError("short input record")
                for offset in range(0, len(data), EVENT_SIZE):
                    event = EVENT.unpack_from(data, offset)
                    if event[:2] == (EV_SYN, 3):  # SYN_DROPPED
                        raise OSError("evdev queue overflow")
                    handle(*event)
                return True
            except BlockingIOError:
                return True
            except OSError as error:
                (on_error or self.on_error)(what, error)
                return False

        watch = GLib.io_add_watch(fd, GLib.PRIORITY_DEFAULT, GLib.IO_IN | GLib.IO_ERR | GLib.IO_HUP,
                                  on_input)
        log.info("reading %s from %s (fd %d, watch %d)", what, node, fd, watch)
        return fd, watch

    def open_inputs(self):
        """Reads the keyboard and the TrackPoint while in a Bluetooth mode, and grabs them so a
        desktop that has not exited yet cannot also see the keys and the pointer. In the normal
        mode they are not read at all, so nothing is forwarded and nothing wakes the program up."""
        for node, what, handle in self.input_nodes:
            if node in self.input_open:
                continue
            opened = self.forward(node, what, handle, self.input_failed)
            if not opened:
                return
            fd, watch = opened
            try:
                fcntl.ioctl(fd, EVIOCGRAB, 1)
            except OSError as error:
                GLib.source_remove(watch)
                os.close(fd)
                self.input_failed(what, error)
                return
            self.input_open.add(node)
            self.inputs.append(opened)

    def close_inputs(self):
        if not self.inputs:
            return
        context = GLib.main_context_default()
        for fd, watch in self.inputs:
            # A node that hung up has already ended its own watch.
            if context.find_source_by_id(watch) is not None:
                GLib.source_remove(watch)
            os.close(fd)
        self.inputs = []
        # Physical releases are no longer observable while the nodes are closed.
        self.trackpoint.buttons = 0
        self.input_open = set()
        log.info("keyboard and TrackPoint are the local session's alone again")

    def input_failed(self, what, error):
        """A Bluetooth keyboard that cannot be read is no keyboard: back to the normal device,
        with the reason in the log and on the desktop, rather than a mode that forwards nothing."""
        log.error("input unavailable (%s): %s", what, error)
        self.close_inputs()
        self.enter_mode(NORMAL, "the keyboard cannot be read")

    def key_event(self, kind, code, value):
        # Bonded subscriptions can survive disconnect. A late event must not
        # update the readable report while no link is ready to receive it.
        if kind != EV_KEY or self.mode in (NORMAL, PAIRING) or not self.host_listening():
            return
        if value == 1:
            self.note_stir(taps=1)
        if code in VOLUME_BIT:
            if value == 1:
                self.tap_volume(code)
            return
        if code == MIC_MUTE:
            if value == 1:
                self.tap_mic()
            return
        usage = self.usage.get(code)
        if usage is None:
            return
        if self.keyboard_path not in self.notified:
            return                      # nobody is listening; do not even remember the state
        if value == 2:
            return                      # the host repeats by itself
        if value == 1:
            if usage in self.held:
                return
            self.held.append(usage)
        else:
            if usage not in self.held:
                return
            self.held.remove(usage)
        self.send_report(self.keyboard_path, self.keyboard_report())

    def keyboard_report(self):
        modifiers = sum(MODIFIER_BIT[usage] for usage in self.held if usage in MODIFIER_BIT)
        keys = [usage for usage in self.held if usage not in MODIFIER_BIT]
        # More than six keys at once cannot be expressed; HID asks for ErrorRollOver in every slot.
        keys = keys[:6] if len(keys) <= 6 else [0x01] * 6
        return [modifiers, 0] + keys + [0] * (6 - len(keys))

    def mouse_event(self, kind, code, value):
        if self.mode in (NORMAL, PAIRING) or not self.host_listening():
            return
        report = self.trackpoint.event(kind, code, value)
        if report and self.mouse_path in self.notified:
            self.send_report(self.mouse_path, report)
        if report:
            x, y = report[1], report[2]
            x = x - 256 if x > 127 else x
            y = y - 256 if y > 127 else y
            if x or y:
                self.note_stir(dx=x, dy=y)

    # ---- modes: normal device, Bluetooth keyboard, pairing window -------------------
    def read_mode_key(self, node):
        opened = self.forward(node, "the mode key", self.mode_key_event)
        if opened:
            self.hotkey_fd = opened[0]
        return opened

    def grab_hotkeys(self, on):
        """While a Bluetooth mode is on, this program is the only reader of the hotkey node, so
        logind does not also suspend on Fn+F4 and the desktop does not also move the brightness.
        In the normal device the node is shared again."""
        if self.hotkey_fd is None:
            return True
        try:
            fcntl.ioctl(self.hotkey_fd, EVIOCGRAB, 1 if on else 0)
        except OSError as error:
            log.warning("cannot %s the hotkey node: %s", "take" if on else "share", error.strerror)
            return False
        log.info("hotkey node %s", "taken: Fn keys are handled here" if on else "shared again")
        return True

    def mode_key_event(self, kind, code, value):
        """One record of the hotkey node. The ThinkVantage key is one pulse per press (press and
        release at once), so only press records count: a second one within the double-press time
        makes a double press, and the rest of such a burst is ignored. Five other Fn keys follow
        the keyboard; brightness and the mixer stay on this computer."""
        if kind == EV_MSC and code == MSC_SCAN:
            self.scan = value
            return
        if kind != EV_KEY:
            return
        scan, self.scan = self.scan, None
        if value != 1:
            return
        self.note_stir(taps=1)
        if self.local_fn and self.mode != NORMAL and self.leave_gui:
            bit = host_fn(code, scan)
            if bit is not None:
                self.tap_host_fn(bit)
                return
            if code in VOLUME_BIT:
                self.tap_volume(code)
                return
            if code == MIC_MUTE:
                self.tap_mic()
                return
            if code in (BRIGHTNESS_DOWN, BRIGHTNESS_UP):
                self.local_brightness(1 if code == BRIGHTNESS_UP else -1)
                return

        if code not in MODE_KEY_CODES:
            return
        now = time.monotonic()
        if now < self.quiet_until:
            return
        if self.single_timer is not None:
            GLib.source_remove(self.single_timer)
            self.single_timer = None
            self.quiet_until = now + self.double_ms / 1000
            self.on_press("double")
        else:
            self.single_timer = GLib.timeout_add(self.double_ms, self.single_press)

    def single_press(self):
        self.single_timer = None
        self.on_press("single")
        return False

    def on_press(self, presses):
        """The user's rule: a single press toggles between the normal device and the Bluetooth
        keyboard, a double press opens the pairing window (from the normal device too, since
        pairing needs the Bluetooth keyboard anyway); during the window a single press ends it."""
        if presses == "double":
            self.enter_mode(PAIRING, "double press")
        elif self.mode == BLUETOOTH:
            self.enter_mode(NORMAL, "single press")
        else:
            self.enter_mode(BLUETOOTH, "single press")

    def enter_mode(self, mode, why):
        if self.leave_gui and (self.mode in (None, NORMAL)) != (mode == NORMAL):
            if self.grab_hotkeys(mode != NORMAL) is False:
                self.on_error("hotkey grab failed", OSError("hotkey unavailable"))
                return
        self.cancel_give_back()
        old, self.mode = self.mode, mode
        if mode == PAIRING and old != PAIRING:
            self.pairing_origin = old or NORMAL
        if old == PAIRING or mode == PAIRING:
            if self.candidate and self.receiver != self.candidate:
                self.drop_subscriptions()
            self.candidate = None
        if old == BLUETOOTH and mode == PAIRING:
            self.release_reports()
        log.info("mode: %s -> %s (%s)", old or "start", mode, why)
        if self.pairing_timer is not None:
            GLib.source_remove(self.pairing_timer)
            self.pairing_timer = None
        self.pairing_until = 0.0
        if mode == NORMAL:
            self.release_reports()
            # Give back the physical devices before any blocking audio or bus call.
            self.close_inputs()
            self.console_generation += 1
            self.panel_owner = None
            self.panel_ready = False
            self.logout_started = 0
            if self.leave_gui and old != NORMAL:
                self.restore_audio()
        self.advertisement_failures = 0
        self.cancel_adv_retry()
        if mode == PAIRING or old == PAIRING:
            self.sync_agent()
        if self.mode != mode:
            return
        self.reconcile()
        if self.mode != mode:
            return
        if mode != PAIRING:
            self.announce()
            self.publish_mode()
            if mode == BLUETOOTH:
                self.request_panel()

    def request_panel(self):
        if self.leave_gui and self.panel_owner is None:
            self.console_generation += 1
            self.leave_desktop()

    def cancel_pairing(self, reason):
        previous = self.pairing_origin
        if previous == BLUETOOTH and not self.host_listening():
            previous = NORMAL
        self.enter_mode(previous, reason)

    def begin_pairing(self):
        if self.mode != PAIRING or not self.agent_registered_now or self.pairing_timer is not None:
            return
        self.pairing_until = time.time() + PAIRING_SECONDS
        self.pairing_timer = GLib.timeout_add_seconds(PAIRING_SECONDS, self.pairing_over)
        self.reconcile()
        self.announce()
        self.publish_mode()
        self.request_panel()

    def pairing_over(self):
        self.pairing_timer = None
        if self.mode == PAIRING:
            self.enter_mode(BLUETOOTH, "the pairing window is over")
        return False

    # ---- the dedicated Bluetooth mode: status console, sound, desktop session ----------
    def export_mode(self):
        """Connects to the session bus, owns org.x230.Hogp there and shows the mode, for
        hogp-display.py. Without a session bus (no user manager) nothing is shown and nothing of
        the desktop can be asked; that is no reason to stop."""
        try:
            self.session = Gio.bus_get_sync(Gio.BusType.SESSION, None)
            self.mode_exporter = Exporter(self.session)
            if self.leave_gui:
                self.session.signal_subscribe("org.freedesktop.DBus", "org.freedesktop.DBus",
                                              "NameOwnerChanged", "/org/freedesktop/DBus",
                                              "org.x230.Hogp.Display", Gio.DBusSignalFlags.NONE,
                                              self.panel_changed)
            self.mode_exporter.object(HOGP_PATH, XML_MODE, {
                "Adapter": GLib.Variant("s", ADAPTER),
                "Mode": lambda: GLib.Variant("s", self.mode or NORMAL),
                "PairingUntil": lambda: GLib.Variant("d", self.pairing_until),
                "Name": lambda: GLib.Variant("s", self.name)})
            self.mode_name = Gio.bus_own_name(Gio.BusType.SESSION, HOGP_NAME, Gio.BusNameOwnerFlags.NONE,
                                              None, None, None)
            log.info("the mode is on the session bus as %s, for the status console", HOGP_NAME)
        except (GLib.Error, TypeError) as error:
            log.warning("the status console cannot be told the mode: %s", error)

    def note_stir(self, dx=0, dy=0, taps=0):
        """Coalesces TrackPoint counts and key taps for the status console. One signal every
        tenth of a second is enough for the ripple; a signal per event would wake the console
        for nothing."""
        if not (self.leave_gui and self.panel_ready and self.panel_owner and self.mode_exporter):
            return
        if self.mode == NORMAL:
            return
        self.stir_dx += dx
        self.stir_dy += dy
        self.stir_taps += taps
        if self.stir_timer is None:
            self.stir_timer = GLib.timeout_add(100, self.flush_stir)

    def flush_stir(self):
        self.stir_timer = None
        dx, dy, taps = self.stir_dx, self.stir_dy, self.stir_taps
        self.stir_dx = self.stir_dy = self.stir_taps = 0
        if self.mode_exporter is None or not (dx or dy or taps):
            return False
        if not (self.leave_gui and self.panel_ready and self.panel_owner and self.mode != NORMAL):
            return False
        self.session.emit_signal(self.panel_owner, HOGP_PATH, HOGP_IFACE, "Stir",
                                 GLib.Variant("(iii)", (max(-2000, min(2000, dx)),
                                                       max(-2000, min(2000, dy)), min(taps, 8))))
        return False

    def publish_mode(self):
        if self.mode_exporter is not None:
            self.session.emit_signal(None, HOGP_PATH, "org.freedesktop.DBus.Properties", "PropertiesChanged",
                                     GLib.Variant("(sa{sv}as)", (HOGP_IFACE, {
                                         "Mode": GLib.Variant("s", self.mode),
                                         "PairingUntil": GLib.Variant("d", self.pairing_until)}, [])))

    def sessions(self):
        """logind's sessions of this user: for each its id, tty, object path and the scope unit
        its processes are in. When logind cannot be asked there are none as far as this program
        knows, which keeps everything as it is."""
        found = []
        try:
            reply = self.bus.call_sync(LOGIND, LOGIND_PATH, LOGIND_MANAGER, "ListSessions", None, None,
                                       Gio.DBusCallFlags.NONE, 2000, None).unpack()[0]
        except (GLib.Error, TypeError, ValueError) as error:
            log.warning("the sessions cannot be listed: %s", getattr(error, "message", error))
            return found
        for sid, uid, _, _, path in reply:
            if uid != os.getuid():
                continue
            try:
                props = self.bus.call_sync(LOGIND, path, "org.freedesktop.DBus.Properties", "GetAll",
                                           GLib.Variant("(s)", (LOGIND_SESSION,)), None, Gio.DBusCallFlags.NONE,
                                           2000, None).unpack()[0]
            except (GLib.Error, TypeError, ValueError) as error:
                log.warning("session %s cannot be read: %s", sid, getattr(error, "message", error))
                continue
            found.append({"id": sid, "path": path, "tty": props.get("TTY", ""),
                          "scope": props.get("Scope", ""), "state": props.get("State", ""),
                          "active": bool(props.get("Active", False))})
        return found

    def graphical_unit(self, iface, method, params=None):
        """Calls something on the user manager's graphical-session target over the session bus;
        None when there is no user manager to ask."""
        if self.session is None:
            return None
        try:
            path = self.session.call_sync(*USER_MANAGER, "LoadUnit", GLib.Variant("(s)", (GRAPHICAL_SESSION,)),
                                          None, Gio.DBusCallFlags.NONE, 2000, None).unpack()[0]
            return self.session.call_sync(USER_MANAGER[0], path, iface, method, params, None,
                                          Gio.DBusCallFlags.NONE, 2000, None)
        except GLib.Error as error:
            log.debug("the user manager could not %s %s: %s", method, GRAPHICAL_SESSION, error.message)
            return None

    def desktop_running(self):
        """Whether a desktop session is up, by the target its services hang on to (every Plasma 6
        service is PartOf graphical-session.target, as GNOME's are of its own target)."""
        reply = self.graphical_unit("org.freedesktop.DBus.Properties", "Get",
                                    GLib.Variant("(ss)", ("org.freedesktop.systemd1.Unit", "ActiveState")))
        if reply is None:
            return None
        return reply.unpack()[0] in ("active", "activating", "reloading")

    def display_owner(self):
        try:
            reply = self.session.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus",
                                           "org.freedesktop.DBus", "GetNameOwner",
                                           GLib.Variant("(s)", ("org.x230.Hogp.Display",)), None,
                                           Gio.DBusCallFlags.NONE, 1500, None)
            return reply.unpack()[0]
        except (GLib.Error, AttributeError):
            return None

    def panel_changed(self, conn, sender, path, iface, signal_name, params):
        _, old_owner, new_owner = params.unpack()
        if self.panel_owner and old_owner == self.panel_owner and new_owner != old_owner:
            self.enter_mode(NORMAL, "status console exited")
            # A dead panel cannot switch back on the normal-mode signal.
            local = self.session_on(self.console_tty)
            if local and not local.get("active") and local.get("path"):
                try:
                    self.bus.call_sync(LOGIND, local["path"], LOGIND_SESSION, "Activate", None, None,
                                       Gio.DBusCallFlags.NONE, 2000, None)
                except GLib.Error:
                    log.warning("could not activate the local console")

    def handoff_ready(self):
        return (self.leave_gui and self.mode == BLUETOOTH and self.panel_ready
                and self.host_listening() and len(self.input_open) == len(self.input_nodes)
                and self.panel_owner and self.display_owner() == self.panel_owner
                and (self.session_on(self.status_tty) or {}).get("active", False))

    def leave_desktop(self, tries=0, generation=None):
        """Showing the panel can precede pairing. Logout requires a confirmed handoff."""
        if not self.leave_gui or self.mode == NORMAL:
            return False
        if generation is None:
            generation = self.console_generation
        if generation != self.console_generation:
            return False
        owner = self.display_owner()
        session = self.session_on(self.status_tty)
        if not owner or not session or self.panel_owner not in (None, owner):
            self.enter_mode(NORMAL, "status console unavailable")
            return False
        self.panel_owner = owner
        if not session["active"]:
            if self.panel_ready or tries >= FRONT_TRIES:
                self.enter_mode(NORMAL, "console switch failed")
                return False
            self.show_console()
            if not (self.session_on(self.status_tty) or {}).get("active"):
                GLib.timeout_add_seconds(FRONT_SECONDS, self.leave_desktop, tries + 1, generation)
                return False
        self.panel_ready = True
        if self.mode != BLUETOOTH or not self.host_listening():
            GLib.timeout_add_seconds(1, self.leave_desktop, tries, generation)
            return False
        self.sync_inputs()
        if not self.handoff_ready():
            if self.mode != NORMAL:
                self.enter_mode(NORMAL, "handoff interrupted")
            return False
        self.mute_audio()
        running = self.desktop_running()
        if not self.handoff_ready():
            self.enter_mode(NORMAL, "handoff interrupted")
            return False
        if running is None:
            self.enter_mode(NORMAL, "cannot confirm desktop state")
            return False
        if not running:
            self.end_console_session()
            return False
        self.logout_started = time.monotonic()
        try:
            result = self.session.call_sync(KSM_SERVER, KSM_PATH, KSM_IFACE, "closeSession", None, None,
                                            Gio.DBusCallFlags.NONE, 2000, None)
            if result.unpack() == (False,):
                self.enter_mode(NORMAL, "desktop refused logout")
                return False
        except GLib.Error as error:
            # A timeout may indicate a pending save dialog. Fail closed.
            if Gio.DBusError.get_remote_error(error) not in (
                    "org.freedesktop.DBus.Error.ServiceUnknown",
                    "org.freedesktop.DBus.Error.NameHasNoOwner"):
                self.enter_mode(NORMAL, "desktop logout not confirmed")
                return False
        GLib.timeout_add_seconds(1, self.desktop_gone, generation)
        return False

    def desktop_gone(self, generation=None):
        if generation is not None and generation != self.console_generation:
            return False
        if not self.logout_started:
            return False
        if not self.handoff_ready():
            if self.mode == BLUETOOTH:
                self.enter_mode(NORMAL, "handoff cancelled")
            return False
        running = self.desktop_running()
        if running is None:
            self.enter_mode(NORMAL, "cannot confirm desktop state")
            return False
        if running:
            if time.monotonic() - self.logout_started < LOGOUT_SECONDS:
                return True
            if not self.handoff_ready():
                self.enter_mode(NORMAL, "handoff cancelled")
                return False
            self.graphical_unit("org.freedesktop.systemd1.Unit", "Stop",
                                GLib.Variant("(s)", ("replace",)))
        self.logout_started = 0
        if self.handoff_ready():
            self.end_console_session()
        return False

    def end_console_session(self):
        """The processes of the session on the console VT are asked to end (a hang-up, which a
        login shell takes as logout; login follows and agetty asks again). It is only done while
        another session of this user stays: the user manager, and with it this program, lives
        only as long as the user has a session."""
        sessions = self.sessions()
        consoles = [session for session in sessions if session["tty"] == self.console_tty]
        if not consoles:
            return
        if len(sessions) <= len(consoles):
            log.warning("the session on %s is kept: it is the only one of this user, and this "
                        "program lives with it", self.console_tty)
            return
        for session in consoles:
            if not SESSION_SCOPE.match(session["scope"]):
                log.warning("cannot see what runs in session %s (scope %r)", session["id"], session["scope"])
                continue
            try:
                parts = ("user.slice", "user-%d.slice" % os.getuid(), session["scope"], "cgroup.procs")
                with open(os.path.join(CGROUP_ROOT, *parts)) as handle:
                    pids = [int(pid) for pid in handle.read().split()]
            except (OSError, ValueError) as error:
                log.warning("cannot see what runs in session %s: %s", session["id"], error)
                continue
            pids = [pid for pid in pids if pid != os.getpid()]     # started from that shell?
            for pid in pids:
                try:
                    os.kill(pid, signal.SIGHUP)
                except OSError:
                    pass                     # it has gone in the meantime
            log.info("the %d process(es) of session %s on %s are asked to end", len(pids),
                     session["id"], self.console_tty)

    def session_on(self, tty):
        """The session of this user that has this tty, or None."""
        for session in self.sessions():
            if session["tty"] == tty:
                return session
        return None

    def show_console(self):
        """Puts the status console in front, and asks again every FRONT_SECONDS while it is not
        (it may just have been started anew on its VT). The console switches by itself, from its
        own session on the seat, on the RequestConsole signal: logind lets a seat's session switch
        VTs, but wants a password from a program like this one that is in no session (a user
        service, an ssh login). This program asks logind as well, for when it runs in such a
        session itself."""
        session = self.session_on(self.status_tty)
        if session is None:
            log.warning("no status console on %s: hogp-display.py does not run there", self.status_tty)
            return False
        if session["active"]:
            return False
        if self.mode == NORMAL:
            return False
        if self.mode_exporter is not None:
            self.session.emit_signal(self.panel_owner, HOGP_PATH, HOGP_IFACE, "RequestConsole", None)
        try:
            self.bus.call_sync(LOGIND, session["path"], LOGIND_SESSION, "Activate", None, None,
                               Gio.DBusCallFlags.NONE, 2000, None)
            log.info("requested the status console on %s", self.status_tty)
            return False
        except GLib.Error as error:
            log.info("logind does not switch for this program (%s); the console is asked to do it",
                     error.message)
        return False

    def tap_mic(self):
        """The microphone key is System Microphone Mute, the HID usage for that key.
        The same press can arrive twice; the second one inside a short window is dropped."""
        now = time.monotonic()
        if now - self.audio_at.get(MIC_MUTE, 0) < 0.12:
            return
        self.audio_at[MIC_MUTE] = now
        if self.system_path not in self.notified:
            return
        self.send_report(self.system_path, b"\x01")
        if self.mic_timer is not None:
            GLib.source_remove(self.mic_timer)
        self.mic_timer = GLib.timeout_add(40, self.release_mic)

    def release_mic(self):
        self.mic_timer = None
        if self.system_path in self.notified:
            self.send_report(self.system_path, b"\x00")
        return False

    def tap_volume(self, code):
        """Mute and the volume keys belong to the host. The same press can arrive on both the
        keyboard and the hotkey node; the second one inside a short window is dropped."""
        now = time.monotonic()
        if now - self.audio_at.get(code, 0) < 0.12:
            return
        self.audio_at[code] = now
        self.tap_consumer(VOLUME_BIT[code])

    def tap_host_fn(self, bit):
        """The five Fn keys that follow the keyboard. Lock also sends Left Control + Left GUI + Q,
        which is the chord a Mac uses to lock the screen; the consumer usage alone does not."""
        self.tap_consumer(bit)
        if bit == 3:
            self.tap_lock_chord()

    def tap_lock_chord(self):
        if self.keyboard_path not in self.notified:
            return
        self.send_report(self.keyboard_path, [MODIFIER_BIT[0xE0] | MODIFIER_BIT[0xE3], 0, 0x14, 0, 0, 0, 0, 0])
        if self.lock_timer is not None:
            GLib.source_remove(self.lock_timer)
        self.lock_timer = GLib.timeout_add(60, self.release_lock_chord)

    def release_lock_chord(self):
        self.lock_timer = None
        if self.keyboard_path in self.notified:
            self.send_report(self.keyboard_path, self.keyboard_report())
        return False

    def tap_consumer(self, bit):
        """Tells the host one Fn key went down and, a moment later, up. thinkpad_acpi reports
        the two at the same instant, which a host reads as a key that never moved."""
        if self.consumer_path not in self.notified:
            return
        self.send_report(self.consumer_path, consumer_report(bit))
        if self.consumer_timer is not None:
            GLib.source_remove(self.consumer_timer)
        self.consumer_timer = GLib.timeout_add(40, self.release_consumer)

    def release_consumer(self):
        self.consumer_timer = None
        if self.consumer_path in self.notified:
            self.send_report(self.consumer_path, b"\x00")
        return False

    def local_audio(self, code):
        """Volume, mute and the microphone stay on this computer. A press also ends the forced
        silence, so the next press is not undone ten seconds later."""
        now = time.monotonic()
        if now - self.audio_at.get(code, 0) < 0.2:
            return
        self.audio_at[code] = now
        self.audio_user = True
        if code == VOLUME_MUTE:
            args = ["set-mute", "@DEFAULT_AUDIO_SINK@", "toggle"]
        elif code == MIC_MUTE:
            args = ["set-mute", "@DEFAULT_AUDIO_SOURCE@", "toggle"]
        elif code == VOLUME_DOWN:
            args = ["set-volume", "@DEFAULT_AUDIO_SINK@", "5%-"]
        else:
            args = ["set-volume", "-l", "1.0", "@DEFAULT_AUDIO_SINK@", "5%+"]
        try:
            done = subprocess.run(["/usr/bin/wpctl", *args], check=False,
                                  capture_output=True, text=True)
        except OSError as error:
            log.warning("wpctl %s: %s", args[0], error)
            return
        if done.returncode != 0:
            log.warning("wpctl %s: %s", args[0], done.stderr.strip() or done.returncode)
            return

    def local_brightness(self, direction):
        """Fn+Home and Fn+End move this panel. The node is grabbed while a Bluetooth mode is on,
        so nothing else would."""
        try:
            current = int(pathlib.Path(BACKLIGHT, "brightness").read_text())
            maximum = int(pathlib.Path(BACKLIGHT, "max_brightness").read_text())
        except (OSError, ValueError) as error:
            log.warning("cannot read the backlight: %s", error)
            return
        target = brightness_step(current, maximum, direction)
        try:
            pathlib.Path(BACKLIGHT, "brightness").write_text(str(target))
        except OSError as error:
            log.warning("cannot set brightness")
            return

    def mute_audio(self):
        """Never mute an output until its previous state is recoverable."""
        self.audio_user = False
        if self.mute_timer is None:
            self.mute_timer = GLib.timeout_add_seconds(MUTE_SECONDS, self.keep_muted)
        self.keep_muted()

    def keep_muted(self):
        if self.mode == NORMAL:
            self.mute_timer = None
            return False
        if self.audio_user:
            return True
        sink = default_sink()
        if not sink:
            return True
        target, node = sink
        try:
            path = audio_state()
            if path.exists():
                saved = json.loads(path.read_text())
                if saved["node"] != node or not isinstance(saved["muted"], bool):
                    return True
            else:
                muted = sink_is_muted(target)
                if muted is None:
                    return True
                path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as stream:
                    try:
                        json.dump({"muted": muted, "node": node}, stream)
                        stream.flush()
                        os.fsync(stream.fileno())
                        os.replace(stream.name, path)
                    finally:
                        pathlib.Path(stream.name).unlink(missing_ok=True)
            mute_sink(True, target)
        except (OSError, ValueError, KeyError, TypeError):
            log.warning("audio snapshot unavailable")
        return True

    def retry_audio(self):
        self.audio_retry = None
        if self.mode == NORMAL:
            self.restore_audio()
        return False

    def restore_audio(self):
        if self.mute_timer is not None:
            GLib.source_remove(self.mute_timer)
            self.mute_timer = None
        try:
            path = audio_state()
            if not path.exists():
                return
            saved = json.loads(path.read_text())
            sink = default_sink()
            # RC.1 snapshots only stored the mute bit.
            if (sink and saved.get("node", sink[1]) == sink[1] and isinstance(saved["muted"], bool)
                    and mute_sink(saved["muted"], sink[0])):
                path.unlink()
                return
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            log.warning("cannot restore audio snapshot")
        if self.mode == NORMAL and self.audio_retry is None:
            self.audio_retry = GLib.timeout_add_seconds(MUTE_SECONDS, self.retry_audio)

    def release_reports(self, notify=True):
        """Clear all state before relinquishing either input device."""
        for timer in ("consumer_timer", "lock_timer", "mic_timer", "stir_timer"):
            source = getattr(self, timer)
            if source is not None:
                GLib.source_remove(source)
                setattr(self, timer, None)
        self.stir_dx = self.stir_dy = self.stir_taps = 0
        self.held.clear()
        self.trackpoint.reset()
        self.trackpoint.buttons = 0
        for path, width in ((self.keyboard_path, 8), (self.mouse_path, 8),
                            (self.consumer_path, 1), (self.system_path, 1)):
            self.value[path] = bytes(width)
            if notify and path in self.notified:
                self.send_report(path, self.value[path])

    def host_listening(self):
        """A host can take the keys: some host's GATT link is up (connected, services resolved)
        and the keyboard and the mouse reports are subscribed to. The subscription outlives the
        link for a bonded host (see on_device_changed), so a host that comes back after a drop of
        the link is listening from the moment its services are resolved; a classic connection
        that never resolved GATT is not a link that can take the keys."""
        return len(self.links) == 1 and self.keyboard_path in self.notified and self.mouse_path in self.notified

    def drop_subscriptions(self):
        """Forget every subscription: the host unpairs, or asks not to be notified."""
        if not self.notified:
            return
        log.info("HID subscriptions dropped; no host is listening")
        self.stop_battery()
        self.notified.clear()
        self.release_reports(notify=False)

    def scan_links(self, after):
        """Reads which hosts have their GATT link up: PropertiesChanged only tells of changes, so
        this is what a start (or a subscription that arrives before any change was seen) goes by.
        after runs once the links are known, with or without an answer from BlueZ."""
        def scanned(reply):
            self.devices = {path: {key: dev.get(key, False) for key in
                                   ("Connected", "ServicesResolved", "Bonded", "Paired")}
                            for path, ifaces in reply.unpack()[0].items()
                            if path.startswith(ADAPTER + "/dev_")
                            and (dev := ifaces.get("org.bluez.Device1"))}
            if self.receiver and not self.devices.get(self.receiver, {}).get("Bonded"):
                self.drop_subscriptions()
            self.refresh_link()
            after()

        def failed(method, error):
            log.warning("cannot read Bluetooth peers")
            self.devices.clear()
            self.refresh_link()
            after()

        if self.bus is None:
            after()
            return
        self.call("/", "org.freedesktop.DBus.ObjectManager", "GetManagedObjects", None, scanned, failed)

    def sync_inputs(self):
        """Take the keyboard and the TrackPoint only while a host will actually receive them.
        Otherwise they stay on this computer, even in a Bluetooth mode. If that mode sits with
        nobody listening, it is given up so the console can hand the keys back."""
        if self.mode == BLUETOOTH and self.host_listening():
            if self.leave_gui and not self.panel_ready:
                return
            self.cancel_give_back()
            self.open_inputs()
            return
        self.logout_started = 0
        if self.input_open:
            log.info("no host is listening; keyboard and TrackPoint stay on this computer")
        self.close_inputs()
        if self.mode == BLUETOOTH and self.input_nodes and self.give_back_timer is None:
            self.give_back_timer = GLib.timeout_add_seconds(GIVE_BACK_SECONDS, self.give_back)
            log.info("keyboard stays here until a host's link is up (%d s)", GIVE_BACK_SECONDS)

    def cancel_give_back(self):
        if self.give_back_timer is not None:
            GLib.source_remove(self.give_back_timer)
            self.give_back_timer = None

    def give_back(self):
        self.give_back_timer = None
        if self.mode == NORMAL or self.host_listening():
            return False
        log.info("no host has its link up; the keyboard returns to this computer")
        self.enter_mode(NORMAL, "no host is listening")
        return False

    def cancel_adv_retry(self):
        if self.adv_retry is not None:
            GLib.source_remove(self.adv_retry)
            self.adv_retry = None

    def retry_advertisement(self, delay):
        # A reconnect can beat the retry. Never disconnect an unresolved Device1:
        # its LE link may already be up while BlueZ is still discovering services.
        self.cancel_adv_retry()

        def retry():
            self.adv_retry = None
            if self.mode == PAIRING or (self.mode == BLUETOOTH and not self.host_listening()):
                self.reconcile()
            return False

        self.adv_retry = GLib.timeout_add_seconds(delay, retry)

    def reconcile(self, *unused):
        """Brings the sleep inhibitor, the input nodes and the advertisement in line with the
        mode; it runs after every mode change and again whenever a step has answered, so a
        press during a step still ends in the right state. Only the advertisement makes the
        ThinkPad reachable, so the normal device has none; a host that is already connected
        stays connected there and is forwarded to again once the keyboard mode returns."""
        self.hold_awake(self.mode != NORMAL and self.leave_gui)
        self.sync_inputs()
        wanted = None if self.mode == NORMAL else self.mode
        if wanted == PAIRING and not self.agent_registered_now:
            wanted = None
        if wanted == self.advertised or self.advertisement_busy:
            return
        self.advertisement_busy = True
        if self.advertised is not None:
            self.call(ADAPTER, "org.bluez.LEAdvertisingManager1", "UnregisterAdvertisement",
                      GLib.Variant("(o)", (self.adv_path,)), self.advertisement_unregistered,
                      self.advertisement_failed)
        else:
            self.discoverable = wanted == PAIRING
            self.call(ADAPTER, "org.bluez.LEAdvertisingManager1", "RegisterAdvertisement",
                      GLib.Variant("(oa{sv})", (self.adv_path, {})), self.advertising_registered,
                      self.advertisement_failed)

    def advertising_registered(self, reply):
        self.cancel_adv_retry()
        self.advertised = PAIRING if self.discoverable else BLUETOOTH
        self.advertisement_busy = False
        self.advertisement_failures = 0
        log.info("advertising as %r%s", self.name,
                 ", discoverable for pairing" if self.discoverable else "")
        self.reconcile()

    def advertisement_unregistered(self, reply):
        self.advertised = None
        self.advertisement_busy = False
        log.info("advertising stopped")
        self.reconcile()

    def advertisement_failed(self, method, error):
        """BlueZ did not register or release the advertisement. With a host connected, a
        controller without extended advertising (the X230's BCM20702 is one) refuses a
        connectable one: the kernel answers Invalid Parameters (seen on 2026-12-29). That is
        harmless while that host stays connected and is forwarded to; on_device_changed takes
        the registration up again when it disconnects. Otherwise nothing is registered as far as
        this program knows, and it is tried again after two seconds, three times in all; the
        mode stays, so the mode key starts over."""
        self.advertised = None
        self.advertisement_busy = False
        if method == "RegisterAdvertisement" and self.links:
            log.info("advertisement refused while a host is connected; taken up again when it "
                     "disconnects")
            return
        self.advertisement_failures += 1
        log.warning("%s failed (%s), attempt %d of 3", method, error.message, self.advertisement_failures)
        if self.advertisement_failures < 3:
            self.retry_advertisement(2)

    def hold_awake(self, wanted):
        """In a Bluetooth mode the ThinkPad must not go to sleep while its keyboard and TrackPoint
        are in use for another computer: a logind inhibitor against sleeping is held until the
        mode ends. The lid switch and the power key are held too, which matters once the desktop
        (whose power management deals with them) is logged out: closing the lid or touching the
        power key would otherwise suspend or switch the keyboard off."""
        if wanted and self.sleep_lock is None:
            try:
                # The inhibitor comes as a file descriptor, so the call has to be the one that
                # hands descriptors back (call_sync returns the body only).
                body, descriptors = self.bus.call_with_unix_fd_list_sync(
                    LOGIND, LOGIND_PATH, LOGIND_MANAGER, "Inhibit",
                    GLib.Variant("(ssss)", ("sleep:handle-lid-switch:handle-power-key", "ThinkBoard",
                                            "Bluetooth keyboard in use", "block")),
                    None, Gio.DBusCallFlags.NONE, 2000, None)
                self.sleep_lock = descriptors.steal_fds()[0]
                log.info("sleeping inhibited while in %s mode", self.mode)
            except (GLib.Error, IndexError, TypeError, ValueError) as error:
                log.warning("could not inhibit sleeping: %s", error)
        elif not wanted and self.sleep_lock is not None:
            os.close(self.sleep_lock)
            self.sleep_lock = None
            log.info("sleeping allowed again")

    def announce(self):
        """Tells the desktop session, when there is one, the new mode: there is no LED for it."""
        if CHINESE:
            words = {
                NORMAL: ("正常模式", "键盘和小红点只控制本机。单按 ThinkVantage 键进入蓝牙键盘模式。"),
                BLUETOOTH: ("蓝牙键盘模式", "键盘和小红点控制已连接的主机。单按 ThinkVantage 键返回正常模式，双击配对。"),
                PAIRING: ("配对模式", "%d 秒内在新设备的蓝牙设置里配对“%s”。" % (PAIRING_SECONDS, self.name)),
            }
        else:
            words = {
                NORMAL: ("Normal mode", "The keyboard and TrackPoint control this ThinkPad. "
                         "Press ThinkVantage once to start Bluetooth keyboard mode."),
                BLUETOOTH: ("Bluetooth keyboard mode", "The keyboard and TrackPoint control the connected host. "
                            "Press ThinkVantage once to return to normal mode or twice to pair."),
                PAIRING: ("Pairing mode", 'Pair "%s" in the new device’s Bluetooth settings within %d seconds.'
                          % (self.name, PAIRING_SECONDS)),
            }
        title, body = words[self.mode]
        try:
            session = Gio.bus_get_sync(Gio.BusType.SESSION, None)
            session.call("org.freedesktop.Notifications", "/org/freedesktop/Notifications",
                         "org.freedesktop.Notifications", "Notify",
                         GLib.Variant("(susssasa{sv}i)", ("ThinkBoard", 0, "input-keyboard", title, body,
                                                          [], {}, 6000)),
                         None, Gio.DBusCallFlags.NONE, -1, None, None, None)
        except GLib.Error as error:
            log.debug("no desktop notification: %s", error.message)

    # ---- life cycle: agent, application, then the mode decides ----------------------
    def start(self, on_ready, on_error):
        self.on_ready = on_ready
        self.on_error = on_error
        self.bluez_owner = self.bus.call_sync(
            "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
            "GetNameOwner", GLib.Variant("(s)", (BLUEZ,)), None,
            Gio.DBusCallFlags.NONE, 3000, None).unpack()[0]
        self.exporter.owner = self.bluez_owner
        self.bus.signal_subscribe("org.freedesktop.DBus", "org.freedesktop.DBus", "NameOwnerChanged",
                                  "/org/freedesktop/DBus", BLUEZ, Gio.DBusSignalFlags.NONE,
                                  lambda *unused: self.transport_lost("BlueZ owner changed"))
        self.bus.signal_subscribe(BLUEZ, "org.freedesktop.DBus.ObjectManager", "InterfacesRemoved",
                                  None, None, Gio.DBusSignalFlags.NONE, self.removed)
        self.watch_devices()
        self.export_agent()
        self.export_gatt()
        self.call(ADAPTER, "org.bluez.GattManager1", "RegisterApplication",
                  GLib.Variant("(oa{sv})", (BASE, {})), self.application_registered)

    def transport_lost(self, reason):
        self.drop_subscriptions()
        self.links.clear()
        self.close_inputs()
        self.on_error(reason, None)

    def removed(self, conn, sender, path, iface, signal_name, params):
        device, interfaces = params.unpack()
        if device == ADAPTER and "org.bluez.Adapter1" in interfaces:
            self.transport_lost("adapter removed")
            return
        if "org.bluez.Device1" in interfaces:
            self.devices.pop(device, None)
            if device == self.receiver:
                self.drop_subscriptions()
            self.refresh_link()

    def sync_agent(self):
        # Registration and becoming the default agent are distinct operations.
        # Re-check the requested mode on every asynchronous completion.
        if self.agent_busy:
            return
        iface = "org.bluez.AgentManager1"
        path = GLib.Variant("(o)", (self.agent_path,))

        def failed(method, error):
            self.agent_busy = False
            self.agent_registered_now = False
            if method == "UnregisterAgent":
                self.on_error(method, error)  # drop the connection and its agent
            elif self.mode == PAIRING:
                self.cancel_pairing("pairing agent unavailable")
            else:
                self.sync_agent()

        def complete(reply):
            self.agent_busy = False
            self.agent_registered_now = self.agent_attached and self.mode == PAIRING
            self.sync_agent()

        def detached(reply):
            self.agent_attached = False
            complete(reply)

        def attached(reply):
            self.agent_attached = True
            self.agent_busy = False
            self.sync_agent()

        if self.mode != PAIRING:
            self.agent_registered_now = False
            if self.agent_attached:
                self.agent_busy = True
                self.call(AGENT_MANAGER, iface, "UnregisterAgent", path, detached, failed)
        elif self.agent_registered_now:
            self.begin_pairing()
        elif self.agent_attached:
            self.agent_busy = True
            self.call(AGENT_MANAGER, iface, "RequestDefaultAgent", path, complete, failed)
        else:
            self.agent_busy = True
            self.call(AGENT_MANAGER, iface, "RegisterAgent",
                      GLib.Variant("(os)", (self.agent_path, "NoInputNoOutput")), attached, failed)

    def application_registered(self, reply):
        log.info("GATT application registered at %s", BASE)
        self.export_advertisement()
        self.scan_links(self.on_ready)

    def stop(self):
        # Nothing may stay pressed on the host: every subscribed report goes out with all bits
        # clear, and BlueZ is asked something afterwards so that it has handled those before this
        # process leaves the bus and the application disappears.
        self.cancel_adv_retry()
        self.stop_battery()
        self.release_reports()
        self.close_inputs()
        try:
            self.bus.call_sync(BLUEZ, ADAPTER, "org.freedesktop.DBus.Properties", "Get",
                               GLib.Variant("(ss)", ("org.bluez.Adapter1", "Address")),
                               None, Gio.DBusCallFlags.NONE, 2000, None)
        except GLib.Error as error:
            log.warning("could not make sure the last reports were sent: %s", error.message)
        self.hold_awake(False)
        # The sound is as it was before a Bluetooth mode: without this program there is no
        # dedicated mode to keep silent for.
        if self.mode != NORMAL and self.leave_gui:
            self.restore_audio()
        # BlueZ drops the application, the advertisement and the agent by itself when this
        # connection leaves the bus; only the exported objects are removed here.
        self.exporter.forget_everything()
        if self.mode_exporter is not None:
            self.mode_exporter.forget_everything()
            Gio.bus_unown_name(self.mode_name)
            self.mode_exporter, self.mode_name = None, 0


def main():
    global ADAPTER, KEYBOARD_REPORT_ID, MOUSE_REPORT_ID, REPORT_MAP
    parser = argparse.ArgumentParser(description="BLE HID keyboard and mouse on BlueZ with a mode key")
    parser.add_argument("--name", default="ThinkPad X230", help="name the host will show")
    parser.add_argument("--minutes", type=int, default=0,
                        help="stop by itself after this many minutes (0: until SIGTERM)")
    parser.add_argument("--keyboard", nargs="?", const=KEYBOARD_NODE, default=None, metavar="NODE",
                        help="forward the keys of this evdev node (default node: %s)" % KEYBOARD_NODE)
    parser.add_argument("--mouse", nargs="?", const=TRACKPOINT_NODE, default=None, metavar="NODE",
                        help="forward the TrackPoint and its buttons from this evdev node "
                             "(default node: %s)" % TRACKPOINT_NODE)
    parser.add_argument("--scroll-step", type=int, default=SCROLL_STEP, metavar="COUNTS",
                        help="TrackPoint counts per wheel notch while the middle button is held "
                             "(default %d)" % SCROLL_STEP)
    parser.add_argument("--plain-modifiers", action="store_true",
                        help="keep Ctrl, Alt and Super as they are instead of mapping them for the Mac")
    parser.add_argument("--keyboard-id", type=lambda text: int(text, 0), default=KEYBOARD_REPORT_ID,
                        metavar="ID", help="report id of the keyboard collection (default 0x01)")
    parser.add_argument("--mouse-id", type=lambda text: int(text, 0), default=MOUSE_REPORT_ID,
                        metavar="ID", help="report id of the mouse collection (default 0x08)")
    parser.add_argument("--debug", action="store_true",
                        help="diagnostic messages without input values")
    parser.add_argument("--mode-key", nargs="?", const=MODE_KEY_NODE, default=None, metavar="NODE",
                        help="the ThinkVantage key switches modes: a single press between the normal "
                             "device and the Bluetooth keyboard, a double press in Bluetooth keyboard "
                             "mode opens the pairing window (default node: %s)" % MODE_KEY_NODE)
    parser.add_argument("--start-mode", choices=("normal", "bluetooth"), default=None,
                        help="the mode at start (default: normal with --mode-key, bluetooth without)")
    parser.add_argument("--no-logout", action="store_true",
                        help="leave the desktop and the sound alone when entering a Bluetooth mode "
                             "(for tests from inside the desktop)")
    parser.add_argument("--console-tty", default=CONSOLE_TTY, metavar="TTY",
                        help="the VT of the desktop session that is logged out (default %s)" % CONSOLE_TTY)
    parser.add_argument("--status-tty", default=STATUS_TTY, metavar="TTY",
                        help="the VT of the status console that comes in front (default %s)" % STATUS_TTY)
    parser.add_argument("--adapter", default="hci0")
    parser.add_argument("--receiver", help="address of a previously bonded host")
    parser.add_argument("--dedicated", action="store_true", help="opt in to desktop logout and audio mute")
    args = parser.parse_args()
    if not re.fullmatch(r"hci[0-9]+", args.adapter):
        parser.error("invalid Bluetooth adapter")
    ADAPTER = "/org/bluez/" + args.adapter
    KEYBOARD_REPORT_ID, MOUSE_REPORT_ID = args.keyboard_id, args.mouse_id
    REPORT_MAP = report_map(KEYBOARD_REPORT_ID, MOUSE_REPORT_ID)
    logging.basicConfig(level=logging.DEBUG if args.debug else logging.INFO, format="%(asctime)s %(message)s",
                        datefmt="%H:%M:%S", stream=sys.stdout)

    # BlueZ knows an application by its unique connection name; a normal user may not own a
    # well-known name on the system bus anyway.
    bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
    keyboard = HogpKeyboard(bus, args.name, "", args.plain_modifiers, args.scroll_step)
    keyboard.leave_gui = args.dedicated and not args.no_logout
    keyboard.receiver_file = pathlib.Path(STATE_DIRECTORY) / ("receiver-" + args.adapter)
    if args.receiver:
        if not re.fullmatch(r"[0-9A-Fa-f]{2}(:[0-9A-Fa-f]{2}){5}", args.receiver):
            parser.error("invalid receiver")
        keyboard.receiver_file = None  # never overwrite a prior automatic choice
        keyboard.receiver = ADAPTER + "/dev_" + args.receiver.upper().replace(":", "_")
    elif keyboard.receiver_file.exists():
        saved = keyboard.receiver_file.read_text().strip()
        if not re.fullmatch(ADAPTER + r"/dev_[A-F0-9]{2}(_[A-F0-9]{2}){5}", saved):
            parser.error("invalid saved receiver")
        keyboard.receiver = saved
    keyboard.console_tty, keyboard.status_tty = args.console_tty, args.status_tty
    for node, what, handle in ((args.keyboard, "key presses", keyboard.key_event),
                               (args.mouse, "TrackPoint movement", keyboard.mouse_event)):
        if node:
            keyboard.input_nodes.append((node, what, handle))
    loop = GLib.MainLoop()
    exit_code = 0

    def stop(signum):
        log.info("signal %d: stopping", signum)
        loop.quit()
        return True

    def ready():
        keyboard.export_mode()
        if args.mode_key:
            if not keyboard.read_mode_key(args.mode_key):
                return
        mode = args.start_mode or ("normal" if args.mode_key else "bluetooth")
        keyboard.enter_mode(NORMAL if mode == "normal" else BLUETOOTH, "started")

    def failed(method, error):
        nonlocal exit_code
        exit_code = 1
        loop.quit()

    for sig in (signal.SIGINT, signal.SIGTERM):
        GLibUnix.signal_add(GLib.PRIORITY_DEFAULT, sig, stop, sig)
    if args.minutes:
        GLib.timeout_add_seconds(args.minutes * 60, stop, signal.SIGTERM)

    try:
        keyboard.start(ready, failed)
    except GLib.Error:
        sys.exit("BlueZ unavailable")
    try:
        loop.run()
    finally:
        keyboard.stop()
    sys.exit(exit_code)


if __name__ == "__main__":
    main()
