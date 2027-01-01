# SPDX-License-Identifier: Apache-2.0
"""Android App Bundles: protobuf manifest, inspect, signing and install through bundletool."""

import json
import os
import stat
import tempfile
import unittest
from unittest import mock

from devdrop import artifact, axml, bundle, protoxml
from tests import builders as b
from tests.fakes import FakeTools
from tests.test_devices import devdrop
from tests.test_install import adb_rules
from tests.test_pages import GOOGLE_ALIGNED, GOOGLE_NOT_ALIGNED, elf64


class ProtoXml(unittest.TestCase):
    def test_same_tree_as_the_binary_xml_reader(self):
        for strip in (False, True):
            with self.subTest(strip_names=strip):
                m = b.manifest(before=(b.launcher_alias(".Off", False), b.launcher_alias(".On", True)))
                proto = protoxml.parse(b.proto_xml(m, strip))
                binary = axml.parse(b.axml(m, strip_names=strip))

                def flat(e):
                    return [(e.tag, e.attrs)] + [x for c in e.children for x in flat(c)]
                self.assertEqual(flat(proto), flat(binary))

    def test_typed_values(self):
        root = protoxml.parse(b.proto_xml(("manifest", [("versionCode", b.INT, 7), ("flag", b.BOOL, False),
                                                        ("ref", b.REF, 0x7F010001), ("hex", b.HEX, 0xFFFFFFFF)], [])))
        self.assertEqual(root.attrs, {"versionCode": 7, "flag": False, "ref": "@0x7f010001", "hex": -1})

    def test_damaged_input(self):
        good = b.proto_xml(b.manifest())
        for bad in (good[:5], good[:-3], b"\x0f\x00", b"\xff" * 12, b"\x12\x00"):
            with self.subTest(bad=bad[:8]):
                with self.assertRaises(axml.AxmlError):
                    protoxml.parse(bad)
        deep = b""
        for _ in range(100):
            deep = b._pb(1, 2, b._pb(3, 2, b"x") + b._pb(5, 2, deep))
        with self.assertRaisesRegex(axml.AxmlError, "too deeply"):
            protoxml.parse(deep)


