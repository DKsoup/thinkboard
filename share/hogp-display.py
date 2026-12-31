#!/usr/bin/env python3
"""ThinkBoard status console for the ThinkPad X230 in Bluetooth keyboard and mouse mode.

The optional console service runs on tty2 without a login shell. The screen shows
text widgets with the clock, the battery and its charging state, the Bluetooth devices and
whether they are connected, and the mode hogp-kbd.py is in, which it reads over the session bus
(name org.x230.Hogp). The battery comes from /sys/class/power_supply and the devices from BlueZ.

It takes no input at all. While a Bluetooth mode is on, the console keyboard of this VT is
switched off with KDSKBMODE K_OFF: the kernel then handles neither characters nor Ctrl+Alt+Fn
nor Ctrl+Alt+Del on this VT (drivers/tty/vt/keyboard.c: with VC_OFF only KT_SPEC handlers
would run, and fn_handler returns at once for all but SAK). The ThinkVantage key is not affected:
hogp-kbd.py reads it through its own evdev node. When the mode returns to normal, the keyboard
mode is restored and VT --back-vt is activated (default tty1, the login prompt). If hogp-kbd.py
leaves the session bus, the keyboard is restored and the screen says so, so Ctrl+Alt+Fn works.

This VT comes in front on hogp-kbd.py's signal RequestConsole, which precedes desktop
logout: logind lets a program switch VTs from a session on the seat, as this one is,
and asks for a password otherwise, so hogp-kbd.py cannot do it where it runs (a user service).

The console's 16 palette entries are replaced
while the program runs. From 07:00 until 19:00 the field is ivory and the ink is slate; from
19:00 until 07:00 the field is dark and the ink is ivory. Crail orange stays the accent. The
palette the VT had is put back when the program ends. In Chinese mode tty2 temporarily uses
spare glyphs for Chinese text, keeping its original cell size, colours and symbols.

    hogp-display [--back-vt 1] [--seconds 0] [--no-kbd-off]
"""
import argparse
import calendar
import curses
import fcntl
import json
import locale
import logging
import os
import runpy
import signal
import sys
import tempfile
import time
import unicodedata
from pathlib import Path

import gi
gi.require_version("GLib", "2.0")
gi.require_version("Gio", "2.0")
gi.require_version("GLibUnix", "2.0")
from gi.repository import Gio, GLib, GLibUnix

# Resolve siblings explicitly because the service runs Python in isolated mode.
HERE = Path(__file__).resolve().parent
CHINESE = runpy.run_path(str(HERE / "ui_text.py"))["CHINESE"]
DAYS_ZH = "一二三四五六日"

HOGP = "org.x230.Hogp"
HOGP_PATH = "/org/x230/hogp"
HOGP_IFACE = "org.x230.Hogp"
XML_MODE = """<node><interface name="org.x230.Hogp">
  <property name="Mode" type="s" access="read"/>
  <property name="Adapter" type="s" access="read"/>
  <property name="PairingUntil" type="d" access="read"/>
  <property name="Name" type="s" access="read"/>
  <signal name="RequestConsole"/>
</interface></node>"""
# The mode names of hogp-kbd.py; a Bluetooth mode is everything but "normal".
NORMAL = "normal"
PAIRING = "pairing"
LOST = "lost"                    # hogp-kbd.py is not on the bus

# Console ioctls (linux/kd.h and linux/vt.h); Python's termios has none of these.
KDGKBMODE, KDSKBMODE = 0x4B44, 0x4B45
K_OFF = 0x04                     # keyboard off (linux/kd.h): the kernel handles no key of this VT
GIO_CMAP, PIO_CMAP = 0x4B70, 0x4B71   # 16 colours, one byte a channel; fbcon repeats the byte into 16 bits
VT_ACTIVATE = 0x5606
VT_GETSTATE = 0x5603             # which VT is in front (struct vt_stat: active, signal, state)
POWER_SUPPLY = "/sys/class/power_supply"
BLUEZ = "org.bluez"
DEV_IFACE, ADAPTER_IFACE = "org.bluez.Device1", "org.bluez.Adapter1"
PROPS_IFACE = "org.freedesktop.DBus.Properties"
OBJECT_MANAGER = "org.freedesktop.DBus.ObjectManager"
LOGIND, LOGIND_PATH = "org.freedesktop.login1", "/org/freedesktop/login1"
LOGIND_MANAGER, LOGIND_SESSION = "org.freedesktop.login1.Manager", "org.freedesktop.login1.Session"
# Display colours by palette entry: the field, then dark terracotta, olive, kraft and slate blue
# for states; Crail orange at 6 is the accent; 7 is the default ink, 8 the muted second line and
# 15 the light rule, which is why the terminal entry with 16 colours is used.
PALETTE_LIGHT = ["F0EEE6", "C15F3C", "6A8A4F", "A9713A", "4F7CAC", "9A5B8F", "D97757", "141413",
                 "6F6A61", "B5492A", "7FA65A", "D4A27F", "6A9BCC", "B07AA8", "5FA8B8", "DAD5CA"]
PALETTE_DARK = ["1C1B19", "E07A5F", "8FBC6A", "D4A574", "7BA3D0", "C58BB8", "D97757", "F0EEE6",
                "A39E94", "E08A6A", "A3C97A", "E0B898", "8FB8DC", "C9A0C4", "8EC4D0", "3A3834"]
# Dark from 19:00 inclusive until 07:00. The accent (entry 6) is the same in both.
DARK_HOUR, LIGHT_HOUR = 19, 7


def night(wall):
    """Whether this local time uses the dark palette."""
    return wall.tm_hour >= DARK_HOUR or wall.tm_hour < LIGHT_HOUR


def palette_for(wall):
    """The 16 colours for this local time. Kept so a reader can see the two looks. The screen
    does not load one and then the other: both live in PALETTE at once. The switch rebinds
    curses pairs and repaints cells. Loading a new palette at 07:00 or 19:00 makes the console
    repaint, and the clock's block characters come out shifted."""
    return PALETTE_DARK if night(wall) else PALETTE_LIGHT


