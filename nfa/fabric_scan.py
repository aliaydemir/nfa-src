"""Read the project inventory and nightly Fabric Deploy scan results."""

from datetime import datetime, timezone
import hashlib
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
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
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
    plain = re.sub(r"\x1b\[[0-9;]*m", "", output)
    if (len(re.findall(r"^\s*PLAY RECAP\b", plain, re.MULTILINE)) > 1 or
            len(re.findall(r"^\s*║\s*CONFIG DIFF SUMMARY:\s*║\s*$", plain, re.MULTILINE)) > 1):
        raise ValueError("ambiguous diff summary")
    for line in plain.splitlines():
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
    listed = [name for group in rows.values() for name in group]
    # Older diff playbooks count only the compared hosts in TOTAL and list the
    # unchecked ones on top of it.
    if "No changes" in counts and total == counts["No changes"] + counts.get("With changes", 0):
        total += len(rows["Unreachable"]) + len(rows["No diff result"])
    if not total or "With changes" not in counts:
        raise ValueError("missing diff counts or no hosts matched")
    for label, hosts in rows.items():
        if counts.get(label, 0) != len(hosts) or len(set(hosts)) != len(hosts):
            raise ValueError(f"device list does not match {label} count")
    if len(set(listed)) != len(listed):
        raise ValueError("same device in multiple diff sections")
    in_sync = total - len(listed)
    if in_sync < 0 or counts.get("No changes", in_sync) != in_sync:
        raise ValueError("inconsistent diff totals")
    return rows["With changes"], rows["Unreachable"] + rows["No diff result"], total


def applied_since_previous_scan(host, scanned):
    """The last completed operation must be a deploy after the earlier scan."""
    newest, applied = scanned, False
    try:
        for run in Path("backups").iterdir():
            try:
                result = json.loads((run / f"{host}-result.json").read_text(encoding="utf-8"))
            except (FileNotFoundError, NotADirectoryError):
                continue
            if not isinstance(result, dict) or result.get("host") != host:
                return False
            finished = datetime.strptime(result["finished_utc"], "%Y-%m-%dT%H:%M:%SZ")
            finished = finished.replace(tzinfo=timezone.utc).timestamp() * 1000
            if finished > time.time() * 1000:
                return False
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
    changed, unchecked, total = parse_summary(output)
    summary_hosts = set(changed + unchecked)
    reported_unchecked = set(unchecked)
    hosts = inventory_hosts(Path("inventory"))
    pending = [host for host in changed if not hosts or host in hosts]
    unchecked = [host for host in unchecked if not hosts or host in hosts]
    # A host that the playbook never targeted is also unchecked. Use the
    # recap only if it accounts for the declared set. Old callbacks may
    # have just the recap heading and a full inventory summary.
    recap = re.sub(r"\x1b\[[0-9;]*m", "", output).rpartition("PLAY RECAP")[2]
    targets = set()
    for line in recap.splitlines():
        match = re.match(r"^\s*([A-Za-z0-9_.-]+)\s*:\s*ok=(\d+)\b", line)
        if not match:
            if re.match(r"^\s*[A-Za-z0-9_.-]+\s*:\s*ok=", line):
                raise ValueError("incomplete target recap")
            continue
        name = match[1]
        targets.add(name)
        if name != "localhost":
            # Old compact callbacks can omit both failure counters.
            partial = re.search(r"\b(?:failed|unreachable)=", line) and not (
                re.search(r"\bfailed=\d+\b", line) and re.search(r"\bunreachable=\d+\b", line))
            if partial or not re.search(r"\b\w+=\d+\s*$", line):
                raise ValueError(f"incomplete target recap for {name}")
        if name != "localhost" and name not in reported_unchecked and (
                int(match[2]) == 0 or re.search(r"\b(?:failed|unreachable)=[1-9]\d*\b", line)):
            raise ValueError(f"diff summary contradicts recap for {name}")
    targets.discard("localhost")
    if not targets and hosts and total == len(hosts):
        targets = hosts
    complete = len(targets) == total and summary_hosts <= targets
    checked = (targets - set(unchecked)) if complete else set(pending)
    if hosts:
        checked &= hosts
    if hosts and checked == hosts:
        return pending, sorted(checked)
    try:
        previous = json.loads(cache.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        previous = {}
    if not isinstance(previous, dict) or not isinstance(previous.get("pendingDevices"), list):
        previous = {}
    # With an ambiguous recap keep earlier marks, but never use arbitrary
    # cache strings as host file names.
    omitted = {host for host in previous.get("pendingDevices", [])
               if isinstance(host, str) and re.fullmatch(r"[A-Za-z0-9_.-]+", host)
               and (not hosts or host in hosts) and host not in checked}
    not_targeted = omitted - set(unchecked)
    unchecked += sorted(not_targeted)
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
    if not complete:
        print("fabric-scan-cron: incomplete target recap, only named changes confirmed", file=sys.stderr)
    if unchecked:
        reasons = "unreachable, no diff result or not targeted" if not_targeted else "unreachable or no diff result"
        print(f"fabric-scan-cron: {len(unchecked)} device(s) could not be checked ({reasons})"
              f"; kept {kept} earlier pending mark(s)", file=sys.stderr)
    if deployed:
        print(f"fabric-scan-cron: {deployed} earlier pending mark(s) not kept: deployed after the previous scan",
              file=sys.stderr)
    return pending, sorted(checked)


def compared_files(hosts):
    """The generated file of each device, as html/edit-config.sh names it: one that differs later was not compared."""
    files = {}
    for host in hosts:
        for ending in (".yaml", ".yml"):
            try:
                files[host] = hashlib.sha256(Path("files/generated_config_folder", host + ending).read_bytes()).hexdigest()[:16]
                break
            except OSError:
                pass
    return files


if __name__ == "__main__":
    try:
        pending, checked = pending_devices(sys.stdin.buffer.read().decode("utf-8"), Path(sys.argv[1]))
    except (OSError, ValueError) as exc:
        sys.exit(f"fabric-scan-cron: {exc}, keeping existing cache")
    print(json.dumps({"timestamp": int(time.time() * 1000), "pendingDevices": pending, "checkedDevices": checked,
                      "files": compared_files(checked)}))