class InspectBundle(unittest.TestCase):
    def setUp(self):
        self._t = tempfile.TemporaryDirectory()
        self.addCleanup(self._t.cleanup)
        self.path = os.path.join(self._t.name, "app.aab")

    def test_report(self):
        b.aab(self.path, b.manifest(min_sdk=26, version_code=9), libs=[
            ("arm64-v8a/libok.so", elf64(0x4000)), ("x86_64/lib4k.so", elf64(0x1000)),
            ("armeabi-v7a/lib32.so", b"\x7fELF\x01")])
        r = artifact.inspect(self.path)
        self.assertEqual((r["type"], r["id"], r["build"], r["min_sdk"], r["launcher"], r["signing"]),
                         ("aab", "com.example.app", "9", 26, "com.example.app.MainActivity", None))
        self.assertEqual(r["abis"], ["arm64-v8a", "armeabi-v7a", "x86_64"])
        self.assertEqual((r["page_16k"]["ready"], [x["ready"] for x in r["page_16k"]["libraries"]]),
                         (False, [True, False]))
        fake = FakeTools()
        self.addCleanup(fake.close)
        self.assertIn("signing:     at install (bundletool)", devdrop(fake, "inspect", self.path).stdout)

    def page(self, config, elf=0x4000):
        b.aab(self.path, b.manifest(), libs=[("arm64-v8a/lib.so", elf64(elf))], config=config)
        page = artifact.inspect(self.path)["page_16k"]
        return page["ready"], page["libraries"][0]["stored"], page["libraries"][0]["zip_aligned_16k"]

    def test_zip_alignment_the_bundle_asks_for(self):
        # Expected values are what bundletool 1.18.3 put in the APKs it built from such bundles.
        unset, k4, k16, k64 = 0, 1, 2, 3
        ready, not_ready, compressed = (True, True, True), (False, True, False), (True, False, None)
        for version, uncompress, want in (
                ("0.5.0", None, compressed), ("0.5.0", (True, unset), not_ready),
                ("0.6.0", None, not_ready),
                ("1.16.0", None, not_ready), ("1.16.0", (True, unset), not_ready),
                ("1.16.0", (True, k4), not_ready), ("1.16.0", (True, k16), ready), ("1.16.0", (True, k64), ready),
                ("1.16.0", (False, unset), compressed), ("1.16.0", (False, k4), compressed),
                ("1.17.0-alpha01", None, not_ready),
                ("1.17.0", None, ready), ("1.17.0", (True, unset), ready), ("1.17.0", (True, k4), not_ready),
                ("1.18.3", None, ready), ("1.18.3", (True, k4), not_ready), ("1.18.3", (False, k4), compressed)):
            with self.subTest(version=version, uncompress=uncompress):
                self.assertEqual(self.page(b.bundle_config(version, uncompress)), want)

    def test_16k_zip_alignment_does_not_excuse_4k_segments(self):
        self.assertEqual(self.page(b.bundle_config(uncompress=(True, 2)), elf=0x1000), (False, True, True))
        self.assertEqual(self.page(b.bundle_config(uncompress=(False, 0)), elf=0x1000), (False, False, None))

    def test_relro_fault_is_reported_in_every_module(self):
        for name, base, feature, ready in (("none", GOOGLE_ALIGNED, GOOGLE_ALIGNED, True),
                                           ("base", GOOGLE_NOT_ALIGNED, GOOGLE_ALIGNED, False),
                                           ("feature", GOOGLE_ALIGNED, GOOGLE_NOT_ALIGNED, False)):
            with self.subTest(fault_in=name):
                b.aab(self.path, b.manifest(), libs=[("arm64-v8a/libbase.so", base)],
                      config=b.bundle_config(uncompress=(True, 2)),
                      extra=dict(self.FEATURE, **{"feature1/lib/arm64-v8a/libfeat.so": feature}))
                page = artifact.inspect(self.path)["page_16k"]
                self.assertEqual((page["ready"], [x["relro_16k"] for x in page["libraries"]]),
                                 (ready, [base is GOOGLE_ALIGNED, feature is GOOGLE_ALIGNED]))
                fake = FakeTools()
                self.addCleanup(fake.close)
                out = devdrop(fake, "inspect", self.path).stdout
                self.assertEqual("writable data follows" in out, not ready)

    FEATURE = {"feature1/manifest/AndroidManifest.xml": b.proto_xml(b.manifest())}

    def test_libraries_in_feature_modules(self):
        k16, k4 = b.bundle_config(uncompress=(True, 2)), b.bundle_config(uncompress=(True, 1))
        base = [("arm64-v8a/libok.so", elf64(0x4000))]
        # Expected values are what bundletool 1.18.3 put in the APKs it built from such bundles.
        for libs, feature_align, config, ready in (
                (base, 0x4000, k16, True), (base, 0x1000, k16, False), (base, 0x4000, k4, False),
                ((), 0x4000, k16, True), ((), 0x1000, k16, False), ((), 0x4000, k4, False)):
            with self.subTest(base=bool(libs), feature_align=feature_align, ready=ready):
                extra = dict(self.FEATURE, **{"feature1/lib/arm64-v8a/libfeat.so": elf64(feature_align)})
                b.aab(self.path, b.manifest(), libs=libs, config=config, extra=extra)
                r = artifact.inspect(self.path)
                self.assertEqual((r["page_16k"]["ready"], r["abis"]), (ready, ["arm64-v8a"]))
                self.assertIn("feature1/lib/arm64-v8a/libfeat.so", [x["path"] for x in r["page_16k"]["libraries"]])

    def test_not_ready_names_the_feature_module(self):
        for align, config, why in ((0x1000, b.bundle_config(), "ELF aligned to 4 KB"),
                                   (0x4000, b.bundle_config(uncompress=(True, 1)), "the bundle asks for 4 KB")):
            with self.subTest(why=why):
                b.aab(self.path, b.manifest(), config=config,
                      extra=dict(self.FEATURE, **{"feature1/lib/arm64-v8a/libfeat.so": elf64(align)}))
                fake = FakeTools()
                self.addCleanup(fake.close)
                self.assertIn(f"feature1/lib/arm64-v8a/libfeat.so: {why}", devdrop(fake, "inspect", self.path).stdout)

    def test_a_directory_without_a_manifest_is_not_a_module(self):
        b.aab(self.path, b.manifest(), extra={"BUNDLE-METADATA/lib/arm64-v8a/lib.so": elf64(0x1000)})
        r = artifact.inspect(self.path)
        self.assertEqual((r["page_16k"], r["abis"]), ({"native_64bit": False, "ready": True, "libraries": []}, []))

    def test_not_ready_names_the_alignment(self):
        self.page(b.bundle_config(uncompress=(True, 1)))
        fake = FakeTools()
        self.addCleanup(fake.close)
        out = devdrop(fake, "inspect", self.path).stdout
        self.assertIn("16k_pages:   NOT ready", out)
        self.assertIn("base/lib/arm64-v8a/lib.so: the bundle asks for 4 KB zip alignment", out)

    def test_unreadable_config_is_an_error(self):
        for config in (b"", b.bundle_config("dev"), b.bundle_config("1.17"), b.bundle_config()[:-2]):
            with self.subTest(config=config), self.assertRaisesRegex(artifact.ArtifactError, "BundleConfig.pb: "):
                self.page(config)
        b.aab(self.path, b.manifest(), config=b"")          # no native code: nothing to align
        self.assertTrue(artifact.inspect(self.path)["page_16k"]["ready"])

    def test_not_a_bundle(self):
        b.apk(self.path, b.axml(b.manifest()))
        with self.assertRaisesRegex(artifact.ArtifactError, "not an App Bundle"):
            artifact.inspect(self.path)