# One hardware palette for the whole run. 0 is the light field and also the dark ink.
# 1 is the dark field. The rest are the ink, accent and states of each look.
PALETTE = ["F0EEE6", "1C1B19", "141413", "D97757", "6F6A61", "A39E94", "DAD5CA", "3A3834",
           "6A8A4F", "8FBC6A", "A9713A", "D4A574", "C15F3C", "E07A5F", "4F7CAC", "9A5B8F"]
INK, MUTED, ACCENT, OK, WARN, ALERT, RULE, FIELD = range(1, 9)


def theme_pairs(dark):
    """Curses pair -> (foreground index, background index) in PALETTE."""
    field = 1 if dark else 0
    return {INK: (0 if dark else 2, field), MUTED: (5 if dark else 4, field),
            ACCENT: (3, field), OK: (9 if dark else 8, field), WARN: (11 if dark else 10, field),
            ALERT: (13 if dark else 12, field), RULE: (7 if dark else 6, field),
            FIELD: (field, field)}
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September",
          "October", "November", "December")

log = logging.getLogger("display")


class ConsoleState:
    """Per-login snapshot for tty2. Only restore values our last process installed."""

    def __init__(self, path):
        self.path = path
        self.data = {}
        try:
            if path.is_file() and not path.is_symlink() and path.stat().st_size < 100000:
                data = json.loads(path.read_text())
                if isinstance(data, dict):
                    self.data = data
        except (OSError, ValueError):
            log.warning("cannot read previous panel state")

    def save(self, **changes):
        data = dict(self.data, **changes)
        with tempfile.NamedTemporaryFile("w", dir=self.path.parent, delete=False) as stream:
            try:
                json.dump(data, stream)
                stream.flush()
                os.replace(stream.name, self.path)
            finally:
                Path(stream.name).unlink(missing_ok=True)
        self.data = data

    def resume(self, console):
        # K_OFF must never become the baseline after a service crash.
        mode = self.data.get("keyboard")
        if console.original == K_OFF and type(mode) is int and mode in range(K_OFF):
            console.original = mode
            console.off = True
            console.keyboard(False)
        if self.data.get("font"):
            module = runpy.run_path(str(HERE / "vt_font.py"))
            module["recover_font"](console.fd, self)


class Console:
    """The VT the program runs on: its keyboard mode and which VT is in front."""

    def __init__(self, fd, back_vt, allow_off=True):
        self.fd = fd
        self.back_vt = back_vt
        self.original = None           # the keyboard mode found at start
        self.off = False
        self.number = None             # this VT's number, for whether it is in front
        self.snapshot = None
        self.saved_palette = None      # the VT's palette, once this program has replaced it
        try:
            name = os.ttyname(fd)
            self.number = int(name[8:]) if name.startswith("/dev/tty") else None
        except (OSError, ValueError):
            pass
        if not allow_off:
            return
        word = bytearray(4)
        try:
            fcntl.ioctl(fd, KDGKBMODE, word, True)
        except OSError as error:
            # Not a console VT (a pty in a test, for instance): the keys are simply discarded.
            log.info("no console keyboard mode on fd %d: %s", fd, error.strerror)
            return
        self.original = int.from_bytes(word, "little")
        log.info("console keyboard mode 0x%02x on fd %d", self.original, fd)

    def palette(self, colours=None, force=False):
        """Replaces the palette of this VT with the 16 "#rrggbb" colours, or with what the VT had
        when there are none; whether it is done. The palette is this VT's alone and comes back
        when the program ends, so the login prompt after it looks as before."""
        if self.original is None:
            return False
        if self.saved_palette is None:
            saved = bytearray(48)
            try:
                fcntl.ioctl(self.fd, GIO_CMAP, saved, True)
            except OSError as error:
                log.info("no console palette on fd %d: %s", self.fd, error.strerror)
                return False
            self.saved_palette = bytes(saved)
            if self.snapshot and colours is not None:
                previous = self.snapshot.data
                applied = bytes(int(c[i:i + 2], 16) for c in colours for i in (0, 2, 4))
                try:
                    original = bytes.fromhex(previous.get("palette", ""))
                    if len(original) == 48 and saved.hex() == previous.get("applied"):
                        self.saved_palette = original
                    self.snapshot.save(palette=self.saved_palette.hex(), applied=applied.hex(),
                                       keyboard=self.original)
                except (OSError, ValueError, TypeError):
                    log.warning("cannot save console state")
                    self.saved_palette = None
                    return False
            log.info("the VT's palette is kept for when the program ends")
        if colours is None:
            wanted = self.saved_palette
        else:
            # A VGA DAC took 6 bits, and shifting made every colour about a quarter as bright on
            # this panel: fbcon uses the byte as the high half of a 16-bit channel.
            wanted = bytes(int(colour[index:index + 2], 16) for colour in colours for index in (0, 2, 4))
        changed = wanted != getattr(self, "applied", None)
        if not changed and not force:
            return False
        try:
            fcntl.ioctl(self.fd, PIO_CMAP, wanted, True)
        except OSError as error:
            log.warning("cannot set the palette of this VT: %s", error.strerror)
            return False
        self.applied = wanted
        return changed

    def keyboard(self, off):
        """K_OFF while a Bluetooth mode is on, the saved mode otherwise; only on a change."""
        if off and self.snapshot and self.snapshot.data.get("keyboard") != self.original:
            try:
                self.snapshot.save(keyboard=self.original)
            except OSError:
                log.warning("cannot save console keyboard mode")
                return
        if self.original is None or off == self.off:
            return
        try:
            fcntl.ioctl(self.fd, KDSKBMODE, K_OFF if off else self.original)
        except OSError as error:
            log.warning("cannot switch the console keyboard %s: %s", "off" if off else "on",
                        error.strerror)
            return
        self.off = off
        log.info("console keyboard %s", "off: no key is handled on this VT" if off else "on again")

    def activate(self, vt):
        """Puts another VT in front; allowed for whoever owns the current one."""
        try:
            fcntl.ioctl(self.fd, VT_ACTIVATE, vt)
        except OSError as error:
            log.warning("cannot switch to VT %d: %s", vt, error.strerror)
            return
        log.info("VT %d in front", vt)

    def visible(self):
        """Whether this VT is the one in front (always so where it cannot be told)."""
        if self.original is None:
            return True
        state = bytearray(6)                      # struct vt_stat
        try:
            fcntl.ioctl(self.fd, VT_GETSTATE, state, True)
            return int.from_bytes(state[:2], "little") == self.number
        except (OSError, TypeError):
            return True


