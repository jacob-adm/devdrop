# SPDX-License-Identifier: Apache-2.0
"""Read what an APK, IPA or .app contains, with the standard library only."""

import datetime
import hashlib
import os
import plistlib
import posixpath
import re
import struct
import zipfile

from devdrop import axml, protoxml


class ArtifactError(ValueError):
    """The file is not a build devdrop can read."""


def _text(value):
    """Plist values are untyped input: report them as text."""
    return value if isinstance(value, str) else str(value)


# What Android accepts in a package name. Anything else is refused: adb hands its arguments to
# the device's shell as one line, so a name with ";" in it would run as a command there.
_PACKAGE = re.compile(r"[A-Za-z0-9_]+(\.[A-Za-z0-9_]+)*")

SIG_BLOCK_MAGIC = b"APK Sig Block 42"   # ends the APK Signing Block (v2+ signatures)


def inspect(path, now=None):
    """Report what a build contains, as a dict, without any platform tool.

    Dispatches on type: .app directory, .apk, .ipa, .aab. `now` fixes the
    clock for profile-expiry checks in tests. Raises ArtifactError for
    anything unreadable, with the path and the cause.
    """
    if os.path.isdir(path) and not path.rstrip("/\\").endswith(".app"):
        raise ArtifactError(f"{path}: a directory must be an .app bundle")
    if not os.path.exists(path):
        raise ArtifactError(f"{path}: not found")
    lower = path.lower()
    try:
        if os.path.isdir(path):
            return _app_dir(path, now)
        if lower.endswith(".apk"):
            return _apk(path)
        if lower.endswith(".ipa"):
            return _ipa(path, now)
        if lower.endswith(".aab"):
            return _aab(path)
    except ArtifactError:
        raise                           # already worded for the user
    except zipfile.BadZipFile as e:
        raise ArtifactError(f"{path}: not a valid zip archive ({e})")
    except axml.AxmlError as e:
        raise ArtifactError(f"{path}: AndroidManifest.xml: {e}")
    except Exception as e:
        # A build is untrusted input: damaged zips, plists and manifests raise
        # many exception types (zlib.error, RuntimeError for "encrypted" entries,
        # ExpatError, TypeError for wrongly typed plist values). Report, never crash.
        raise ArtifactError(f"{path}: unreadable build ({type(e).__name__}: {e})")
    raise ArtifactError(f"{path}: unknown build type (expected .apk, .aab, .ipa or .app)")


# ---------------------------------------------------------------- Android

def _int_or_codename(value):
    """SDK level as int when numeric; otherwise the text as found (a preview codename)."""
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.isdigit():
        return int(value)
    return value  # preview codename such as "VanillaIceCream", or a reference


def _apk_signing(path, names):
    """Signature schemes present: "v1" (JAR signing) and/or "v2+" (APK Signing Block).

    Empty list: the APK is unsigned and Android will refuse it.
    """
    # v1: a .SF signature file under META-INF/.
    v1 = any(n.startswith("META-INF/") and n.upper().endswith(".SF") for n in names)
    v2 = False
    with open(path, "rb") as f:
        f.seek(0, os.SEEK_END)
        size = f.tell()
        # The End of Central Directory record sits in the last 22 bytes + up to 64 KB of comment.
        f.seek(max(0, size - 65557))
        tail = f.read()
    eocd = tail.rfind(b"PK\x05\x06")
    if eocd >= 0 and eocd + 20 <= len(tail):
        cd_offset = struct.unpack_from("<I", tail, eocd + 16)[0]
        # v2+: the signing block sits right before the central directory and ends with its magic.
        if cd_offset >= 16:
            with open(path, "rb") as f:
                f.seek(cd_offset - 16)
                v2 = f.read(16) == SIG_BLOCK_MAGIC
    schemes = (["v1"] if v1 else []) + (["v2+"] if v2 else [])
    return schemes


def _launcher(app):
    """First enabled activity or alias, in manifest order, that the launcher shows."""
    for act in app.children:
        # A disabled alias is invisible to the launcher: picking it makes `am start` fail.
        if act.tag not in ("activity", "activity-alias") or act.attrs.get("enabled") is False:
            continue
        for f in act.find_all("intent-filter"):
            actions = {a.attrs.get("name") for a in f.find_all("action")}
            cats = {c.attrs.get("name") for c in f.find_all("category")}
            if "android.intent.action.MAIN" in actions and "android.intent.category.LAUNCHER" in cats:
                return act.attrs.get("name", "")
    return ""


