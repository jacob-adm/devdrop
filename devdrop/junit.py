# SPDX-License-Identifier: Apache-2.0
"""JUnit XML for a devdrop run: one testcase per device, so CI dashboards show each device."""

import re
import xml.etree.ElementTree as ET

# Characters XML 1.0 cannot hold even escaped: one in a device name or reason makes CI parsers
# refuse the whole file. Written as \xNN instead, as the terminal output does.
_NOT_XML = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")


def _xml(text):
    """text with the characters XML cannot hold replaced by \\xNN."""
    return _NOT_XML.sub(lambda m: f"\\x{ord(m.group()):02x}", str(text))


def write(path, command, records):
    """Write one <testsuite> for this run; skipped and failed devices carry devdrop's reason."""
    failures = sum(r["result"] == "failed" for r in records)
    skipped = sum(r["result"] == "skipped" for r in records)
    total = sum(r.get("seconds", 0) for r in records)  # summed device time, not wall time
    suite = ET.Element("testsuite", name=f"devdrop {command}", tests=str(len(records)),
                       failures=str(failures), errors="0", skipped=str(skipped), time=f"{total:.1f}")
    for r in records:
        # classname groups devices in CI views: android.emulator, ios.physical, ...
        case = ET.SubElement(suite, "testcase", name=_xml(r.get("name") or r["id"]),
                             classname=f"{r['platform']}.{r.get('kind') or 'device'}",
                             time=f"{r.get('seconds', 0):.1f}")
        message = _xml(f"{r['stage']}: {r['reason']}" if r.get("reason") else r["stage"])
        if r["result"] == "failed":
            ET.SubElement(case, "failure", message=message, type=r["stage"]).text = message
        elif r["result"] == "skipped":
            ET.SubElement(case, "skipped", message=message)
        # Device facts, warnings and the log path go to system-out so a CI page shows them per device.
        details = [f"device: {r['id']}"]
        details += [f"{k}: {r[k]}" for k in ("manufacturer", "model", "os_version", "api") if r.get(k)]
        details += [f"warning: {w}" for w in r.get("warnings", [])]
        if r.get("log"):
            details.append(f"log: {r['log']}")
        if r.get("screenshot"):
            details.append(f"screenshot: {r['screenshot']}")
        ET.SubElement(case, "system-out").text = _xml("\n".join(details))
    # Wrapped in <testsuites>: the root most CI parsers expect.
    tree = ET.ElementTree(ET.Element("testsuites"))
    tree.getroot().append(suite)
    ET.indent(tree)
    tree.write(path, encoding="utf-8", xml_declaration=True)
