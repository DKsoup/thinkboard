#!/usr/bin/env python3
"""只读统计 Mac 上 X230 的 BLE 键盘实例。不打开输入设备，不采集按键。"""
from collections import defaultdict
import hashlib
import re
import subprocess


def groups(text):
    result = defaultdict(set)
    for node in re.split(r"(?m)^\+-o IOHIDUserDevice\s+", text)[1:]:
        entry = re.search(r"\bid (0x[0-9a-fA-F]+),", node.splitlines()[0])
        props = dict(re.findall(r'^\s*"([A-Za-z]+)" = (.+)$', node, re.M))
        if (props.get("Product"), props.get("Transport")) != (
                '"thinkpad-x230"', '"Bluetooth Low Energy"'):
            continue
        if (props.get("PrimaryUsagePage"), props.get("PrimaryUsage")) != ("1", "6"):
            continue
        descriptor = props.get("ReportDescriptor", "")
        if not entry or not props.get("LocationID") or not re.fullmatch(r"<[0-9A-Fa-f]+>", descriptor):
            raise ValueError("无法核对本机 IORegistry 字段，请用 hidutil list 复核。")
        digest = hashlib.sha256(bytes.fromhex(descriptor[1:-1])).hexdigest()
        result[(props["LocationID"], digest)].add(entry.group(1))
    return result


def main():
    data = subprocess.check_output(
        ["/usr/sbin/ioreg", "-r", "-c", "IOHIDUserDevice", "-l", "-w0", "-d", "1"],
        text=True, errors="replace")
    devices = groups(data)
    if not devices:
        print("未匹配到 thinkpad-x230 BLE 键盘，请核对连接和名称。")
        return 2
    for (location, digest), ids in devices.items():
        print(f"LocationID {int(location):#x}  描述符 SHA-256 {digest}")
        print(f"键盘实例 {len(ids)} 个  {', '.join(sorted(ids))}")
    if any(len(ids) > 1 for ids in devices.values()):
        print("同一位置和描述符对应多个实例。仅凭实例数无法判定一次按键是否会输入两次。")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
