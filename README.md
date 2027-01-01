# ThinkBoard

**English** · [简体中文](README.zh-CN.md)

**Give your ThinkPad a second life.**

ThinkBoard turns your **ThinkPad X230** into a Bluetooth keyboard and mouse for your Mac. Type on the ThinkPad keyboard, move the pointer with the TrackPoint, and hold the middle button to scroll. Press <kbd>ThinkVantage</kbd> once to switch control back to the X230.

The X230 sends standard Bluetooth Low Energy HID reports over its built-in radio. Pair it in your Mac’s Bluetooth settings. No extra driver or app is required on the Mac.

**1.0.0-rc.2** · Arch Linux x86_64 · One receiving computer · [MIT + NO CLAUDE](LICENSE)

[Quick start](#quick-start) · [First pairing](#first-pairing) · [Controls](#controls) · [Dedicated mode](#dedicated-mode) · [Troubleshooting](#troubleshooting) · [Uninstall](#uninstall)

> [!IMPORTANT]
> [ThinkBoard v1.0.0-rc.2](https://github.com/DKsoup/thinkboard/releases/tag/v1.0.0-rc.2) is a GitHub pre-release. It has not been published to npm. Test on a spare X230 first. For a CLI-managed RC.1 installation, see [Update](#update). If you have a legacy service, leave it in place and use only `thinkboard status` and `thinkboard doctor`.

## Quick start

Run these commands on the **X230**. You’ll need the Mac when you’re ready to pair.

**Chinese display (Beta) is off by default.** The CLI, status display and desktop notifications use English even on Chinese systems. The default display leaves the console font alone. To try Chinese for a single command, run `THINKBOARD_ZH_BETA=1 THINKBOARD_LANG=zh thinkboard --help`.

Only `THINKBOARD_ZH_BETA=1` enables language detection. Each process then checks `THINKBOARD_LANG`, `LC_ALL`, `LC_MESSAGES`, `LANGUAGE` (first entry) and `LANG` in order at startup. Chinese locales select Simplified Chinese. Other locales use English. A CLI setting does not change either service. System tools such as sudo use their own settings.

### 1. Check the requirements

| Component | Requirements |
| --- | --- |
| Hardware | ThinkPad X230 with a working internal keyboard, TrackPoint, and ThinkVantage button |
| System | Arch Linux x86_64, a regular user account with an active systemd user session, and access to sudo |
| Bluetooth | BlueZ running and a powered adapter that supports LE advertising and GATT server mode |
| Software | Node.js 22+, npm, Python 3.10+, PyGObject, and curses |

On Arch Linux, install any missing dependencies from the system repositories. This step requires access to those repositories.

```sh
sudo pacman -S --needed git nodejs npm python python-gobject bluez bluez-utils
```

### 2. Install the CLI

Download the [offline CLI package](https://github.com/DKsoup/thinkboard/releases/download/v1.0.0-rc.2/thinkboard-1.0.0-rc.2.tgz) and [SHA-256 checksum](https://github.com/DKsoup/thinkboard/releases/download/v1.0.0-rc.2/thinkboard-1.0.0-rc.2.tgz.sha256) to the same directory. Open that directory and skip the build step. To build the same version from source, run the following commands.

```sh
git clone --branch v1.0.0-rc.2 --depth 1 https://github.com/DKsoup/thinkboard.git
cd thinkboard
npm ci --offline --ignore-scripts --no-audit --no-fund
npm run bundle
cd dist
```

Run `sha256sum -c thinkboard-1.0.0-rc.2.tgz.sha256` in the package directory. Continue only if it prints `OK`.

Run the following commands as your regular user. This installs the CLI from the local archive without starting or stopping the keyboard and mouse service.

```sh
export PATH="$HOME/.local/bin:$PATH"
npm install --global --prefix "$HOME/.local" --offline --ignore-scripts --no-audit --no-fund ./thinkboard-1.0.0-rc.2.tgz
thinkboard --version
thinkboard doctor
```

The version should be `1.0.0-rc.2`. The `doctor` command checks Bluetooth, input devices, system dependencies, and conflicts with older installations. If a new terminal can’t find the command, use `"$HOME/.local/bin/thinkboard"` directly or add the `export PATH` line to your shell configuration.

### 3. Preview and enable the service

The default configuration preserves the X230’s desktop session, audio settings, and sleep policy. Before your first setup, check whether either of these options applies to you.

- **Already paired with your Mac?** Run `bluetoothctl devices Paired` to find its Bluetooth address. Append `--host` followed by that address to both `setup` commands below. Once setup finishes, press <kbd>ThinkVantage</kbd> once to connect. You can skip [first pairing](#first-pairing).
- **Using the X230 as a dedicated keyboard and mouse?** Review [dedicated mode](#dedicated-mode) before choosing your setup options.

```sh
thinkboard setup --dry-run
```

> [!WARNING]
> When you apply the changes, `setup` requests sudo access to install udev rules that give your account ownership of the internal keyboard, TrackPoint, and ThinkVantage input devices. Processes running under your account can then read input from those devices, including input from other local sessions. Use this only on a trusted, single-user machine. Keep a spare keyboard or an SSH connection available.

If the proposed changes look right, run these commands as your regular user. The CLI requests elevated privileges only for the steps that need them.

```sh
thinkboard setup
thinkboard status
```

On first startup, look for service state `active` and mode `normal`. The keyboard and TrackPoint still control the X230.

## First pairing

1. **On the Mac**, open **System Settings → Bluetooth** and leave the device list open.
2. **On the X230**, double-press <kbd>ThinkVantage</kbd>. Once the pairing agent is ready, ThinkBoard advertises and opens a window of up to 120 seconds. If registration fails, it cancels pairing and returns to the previous working connection or to normal mode.
3. **On the Mac**, select **ThinkPad X230** and connect. Pairing uses Bluetooth Just Works. Choose a trusted location to reduce the risk of another device requesting pairing first.
4. The X230 enters Bluetooth mode after pairing. Once both the keyboard and mouse are ready, type a line in a blank document on the Mac and move the TrackPoint.
5. Press <kbd>ThinkVantage</kbd> once to return control to the X230. Next time, press it once to switch back to the paired Mac.

## Controls

| On the X230 | What happens |
| --- | --- |
| Press <kbd>ThinkVantage</kbd> once | Switch between local and Bluetooth input |
| Double-press <kbd>ThinkVantage</kbd> | Open the pairing window |
| Press <kbd>ThinkVantage</kbd> once while pairing | Close the window early and enter Bluetooth mode |
| Move the TrackPoint | Move the pointer |
| Hold the middle button and move the TrackPoint | Scroll vertically or horizontally |
| <kbd>Ctrl</kbd> / <kbd>Alt</kbd> / <kbd>Windows</kbd> | Send <kbd>Control</kbd> / <kbd>⌘ Command</kbd> / <kbd>⌥ Option</kbd> on the Mac, respectively |

**If the connection drops**, the service releases the local input devices. If no host is ready to receive both keyboard and mouse input for about 20 seconds in Bluetooth mode, the X230 returns to normal mode. This timer is independent of the 120-second pairing window.

**If several devices are connected to the same X230 Bluetooth adapter**, forwarding pauses. For example, connecting Bluetooth headphones to the X230 can pause typing even if the Mac still shows a Bluetooth connection. ThinkBoard currently supports one receiving computer at a time.

## Dedicated mode

If you keep the X230 on your desk as a dedicated keyboard and mouse, you can use its screen as a full-screen status display. It shows the time, battery level, Bluetooth devices, and current mode. The display switches to the light theme at 07:00 and the dark theme at 19:00, using the X230’s local time.

To opt in for a service, set `Environment=THINKBOARD_ZH_BETA=1` in the `[Service]` section of its systemd drop-in. Use the system unit `thinkboard-panel.service` for tty2 and the user unit `thinkboard.service` for desktop notifications. On an English system add `Environment=THINKBOARD_LANG=zh`. Remove the Beta setting or set it to `0` to return to English. Changes take effect when the service next starts. Avoid restarting it while using the keyboard.

For Chinese on tty2, install Pango and a Chinese font such as Noto Sans CJK (Arch packages `pango` and `noto-fonts-cjk`). The display temporarily adds glyphs to tty2, keeps the original grid and restores the font on normal exit. If the console or fonts cannot display Chinese, the panel falls back to English. Desktop notifications follow the keyboard service’s Beta and language settings.

> [!CAUTION]
> **Save your work first.** The `--dedicated` option allows desktop logout. The status display can appear during pairing. Logout starts only once tty2 is in front and the receiver is ready for both keyboard and mouse input. A failed console switch or a lost panel returns control locally. If the desktop is still running after three seconds and those conditions still hold, the service may force the graphical session to stop and end the tty1 session. Returning to normal mode cannot restore unsaved changes.

You can select any combination of the three options. This command only previews the changes.

```sh
thinkboard setup --dry-run --dedicated --boot --one-seat
```

| Option | Effect |
| --- | --- |
| `--dedicated` | Uses an available tty2 for the status display and configures hotkeys and backlight access. Entering dedicated mode switches consoles, mutes local audio, and inhibits sleep. Requires thinkpad_acpi, wpctl, and a working PAM login configuration. |
| `--boot` | Enables systemd lingering for your account so the user service can start before login. The service still starts in normal mode. |
| `--one-seat` | Disables WirePlumber’s Bluetooth seat monitoring and BLE MIDI for your account. This affects other Bluetooth uses and takes effect at the next login. |

To apply the changes, remove `--dry-run` and keep only the options you want. To change the profile, adapter or an explicit `--host`, return to normal mode, run `thinkboard uninstall`, then run setup with the new options. You can keep the npm CLI installed.

Dedicated mode mutes audio only after saving the original output’s mute state. If PipeWire is unavailable or the output changes, the service keeps that record and retries when the original output is the default again. The display shows only the selected adapter. The Bluetooth battery reading comes from the internal battery and is unavailable if the battery cannot be read.

## Troubleshooting

### How do I get local control back immediately?

Press <kbd>ThinkVantage</kbd> once. If the button doesn’t respond, use a spare keyboard or an SSH session to stop the service installed by the CLI.

```sh
thinkboard stop
```

If a transaction is pending or the installation record is damaged, `thinkboard stop` still stops a verified managed unit and preserves the recovery records. If the CLI is unavailable or cannot verify ownership, first inspect `systemctl --user cat thinkboard.service`. Once you confirm the unit belongs to ThinkBoard, use `systemctl --user stop thinkboard.service`. To resume, run `thinkboard start` and check `thinkboard status`.

### Replace an automatically remembered receiver

A disconnect or a lost bond never authorizes a different computer. Return to normal mode and disconnect the old computer. If it was lost, remove its bond in the X230’s Bluetooth settings. Then run these commands.

```sh
thinkboard stop
thinkboard forget-host
thinkboard start
```

This clears only the selected adapter’s automatic receiver. It keeps Bluetooth bonds and refuses to change an explicit `--host` selection. Double-press the mode key to pair again.

### My Mac shows a connection, but the keyboard and mouse don’t respond

Run `thinkboard status`. If the mode is `normal`, press <kbd>ThinkVantage</kbd> once. If it’s `Bluetooth keyboard`, make sure the Mac is the only device connected to the selected X230 adapter. Wait for both keyboard and mouse input to become available. If the problem persists, switch back to local control and run `thinkboard doctor`.

### The preflight check asks for an adapter or reports an existing installation

- If you have several adapters, run `thinkboard doctor --adapter hci0`. Replace `hci0` with the adapter you want and pass the same option to `setup`.
- If `thinkboard doctor` reports a conflict, leave the existing service and its files in place. Even a stopped service can start again at login and claim the keyboard.

### Setup or removal was interrupted

Return to normal mode and run `thinkboard recover`. If the CLI finds manually edited files, review the differences before proceeding. Keep `~/.local/share/thinkboard/` and `/var/lib/thinkboard-rc/state.json` for local recovery. Keep these files, raw logs, and keystrokes out of public bug reports.

## Update

Switch back to normal mode and save your work. Install the new CLI archive as above, then run `thinkboard setup --dry-run` and `thinkboard setup`. With unchanged files and settings, the CLI checks the managed system files and skips reinstallation and restart. An upgrade updates the input service and refreshes a running dedicated panel. Check the installed service version and mode with `thinkboard status`.

## Uninstall

Return to normal mode. Remove the service and device permissions before removing the CLI. The system keeps its Bluetooth bonds and the X230 remembers the selected receiver.

```sh
thinkboard uninstall --dry-run
thinkboard uninstall
npm uninstall --global --prefix "$HOME/.local" thinkboard
```

If you already removed the npm package, use the copy saved during setup to undo the system changes.

```sh
node "$HOME/.local/share/thinkboard/bin/thinkboard.cjs" uninstall
```

## Build from source

The Node.js CLI manages installation, the user service, and removal. It has no third-party npm dependencies. The Python service reads Linux evdev events and sends them through BlueZ using the HID over GATT Profile (HOGP). You can close the terminal once setup finishes.

Run these commands in the source directory. The engine tests require Linux, PyGObject, `dbus-run-session`, `timeout`, and terminal descriptions for curses.

```sh
npm ci --offline --ignore-scripts --no-audit --no-fund
npm run build
npm test
npm run test:engine
npm run bundle
```

The `bundle` script checks the package contents, installs and removes the CLI offline in a temporary directory, and writes the archive and its SHA-256 checksum to `dist/`. To install your build, open `dist/` and follow the [quick start](#quick-start).

This release candidate has passed tests for simulated input, private D-Bus communication, terminal rendering, and local package installation. Hardware validation is still pending for permissions and removal on a clean system, Bluetooth pairing, reconnection after audio use, and theme changes on the X230 display.

## License

ThinkBoard uses the [MIT + NO CLAUDE License (MITNC-1.0)](LICENSE), identified as `LicenseRef-MITNC-1.0`. This source-available license includes exclusions. Read the full terms before using, modifying, or redistributing the software.
