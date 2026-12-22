# SPDX-License-Identifier: Apache-2.0
"""Nothing a build or the command line names can run as a command on a device.

adb joins everything after "shell" into one line, which the device's shell parses.
"""

import os
import shlex
import subprocess
import tempfile
import unittest

from devdrop import artifact
from tests import builders as b
from tests.fakes import FakeTools
from tests.test_devices import devdrop
from tests.test_install import adb_rules

HOSTILE = "com.x;reboot"


def device_words(call):
    """The words the device's shell makes of one `adb ... shell ARGS` call; ; & | ( ) < > stand alone."""
    line = " ".join(call[call.index("shell") + 1:])
    lexer = shlex.shlex(line, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    return list(lexer)


class DeviceShell(unittest.TestCase):
    def setUp(self):
        self.fake = FakeTools()
        self.addCleanup(self.fake.close)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.apk = os.path.join(tmp.name, "app.apk")

    def shell_calls(self):
        return [c for c in self.fake.calls("adb") if "shell" in c]

    def test_a_build_with_an_unsafe_package_name_is_refused_before_adb_runs(self):
        self.fake.add("adb", adb_rules())
        for name in (HOSTILE, "com.x$(reboot)", "com.x`reboot`", "com.x reboot", "com.x\nreboot", "-p", ""):
            with self.subTest(name=name):
                b.apk(self.apk, b.axml(b.manifest(package=name)), v2=True)
                r = devdrop(self.fake, "install", self.apk, "--dry-run")
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                self.assertIn("is not a valid Android package name", r.stderr)
        self.assertEqual([c for c in self.shell_calls() if "dumpsys" in c], [])

    def test_ordinary_names_are_accepted(self):
        for name in ("com.example.app", "com.example.app_2", "Com.Example.App", "android"):
            with self.subTest(name=name):
                b.apk(self.apk, b.axml(b.manifest(package=name)), v2=True)
                self.assertEqual(artifact.inspect(self.apk)["id"], name)

    def test_a_package_typed_on_the_command_line_stays_one_word(self):
        self.fake.add("adb", adb_rules())
        devdrop(self.fake, "launch", HOSTILE)
        devdrop(self.fake, "launch", HOSTILE, "--url", "https://example.com/?a=1&b=2")
        named = [device_words(c) for c in self.shell_calls() if any("reboot" in a for a in c)]
        self.assertTrue(named)
        for words in named:
            self.assertIn(HOSTILE, words)
            self.assertNotIn(";", words)

    def test_the_manifests_launcher_stays_one_word(self):
        """The fallback activity comes from the build; an inner class has a "$" the shell would expand."""
        silent = [{"match": ["resolve-activity"], "stdout": "No activity found\n"}]
        for activity in ("com.example.app.Main;reboot", "com.example.app.Main$Inner"):
            with self.subTest(activity=activity):
                fake = FakeTools()
                self.addCleanup(fake.close)
                fake.add("adb", adb_rules(extra=silent))
                b.apk(self.apk, b.axml(b.manifest(launcher=activity)), v2=True)
                devdrop(fake, "install", self.apk, "--launch")
                starts = [c for c in fake.calls("adb") if "start" in c]
                self.assertTrue(starts)
                for call in starts:
                    self.assertEqual(device_words(call), ["am", "start", "-n", "com.example.app/" + activity])

    @unittest.skipIf(os.name == "nt", "needs a POSIX shell")
    def test_an_inner_class_survives_a_real_shell(self):
        self.fake.add("adb", adb_rules(extra=[
            {"match": ["resolve-activity"], "stdout": "com.example.app/.Main$Inner\n"}]))
        devdrop(self.fake, "launch", "com.example.app")
        start = next(c for c in self.shell_calls() if "start" in c)
        self.assertEqual(start[-2], "-n")
        out = subprocess.run(["sh", "-c", "printf %s " + start[-1]], capture_output=True, text=True).stdout
        self.assertEqual(out, "com.example.app/.Main$Inner")


if __name__ == "__main__":
    unittest.main()