class Status:
    """What the widgets show: the mode from hogp-kbd.py, the Bluetooth devices."""

    def __init__(self, system_bus=None, session_bus=None):
        self.mode = LOST if session_bus is not None else NORMAL
        self.pairing_until = 0.0
        self.name = "ThinkPad X230"
        self.devices = {}              # object path -> {alias, address, connected}
        self.discoverable = False
        self.bluetooth = None          # "on" / "off" / None until BlueZ has answered
        self.dirty = True
        self.checked = 0.0
        self.adapter = "/org/bluez/hci0"
        self.surface = Surface()
        self.system_bus = system_bus
        if system_bus is not None:
            system_bus.signal_subscribe(BLUEZ, OBJECT_MANAGER, "InterfacesAdded", None, None,
                                        Gio.DBusSignalFlags.NONE, self.bluetooth_changed)
            system_bus.signal_subscribe(BLUEZ, OBJECT_MANAGER, "InterfacesRemoved", None, None,
                                        Gio.DBusSignalFlags.NONE, self.bluetooth_changed)
            for iface in (DEV_IFACE, ADAPTER_IFACE):
                system_bus.signal_subscribe(BLUEZ, PROPS_IFACE, "PropertiesChanged", None, iface,
                                            Gio.DBusSignalFlags.NONE, self.bluetooth_changed)
        if session_bus is not None:
            session_bus.signal_subscribe(HOGP, PROPS_IFACE, "PropertiesChanged", HOGP_PATH, HOGP_IFACE,
                                         Gio.DBusSignalFlags.NONE, self.mode_changed)
            session_bus.signal_subscribe(HOGP, HOGP_IFACE, "Stir", HOGP_PATH, None,
                                         Gio.DBusSignalFlags.NONE, self.stirred)
            Gio.bus_watch_name(Gio.BusType.SESSION, HOGP, Gio.BusNameWatcherFlags.NONE,
                               self.daemon_appeared, self.daemon_vanished)

    def daemon_appeared(self, conn, name, owner):
        try:
            reply = conn.call_sync(name, HOGP_PATH, PROPS_IFACE, "GetAll", GLib.Variant("(s)", (HOGP_IFACE,)),
                                   None, Gio.DBusCallFlags.NONE, 2000, None)
        except GLib.Error as error:
            log.warning("cannot read the mode of %s: %s", name, error.message)
            return
        props = reply.unpack()[0]
        self.adapter = props.get("Adapter", "/org/bluez/hci0")
        self.take_mode(props.get("Mode", NORMAL), props.get("PairingUntil", 0.0), props.get("Name", self.name))

    def daemon_vanished(self, conn, name):
        log.warning("%s is not on the session bus any more", name)
        self.take_mode(LOST, 0.0, self.name)

    def stirred(self, conn, sender, path, iface, signal, params):
        dx, dy, taps = params.unpack()
        self.surface.stir(dx, dy, taps, time.time())

    def mode_changed(self, conn, sender, path, iface, signal, params):
        _, changed, _ = params.unpack()
        if "Mode" in changed or "PairingUntil" in changed or "Name" in changed:
            self.take_mode(changed.get("Mode", self.mode), changed.get("PairingUntil", self.pairing_until),
                           changed.get("Name", self.name))

    def take_mode(self, mode, pairing_until, name):
        old, self.mode, self.pairing_until, self.name = self.mode, mode, pairing_until, name
        self.dirty = True
        if mode != old:
            log.info("mode: %s -> %s", old, mode)

    @property
    def on(self):
        """A Bluetooth mode is on: the keys of this console are not for the ThinkPad."""
        return self.mode not in (NORMAL, LOST)

    def bluetooth_changed(self, *unused):
        self.dirty = True

    def refresh(self, now, interval=2.0):
        """Asks BlueZ for the devices when something changed or every interval seconds."""
        if self.system_bus is None:
            self.dirty = False
            return
        if not self.dirty and 0 <= now - self.checked < interval:
            return
        self.checked = now
        self.dirty = False
        try:
            reply = self.system_bus.call_sync(BLUEZ, "/", OBJECT_MANAGER, "GetManagedObjects", None,
                                              None, Gio.DBusCallFlags.NONE, 2000, None)
            objects = reply.unpack()[0]
        except GLib.Error as error:
            if self.bluetooth != "off":
                log.warning("BlueZ does not answer: %s", error.message)
            self.bluetooth, self.devices, self.discoverable = "off", {}, False
            return
        adapter = objects.get(self.adapter, {}).get(ADAPTER_IFACE, {})
        powered = bool(adapter.get("Powered"))
        self.bluetooth = "on" if powered else "off"
        self.discoverable = powered and bool(adapter.get("Discoverable"))
        self.devices = {}
        for path, interfaces in objects.items():
            if not path.startswith(self.adapter + "/"):
                continue
            props = interfaces.get(DEV_IFACE)
            if props is not None:
                self.devices[path] = {"alias": props.get("Alias") or props.get("Address", path.rsplit("/", 1)[-1]),
                                      "address": props.get("Address", ""),
                                      "connected": bool(props.get("Connected", False))}

    def hosts(self):
        """The devices with the connected ones first, then by name."""
        return sorted(self.devices.values(), key=lambda device: (not device["connected"], device["alias"]))


def read_number(path):
    try:
        with open(path) as handle:
            return int(handle.read())
    except (OSError, ValueError):
        return None


