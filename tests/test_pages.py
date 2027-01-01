# SPDX-License-Identifier: Apache-2.0
"""16 KB page-size readiness: ELF alignment, zip alignment, device page size, warnings."""

import io
import json
import os
import struct
import tempfile
import unittest
import zipfile

from devdrop import artifact, preflight
from devdrop.device import Device
from tests import builders as b
from tests.fakes import FakeTools
from tests.test_devices import devdrop
from tests.test_install import LAB, PROPS, adb_rules


def elf64(align, loads=3, machine=0xB7):
    """A minimal 64-bit little-endian ELF with `loads` PT_LOAD headers of the given alignment."""
    phoff, entsize = 64, 56
    header = (b"\x7fELF" + bytes([2, 1, 1, 0]) + b"\0" * 8
              + struct.pack("<HHIQQQIHHHHHH", 3, machine, 1, 0, phoff, 0, 0, 64, entsize, loads, 0, 0, 0))
    phdrs = b"".join(struct.pack("<IIQQQQQQ", 1, 5, i * 0x1000, i * 0x1000, i * 0x1000, 0x10, 0x10, align)
                     for i in range(loads))
    return header + phdrs


LOAD, RELRO, R, RW, RX = 1, 0x6474E552, 4, 6, 5


def elf_segments(*segments, machine=0xB7):
    """An ELF with these program headers: (type, flags, VirtAddr, MemSiz[, Align]), as llvm-readelf lists them."""
    header = (b"\x7fELF" + bytes([2, 1, 1, 0]) + b"\0" * 8
              + struct.pack("<HHIQQQIHHHHHH", 3, machine, 1, 0, 64, 0, 0, 64, 56, len(segments), 0, 0, 0))
    return header + b"".join(
        struct.pack("<IIQQQQQQ", kind, flags, 0, vaddr, vaddr, 0, size, *(align or [0x4000 if kind == LOAD else 1]))
        for kind, flags, vaddr, size, *align in segments)


# The four examples of developer.android.com/guide/practices/page-sizes, "Check the RELRO security flag"
TEXT = (LOAD, RX, 0, 0xCFAF0)
GOOGLE_NOT_ALIGNED = elf_segments(TEXT, (LOAD, RW, 0xDFAF0, 0x4510), (RELRO, R, 0xDFAF0, 0x1510))
GOOGLE_ALIGNED = elf_segments(TEXT, (LOAD, RW, 0xDFAF0, 0x3510), (RELRO, R, 0xDFAF0, 0x510))
GOOGLE_NO_RELRO = elf_segments((LOAD, RX, 0, 0x680), (LOAD, RW, 0x4680, 0x1D8))
GOOGLE_OWN_LOAD = elf_segments((LOAD, RX, 0, 0x680), (LOAD, RW, 0x4680, 0x980), (RELRO, R, 0x4680, 0x980))


