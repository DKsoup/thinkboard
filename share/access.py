"""Privileged setup for the X230. No paths, commands or templates from user input."""
import fcntl
import json
import os
from pathlib import Path
import pwd
import re
import stat
import subprocess
import sys
import tempfile

LEDGER = Path("/var/lib/thinkboard-rc")
RULE = Path("/etc/udev/rules.d/99-thinkboard-rc.rules")
PANEL = Path("/etc/systemd/system/thinkboard-panel.service")
KEYS = Path("/etc/systemd/system/thinkboard-keys.service")
HOOK = Path("/usr/lib/systemd/system-sleep/thinkboard-rc")
HOTKEY = Path("/proc/acpi/ibm/hotkey")
BRIGHT = Path("/sys/class/backlight/intel_backlight/brightness")
INPUTS = {
    "platform-i8042-serio-0-event-kbd": "AT Translated Set 2 keyboard",
    "platform-i8042-serio-2-event-mouse": "TPPS/2 IBM TrackPoint",
    "platform-thinkpad_acpi-event": "ThinkPad Extra Buttons",
}


# The CLI passes the resolved language explicitly because sudo may reset the locale.
LANGUAGE = "en"


def message(en, zh):
    return zh if LANGUAGE == "zh" else en


def run(program, *args, check=True):
    return subprocess.run(["/usr/bin/" + program, *args], env={"PATH": "/usr/bin"},
                          timeout=35, check=check, stdin=subprocess.DEVNULL).returncode


def hardware():
    for alias, name in INPUTS.items():
        path = (Path("/dev/input/by-path") / alias).resolve(strict=True)
        if not re.fullmatch(r"/dev/input/event[0-9]+", str(path)) or not stat.S_ISCHR(path.stat().st_mode):
            raise ValueError(message("Unexpected input device.", "输入设备与预期不符。"))
        if (Path("/sys/class/input") / path.name / "device/name").read_text().strip() != name:
            raise ValueError(message("Input device name does not match.", "输入设备名称不匹配。"))
        yield path


def mask():
    return int(re.search(r"^mask:\s+(0x[0-9a-fA-F]+)", HOTKEY.read_text(), re.M)[1], 16)


def templates(info):
    uid = info["uid"]
    rules = []
    for alias, name in INPUTS.items():
        ident = alias.split("-event")[0]
        rules.append(f'SUBSYSTEM=="input", KERNEL=="event*", ENV{{ID_PATH}}=="{ident}", '
                     f'ATTRS{{name}}=="{name}", ACTION=="add", RUN+="/usr/bin/chown {uid} $devnode"')
    files = {}
    if info["dedicated"]:
        home = info["home"]
        files[PANEL] = f"""[Unit]
Description=ThinkBoard status console
Conflicts=getty@tty2.service
After=systemd-user-sessions.service user@{uid}.service getty@tty2.service
Wants=user@{uid}.service

[Service]
User={uid}
PAMName=login
Environment=XDG_RUNTIME_DIR=/run/user/{uid} DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/{uid}/bus TERM=linux
ExecStart=/usr/bin/python3 -I -B {home}/.local/share/thinkboard/share/hogp-display.py --log -
StandardInput=tty
StandardOutput=tty
StandardError=journal
TTYPath=/dev/tty2
TTYReset=yes
TTYVTDisallocate=yes
Restart=on-failure
RestartSec=5
UMask=0077

[Install]
WantedBy=multi-user.target
"""
        value = hex(info["mask"] | 0x18004)
        files[KEYS] = f"""[Unit]
Description=ThinkBoard Fn and brightness events on the X230
After=systemd-modules-load.service
ConditionPathExists={HOTKEY}
[Service]
Type=oneshot
ExecStart=/bin/sh -c 'echo {value} > {HOTKEY}'
RemainAfterExit=yes
[Install]
WantedBy=multi-user.target
"""
        files[HOOK] = f'#!/bin/sh\nif [ "$1" = post ]; then echo {value} > {HOTKEY}; fi\n'
        if "brightness" in info:
            rules.append(f'SUBSYSTEM=="backlight", KERNEL=="intel_backlight", '
                         f'ACTION=="add", RUN+="/usr/bin/chown {uid} {BRIGHT}"')
    files[RULE] = "\n".join(rules) + "\n"
    return files


def save(info):
    with tempfile.NamedTemporaryFile("w", dir=LEDGER, delete=False) as stream:
        json.dump(info, stream)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(stream.name, LEDGER / "state.json")


def verify(info, strict=False):
    for path, body in templates(info).items():
        if strict and not path.exists():
            raise ValueError(message(f"Missing managed file {path}", f"缺少受管文件 {path}"))
        if path.is_symlink() or (path.exists() and path.read_text() != body):
            raise ValueError(message(f"Keeping the manually edited file {path}", f"保留手动修改的文件 {path}"))


