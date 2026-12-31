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
        if props.get("Transport") != '"Bluetooth Low Energy"':
            continue
        if not re.fullmatch(r'"thinkpad[- ]x230"', props.get("Product", ""), re.I):
            continue
        if (props.get("PrimaryUsagePage"), props.get("PrimaryUsage")) != ("1", "6"):
            continue
        descriptor = props.get("ReportDescriptor", "")
        if not entry or not props.get("LocationID") or not re.fullmatch(r"<[0-9A-Fa-f]+>", descriptor):
            raise ValueError("incomplete device record")
        digest = hashlib.sha256(bytes.fromhex(descriptor[1:-1])).hexdigest()
        result[(props["LocationID"], digest)].add(int(entry.group(1), 16))
    return result


def main():
    try:
        data = subprocess.check_output(
            ["/usr/sbin/ioreg", "-r", "-c", "IOHIDUserDevice", "-l", "-w0", "-d", "1"],
            text=True, errors="replace", stderr=subprocess.DEVNULL, timeout=10)
        devices = groups(data)
    except (OSError, ValueError, subprocess.SubprocessError):
        print("无法核对本机 IORegistry 记录。")
        return 3
    instances = set().union(*devices.values())
    print(f"键盘实例 {len(instances)} 个，位置和描述符分组 {len(devices)} 个。")
    if not instances:
        print("未匹配到 ThinkPad X230 BLE 键盘，请核对连接和名称。")
        return 2
    if len(instances) > 1:
        print("发现多个键盘实例。仅凭实例数无法判断是否重复输入。")
        return 1
    if len(devices) > 1:
        print("实例记录互相矛盾，无法确定。")
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
