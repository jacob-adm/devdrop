# Commands

What each devdrop command does, what `install` checks first, and the exit codes.

```
devdrop devices [--json] [--all] [--to SEL]   list attached devices and their state
devdrop doctor [--json]            check the toolchain; say what to fix on each device
devdrop inspect PATH [--json]      show what an .apk, .aab, .ipa or .app contains
devdrop install PATH [PATH] [--to SEL] [--launch] [--clean] [--dry-run] [--jobs N] [--json]
                [--ks KEYSTORE --ks-alias ALIAS]      (.aab only)
                [--logs DIR [--log-seconds N]] [--watch [--watch-timeout S]]
                [--screenshot DIR [--screenshot-seconds N]] [--url URL]
devdrop launch APP_ID [--to SEL] [--logs DIR [--log-seconds N]] [--jobs N] [--json]
                [--screenshot DIR [--screenshot-seconds N]] [--url URL]
devdrop uninstall APP_ID [--to SEL] [--jobs N] [--json]
devdrop pair HOST:PORT CODE        pair with an Android device over Wi-Fi
devdrop connect [HOST:PORT ...]    connect over Wi-Fi (default: every paired device found by mDNS)
devdrop boot --to SEL [--show] [--boot-timeout S] [--json]
devdrop shutdown [--to SEL] [--json]
```

## devices and doctor

`devices` lists each device once: id, name, platform, kind (physical,
emulator, simulator), model, OS version and state. Only `ready` devices
take installs; any other state names what needs doing, and `doctor` gives
the fix. Simulators are listed when booted; `--all` adds shut-down ones.
`--to SEL` lists only the devices that `--to SEL` would select in `install`, `launch` and the other
commands, with the same selector (for example `--to emulator,simulator`); without it every device is
listed. `--json` lists the same devices.