PAGE_16K = 16384
ABIS_64 = ("arm64-v8a", "x86_64")   # 16 KB pages exist only on 64-bit devices


PT_LOAD, PT_GNU_RELRO, PF_W = 1, 0x6474E552, 2
MAX_SEGMENTS = 65536 // 56   # Android's linker loads no library with more program headers


def _segments(data):
    """Program headers of a 64-bit little-endian ELF as (type, flags, start, end, align); [] if not one.

    start and end are addresses in memory: VirtAddr and VirtAddr + MemSiz.
    """
    # ELF magic, ELFCLASS64 (byte 4 = 2), little-endian (byte 5 = 1); anything else: none.
    if len(data) < 64 or data[:4] != b"\x7fELF" or data[4] != 2 or data[5] != 1:
        return []
    phoff = struct.unpack_from("<Q", data, 0x20)[0]
    entsize, count = struct.unpack_from("<HH", data, 0x36)
    if count > MAX_SEGMENTS:
        return []
    found = []
    for i in range(count):
        at = phoff + i * entsize
        if at + 56 > len(data):
            break                       # truncated header table: use what was read
        kind, flags, _, start, _, _, size, align = struct.unpack_from("<IIQQQQQQ", data, at)
        found.append((kind, flags, start, start + size, align))
    return found


def elf_load_align(data):
    """Smallest PT_LOAD alignment of a 64-bit little-endian ELF, or None if not one."""
    # The weakest segment decides readiness.
    return min((align for kind, _, _, _, align in _segments(data) if kind == PT_LOAD), default=None)


def elf_relro_16k(data):
    """Whether a library's GNU_RELRO segment is safe on 16 KB pages; None when it has none.

    Android makes the whole page with the end of GNU_RELRO read-only. When that
    end is not on a 16 KB boundary and writable data follows in the same LOAD
    segment, the app crashes (SIGSEGV) when it writes there.
    """
    segments = _segments(data)
    relro = [(start, end) for kind, _, start, end, _ in segments if kind == PT_GNU_RELRO]
    if not relro:
        return None
    return not any(end % PAGE_16K and load_start <= start < load_end and end < load_end
                   for start, end in relro
                   for kind, flags, load_start, load_end, _ in segments if kind == PT_LOAD and flags & PF_W)


def _library(path, data, stored, zip_ok):
    """One 64-bit native library's entry in the 16 KB readiness report."""
    align, relro = elf_load_align(data), elf_relro_16k(data)
    return {"path": path, "elf_align": align, "stored": stored, "zip_aligned_16k": zip_ok, "relro_16k": relro,
            "ready": align is not None and align >= PAGE_16K and zip_ok is not False and relro is not False}


def _data_offset(f, info):
    """Where an entry's data starts: after its local header, whose extra field
    can differ in length from the central directory's copy."""
    f.seek(info.header_offset)
    header = f.read(30)
    if len(header) < 30 or header[:4] != b"PK\x03\x04":
        return None
    name_len, extra_len = struct.unpack_from("<HH", header, 26)
    return info.header_offset + 30 + name_len + extra_len


def _page_16k(path, z):
    """16 KB page-size readiness of the 64-bit native libraries in an APK.

    A library is ready when every LOAD segment is aligned to 16 KB, no writable data
    shares a page with the end of its RELRO segment and, if it is stored uncompressed
    (loaded in place), its data starts on a 16 KB boundary.
    """
    libs = []
    with open(path, "rb") as f:
        for info in z.infolist():
            parts = info.filename.split("/")
            # Only lib/<64-bit abi>/<name>.so; 32-bit code never runs on a 16 KB device.
            if len(parts) != 3 or parts[0] != "lib" or parts[1] not in ABIS_64 or not parts[2].endswith(".so"):
                continue
            stored = info.compress_type == zipfile.ZIP_STORED
            zip_ok = None                   # compressed: extracted at install, zip offset irrelevant
            if stored:
                offset = _data_offset(f, info)
                zip_ok = offset is not None and offset % PAGE_16K == 0
            libs.append(_library(info.filename, z.read(info), stored, zip_ok))
    return {"native_64bit": bool(libs), "ready": all(x["ready"] for x in libs), "libraries": libs}


SIGNATURE_IDS = (0x7109871a, 0xf05368c0, 0x1b93ad61)   # signing block entries: scheme v2, v3, v3.1