def apk_with_libs(path, libs, data_at=None, shift=0):
    """libs: [(zip path, bytes, compressed)]. Stored entries get an extra field so their
    data starts at a multiple of `data_at`, plus `shift` bytes."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("AndroidManifest.xml", b.axml(b.manifest()))
        for name, data, compressed in libs:
            info = zipfile.ZipInfo(name)
            info.compress_type = zipfile.ZIP_DEFLATED if compressed else zipfile.ZIP_STORED
            if data_at and not compressed:
                base = buf.tell() + 30 + len(name)
                pad = (shift - base) % data_at
                if pad < 4:
                    pad += data_at
                info.extra = struct.pack("<HH", 0xD935, pad - 4) + b"\0" * (pad - 4)
            z.writestr(info, data)
    with open(path, "wb") as f:
        f.write(buf.getvalue())


class ElfAlign(unittest.TestCase):
    def test_reads_smallest_load_alignment(self):
        self.assertEqual(artifact.elf_load_align(elf64(0x4000)), 0x4000)
        self.assertEqual(artifact.elf_load_align(elf64(0x1000)), 0x1000)
        self.assertIsNone(artifact.elf_load_align(elf64(0x4000, loads=0)))
        self.assertIsNone(artifact.elf_load_align(b"\x7fELF\x01\x01" + b"\0" * 80))   # 32-bit
        self.assertIsNone(artifact.elf_load_align(b"not elf"))
        truncated = elf64(0x4000)[:64 + 56 + 10]                                   # second header cut off
        self.assertEqual(artifact.elf_load_align(truncated), 0x4000)


class ElfRelro(unittest.TestCase):
    def test_the_four_examples_of_googles_page(self):
        for name, elf, ok in (("1 not aligned", GOOGLE_NOT_ALIGNED, False), ("2 aligned", GOOGLE_ALIGNED, True),
                              ("3 no RELRO", GOOGLE_NO_RELRO, None), ("4 own LOAD", GOOGLE_OWN_LOAD, True)):
            with self.subTest(name):
                self.assertIs(artifact.elf_relro_16k(elf), ok)

    def test_only_writable_data_in_the_same_load_counts(self):
        relro = (RELRO, R, 0x8000, 0x1000)
        for name, segments, ok in (
                ("a later LOAD on its own page", [(LOAD, RW, 0x8000, 0x1000), (LOAD, RW, 0xC000, 0x100)], True),
                ("one byte follows", [(LOAD, RW, 0x8000, 0x1001)], False),
                ("RELRO rounded up past the end of its LOAD", [(LOAD, RW, 0x8000, 0xF00)], True),
                ("read-only LOAD", [(LOAD, R, 0x8000, 0x2000)], True),
                ("RELRO in the middle of its LOAD", [(LOAD, RW, 0x7000, 0x4000)], False),
                ("the writable LOAD is listed first", [(LOAD, RW, 0xC000, 0x9000), (LOAD, RW, 0x8000, 0x1000)], True)):
            with self.subTest(name):
                self.assertIs(artifact.elf_relro_16k(elf_segments(*segments, relro)), ok)

    def test_header_order_does_not_matter(self):
        self.assertIs(artifact.elf_relro_16k(
            elf_segments((RELRO, R, 0xDFAF0, 0x1510), (LOAD, RW, 0xDFAF0, 0x4510))), False)

    def test_more_headers_than_android_loads_is_unreadable(self):
        most = [(LOAD, RW, 0x8000, 0x2000)] * (artifact.MAX_SEGMENTS - 1) + [(RELRO, R, 0x8000, 0x1000)]
        self.assertIs(artifact.elf_relro_16k(elf_segments(*most)), False)
        over = elf_segments(*most, (LOAD, RW, 0, 1))
        self.assertEqual((artifact.elf_load_align(over), artifact.elf_relro_16k(over)), (None, None))

    def test_unreadable_files_have_no_verdict(self):
        for data in (b"", b"not elf", b"\x7fELF\x01\x01" + b"\0" * 80, GOOGLE_NOT_ALIGNED[:64 + 56 + 10]):
            self.assertIsNone(artifact.elf_relro_16k(data))


class ApkPages(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def page(self, libs, **kw):
        p = os.path.join(self.tmp.name, "a.apk")
        apk_with_libs(p, libs, **kw)
        return artifact.inspect(p)["page_16k"]

    def test_stored_16k_elf_on_a_16k_boundary_is_ready(self):
        r = self.page([("lib/arm64-v8a/libok.so", elf64(0x4000), False)], data_at=16384)
        self.assertEqual((r["native_64bit"], r["ready"]), (True, True))
        self.assertEqual(r["libraries"][0]["zip_aligned_16k"], True)

    def test_stored_16k_elf_4k_off_the_boundary_is_not_ready(self):
        r = self.page([("lib/x86_64/libz.so", elf64(0x4000), False)], data_at=16384, shift=4096)
        lib = r["libraries"][0]
        self.assertEqual((lib["zip_aligned_16k"], lib["ready"], r["ready"]), (False, False, False))
        self.assertEqual(preflight._why(lib), "not on a 16 KB boundary in the APK")

    def test_compressed_4k_elf_is_not_ready_and_has_no_zip_check(self):
        r = self.page([("lib/arm64-v8a/lib4k.so", elf64(0x1000), True)])
        lib = r["libraries"][0]
        self.assertEqual((r["ready"], lib["elf_align"], lib["stored"], lib["zip_aligned_16k"]),
                         (False, 0x1000, False, None))

    def test_compressed_16k_elf_is_ready(self):
        self.assertTrue(self.page([("lib/arm64-v8a/lib.so", elf64(0x4000), True)])["ready"])

    def test_relro_fault_is_not_ready(self):
        for name, compressed in (("compressed", True), ("stored on a 16 KB boundary", False)):
            with self.subTest(name):
                r = self.page([("lib/arm64-v8a/libr.so", GOOGLE_NOT_ALIGNED, compressed)], data_at=16384)
                lib = r["libraries"][0]
                self.assertEqual((r["ready"], lib["ready"], lib["elf_align"], lib["relro_16k"]),
                                 (False, False, 0x4000, False))
                self.assertIn("RELRO", preflight._why(lib))

    def test_relro_compliant_libraries_are_ready(self):
        r = self.page([(f"lib/arm64-v8a/lib{i}.so", elf, True)
                       for i, elf in enumerate((GOOGLE_ALIGNED, GOOGLE_NO_RELRO, GOOGLE_OWN_LOAD))])
        self.assertTrue(r["ready"])
        self.assertEqual([x["relro_16k"] for x in r["libraries"]], [True, None, True])

    def test_32_bit_and_other_paths_are_ignored(self):
        r = self.page([("lib/armeabi-v7a/lib32.so", elf64(0x1000), True),
                       ("lib/arm64-v8a/sub/libx.so", elf64(0x1000), True),
                       ("assets/lib.so", elf64(0x1000), True)])
        self.assertEqual(r, {"native_64bit": False, "ready": True, "libraries": []})


class DevicePageSize(unittest.TestCase):
    def test_getconf_on_android_15_and_later_only(self):
        fake = FakeTools()
        self.addCleanup(fake.close)
        lab = [("NEW35", 35, "15", "Pixel 9"), ("OLD34", 34, "14", "Pixel 8")]
        rules = adb_rules(devices=lab, extra=[
            {"match": ["-s", "NEW35", "getconf", "PAGE_SIZE"], "stdout": "16384\n"},
            {"match": ["-s", "OLD34", "getconf"], "stdout": "4096\n"}])
        fake.add("adb", rules)
        out = json.loads(devdrop(fake, "devices", "--json").stdout)
        pages = {d["id"]: d["page_size"] for d in out["devices"]}
        self.assertEqual(pages, {"NEW35": 16384, "OLD34": None})
        self.assertFalse(any("OLD34" in c and "getconf" in c for c in fake.calls("adb")))
        self.assertIn("16 KB pages", devdrop(fake, "devices").stdout)


class Warnings(unittest.TestCase):
    PAGE = {"native_64bit": True, "ready": False, "libraries": [
        {"path": "lib/arm64-v8a/libfoo.so", "elf_align": 4096, "stored": True, "zip_aligned_16k": True,
         "relro_16k": None, "ready": False}]}

    def test_only_16k_android_devices_with_unready_code(self):
        report = {"platform": "android", "page_16k": self.PAGE}
        dev16 = Device("A", "android", "physical", "ready", page_size=16384)
        dev4 = Device("B", "android", "physical", "ready", page_size=4096)
        (w,) = preflight.warnings(report, dev16)
        self.assertIn("lib/arm64-v8a/libfoo.so (ELF aligned to 4 KB)", w)
        self.assertEqual(preflight.warnings(report, dev4), [])
        self.assertEqual(preflight.warnings({"platform": "android", "page_16k": dict(self.PAGE, ready=True)},
                                            dev16), [])
        self.assertEqual(preflight._why(dict(self.PAGE["libraries"][0], elf_align=None)),
                         "not a readable 64-bit ELF")

    def test_install_record_and_text_carry_the_warning(self):
        for elf, why in ((elf64(0x1000), "ELF aligned to 4 KB"), (GOOGLE_NOT_ALIGNED, "RELRO")):
            with self.subTest(why):
                self.carries(elf, why)

    def carries(self, elf, why):
        fake = FakeTools()
        self.addCleanup(fake.close)
        fake.add("adb", adb_rules(devices=[("P16", 35, "15", "Pixel 9")],
                                  extra=[{"match": ["getconf", "PAGE_SIZE"], "stdout": "16384\n"}]))
        apk = os.path.join(fake.root, "n.apk")
        apk_with_libs(apk, [("lib/arm64-v8a/libfoo.so", elf, True)])
        with zipfile.ZipFile(apk, "a") as z:
            z.writestr("META-INF/CERT.SF", b"x")
        rec = json.loads(devdrop(fake, "install", apk, "--json").stdout)["results"][0]
        self.assertEqual((rec["result"], rec["page_size"]), ("ok", 16384))
        self.assertEqual(len(rec["warnings"]), 1)
        self.assertIn(why, rec["warnings"][0])
        text = devdrop(fake, "install", apk).stdout
        self.assertIn("warning: 16 KB page-size device", text)
        shown = devdrop(fake, "inspect", apk).stdout
        self.assertIn("16k_pages:   NOT ready", shown)
        self.assertIn(why, shown)


if __name__ == "__main__":
    unittest.main()
