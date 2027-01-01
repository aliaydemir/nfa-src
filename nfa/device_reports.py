#!/usr/bin/env python3
"""What the reports of the last scan say about one switch, as JSON.

The Details page lists the findings of its switch with the program of the maps
(html/topology/v2-details.js), which reads the exports of all reports. On a large
fabric these are some ten megabytes: here they come without the other switches.

usage: device_reports.py WEB_ROOT NFA_DIR DEVICE
"""

import json
import sys
from pathlib import Path

import lldp_report

EXPORTS = {"bgp": "bgp", "hardware": "hardware", "flap": "flap", "ber": "ber", "optical": "optical", "mh": "evpn-mh",
           "drift": "config-drift", "routes": "routes", "fabric": "fabric-check", "pfc": "pfc-ecn"}


def _load(path):
    try:
        with open(path, encoding="utf-8") as handle:
            document = json.load(handle)
        return document if isinstance(document, dict) else {}
    except (OSError, ValueError):
        return None


def reports(results, device):
    """{name of the document in v2-details.js: the document with the rows of this switch}"""
    results, wanted, found = Path(results), device.lower(), {}
    is_it = lambda row: any(str(row.get(key) or "").lower() == wanted for key in ("device", "device_a", "device_b"))
    for name, export in EXPORTS.items():
        document = _load(results / f"export/{export}.json")
        if document is not None:
            found[name] = {"generated_at": document.get("generated_at"), "rows": [row for row in document.get("rows") or () if is_it(row)]}
            isolated = ((document.get("extra") or {}).get("evpn") or {}).get("isolated_vnis")
            if isolated:
                found[name]["extra"] = {"evpn": {"isolated_vnis": [row for row in isolated if is_it(row)]}}
    # What the switches at the other end of its segments lack is missing as a backup here
    pairs = {(str(row.get(f"device_{b}") or "").lower(), row.get(f"bond_{b}")) for row in (found.get("mh") or {}).get("rows") or ()
             for a, b in ("ab", "ba") if str(row.get(f"device_{a}") or "").lower() == wanted}
    fabric = _load(results / "export/fabric-check.json") or {}
    if "fabric" in found:
        found["fabric"]["rows"] += [row for row in fabric.get("rows") or () if row.get("check") == "vlan-missing" and not is_it(row)
                                    and (str(row.get("device_a") or "").lower(), row.get("port_a")) in pairs]
    summary = _load(results / "summary/evpn-mh-summary.json")
    if summary is not None:
        found["mlag"] = {"generated_at": summary.get("generated_at"),
                         "mlag_open": [pair for pair in summary.get("mlag_open") or () if wanted in map(str.lower, pair["switches"])]}
    duplicate, loops = _load(results / "export/duplicate.json"), _load(results / "summary/duplicate-summary.json")
    if duplicate is not None:
        found["duplicate"] = {
            "generated_at": duplicate.get("generated_at"),
            "rows": [row for row in duplicate.get("rows") or () if (row.get("finding_type") == "ip" or row.get("kind") == "confirmed")
                     and wanted in str(row.get("hosts") or "").lower().split()],
            "open_loops": [loop for loop in (loops or {}).get("open_loops") or () if wanted in map(str.lower, loop["switches"])]}
    logs = _load(results / "log_summary.json")
    if logs is not None:
        found["logs"] = {**{key: logs[key] for key in ("generated_epoch", "generated_at", "timestamp") if key in logs},
                         "device_counts": {name: counts for name, counts in (logs.get("device_counts") or {}).items() if name.lower() == wanted}}
    return found


def wiring(report_path, device):
    """The cables of the switch as the maps count them: how many are not as designed, and whether one is missing."""
    try:
        report = lldp_report.load_lldp_report(report_path)
    except (OSError, ValueError):
        return {}
    failed = [row for row in report.rows if row.local_device.lower() == device.lower() and row.status == "Fail"]
    return {"problems": len(failed), "missing": any(row.port_status == "DOWN" for row in failed)}


if __name__ == "__main__":
    web_root, nfa_dir, name = sys.argv[1:]
    print(json.dumps({"success": True, "reports": reports(Path(web_root) / "monitor-results", name),
                      "wiring": wiring(Path(nfa_dir) / "lldp-results/lldp_results.ini", name)}))