def _prefixed(buf, at=0):
    """The length-prefixed (uint32) value at `at`, and the offset after it."""
    n = struct.unpack_from("<I", buf, at)[0]
    if at + 4 + n > len(buf):
        raise ValueError("length runs past the end")
    return buf[at + 4:at + 4 + n], at + 4 + n


def _sequence(buf):
    """Every length-prefixed value in buf."""
    out, at = [], 0
    while at < len(buf):
        value, at = _prefixed(buf, at)
        out.append(value)
    return out


def signer_certs(path):
    """The signing certificates (DER) in an APK's Signing Block (schemes v2 and v3), in file order.

    An APK signed with a rotated key carries the old certificate in its v2
    signature and the new one in v3: both are returned. Empty for an APK
    with only a v1 (JAR) signature or a block that cannot be read.
    """
    try:
        with open(path, "rb") as f:
            data = f.read()
        eocd = data.rfind(b"PK\x05\x06")
        cd = struct.unpack_from("<I", data, eocd + 16)[0]
        if eocd < 0 or cd < 32 or data[cd - 16:cd] != SIG_BLOCK_MAGIC:
            return []
        size = struct.unpack_from("<Q", data, cd - 24)[0]
        block = data[cd - size:cd - 24]         # the id-value pairs between the two size fields
        certs, at = [], 0
        while at + 12 <= len(block):
            length, ident = struct.unpack_from("<QI", block, at)
            value = block[at + 12:at + 8 + length]
            at += 8 + length
            if ident not in SIGNATURE_IDS:
                continue
            for signer in _sequence(_prefixed(value)[0]):
                signed = _prefixed(signer)[0]           # signed data: digests, then certificates
                for cert in _sequence(_prefixed(signed, _prefixed(signed)[1])[0]):
                    if cert not in certs:
                        certs.append(cert)
        return certs
    except (OSError, ValueError, struct.error):
        return []


def android_cert_id(cert):
    """A certificate as Android prints it in `dumpsys package` (signatures:[...]).

    That is Java's Arrays.hashCode over the certificate bytes, in hex.
    """
    h = 1
    for byte in cert:
        h = (31 * h + (byte - 256 if byte > 127 else byte)) & 0xFFFFFFFF
    return format(h, "x")


def _android_report(kind, path, root, lib_names, page_16k, signing, certs=()):
    """The report shared by APKs and App Bundles, from the manifest's element tree."""
    if root.tag != "manifest":
        raise ArtifactError(f"{path}: AndroidManifest.xml root is <{root.tag}>, not <manifest>")
    sdk = next(root.find_all("uses-sdk"), None)
    app = next(root.find_all("application"), None)
    package = _text(root.attrs.get("package", ""))
    if not _PACKAGE.fullmatch(package):
        raise ArtifactError(f"{path}: {package!r} is not a valid Android package name")
    # Launcher names may be relative (".Main" or "Main"); make them fully qualified for `am start`.
    launcher = _launcher(app) if app else ""
    if launcher.startswith("."):
        launcher = package + launcher
    elif launcher and "." not in launcher:      # bare class name: relative to the package
        launcher = f"{package}.{launcher}"
    min_sdk = _int_or_codename(sdk.attrs.get("minSdkVersion", 1)) if sdk else 1   # Android's default is 1
    return {
        "type": kind,
        "platform": "android",
        "path": path,
        "id": package,
        "version": _text(root.attrs.get("versionName", "")),
        "build": _text(root.attrs.get("versionCode", "")),
        "min_sdk": min_sdk,
        "target_sdk": _int_or_codename(sdk.attrs.get("targetSdkVersion", min_sdk)) if sdk else min_sdk,
        "abis": sorted({n.split("/")[-2] for n in lib_names}),   # empty: no native code, any ABI
        "debuggable": app.attrs.get("debuggable", False) in (True, "true") if app else False,
        "launcher": launcher,
        "split": _text(root.attrs.get("split", "")),
        "signing": signing,
        "certs": [hashlib.sha256(c).hexdigest() for c in certs],     # as apksigner prints them
        "cert_ids": [android_cert_id(c) for c in certs],             # as the device prints them
        "size": os.path.getsize(path),
        "page_16k": page_16k,
        "page_size_compat": _text(app.attrs.get("pageSizeCompat", "")) if app else "",
    }


