#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
export DBUS_SYSTEM_BUS_ADDRESS=unix:path=/dev/null PYTHONDONTWRITEBYTECODE=1
for name in test_local test_display test_report_delivery test_bus_privacy v1_release_checks test_policy; do
    target=kbd
    if [ "$name" = test_display ]; then target=display; fi
    timeout 45s dbus-run-session -- python3 -B "tests/$name.py" "share/hogp-$target.py"
done
timeout 45s dbus-run-session -- python3 -B tests/test_display.py share/hogp-display.py --zh
timeout 45s dbus-run-session -- python3 -I -B tests/test_ui.py
python3 -B tests/test_access.py
python3 -I -B tests/test_mac_hid.py
