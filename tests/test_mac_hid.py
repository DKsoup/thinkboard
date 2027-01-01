"""Synthetic registry input only. The test never invokes ioreg."""
import contextlib
import importlib.util
import io
from pathlib import Path
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("mac_hid", Path(__file__).resolve().parents[1] / "tools/check_mac_hid.py")
mac = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mac)


def entry(identity="0x12345678", location="123456", product="ThinkPad X230"):
    return f'''+-o IOHIDUserDevice <class IOHIDUserDevice, id {identity}, registered>
    "Product" = "{product}"
    "Transport" = "Bluetooth Low Energy"
    "PrimaryUsagePage" = 1
    "PrimaryUsage" = 6
    "ReportDescriptor" = <aabbcc>
    "LocationID" = {location}
'''


class Registry(unittest.TestCase):
    def check(self, text, expected):
        output = io.StringIO()
        with patch.object(mac.subprocess, "check_output", return_value=text), contextlib.redirect_stdout(output):
            self.assertEqual(mac.main(), expected)
        self.assertNotIn("123456", output.getvalue())

    def test_product_and_repeated_rows(self):
        self.check(entry(), 0)
        self.check(entry() + entry(product="thinkpad-x230"), 0)

    def test_duplicates_across_groups(self):
        for location in ("123456", "345678"):
            self.check(entry() + entry("0x99", location), 1)

    def test_invalid_and_missing(self):
        self.check(entry(product="unrelated"), 2)
        self.check(entry().replace("<aabbcc>", "missing"), 3)


if __name__ == "__main__":
    unittest.main()
