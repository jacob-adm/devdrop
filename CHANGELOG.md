# Changelog

## 0.7.0 - 2027-01-01

- A crash in an Android app's native code is reported with its cause: the
  signal, the library and function it crashed in, and the abort message, such
  as `Fatal signal 11 (SIGSEGV) in libfoo.so, load`. The reason was only
  `app exited within 5s`, with the cause left in the log.
- When Android refuses a call and the app crashes, the reason is the refusal,
  such as a `SecurityException` and its message. It was `Remote stack trace:`,
  which says nothing.
- `inspect` checks the RELRO segment of each 64-bit library for 16 KB pages,
  the third check on Google's page. It called a library ready when Android
  would make some of its writable data read-only on a 16 KB device, which
  crashes the app. Such a build is now NOT ready, and `install` warns about
  it on a 16 KB device. In `--json`, each library has a new field,
  `relro_16k`.
- `doctor` no longer counts the missing Xcode as a problem on Linux and
  Windows. It ended with exit 1 on every such machine, also when Android was
  ready.
- `doctor --json` prints its checks as one JSON document.

## 0.6.1 - 2026-12-24

- `inspect` reads the native libraries of every module in an `.aab`. It
  read only those of the base module, so a feature module with a library
  that is not 16 KB ready went unnoticed. `abis` covers every module too,
  so when only a feature module has native code, `install` skips a device
  whose CPU it does not support.

## 0.6.0 - 2026-12-24

- `inspect` checks the zip alignment an `.aab` asks for. It looked only at
  the LOAD segments of the libraries, so it called a bundle 16 KB ready
  when the APKs built from it store them on 4 KB boundaries. Such a bundle
  is now NOT ready, and `install` warns about it on a 16 KB device. In
  `--json`, `stored` and `zip_aligned_16k` now have values for an `.aab`;
  they were always null.
- An `.aab` with 64-bit native code and a missing or damaged
  `BundleConfig.pb` is refused (exit 2), as bundletool does.

## 0.5.2 - 2026-12-24

- Security: an `.ipa` could have one app checked and another installed. With
  two apps in it, `install` now installs the one `inspect` reads. An `.ipa`
  with two entries that are one file on a Mac, such as `Info.plist` and
  `info.plist`, is refused (exit 2).
- A damaged entry in an `.ipa` is an error with exit 2. It ended in a
  traceback with exit 1, the status for a skipped or failed device, and
  `--json` printed nothing.
- `--junit` writes control characters in device text as `\xNN`, so XML
  readers accept the file.
- A device property or `versionCode` with a digit such as `²` counts as
  unknown. It ended the run with a traceback.

## 0.5.1 - 2026-12-22

- Security: a crafted build could run commands on a connected Android
  device. adb passes its `shell` arguments to the device's shell as one
  line, and devdrop put the build's package name in that line as it was,
  even with `--dry-run`. A build whose package name Android would not
  accept is now refused before any device is asked (exit 2), and every
  package and activity name sent to the device's shell is quoted.
- `--launch` starts a launcher activity that is an inner class
  (`Main$Inner`): the device's shell no longer expands the `$`.

## 0.5.0 - 2026-11-28

- `devices` takes `--to SEL`, the selector `install`, `launch` and the other
  commands take, and lists only the devices it selects (`--json` too). For
  example `devdrop devices --to emulator,simulator` leaves physical devices
  out. Without `--to` the output is unchanged.

## 0.4.0 - 2026-11-27

- Android installs are confirmed: after adb reports success, devdrop
  reads back what the device holds and fails the device at the new stage
  `verify` when the app is missing, its `versionCode` differs from the
  build's, or (an APK on Android 9 and later) it is signed with another
  key. `--json` records carry what the device listed as `installed`. An
  answer that cannot be read leaves the install `ok` with the warning
  `install not confirmed`.

## 0.3.4 - 2026-11-21

- A second Ctrl-C during an install stops at once, as the 0.3.1 notes
  first said: devdrop ends the `adb` and `xcrun` calls under way and
  exits with code 130. Since 0.3.1 it waited for them to return.

## 0.3.3 - 2026-11-20

- Docs corrected to what was tested. A second Ctrl-C during `--watch`
  does not stop at once, as the 0.3.1 notes said: devdrop exits with
  code 130 once the installs under way have returned. The README names
  what devdrop has and has not been run on and gives measured install
  times; "Not tested" in `docs/testing.md` now lists tablets and iPads,
  `pair`, real `adb` on Windows and Linux, vendor Android builds and
  older Xcode versions.