def _libs(names, prefix):
    """Native libraries directly under <prefix>lib/<abi>/."""
    depth = prefix.count("/") + 3      # lib/<abi>/<file> below the prefix: nothing nested deeper
    return [n for n in names if n.startswith(prefix + "lib/") and n.endswith(".so") and n.count("/") == depth - 1]


def _apk(path):
    """Report for an .apk: binary manifest, native libraries, 16 KB readiness, signing."""
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        if "AndroidManifest.xml" not in names:
            raise ArtifactError(f"{path}: no AndroidManifest.xml (not an APK)")
        root = axml.parse(z.read("AndroidManifest.xml"))
        page_16k = _page_16k(path, z)
    return _android_report("apk", path, root, _libs(names, ""), page_16k, _apk_signing(path, names),
                           signer_certs(path))


# BundleConfig.pb (bundletool's config.proto): field numbers on the way to the zip alignment
CFG_BUNDLETOOL, CFG_OPTIMIZATIONS = 1, 2
BT_VERSION = 2
OPT_UNCOMPRESS_LIBS = 2
LIBS_ENABLED, LIBS_ALIGNMENT = 1, 2
ALIGN_UNSPECIFIED, ALIGN_16K, ALIGN_64K = 0, 2, 3


def _bundle_libs(config):
    """How bundletool will place native libraries in the APKs: (stored uncompressed, on 16 KB boundaries).

    What the bundle does not set comes from the defaults of the bundletool
    version that built it: uncompressed since 0.6.0, 16 KB since 1.17.0.
    The second value is None for compressed libraries, which have no boundary to keep.
    """
    version, enabled, alignment = "", None, ALIGN_UNSPECIFIED
    for number, wire, value in protoxml.fields(config):
        if number == CFG_BUNDLETOOL and wire == 2:
            for n, w, v in protoxml.fields(value):
                if n == BT_VERSION and w == 2:
                    version = v.decode("utf-8", "replace")
        elif number == CFG_OPTIMIZATIONS and wire == 2:
            for n, w, v in protoxml.fields(value):
                if n == OPT_UNCOMPRESS_LIBS and w == 2:
                    enabled = bool(enabled)      # present: protobuf leaves out a false `enabled`
                    for m, x, setting in protoxml.fields(v):
                        if m == LIBS_ENABLED and x == 0:
                            enabled = bool(setting)
                        elif m == LIBS_ALIGNMENT and x == 0:
                            alignment = setting
    parts = re.fullmatch(r"([0-9]{1,9})\.([0-9]{1,9})\.([0-9]{1,9})(-.+)?", version)
    if parts is None:                            # bundletool refuses such a bundle too
        raise ArtifactError("no valid bundletool version")
    # A pre-release (1.17.0-alpha01) comes before its release.
    built_with = (*map(int, parts.groups()[:3]), parts[4] is None)
    if enabled is None:
        enabled = built_with >= (0, 6, 0, True)
    if not enabled:
        return False, None
    if alignment == ALIGN_UNSPECIFIED:
        return True, built_with >= (1, 17, 0, True)
    return True, alignment in (ALIGN_16K, ALIGN_64K)


def _aab(path):
    """An Android App Bundle: protobuf manifest in base/; signed later, by bundletool."""
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        manifest = "base/manifest/AndroidManifest.xml"
        if manifest not in names:
            raise ArtifactError(f"{path}: no {manifest} (not an App Bundle)")
        root = protoxml.parse(z.read(manifest))
        # Every module, base or feature, is a top-level directory with a manifest of its own.
        modules = [m[1] for m in (re.fullmatch(r"([^/]+)/manifest/AndroidManifest\.xml", n) for n in names) if m]
        libs = [name for module in dict.fromkeys(modules) for name in _libs(names, module + "/")]
        libs_64 = [name for name in libs if name.split("/")[2] in ABIS_64]
        page = []
        if libs_64:
            if "BundleConfig.pb" not in names:
                raise ArtifactError(f"{path}: no BundleConfig.pb (not an App Bundle)")
            try:
                stored, zip_ok = _bundle_libs(z.read("BundleConfig.pb"))
            except ValueError as e:
                raise ArtifactError(f"{path}: BundleConfig.pb: {e}")
        for name in libs_64:
            page.append(_library(name, z.read(name), stored, zip_ok))
    page_16k = {"native_64bit": bool(page), "ready": all(x["ready"] for x in page), "libraries": page}
    return _android_report("aab", path, root, libs, page_16k, None)


# ---------------------------------------------------------------- iOS