On a Mac, `doctor` also shows which Xcode is selected (`xcode-select -p`;
every `xcrun` call uses that one) and the installed iOS simulator
runtimes. With none installed no simulator can be listed; `doctor` then
names the command that downloads one, `xcodebuild -downloadPlatform iOS`.
On Linux and Windows, where there is no Xcode, `doctor` says so and does
not count it as a problem. `doctor --json` prints the same checks for a
[script](json.md#doctor).

## inspect

`inspect` reads the build directly, without the platform tools:

- APK: package, version name and code, minimum and target SDK, native
  ABIs, whether it is debuggable, the launcher activity, signing
  schemes (v1, v2 or later), the file size, and the signing
  certificates from the v2 or later signature: `certs` is each one's
  SHA-256, as `apksigner verify --print-certs` shows it, and `cert_ids`
  the short form Android prints in `dumpsys package`.
- Android App Bundle (.aab): the same fields, read from the bundle's
  protobuf manifest. A bundle is signed later, when APKs are built from it.
  For 16 KB pages, `inspect` checks the LOAD and RELRO segments and the zip
  alignment the bundle's `BundleConfig.pb` asks for. A bundle that does not set one
  gets the default of the bundletool version that built it: 4 KB before
  1.17.0, 16 KB since. The libraries of every module are checked, feature
  modules included.
- APK native code and 16 KB memory pages: for each 64-bit library,
  whether every ELF LOAD segment is 16 KB aligned, whether its RELRO segment
  is safe and, if it is stored uncompressed, whether it starts on a 16 KB
  boundary in the APK. RELRO is the part Android makes read-only after
  loading, in whole pages. If it does not end on a 16 KB boundary and
  writable data follows it in the same LOAD segment, that data becomes
  read-only too, and the app crashes when it writes there.
  Newer Android hardware uses 16 KB pages, and Google Play has a 16 KB
  requirement for apps that target Android 15 or later; Google's
  [16 KB page sizes](https://developer.android.com/guide/practices/page-sizes)
  page has the current rules and dates.
- IPA or .app: bundle id, version and build, minimum iOS version, device
  families, whether it is built for devices or the simulator, and the
  embedded provisioning profile: type, team, the device UDIDs it allows
  and when it expires.

## install

`install` sends the build to every selected device at once. Before
touching a device it checks that the build can go there and skips the
device with a plain reason if not: the device is not ready, its API
level is below the app's minSdk, the build has no native code for its
CPU, or the APK is unsigned. For iOS: a simulator build sent to a device
or the reverse, an iOS version below the app's minimum, an iPad-only app
on an iPhone, and for devices a missing, expired or App Store profile,
or a device whose UDID the profile does not list. Installing an APK whose
native code is not 16 KB ready on a 16 KB page-size device goes ahead
with a warning naming each library: on the 16 KB emulator images tested
(Android 15 and 17), such apps installed and ran, on Android 16+ in the
page-size compatibility mode, which shows a warning on first launch.
That was seen with libraries aligned to 4 KB. A library with the RELRO
fault crashed the app at start on the Android 15 image.

On Android, devdrop also asks each device what it already holds and
skips it when Android is certain to refuse the build:

- the installed copy has a newer `versionCode` (a downgrade);
- the installed copy is signed with a different key. This is checked for
  an APK on Android 9 and later, where the device reports the installed
  certificate. After a key rotation the device also lists the earlier
  certificate: an APK signed with the rotated key passes, and one
  signed only with the earlier key passes when the rotation allows
  rollback. Older Android versions and App Bundles are not checked;
- the device has less free storage than the APK's own size.

The first two do not apply with `--clean`, which removes the installed
copy first, and the storage check is left out then too. A device that
does not answer the question is not skipped for it. Anything the device
still refuses is translated (for example a signing-key clash on an older
Android says to use `--clean`).
`--clean` uninstalls the app first, which also removes its data;
`--launch` starts it afterwards.

On Android, devdrop does not take adb's `Success` on trust: it then asks
the device what it holds and fails the device at stage `verify` when the
device says it has no such package, lists a different `versionCode` than
the build's, or (for an APK on Android 9 and later) lists a copy signed
with a key the build is not signed with. The `--json` record carries what
the device listed as `installed`. When the device's answer cannot be
read, the install stays `ok` with the warning `install not confirmed`.
iOS installs are not read back.

With `--dry-run`, `install` stops after those checks. Each device that
would take the build is reported `ok` at stage `preflight` with
`would install; nothing was sent (dry run)` (and `"dry_run": true` in
`--json`); the others are skipped with their reason. Nothing is
installed, uninstalled or launched, and the exit code follows the usual
rule, so a CI job can fail before a release when a device in the lab
would be left out. `--dry-run` cannot be combined with `--watch`;
`--boot` still starts the devices it names.

`install` takes one build, or an Android build and an iOS build
together (`devdrop install app.apk app.ipa`): each device gets the build
for its platform, and the summary, exit code, `--json` and `--junit`
cover both. Each line then names its build, and every `--json` record
carries the build's path in `artifact`. Two builds for the same platform
are a usage error. If the tool for one build's platform is missing,
nothing is sent and the exit code is 4. A build that no selected device
matched is named on stderr and the run exits 1.

Each device's result prints as it
finishes, followed by a count. With `--json`, every result also names
the device's maker, model, kind, OS version and Android API level, so a
failure can be traced to a device family.

iOS devices are driven with `xcrun devicectl` and simulators with
`xcrun simctl`; an `.ipa` is unpacked to its `.app` first. Only booted
simulators are targets. `launch` and `uninstall` take an Android package
name or an iOS bundle id and act on every selected device.

## Launch logs

With `--logs DIR`, `install --launch` and `launch` watch the app for
`--log-seconds` (default 5) after starting it: an app that is no longer
running is reported as failed at stage `running`, with the first crash
line found (an Android `FATAL EXCEPTION`, a Swift `Fatal error`, an
uncaught Objective-C exception) or, when Android native code crashed, the
signal and the library it crashed in, and each device's log for that window
is saved as `DIR/<device>.log` (Android: logcat main and crash buffers;
iOS simulator: the app's process in the unified log). On a physical
iPhone devdrop checks that the app is running; it saves the app's lines
of the device log, and finds the crash line, when the optional
[pymobiledevice3](#optional-pymobiledevice3) tool is installed, and no
log otherwise.

## Checking an update

Some crashes appear only when a new build starts on data an older build left, and a clean install
does not show them. Install the old build and let it run, then install the new one over it:

```sh
devdrop install old.apk --clean --launch --logs logs/old &&
devdrop install new.apk --launch --logs logs/new
```

Without `--clean`, `install` keeps the app's data. The second command fails each device where the
new build exits while devdrop watches it, so the exit code can stop a CI job. Both builds need the
same signing key, and the new one must not have a lower `versionCode`. Use the same `--to` in both
commands.

If the crash depends on something the user saved, such as a setting, make that change between the
two commands, by hand or with your own UI test. To confirm that the update is the cause, install
the new build with `--clean --launch --logs logs/clean`: it should start normally.

This was tried on an Android 15 emulator with three published apps that had a reported crash after
an update. All three were reported as failed. Two needed only the two commands; the third also
needed a saved setting. It was not tried on iOS.

## Opening a link

With `--url URL`, `install --launch` and `launch` open that link in the
app instead of its start screen, to test a deep link on every device at
once. It works with `--logs` and `--screenshot`.

- Android: a `VIEW` intent for the URL, limited to the app's package. If
  no activity of the app declares the link, the device is reported as
  failed with `the app has no activity that opens this URL`.
- iOS simulator: the app is started, then `simctl openurl` hands the URL
  to iOS, which gives it to whichever installed app claims it. A link no
  app claims fails the launch.
- Physical iPhone or iPad: the URL is passed with the launch
  (`devicectl ... --payload-url`).

## Screenshots

With `--screenshot DIR`, `install --launch` and `launch` save what each
device shows `--screenshot-seconds` (default 3) after the app starts, as
`DIR/<device>.png`. With `--logs` as well, the picture is taken after the
log window if that is longer. Android devices and emulators use
`screencap`; iOS simulators use `simctl io`. `devicectl` has no
screenshot command for a physical iPhone or iPad: with the optional
[pymobiledevice3](#optional-pymobiledevice3) tool installed its screen
is saved like the others, and without it the result carries the warning
`no screenshot: not available on a physical iPhone or iPad`.

A screenshot that cannot be taken never changes a result: the device
stays `ok` and the reason is in its warnings. The picture is taken even
when `--logs` finds that the app has exited, so it shows what a user
would see. Each `--json` record names its file in `screenshot`.

## Optional: pymobiledevice3

Apple's `devicectl` cannot read a physical iPhone's log or take its
screenshot. [pymobiledevice3](https://github.com/doronz88/pymobiledevice3)
can. It is not a dependency: when a `pymobiledevice3` command is on
`PATH`, devdrop runs it for those two things on physical iPhones and
iPads, and `doctor` says whether it was found. Without it nothing
changes.

- Install it apart from devdrop, for example `pipx install pymobiledevice3`.
- Connect the iPhone by USB. This is the setup devdrop was tested with
  (iOS 26); it needs no root and no extra pairing. Over the network
  pymobiledevice3 wants its own pairing with the phone first
  (`pymobiledevice3 remote pair`), which devdrop does not do for you.
- `--logs`: the device's log is read from just before the launch until
  the watch ends, and the lines written by the app's own process are
  saved. Debug-level lines are left out.
- A failure of the tool never changes a result: the screenshot becomes a
  warning with the tool's message, and the log is left out.

## App Bundles (.aab)

An `.aab` is installed through
[bundletool](https://developer.android.com/tools/bundletool) (on `PATH`,
or `BUNDLETOOL_JAR` with Java): for each device devdrop builds the APK
set that device needs and installs it. The APKs are signed with `--ks`
and `--ks-alias`, with the keystore password in `DEVDROP_KS_PASS` (and
`DEVDROP_KEY_PASS` if the key's differs); without `--ks`, the Android
debug keystore (`~/.android/debug.keystore`) is used if it exists.
Passwords reach bundletool through files only the user can read, never
on the command line. devdrop does not create keys.

## Settings

`DEVDROP_TOOL_TIMEOUT` sets how many seconds devdrop waits for a single
`adb` or `xcrun` call before treating the device as not responding
(default 30). Installs and boots have their own, longer limits.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | success |
| 1 | a device was skipped or failed, a platform tool failed, or `doctor` found something to fix |
| 2 | usage or configuration error, or a build devdrop cannot read |
| 3 | no device matched `--to` |
| 4 | the platform tools needed were not found (adb, xcrun, or bundletool for an .aab) |