- The signing-key check follows key rotation as the device does: an APK
  signed only with the key from before a rotation is skipped unless the
  rotation allows rollback. It was reported as installable, and the
  device then refused it.

## 0.3.2 - 2026-11-20

- The signing-key check before an install now covers Android 9 and
  later (it was Android 15 and later).

## 0.3.1 - 2026-11-20

- `install --watch`: an install under way when Ctrl-C arrives now
  finishes and is in the summary. It used to complete on the device but
  be missing from the results.
- `--logs` on a physical iPhone with pymobiledevice3: an app that
  crashed is reported as failed when its log holds the crash line. iOS
  can list a process for the app again right after a crash, which made
  the crash read as "running".

## 0.3.0 - 2026-11-20

- `install --dry-run`: checks the build against every selected device
  and reports which would take it and which would be skipped, without
  installing or launching anything.
- `install` asks each Android device what it already holds and skips it
  before sending when the installed copy has a newer `versionCode`, is
  signed with a different key (APKs on Android 15 and later), or the
  device has less free storage than the APK's size. These were reported
  only after the device refused the upload.
- `inspect` shows an APK's signing certificates (`certs`, `cert_ids`)
  and file size.
- `install` accepts an Android build and an iOS build in one run:
  `devdrop install app.apk app.ipa`. Each device gets its platform's
  build and one report covers both. Every `--json` install record now
  has `artifact`, the path of the build it was for.
- New page, `docs/json.md`: every `--json` field of every command, what
  stays stable between releases, and a short sequence for scripts and
  coding agents. A test keeps the page and the output in step.
- `--logs` and `--screenshot` on a physical iPhone or iPad, when the
  optional `pymobiledevice3` tool is on `PATH`: the app's lines of the
  device log are saved and checked for a crash, and the screen is saved
  as a PNG. Without the tool nothing changes. `doctor` says whether it
  was found.

## 0.2.0 - 2026-11-20

- `doctor` shows which Xcode `xcode-select` points at and the installed
  iOS simulator runtimes, with the command to download one when there
  is none.
- `--url URL` on `install --launch` and `launch`: opens a link in the app
  on every device, for testing deep links.
- `--screenshot DIR` on `install --launch` and `launch`: saves what each
  Android device, emulator and iOS simulator shows after the app starts,
  one PNG per device. A physical iPhone gets a warning instead.

## 0.1.1 - 2026-11-19

- `install --watch` waits until a newly seen Android device has finished
  booting. adb lists a device as ready a few seconds before Android can
  take an install; the watch used to install in that gap, fail with
  "Can't find service: package" and not try that device again.

## 0.1.0 - 2026-11-15

First release. devdrop installs one mobile build on every attached
Android and iOS device, emulator and simulator, with the platform tools
already on the machine and no Python dependencies.

- `devices` and `doctor`: one list of Android devices (adb) and iPhones,
  iPads and simulators (devicectl, simctl), with each device's state and
  what to fix when it is not ready.
- `inspect`: what an `.apk`, `.aab`, `.ipa` or `.app` contains, read with
  the standard library: versions, SDK and iOS minimums, native ABIs and
  16 KB page-size readiness, signing, the launcher activity, and the
  provisioning profile's type, devices and expiry.
- `install`, `launch`, `uninstall` on every selected device at once, with
  a check before each install that skips devices the build cannot go on
  and says why, and plain reasons for install failures.
- App Bundles (`.aab`) through bundletool: each device gets the APK set
  built for it.
- `boot` and `shutdown` for emulators and simulators; `install --boot`.
- `pair` and `connect` over Wi-Fi; `install --watch` installs on devices
  as they appear.
- `--to` selectors (platform, kind, API or iOS version, names, groups,
  ids, patterns) and `devdrop.toml` aliases and groups.
- `--logs DIR` on `install --launch` and `launch`: watches each app after
  it starts, reports a crash with its cause, and saves each device's log.
- `--junit FILE`: one JUnit testcase per device, for CI dashboards.
- Tested end to end on Android emulators (API 23 to 37, including 16 KB
  page-size images), iOS 18.5 and 26.3 simulators, and a physical iPhone
  with a development-signed build.