class Signing(unittest.TestCase):
    def setUp(self):
        self._t = tempfile.TemporaryDirectory()
        self.addCleanup(self._t.cleanup)
        self.dir = self._t.name
        self.ks = os.path.join(self.dir, "k.jks")
        open(self.ks, "w").close()

    def test_keystore_passwords_go_to_private_files(self):
        s = bundle.signing(self.ks, "a", self.dir, env={"DEVDROP_KS_PASS": "s3cret"})
        self.assertEqual((s.keystore, s.alias), (self.ks, "a"))
        for f, want in ((s.ks_pass_file, "s3cret"), (s.key_pass_file, "s3cret")):
            with open(f) as fh:
                self.assertEqual(fh.read(), want)
            if os.name != "nt":
                self.assertEqual(stat.S_IMODE(os.stat(f).st_mode), 0o600)
        s = bundle.signing(self.ks, "a", self.dir, env={"DEVDROP_KS_PASS": "x", "DEVDROP_KEY_PASS": "y"})
        with open(s.key_pass_file) as fh:
            self.assertEqual(fh.read(), "y")

    def test_errors(self):
        cases = [((self.ks, None, {}), "needs --ks-alias"),
                 ((self.ks + "x", "a", {}), "not found"),
                 ((self.ks, "a", {}), "DEVDROP_KS_PASS")]
        for args, msg in cases:
            with self.subTest(msg=msg), self.assertRaisesRegex(bundle.BundleError, msg):
                bundle.signing(args[0], args[1], self.dir, env=args[2])

    def test_debug_keystore_or_a_clear_error(self):
        # "~" is HOME on Unix and USERPROFILE on Windows: point both at the temp dir.
        with mock.patch.dict(os.environ, {"HOME": self.dir, "USERPROFILE": self.dir}):
            with self.assertRaisesRegex(bundle.BundleError, "needs a signing key"):
                bundle.signing(None, None, self.dir, env={})
            os.makedirs(os.path.join(self.dir, ".android"))
            open(os.path.join(self.dir, ".android", "debug.keystore"), "w").close()
            s = bundle.signing(None, None, self.dir, env={})
            self.assertEqual(s.alias, "androiddebugkey")

    def test_find_bundletool(self):
        fake = FakeTools()
        self.addCleanup(fake.close)
        jar = os.path.join(self.dir, "bt.jar")
        empty = {"PATH": fake.bin}
        with self.assertRaisesRegex(bundle.BundletoolMissing, "BUNDLETOOL_JAR"):
            bundle.find_bundletool(dict(empty, BUNDLETOOL_JAR=jar))
        open(jar, "w").close()
        with self.assertRaisesRegex(bundle.BundletoolMissing, "java is not on PATH"):
            bundle.find_bundletool(dict(empty, BUNDLETOOL_JAR=jar))
        with self.assertRaisesRegex(bundle.BundletoolMissing, "bundletool not found"):
            bundle.find_bundletool(empty)
        java = fake.add("java", [{"match": []}])
        found = bundle.find_bundletool(dict(empty, BUNDLETOOL_JAR=jar))
        self.assertEqual([os.path.normcase(found[0])] + found[1:], [os.path.normcase(java), "-jar", jar])
        tool = fake.add("bundletool", [{"match": []}])
        self.assertEqual([os.path.normcase(p) for p in bundle.find_bundletool(empty)], [os.path.normcase(tool)])