def read_supply():
    """The battery and the external power as the kernel sees them in /sys/class/power_supply:
    capacity in percent, status, watts being drawn (0 when it does not report any), energy in
    watt hours, and whether external power is connected; None without a battery."""
    supply = None
    external = False
    try:
        names = sorted(os.listdir(POWER_SUPPLY))
    except OSError:
        names = []
    for name in names:
        base = os.path.join(POWER_SUPPLY, name)
        if read_number(os.path.join(base, "online")):
            external = True
        capacity = read_number(os.path.join(base, "capacity"))
        if capacity is None:
            continue
        try:
            with open(os.path.join(base, "status")) as handle:
                status = handle.read().strip()
        except OSError:
            status = ""
        power = read_number(os.path.join(base, "power_now"))
        if power is None:
            # Batteries that report current and voltage instead of power: watts = volts * amps.
            current, voltage = read_number(os.path.join(base, "current_now")), read_number(os.path.join(base, "voltage_now"))
            power = current * voltage // 1e6 if current is not None and voltage is not None else None
        supply = {"capacity": capacity, "status": status, "power": (power or 0) / 1e6,
                  "energy": (read_number(os.path.join(base, "energy_now")) or 0) / 1e6,
                  "external": external}
    return supply


def power_line(supply):
    """One line for the power widget: where the power comes from and what the battery does."""
    if supply is None:
        return "未检测到电池" if CHINESE else "no battery found"
    if CHINESE:
        status = {"charging": "充电中", "discharging": "放电中", "full": "已充满",
                  "not charging": "未充电"}.get(supply["status"].lower(), "状态未知")
        return ("外接电源" if supply["external"] else "电池供电") + "  " + status
    return "%s, %s" % ("AC power" if supply["external"] else "battery", supply["status"].lower() or "status unknown")


# Digits three pixels wide and five tall, for the clock. A console cell is twice as tall as wide
# (16x32 with ter-132), so a pixel is two cells wide and thus square; WIDE is the stride of a
# character on the screen.
DIGITS = {"0": ("███", "█ █", "█ █", "█ █", "███"), "1": (" █ ", "██ ", " █ ", " █ ", "███"),
          "2": ("███", "  █", "███", "█  ", "███"), "3": ("███", "  █", "███", "  █", "███"),
          "4": ("█ █", "█ █", "███", "  █", "  █"), "5": ("███", "█  ", "███", "  █", "███"),
          "6": ("███", "█  ", "███", "█ █", "███"), "7": ("███", "  █", "  █", "  █", "  █"),
          "8": ("███", "█ █", "███", "█ █", "███"), "9": ("███", "█ █", "███", "  █", "███"),
          ":": ("   ", " █ ", "   ", " █ ", "   "), " ": ("   ",) * 5}
WIDE = 8


def big(character):
    """One character of DIGITS as five rows of six cells, the first row the top one."""
    return ["".join("██" if pixel == "█" else "  " for pixel in row)
            for row in DIGITS.get(character, DIGITS[" "])]


def month_block(wall):
    """This month, Monday first, as lines of 20 cells. A line's second value is where today's
    two digits start, or None."""
    weeks = calendar.Calendar(calendar.MONDAY).monthdayscalendar(wall.tm_year, wall.tm_mon)
    month = "%d月" % wall.tm_mon if CHINESE else MONTHS[wall.tm_mon - 1]
    rows = [(month, None), (" ".join(DAYS_ZH) if CHINESE else "Mo Tu We Th Fr Sa Su", None)]
    for week in weeks:
        parts, mark = [], None
        for index, day in enumerate(week):
            parts.append("  " if day == 0 else "%2d" % day)
            if day == wall.tm_mday:
                mark = index * 3
        rows.append((" ".join(parts), mark))
    return rows


def paint_month(canvas, wall, x, y, bottom):
    """The month on the right, above the hints. Today is the accent; the rest is muted."""
    for index, (text, mark) in enumerate(month_block(wall)):
        if y + index >= bottom:
            return
        canvas.put(y + index, x, text, MUTED)
        if mark is not None:
            canvas.put(y + index, x + mark, text[mark:mark + 2], ACCENT)


class Surface:
    """A flat current under the widgets, pushed by the TrackPoint and the keys.

    While you keep using them the phase keeps advancing, so the picture does not settle on
    the first bands. Two slopes and a drifting speckle keep the shape from repeating, and
    each ring is born with its own speed. The field takes the whole phase and the text
    about two fifths of it. A handful of numbers, no grid, and nothing is drawn once it
    has settled."""

    def __init__(self):
        self.energy = 0.0
        self.phase = 0.0
        self.fx = self.fy = 0.0         # which way the current was last pushed
        self.cx, self.cy = 40.0, 12.0   # where the next ring starts
        self.dropped = (40.0, 12.0)
        self.seed = 1
        self.ripples = []               # (x, y, when, speed, bend), each lives out its own age
        self.rows, self.columns = 24, 85

    def stir(self, dx, dy, taps, now):
        self.energy = min(1.0, self.energy + 0.55)
        self.cx = (self.cx + dx * 0.18) % self.columns
        self.cy = min(self.rows - 1, max(0.0, self.cy + dy * 0.09))
        self.fx = self.fx * 0.65 + dx
        self.fy = self.fy * 0.65 + dy
        moved = abs(self.cx - self.dropped[0]) + abs(self.cy - self.dropped[1])
        drops = (1 if taps else 0) + (1 if moved > 3.5 else 0)
        for _ in range(drops):
            self.seed = (self.seed * 1103515245 + 12345) & 0x7fffffff
            speed = 3.5 + (self.seed % 70) / 10.0
            bend = ((self.seed >> 8) % 9) - 4
            self.ripples.append((self.cx, self.cy, now, speed, bend))
            self.dropped = (self.cx, self.cy)
        del self.ripples[:-8]

    def step(self, now):
        # The phase is what keeps the picture changing for as long as the current lasts.
        self.phase += self.energy * 0.9
        self.energy *= 0.92
        self.ripples = [item for item in self.ripples if now - item[2] < 3.2]

    def alive(self):
        return self.energy > 0.06 or bool(self.ripples)

    def dress(self, canvas, now):
        """Shade empty cells on the field's crest, and recolour text on its own, slower crest.
        Where only the field is up, ink recedes; where the text's wave is up, it takes the accent."""
        if not self.alive():
            return
        for y, row in enumerate(canvas.cells):
            for x, (ch, colour) in enumerate(row):
                if not ch or (y, x) in canvas.keep or ch in "─█":
                    continue
                ground = _wave(x, y, self.phase, self.energy, self.fx, self.fy, self.ripples, now, 1.0)
                if ch == " ":
                    if ground >= 2.3:
                        row[x] = ("░", MUTED)
                    elif ground >= 1.15:
                        row[x] = ("·", RULE)
                    continue
                front = _wave(x, y, self.phase, self.energy, self.fx, self.fy, self.ripples, now, 0.4)
                if front >= 1.5:
                    row[x] = (ch, ACCENT)
                elif ground >= 2.2 and colour in (0, INK):
                    row[x] = (ch, MUTED)