def profile_from_bytes(data, now=None):
    """Summarise an embedded.mobileprovision: name, kind, team, device UDIDs, expiry.

    The file is a CMS (PKCS#7) envelope; the signed payload is a plain XML
    plist, so it is cut out by its markers instead of parsing the envelope.
    The signature is not verified: iOS does that at install.
    """
    start = data.find(b"<?xml")
    end = data.find(b"</plist>", start)
    if start < 0 or end < 0:
        raise ArtifactError("embedded.mobileprovision: no property list found")
    try:
        p = plistlib.loads(data[start:end + len(b"</plist>")])
    except Exception as e:
        raise ArtifactError(f"embedded.mobileprovision: unreadable property list ({type(e).__name__}: {e})")
    if not isinstance(p, dict):
        raise ArtifactError("embedded.mobileprovision: property list is not a dictionary")
    now = now or datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    expires = p.get("ExpirationDate")
    devices = p.get("ProvisionedDevices")
    ent = p.get("Entitlements", {})
    # Profile kind, from Apple's fields: enterprise allows all devices, App Store lists none,
    # development allows debugging (get-task-allow), ad-hoc is the rest.
    if p.get("ProvisionsAllDevices"):
        kind = "enterprise"
    elif devices is None:
        kind = "app-store"
    elif ent.get("get-task-allow"):
        kind = "development"
    else:
        kind = "ad-hoc"
    team = p.get("TeamIdentifier") or [""]
    return {
        "name": _text(p.get("Name", "")),
        "kind": kind,
        "team": _text(team[0] if isinstance(team, list) else team),
        "devices": [_text(d) for d in devices] if isinstance(devices, list) else [],
        "all_devices": bool(p.get("ProvisionsAllDevices")),
        "expires": expires.isoformat() + "Z" if isinstance(expires, datetime.datetime) else "",
        "expired": isinstance(expires, datetime.datetime) and expires <= now,
    }


def _ios_report(kind, path, info, profile):
    """The report shared by .ipa and .app, from Info.plist and the profile summary."""
    platforms = info.get("CFBundleSupportedPlatforms") or [info.get("DTPlatformName", "")]
    simulator = any("simulator" in str(p).lower() for p in platforms)
    families = {1: "iphone", 2: "ipad"}
    family_ids = info.get("UIDeviceFamily", [1])   # absent means iPhone only
    if not isinstance(family_ids, list):
        family_ids = [family_ids]
    return {
        "type": kind,
        "platform": "ios",
        "path": path,
        "id": _text(info.get("CFBundleIdentifier", "")),
        "executable": _text(info.get("CFBundleExecutable", "")),
        "version": _text(info.get("CFBundleShortVersionString", "")),
        "build": _text(info.get("CFBundleVersion", "")),
        "min_os": _text(info.get("MinimumOSVersion", "")),
        "families": [families.get(f, _text(f)) for f in family_ids],
        "target": "simulator" if simulator else "device",
        "profile": profile,
    }


def _ipa(path, now):
    """Report for an .ipa: the first Payload/*.app's Info.plist and embedded profile."""
    with zipfile.ZipFile(path) as z:
        apps = sorted({n.split("/")[1] for n in z.namelist()
                       if n.startswith("Payload/") and n.split("/")[1].endswith(".app")})
        if not apps:
            raise ArtifactError(f"{path}: no Payload/*.app (not an IPA)")
        base = posixpath.join("Payload", apps[0])
        try:
            info = plistlib.loads(z.read(base + "/Info.plist"))
        except KeyError:
            raise ArtifactError(f"{path}: {base}/Info.plist missing")
        try:
            prov = z.read(base + "/embedded.mobileprovision")
        except KeyError:
            prov = None                 # simulator and unsigned builds carry no profile
    return _ios_report("ipa", path, info, profile_from_bytes(prov, now) if prov else None)


def _app_dir(path, now):
    """Report for an .app directory (what Xcode builds), read from disk."""
    try:
        with open(os.path.join(path, "Info.plist"), "rb") as f:
            info = plistlib.load(f)
    except FileNotFoundError:
        raise ArtifactError(f"{path}: Info.plist missing")
    except plistlib.InvalidFileException as e:
        raise ArtifactError(f"{path}: Info.plist: {e}")
    prov_path = os.path.join(path, "embedded.mobileprovision")
    profile = None
    if os.path.isfile(prov_path):
        with open(prov_path, "rb") as f:
            profile = profile_from_bytes(f.read(), now)
    return _ios_report("app", path, info, profile)