class InstallBundle(unittest.TestCase):
    def setUp(self):
        self.fake = FakeTools()
        self.addCleanup(self.fake.close)
        self.aab = os.path.join(self.fake.root, "app.aab")
        b.aab(self.aab, b.manifest(min_sdk=26), libs=[("arm64-v8a/libok.so", elf64(0x4000))])
        self.ks = os.path.join(self.fake.root, "k.jks")
        open(self.ks, "w").close()
        self.env = {"DEVDROP_KS_PASS": "pw"}
        self.fake.add("adb", adb_rules())

    def run_install(self, *extra):
        return devdrop(self.fake, "install", self.aab, "--ks", self.ks, "--ks-alias", "a", "--json", *extra,
                       env_extra=self.env)

    def test_acceptance_per_device_apk_sets_and_skip(self):
        self.fake.add("bundletool", [
            {"match": ["build-apks"], "stdout": ""},
            {"match": ["install-apks"], "stdout": "The APKs have been extracted in the directory: /tmp/x\n"}])
        out = json.loads(self.run_install("--launch").stdout)
        recs = {r["id"]: r for r in out["results"]}
        self.assertEqual((recs["AAA111"]["result"], recs["AAA111"]["stage"]), ("ok", "launch"))
        self.assertEqual(recs["CCC333"]["reason"], "API 23 < minSdk 26")
        calls = self.fake.calls("bundletool")
        built = sorted(next(a for a in c if a.startswith("--device-id=")) for c in calls if c[0] == "build-apks")
        self.assertEqual(built, ["--device-id=AAA111", "--device-id=BBB222"])
        for c in calls:
            self.assertFalse(any("pw" == a.split(":", 1)[-1] for a in c), "password leaked into argv")
        self.assertTrue(any(a.startswith("--ks-pass=file:") for a in calls[0]))

    def test_bundletool_and_install_failures(self):
        self.fake.add("bundletool", [
            {"match": ["build-apks", "--device-id=AAA111"], "rc": 1,
             "stderr": "[BT:1.18.3] Error: Incorrect keystore password.\n"},
            {"match": ["build-apks"], "stdout": ""},
            {"match": ["install-apks", "--device-id=BBB222"], "rc": 1,
             "stderr": "Failure [INSTALL_FAILED_UPDATE_INCOMPATIBLE: signatures do not match]\n"}])
        recs = {r["id"]: r for r in json.loads(self.run_install().stdout)["results"]}
        self.assertEqual((recs["AAA111"]["stage"], recs["AAA111"]["reason"]),
                         ("build-apks", "Incorrect keystore password."))
        self.assertEqual(recs["BBB222"]["stage"], "install")
        self.assertIn("use --clean", recs["BBB222"]["reason"])

    def test_missing_tool_or_key_stops_before_any_device(self):
        r = self.run_install()
        self.assertEqual(r.returncode, 4)
        self.assertIn("bundletool not found", r.stderr)
        self.fake.add("bundletool", [{"match": []}])
        r = devdrop(self.fake, "install", self.aab, "--ks", self.ks, env_extra=self.env)
        self.assertEqual((r.returncode, "needs --ks-alias" in r.stderr), (2, True))
        self.assertEqual(self.fake.calls("bundletool"), [])


if __name__ == "__main__":
    unittest.main()