def _fold(value):
    """A triangle, 0 at the trough and 1 at the crest, period 2. No trigonometry."""
    wrapped = value % 2.0
    return wrapped if wrapped < 1.0 else 2.0 - wrapped


def _grain(x, y, tick):
    """A speckle in 0..1 that does not line up with the bands. Integer arithmetic only."""
    mixed = (int(x) * 374761393 + int(y) * 668265263 + int(tick) * 1442695041) & 0x7fffffff
    mixed = (mixed ^ (mixed >> 13)) * 1274126177 & 0x7fffffff
    return (mixed % 1000) / 1000.0


def _wave(x, y, phase, energy, fx, fy, ripples, now, follow):
    """How high the current is at one cell. follow is 1 for the field and 0.4 for text, so the
    two crests, and their speckles, do not travel together."""
    travelled = phase * follow
    slope = (0.55 * _fold(x * 0.16 + y * 0.11 + travelled)
             + 0.45 * _fold(x * 0.07 - y * 0.21 + travelled * 0.61 + fx * 0.002 + fy * 0.002))
    level = (slope - 0.55) * 5.5 * energy if slope > 0.55 else 0.0
    if slope > 0.48 and _grain(x, y, travelled * 2.0 + follow * 9.0) > 0.74:
        level += 0.9 * energy
    sx = x - travelled * 1.6
    sy = y - travelled * 0.45
    for item in ripples:
        rx, ry, born = item[0], item[1], item[2]
        speed = item[3] if len(item) > 3 else 6.0
        bend = item[4] if len(item) > 4 else 0.0
        age = now - born
        if not 0.0 <= age <= 3.2:
            continue
        dx, dy = sx - rx, sy - ry
        dist = abs(dx) * (0.8 + 0.08 * bend) + abs(dy) * (1.15 - 0.06 * bend) + abs(dx + dy) * 0.22
        band = abs(dist - age * speed)
        if band <= 1.6:
            level += (1.6 - band) * (1.0 - age / 3.2)
    return level


def clock_face(wall, seconds=False):
    """The time. The colon in the middle is on for one second and off for the next, and a
    space keeps the digits where they are while it is off."""
    text = time.strftime("%H:%M:%S" if seconds else "%H:%M", wall)
    return text if wall.tm_sec % 2 == 0 else text.replace(":", " ")


def console_name(name, width):
    """What this console font can draw of a Bluetooth name. Anything outside ASCII, such as
    the character in 'Office的Mac mini', becomes a space, so the following columns stay put."""
    kept = []
    for ch in name or "":
        if 32 <= ord(ch) <= 126:
            kept.append(ch)
        elif kept and kept[-1] != " ":
            kept.append(" ")
    text = " ".join("".join(kept).split()) or ("设备" if CHINESE else "device")
    return text[:width]


def date_line(wall, short=False):
    if CHINESE:
        fmt = "%04d-%02d-%02d 周%s" if short else "%d年%d月%d日 星期%s"
        return fmt % (wall.tm_year, wall.tm_mon, wall.tm_mday, DAYS_ZH[wall.tm_wday])
    if short:
        return "%04d-%02d-%02d %s" % (wall.tm_year, wall.tm_mon, wall.tm_mday, WEEKDAYS[wall.tm_wday][:3])
    return "%s %d %s %d" % (WEEKDAYS[wall.tm_wday], wall.tm_mday, MONTHS[wall.tm_mon - 1], wall.tm_year)


def columns(text):
    """Count the cells occupied by labels, including both halves of wide glyphs."""
    return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in text)


class Canvas:
    """The screen as a grid of (character, colour) before curses draws it."""

    def __init__(self, height, width):
        self.height, self.width = height, width
        self.cells = [[(" ", 0)] * width for _ in range(height)]
        self.keep = set()          # cells the current must not rewrite, such as the clock

    def put(self, y, x, text, colour=0):
        if not 0 <= y < self.height:
            return
        row = self.cells[y]
        for ch in text:
            size = 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
            if x >= self.width:
                break
            if 0 <= x and x + size <= self.width:
                # An empty string reserves the second cell, including during ripples.
                if x and row[x][0] == "":
                    row[x - 1] = (" ", 0)
                if x + size < self.width and row[x + size][0] == "":
                    row[x + size] = (" ", 0)
                row[x] = (ch, colour)
                if size == 2:
                    row[x + 1] = ("", colour)
            x += size

    def hold(self, y, x, count):
        """These cells stay as drawn. The current treats a space as empty background."""
        if not 0 <= y < self.height:
            return
        for index in range(count):
            if 0 <= x + index < self.width:
                self.keep.add((y, x + index))

    def blit(self, screen, glyphs=None):
        for y, row in enumerate(self.cells):
            for x, (ch, colour) in enumerate(row):
                if not ch:
                    continue
                try:
                    screen.addstr(y, x, glyphs.get(ch, ch) if glyphs else ch, curses.color_pair(FIELD if colour == 0 else colour))
                except curses.error:
                    pass                 # the last cell of the last line cannot be written


