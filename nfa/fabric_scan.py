"""Read the project inventory and nightly Fabric Deploy scan results."""

from datetime import datetime, timezone
import json
from pathlib import Path
import re
import shlex
import sys
import time


def inventory_hosts(inventory):
    """Return literal switch names, or None if Ansible must expand them."""
    for name in ("inventory.ini", "hosts"):
        path = inventory / name
        if not path.is_file():
            continue
        hosts = set()
        group = False
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith(("#", ";")):
                continue
            section = re.fullmatch(r"\[([^:\]]+)(?::(vars|children))?\](?:\s*[#;].*)?", line)
            if section:
                group = not section[2] and section[1] not in {"local", "all", "ungrouped"}
            elif group:
                host = shlex.split(line, comments=True)[0]
                host = re.sub(r"^([^:\[\]]+):[0-9]+$", r"\1", host)
                # Ansible expands e.g. leaf[01:08] before reporting. A partial
                # list of literal names would silently drop those switches.
                # Use the validated playbook results for such inventories.
                if not re.fullmatch(r"[A-Za-z0-9_.-]+", host):
                    return None
                hosts.add(host)
        if hosts:
            return hosts
        break

    # Projects without a usable INI inventory can still have host overrides.
    return {path.stem for path in (inventory / "host_vars").glob("*")
            if path.suffix in (".yaml", ".yml") and path.is_file()}


SECTIONS = {
    "SWITCHES WITH CHANGES": "With changes",
    "UNREACHABLE SWITCHES": "Unreachable",
    "SWITCHES WITHOUT DIFF RESULT": "No diff result",
}


def parse_summary(output):
    """Read the same diff boxes as Fabric Deploy and check counts before use."""
    counts = {}
    rows = {name: [] for name in SECTIONS.values()}
    section = None
    summary = "CONFIG DIFF SUMMARY"
    for line in re.sub(r"\x1b\[[0-9;]*m", "", output).splitlines():
        line = line.strip()
        title = re.fullmatch(r"║\s*(.+?):\s*║", line)
        if title:
            if title[1] == summary:
                if section is not None:
                    raise ValueError("ambiguous diff summary")
                section = summary
            elif section is not None:
                section = SECTIONS.get(title[1], "")
            continue
        if section is not None and line.startswith("PLAY RECAP"):
            break
        if section == summary:
            count = re.match(r"^(?:[✓✗⚠]\s*)?([A-Za-z ]+?):\s*([0-9]+)\b", line)
            if count:
                if count[1] in counts:
                    raise ValueError(f"duplicate {count[1]} count")
                counts[count[1]] = int(count[2])
        elif section in rows:
            if section == "With changes":
                host = re.match(r"^(?:✗\s+)?([A-Za-z0-9_.-]+):\s*\d+\s+changes?\b", line)
            else:
                host = re.match(r"^⚠\s+([A-Za-z0-9_.-]+)(?:\s|$)", line)
            if host:
                rows[section].append(host[1])
    else:
        raise ValueError("missing diff summary or PLAY RECAP")

    total = counts.get("TOTAL", 0)
    if not total or "With changes" not in counts:
        raise ValueError("missing diff counts or no hosts matched")
    for label, hosts in rows.items():
        if counts.get(label, 0) != len(hosts) or len(set(hosts)) != len(hosts):
            raise ValueError(f"device list does not match {label} count")
    in_sync = total - sum(map(len, rows.values()))
    if in_sync < 0 or counts.get("No changes", in_sync) != in_sync:
        raise ValueError("inconsistent diff totals")
    return rows["With changes"], rows["Unreachable"] + rows["No diff result"]


def applied_since_previous_scan(host, scanned):
    """The last completed operation must be a deploy after the earlier scan."""
    newest, applied = scanned, False
    try:
        for run in Path("backups").iterdir():
            try:
                result = json.loads((run / f"{host}-result.json").read_text(encoding="utf-8"))
            except (FileNotFoundError, NotADirectoryError):
                continue
            finished = datetime.strptime(result["finished_utc"], "%Y-%m-%dT%H:%M:%SZ")
            finished = finished.replace(tzinfo=timezone.utc).timestamp() * 1000
            success = result.get("playbook") == "deploy" and result.get("status") == "applied"
            if finished > newest:
                newest, applied = finished, success
            elif finished == newest:
                # Conflicting operations within the same second have no reliable order.
                applied = applied and success
    except (OSError, ValueError, TypeError, KeyError, OverflowError):
        # An unreadable operation may be newer than the last known deploy.
        return False
    return applied


def pending_devices(output, cache):
    changed, unchecked = parse_summary(output)
    hosts = inventory_hosts(Path("inventory"))
    pending = [host for host in changed if not hosts or host in hosts]
    unchecked = [host for host in unchecked if not hosts or host in hosts]
    if not unchecked:
        return pending
    try:
        previous = json.loads(cache.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        previous = {}
    if not isinstance(previous, dict) or not isinstance(previous.get("pendingDevices"), list):
        previous = {}
    scanned = previous.get("timestamp")
    kept = deployed = 0
    for host in unchecked:
        if host in pending or host not in previous.get("pendingDevices", []):
            continue
        if isinstance(scanned, (int, float)) and scanned > 0 and applied_since_previous_scan(host, scanned):
            deployed += 1
            continue
        pending.append(host)
        kept += 1
    print(f"fabric-scan-cron: {len(unchecked)} device(s) could not be checked (unreachable or no diff result)"
          f"; kept {kept} earlier pending mark(s)", file=sys.stderr)
    if deployed:
        print(f"fabric-scan-cron: {deployed} earlier pending mark(s) not kept: deployed after the previous scan",
              file=sys.stderr)
    return pending


if __name__ == "__main__":
    try:
        pending = pending_devices(sys.stdin.buffer.read().decode("utf-8"), Path(sys.argv[1]))
    except (OSError, ValueError) as exc:
        sys.exit(f"fabric-scan-cron: {exc}, keeping existing cache")
    print(json.dumps({"timestamp": int(time.time() * 1000), "pendingDevices": pending}))