def remove(info):
    verify(info)
    nodes = list(hardware())
    files = templates(info)
    for unit in (PANEL, KEYS):
        if unit in files and unit.exists():
            run("systemctl", "disable", "--now", unit.name)
    for path in files:
        path.unlink(missing_ok=True)
    run("systemctl", "daemon-reload")
    run("udevadm", "control", "--reload")
    for path, owner in zip(nodes, info["owners"]):
        if path.stat().st_uid == info["uid"]:
            os.chown(path, owner, -1)
    if "brightness" in info and BRIGHT.exists() and BRIGHT.stat().st_uid == info["uid"]:
        os.chown(BRIGHT, info["brightness"], -1)
    if "mask" in info and HOTKEY.exists() and mask() in (info.get("applied"), info["mask"] | 0x18004):
        HOTKEY.write_text(hex(info["mask"]) + "\n")
    if info["linger"]:
        run("loginctl", "disable-linger", str(info["uid"]))
    (LEDGER / "state.json").unlink()


def install(uid, user, flags, token):
    dedicated = "dedicated" in flags
    info = dict(uid=uid, token=token, home=user.pw_dir, dedicated=dedicated,
                owners=[p.stat().st_uid for p in hardware()],
                linger="boot" in flags and not (Path("/var/lib/systemd/linger") / user.pw_name).exists())
    if any(owner not in (0, uid) for owner in info["owners"]):
        raise ValueError(message("Another user owns an input device.", "输入设备属于其他用户。"))
    if dedicated:
        if not re.fullmatch(r"/[a-zA-Z0-9_./-]+", user.pw_dir):
            raise ValueError(message("Dedicated mode cannot use this home directory.", "专用模式不支持当前主目录。"))
        if (Path("/sys/class/tty/tty0/active").read_text().strip() == "tty2"
                or run("systemctl", "is-active", "--quiet", "getty@tty2.service", check=False) == 0
                or Path("/etc/systemd/system/getty@tty2.service.d").exists()):
            raise ValueError(message("tty2 is in use or has custom settings.", "tty2 正在使用或已有自定义配置。"))
        info["mask"] = mask()
        if BRIGHT.exists():
            info["brightness"] = BRIGHT.stat().st_uid
    files = templates(info)
    for path in files:
        if os.path.lexists(path):
            raise ValueError(message(f"Existing file would be overwritten at {path}", f"已存在同名文件，停止操作 {path}"))
    save(info)
    try:
        for path, contents in files.items():
            with path.open("x") as stream:
                stream.write(contents)
            path.chmod(0o755 if path == HOOK else 0o644)
        run("udevadm", "control", "--reload")
        for path in hardware():
            os.chown(path, uid, -1)
        if info["linger"]:
            run("loginctl", "enable-linger", str(uid))
        if dedicated:
            if "brightness" in info:
                os.chown(BRIGHT, uid, -1)
            run("systemctl", "daemon-reload")
            run("systemctl", "enable", "--now", KEYS.name)
            info["applied"] = mask()
            save(info)
            run("systemctl", "enable", "--now", PANEL.name)
    except BaseException:
        remove(info)
        raise


def main():
    uid = int(os.environ.get("SUDO_UID", "0"))
    if uid == 0 or os.geteuid() != 0:
        raise ValueError(message("Run setup from a regular account.", "请使用普通账户执行 setup。"))
    user = pwd.getpwuid(uid)
    LEDGER.mkdir(mode=0o700, exist_ok=True)
    if LEDGER.is_symlink() or LEDGER.stat().st_uid or LEDGER.stat().st_mode & 0o077:
        raise ValueError(message("Check the state directory ownership and permissions.", "请检查状态目录的所有者和权限。"))
    lock = os.open(LEDGER, os.O_RDONLY | os.O_DIRECTORY)
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    state = LEDGER / "state.json"
    action, token, *args = sys.argv[1:]
    if not re.fullmatch(r"[0-9a-f-]{36}", token) or set(args) - {"boot", "dedicated"}:
        raise ValueError(message("Invalid system setup request.", "系统配置请求无效。"))
    if action in ("install", "restore") and not state.exists():
        install(uid, user, args, token)
    elif state.exists():
        info = json.loads(state.read_text())
        if info["uid"] != uid or info["token"] != token or action not in ("remove", "verify", "restore"):
            raise ValueError(message("A different installation manages this system.", "系统由另一份安装管理。"))
        verify(info, strict=action in ("verify", "restore"))
        if action == "remove":
            remove(info)
    elif action != "remove":
        raise ValueError(message("System installation record is missing.", "缺少系统安装记录。"))


if __name__ == "__main__":
    if sys.argv[1:2] in (["en"], ["zh"]):
        LANGUAGE = sys.argv.pop(1)
    try:
        main()
    except json.JSONDecodeError:
        sys.exit(message("Invalid system installation record.", "系统安装记录损坏。"))
    except ValueError as error:
        sys.exit(str(error))
    except subprocess.SubprocessError as error:
        program = Path(error.cmd[0]).name
        sys.exit(message(f"{program} failed during system setup.", f"配置系统时 {program} 执行失败。"))
    except OSError as error:
        detail = f"{error.errno} {error.filename or ''}".strip()
        sys.exit(message(f"System file operation failed ({detail})", f"系统文件操作失败（{detail}）"))