def title_of(status):
    """The heading and its colour: the accent while the keyboard serves a host or pairs, muted
    while it is off, the alert when nothing runs that could switch it."""
    if status.mode == LOST:
        return ("hogp-kbd.py 未运行" if CHINESE else "HOGP-KBD.PY IS NOT RUNNING"), ALERT
    if status.mode == PAIRING:
        return ("配对模式" if CHINESE else "PAIRING MODE"), ACCENT
    if status.on:
        return ("蓝牙键盘模式" if CHINESE else "BLUETOOTH KEYBOARD MODE"), ACCENT
    return ("蓝牙键盘已关闭" if CHINESE else "BLUETOOTH KEYBOARD OFF"), MUTED


def hints_of(status, now):
    """The lines at the bottom: what the ThinkVantage key does now (each fits in 78 columns)."""
    if status.mode == LOST:
        if CHINESE:
            return ["当前无法切换模式。按 Ctrl+Alt+F1 返回登录界面。",
                    "运行 systemctl --user start thinkboard 恢复模式切换。"]
        return ["No key switches the mode now; Ctrl+Alt+F1 goes to the login prompt.",
                "Run systemctl --user start thinkboard to enable the mode key."]
    if status.mode == PAIRING:
        left = max(0, int(status.pairing_until - now))
        if CHINESE:
            return ['请在 %d:%02d 内用新设备配对 "%s"。单按可结束配对。'
                    % (left // 60, left % 60, status.name)]
        return ["Pair \"%s\" on the new device within %d:%02d; a single press ends the window."
                % (status.name, left // 60, left % 60)]
    if status.on:
        if CHINESE:
            return ["键盘和小红点控制已连接的主机，本机不接收输入。",
                    "单按 ThinkVantage 键返回正常模式，双击配对。"]
        return ["Keyboard and TrackPoint serve the connected host; this console takes no key.",
                "ThinkVantage key: single press = normal device again, double press = pairing."]
    if CHINESE:
        return ["单按 ThinkVantage 键开启蓝牙键盘。"]
    return ["A single press of the ThinkVantage key starts the Bluetooth keyboard."]


def supply_colour(supply):
    """The colour of the power widget: the alert without a battery or nearly empty, olive on
    external power, kraft on the battery."""
    if supply is None or supply["capacity"] <= 15:
        return ALERT
    return OK if supply["external"] else WARN


def render(status, now, height, width, supply, surface=None):
    """The widgets on a canvas: a field of ivory with everything on one left
    margin, the heading with the orange mark, the clock big with square pixels and the power
    beside it, light rules between the parts, muted labels and the ink for what matters. With
    less room there is one line each."""
    canvas = Canvas(height, width)
    wall = time.localtime(now)
    clock = clock_face(wall)
    date = date_line(wall)
    hosts = status.hosts()
    hints = hints_of(status, now)
    title, colour = title_of(status)
    tint = supply_colour(supply)
    percent = "%d%%" % supply["capacity"] if supply else "--"
    battery = "电池" if CHINESE else "Battery"
    states = ("未连接", "已连接") if CHINESE else ("not connected", "connected")

    if width < 80 or height < 20:
        canvas.put(0, 0, clock_face(wall, seconds=True), ACCENT)
        canvas.put(0, 10, date_line(wall, short=True), MUTED)
        canvas.put(1, 0, "*", ACCENT)
        canvas.put(1, 2, title, colour)
        line = "电池 %s  %s" if CHINESE else "Battery %s, %s"
        canvas.put(2, 0, line % (percent, power_line(supply)), tint)
        row = 3
        for device in hosts[:max(0, height - len(hints) - 4)]:
            connected = device["connected"]
            canvas.put(row, 0, "•" if connected else "·", ACCENT if connected else MUTED)
            name = console_name(device["alias"], 20)
            label = name + " " * (21 - columns(name)) + states[bool(connected)]
            canvas.put(row, 2, label, INK if connected else MUTED)
            row += 1
        for line in hints:
            canvas.put(height - len(hints) + hints.index(line), 0, line, MUTED)
        return canvas

    margin = 3
    canvas.put(1, margin, "*", ACCENT)
    canvas.put(1, margin + 2, title, colour)
    canvas.put(1, width - margin - columns(status.name), status.name, MUTED)
    for index, character in enumerate(clock):
        origin = margin + index * WIDE
        ink = ACCENT if character == ":" else INK
        for row, part in enumerate(big(character)):
            # Centre the six-cell glyph in the eight-cell stride. Left-aligned, the colon's
            # two dots sat closer to the hours than to the minutes.
            canvas.put(3 + row, origin + (WIDE - len(part)) // 2, part, ink)
    # The row above the digits too: specks there read as part of the type.
    canvas.hold(2, margin - 1, len(clock) * WIDE + 2)
    for row in range(5):
        canvas.hold(3 + row, margin - 1, len(clock) * WIDE + 2)
    canvas.put(8, margin, date, MUTED)
    power = width - margin - 38                # the power widget: 38 cells beside the clock
    canvas.put(3, power, "电源" if CHINESE else "POWER", MUTED)
    canvas.put(4, power, battery, MUTED)
    canvas.put(4, power + 9, percent, tint)
    filled = max(0, min(38, round(supply["capacity"] * 38 / 100))) if supply else 0
    canvas.put(5, power, "█" * filled, tint)
    canvas.put(5, power + filled, "░" * (38 - filled), RULE)
    canvas.put(6, power, power_line(supply), MUTED if supply else ALERT)
    if supply and supply["status"].lower() == "discharging" and supply["power"] > 0:
        minutes = int(supply["energy"] * 60 / supply["power"])
        remaining = "剩余 %d:%02d  功耗 %.1f W" if CHINESE else "Time left %d:%02d at %.1f W"
        canvas.put(7, power, remaining % (divmod(minutes, 60) + (supply["power"],)), WARN)
    canvas.put(10, margin, "─" * (width - 2 * margin), RULE)
    count = sum(1 for device in hosts if device["connected"])
    if CHINESE:
        adapter = {"on": "开", "off": "关", None: "未知"}[status.bluetooth]
        summary = "蓝牙%s%s  已知 %d  已连接 %d" % (
            adapter, " 可发现" if status.discoverable else "", len(hosts), count)
    else:
        adapter = {"on": "on", "off": "off", None: "unknown"}[status.bluetooth]
        summary = "adapter %s%s, %d known, %d connected" % (
            adapter, ", discoverable" if status.discoverable else "", len(hosts), count)
    # Two columns under the rule. The calendar used to start on the same rows as the
    # devices and read as one line; a bar keeps the list on the left and the month on the right.
    calendar_x = width - margin - 20
    bar = calendar_x - 2
    rule = height - 3 - len(hints)             # above the hints, with a free row in between
    canvas.put(11, margin, "设备" if CHINESE else "DEVICES", MUTED)
    if margin + 9 + columns(summary) < bar:
        canvas.put(11, margin + 9, summary, MUTED)
    row = 12
    for device in hosts[:max(0, rule - row)]:
        connected = device["connected"]
        state = states[bool(connected)]
        canvas.put(row, margin, "•" if connected else "·", ACCENT if connected else MUTED)
        canvas.put(row, margin + 2, console_name(device["alias"], 18), INK)
        address_at = margin + 21
        if address_at + 18 + columns(state) < bar:
            canvas.put(row, address_at, device["address"][:17], MUTED)
        canvas.put(row, bar - columns(state) - 1, state, OK if connected else MUTED)
        row += 1
    if not hosts:
        canvas.put(row, margin + 2, "暂无设备" if CHINESE else "none known", MUTED)
    paint_month(canvas, wall, calendar_x, 11, rule)
    for y in range(11, rule):
        canvas.put(y, bar, "│", RULE)
    canvas.put(rule, margin, "─" * (width - 2 * margin), RULE)
    for index, line in enumerate(hints):
        canvas.put(rule + 2 + index, margin, line, MUTED)
    if surface is not None:
        surface.rows, surface.columns = height, width
        surface.dress(canvas, now)
    return canvas


def sixteen_colours():
    """Whether the terminal has all 16 palette entries, as the terminfo entry in use says."""
    curses.start_color()
    try:
        curses.color_content(15)
        return True
    except (curses.error, ValueError):
        return False


def curses_colours(dark):
    """Bind each pair to this look. The hardware palette is not touched: both looks are
    already in it, so a switch cannot make the console repaint the clock."""
    curses.start_color()
    for role, (foreground, background) in theme_pairs(dark).items():
        try:
            curses.init_pair(role, foreground, background)
        except (curses.error, ValueError):
            pass


class Theme:
    """Track the look actually painted on the visible VT."""

    def __init__(self):
        self.dark = None

    def prepare(self, screen, dark, force=False):
        if self.dark == dark and not force:
            return False
        # Changing the RGB values behind a pair does not invalidate all spaces
        # in ncurses' physical screen cache. Bind the background *before* the
        # erase, so even terminal clear-to-end operations use the new field.
        background = 0
        if curses.has_colors():
            curses_colours(dark)
            background = curses.color_pair(FIELD)
        screen.bkgdset(" ", background)
        screen.clear()  # full repaint on the next refresh, no empty intermediate frame
        self.dark = dark
        return True


def main():
    parser = argparse.ArgumentParser(description="ThinkBoard status console for the ThinkPad X230")
    parser.add_argument("--back-vt", type=int, default=1,
                        help="the VT to put in front when the mode returns to normal (default 1)")
    parser.add_argument("--seconds", type=int, default=0,
                        help="leave after this many seconds (0: until a signal; for tests)")
    parser.add_argument("--no-kbd-off", action="store_true",
                        help="never switch the console keyboard off (for tests on a VT that is in use)")
    parser.add_argument("--log", default=None, metavar="FILE",
                        help="where to log (default $XDG_STATE_HOME/thinkboard/display.log; '-' is stderr)")
    args = parser.parse_args()
    state = os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state")
    log_path = args.log or os.path.join(state, "thinkboard", "display.log")
    if log_path != "-":
        os.makedirs(os.path.dirname(log_path), exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S",
                        stream=sys.stderr if log_path == "-" else open(log_path, "a", encoding="utf-8"))
    try:
        locale.setlocale(locale.LC_ALL, "")
    except locale.Error:
        locale.setlocale(locale.LC_ALL, "C.UTF-8")
    if locale.nl_langinfo(locale.CODESET).lower().replace("-", "") != "utf8":
        locale.setlocale(locale.LC_CTYPE, "C.UTF-8")

    system_bus = session_bus = None
    for kind, name in ((Gio.BusType.SYSTEM, "system"), (Gio.BusType.SESSION, "session")):
        try:
            bus = Gio.bus_get_sync(kind, None)
        except GLib.Error as error:
            log.warning("no %s bus: %s", name, error.message)
            continue
        if kind == Gio.BusType.SYSTEM:
            system_bus = bus
        else:
            session_bus = bus
    status = Status(system_bus, session_bus)

    if not os.isatty(0) or not os.isatty(1):
        sys.exit("hogp-display must run on a terminal")
    console = Console(0, args.back_vt, not args.no_kbd_off)
    runtime = Path("/run/user") / str(os.getuid())
    if console.number == 2 and console.original is not None and runtime.is_dir():
        console.snapshot = ConsoleState(runtime / "thinkboard-tty2.json")
        try:
            console.snapshot.resume(console)
        except (OSError, ValueError, TypeError, KeyError):
            log.warning("cannot recover the previous panel font")
            # Do not use an unrestored font as the baseline for another edit.
            console.snapshot = None

    def own_session():
        """logind's object path of the login session this program runs in: from XDG_SESSION_ID,
        which pam_systemd sets, else the session of this user that has this program's tty."""
        if system_bus is None:
            return None
        try:
            session = os.environ.get("XDG_SESSION_ID")
            if session:
                return system_bus.call_sync(LOGIND, LOGIND_PATH, LOGIND_MANAGER, "GetSession",
                                            GLib.Variant("(s)", (session,)), None, Gio.DBusCallFlags.NONE,
                                            2000, None).unpack()[0]
            sessions = system_bus.call_sync(LOGIND, LOGIND_PATH, LOGIND_MANAGER, "ListSessions", None,
                                            None, Gio.DBusCallFlags.NONE, 2000, None).unpack()[0]
            for sid, uid, _, _, path in sessions:
                if uid == os.getuid():
                    props = system_bus.call_sync(LOGIND, path, PROPS_IFACE, "GetAll",
                                                 GLib.Variant("(s)", (LOGIND_SESSION,)), None,
                                                 Gio.DBusCallFlags.NONE, 2000, None).unpack()[0]
                    if props.get("TTY", "") == os.ttyname(0)[len("/dev/"):]:
                        return path
        except (GLib.Error, OSError) as error:
            log.warning("logind does not tell this program's session: %s", getattr(error, "message", error))
        return None

    def bring_to_front():
        """Puts this VT in front from this program's own session on the seat (see the module
        docstring); the VT ioctl is a last try, which only works from the VT in front."""
        log.info("asked to come in front")
        path = own_session()
        if path is not None:
            try:
                system_bus.call_sync(LOGIND, path, LOGIND_SESSION, "Activate", None, None,
                                     Gio.DBusCallFlags.NONE, 2000, None)
                log.info("this VT is in front")
                return
            except GLib.Error as error:
                log.warning("logind does not put this VT in front: %s", error.message)
        if console.number is not None:
            console.activate(console.number)

    was_on = None

    def asked(conn, sender, path, iface, member, params):
        nonlocal was_on
        was_on = True  # Also switch back if cancelled between two paint ticks.
        bring_to_front()

    if session_bus is not None:
        session_bus.signal_subscribe(HOGP, HOGP_IFACE, "RequestConsole", HOGP_PATH, None,
                                     Gio.DBusSignalFlags.NONE, asked)
    # A console VT has no TERM of its own unless agetty set one; linux is what it is. The entry
    # that knows all 16 palette entries is used instead when the database has it: the muted and
    # the rule colour are among them; it is told from the colours curses reports.
    if os.environ.get("TERM", "linux") == "linux":
        os.environ["TERM"] = "linux-16color"
    theme = Theme()
    screen = curses.initscr()
    if os.environ["TERM"] == "linux-16color" and not sixteen_colours():
        curses.endwin()
        os.environ["TERM"] = "linux"
        screen = curses.initscr()
    curses.noecho()
    # Raw, not cbreak: no key of this VT is to do anything, so Ctrl+C must not end the program
    # and Ctrl+S must not stop its output (there is no shell to resume it).
    curses.raw()
    curses.curs_set(0)
    screen.nodelay(True)
    screen.keypad(False)
    for sig in (signal.SIGTSTP, signal.SIGQUIT):
        signal.signal(sig, signal.SIG_IGN)
    console.palette(PALETTE)
    if session_bus is not None:
        Gio.bus_own_name_on_connection(session_bus, "org.x230.Hogp.Display",
                                       Gio.BusNameOwnerFlags.NONE, None, None)
    loop = GLib.MainLoop()
    shown = None
    painted = 0.0
    was_visible = False

    def quit(signum=None):
        if signum is not None:
            log.info("signal %d: leaving", signum)
        loop.quit()
        return True

    font = None

    def restore_font():
        if font is not None:
            try:
                font.restore()
            except (OSError, ValueError) as error:
                log.warning("cannot restore console font: %s", error)

    def paint(now):
        global CHINESE
        nonlocal font
        args = status, now, *screen.getmaxyx(), read_supply(), status.surface
        canvas = render(*args)
        glyphs = None
        if CHINESE and console.number is not None:
            try:
                if console.number != 2 or console.original is None or console.snapshot is None:
                    raise ValueError("not the dedicated console")
                if font is None:
                    font = runpy.run_path(str(HERE / "vt_font.py"))["PanelFont"](console.fd, console.snapshot)
                previous = font.mapping
                glyphs = font.prepare(canvas.cells)
                if glyphs is not previous:
                    screen.clearok(True)
            except (OSError, AttributeError, ValueError) as error:
                log.warning("Chinese console unavailable, using English: %s", error)
                restore_font()
                CHINESE = False
                canvas = render(*args)
        canvas.blit(screen, glyphs)
        screen.refresh()
        # Same bytes every time. A refresh can put the stock palette back; writing the
        # identical one does not shift the clock.
        console.palette(PALETTE, force=True)

    def tick():
        nonlocal shown, painted, was_on, was_visible
        # Whatever is typed is dropped: the program has no input at all.
        while screen.getch() != curses.ERR:
            pass
        now = time.time()
        changed = status.dirty
        status.refresh(now)
        on = status.on
        console.keyboard(on)
        if on != was_on:
            if was_on:                        # a Bluetooth mode has ended
                console.activate(args.back_vt)
            was_on = on
        # Once a second for the clock, and about five times a second while a ripple is still
        # moving. Settled, the extra draws stop. Nothing is drawn while this VT is behind.
        status.surface.step(now)
        visible = console.visible()
        returned = visible and not was_visible
        was_visible = visible
        if not visible:
            return True
        wall = time.localtime(now)
        repaint = theme.prepare(screen, night(wall), force=returned)
        if repaint:
            log.info("full repaint: %s at %02d:%02d", "dark" if theme.dark else "light",
                     wall.tm_hour, wall.tm_min)
        if repaint or shown != int(now) or changed or (status.surface.alive() and now - painted >= 0.18):
            paint(now)
            shown = int(now)
            painted = now
        return True

    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        GLibUnix.signal_add(GLib.PRIORITY_DEFAULT, sig, quit, sig)
    if args.seconds:
        GLib.timeout_add_seconds(args.seconds, quit)
    failure = []

    def guarded_tick():
        try:
            return tick()
        except Exception as error:
            # GLib otherwise swallows a Python callback exception and leaves
            # the service alive with an unresponsive console.
            failure.append(error)
            loop.quit()
            return False

    GLib.timeout_add(200, guarded_tick)
    try:
        loop.run()
        if failure:
            raise failure[0]
    finally:
        console.keyboard(False)
        restore_font()
        try:
            curses.endwin()
        finally:
            console.palette(None)
            if (console.snapshot and not console.off and not console.snapshot.data.get("font")
                    and getattr(console, "applied", None) == console.saved_palette):
                console.snapshot.path.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
