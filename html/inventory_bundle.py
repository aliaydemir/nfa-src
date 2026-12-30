"""Inventory designs in a Setup backup bundle.

The Inventory page keeps every uploaded design (P2P cabling, IP allocation,
Rack / Unit Mapping) as a version file, parsed, under the inventory state
directory; the workbook it came from is not kept. A bundle carries the
design in use of each kind as inventory/<kind>.json, in that stored form, so
a move to another host does not need the workbooks again.

A restore stores each design as one more version, unless the host already
holds that design: the version it has is then the one meant. Where the host
has no design of that kind in use it becomes the one in use; otherwise it
waits in the version list, to be chosen there. A Rack / Unit Mapping that
names another place for a device than the P2P cabling in use is not put in
use, as on the Inventory page: the device would lose its location. The
Inventory page publishes a design in use that has no published copy the next
time it lists its versions.
"""

import fcntl
import hashlib
import io
import json
import os
import re
import secrets
import stat
import tarfile
import tempfile
import time

import device_locations

KINDS = ("p2p", "ipam", "locations")
LABELS = {"p2p": "P2P cabling", "ipam": "IP allocation", "locations": "Rack / Unit Mapping"}
# The limit of an upload on the Inventory page.
MAX_DESIGN_BYTES = 64 * 1024 * 1024
_VERSION_RE = re.compile(r"^\d+-[0-9a-f]{8}\.json$")
_SHA_RE = re.compile(r"^[0-9a-f]{8}$")


def member_name(kind):
    return "inventory/%s.json" % kind


def _load(path):
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def _version_in_use(directory):
    """Name of the version the pointer names, '' without a usable pointer."""
    try:
        pointer = _load(os.path.join(directory, "active.json"))
    except (OSError, ValueError):
        return ""
    version = pointer.get("active", "") if isinstance(pointer, dict) else ""
    return version if isinstance(version, str) and _VERSION_RE.match(version) else ""


def version_limit():
    try:
        return max(1, int(os.environ.get("INVENTORY_KEEP", "10")))
    except ValueError:
        return 10


def list_versions(directory):
    """Sort legacy versions and equal-second uploads and restores together."""
    active = _version_in_use(directory)
    try:
        names = os.listdir(directory)
    except FileNotFoundError:
        return []
    versions = []
    for name in names:
        if not _VERSION_RE.fullmatch(name):
            continue
        try:
            wrapper = _load(os.path.join(directory, name))
        except (OSError, ValueError):
            wrapper = {}
        if not isinstance(wrapper, dict):
            wrapper = {}
        versions.append({
            "version": name,
            "filename": wrapper.get("filename", ""),
            "ts": wrapper.get("ts", 0),
            "sequence": wrapper.get("sequence", 0),
            "sha": wrapper.get("sha", ""),
            "summary": wrapper.get("summary", {}),
            "active": (name == active),
        })
    versions.sort(key=lambda v: (v["ts"], v["sequence"], v["version"]), reverse=True)
    return versions


def write_version(directory, wrapper, ts, keep):
    """Allocate, write and prune while the caller holds .activation.lock."""
    previous = list_versions(directory)
    version = "%d-%s.json" % (ts, wrapper["sha"])
    # Two uploads may share both the second and the workbook bytes. Preserve
    # the full history and the active source filename. The wrapper keeps the
    # workbook digest even when we need a different suffix for a unique ID.
    reserved = {v["version"] for v in previous}
    reserved.add(_version_in_use(directory))
    while version in reserved:
        version = "%d-%s.json" % (ts, secrets.token_hex(4))
    wrapper.update(ts=ts, sequence=1 + max(
        (v["sequence"] for v in previous if v["ts"] == ts), default=0))
    _write(os.path.join(directory, version), json.dumps(wrapper, ensure_ascii=False))
    for stale in previous[keep - 1:]:
        if not stale["active"]:
            try:
                os.unlink(os.path.join(directory, stale["version"]))
            except OSError:
                pass
    return version


def collect_active(inventory_dir, *, warnings=None):
    """Return active designs. Only an absent pointer means no design was chosen."""
    if not os.path.isdir(inventory_dir):
        return []
    # An activation can still roll the pointer back until publication
    # completes. Never export the transient choice, even in a mixed bundle.
    with open(os.path.join(inventory_dir, ".activation.lock"), "a") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_SH | fcntl.LOCK_NB)
        return _collect_locked(inventory_dir, warnings)


def _collect_locked(inventory_dir, warnings):
    designs = []
    for kind in KINDS:
        directory = os.path.join(inventory_dir, kind)
        try:
            try:
                pointer = os.lstat(os.path.join(directory, "active.json"))
            except FileNotFoundError:
                continue
            if not stat.S_ISREG(pointer.st_mode):
                raise ValueError("invalid pointer")
            version = _version_in_use(directory)
            if not version:
                raise ValueError("invalid pointer")
            path = os.path.join(directory, version)
            if not stat.S_ISREG(os.lstat(path).st_mode):
                raise ValueError("invalid version")
            with open(path, "rb") as handle:
                content = handle.read(MAX_DESIGN_BYTES + 1)
            if len(content) > MAX_DESIGN_BYTES:
                raise ValueError("oversize version")
            # A design offered for backup must pass the same checks on restore.
            _checked_design(json.loads(content.decode("utf-8")), kind, device_locations.validate_design)
        except (OSError, ValueError) as exc:
            message = "%s was left out of the bundle. Check the active design in Inventory." % LABELS[kind]
            if warnings is None:
                raise ValueError(message) from exc
            warnings.append(message)
            continue
        designs.append((kind, content))
    return designs


def _directory(path):
    """A state directory the group can read, under any umask.

    The Setup API runs with umask 077. A directory made there would be the
    owner's alone, and the monitor, which reads the designs in use as a
    member of the group, could not open it: no report would be published.
    """
    os.makedirs(path, mode=0o2770, exist_ok=True)
    mode = stat.S_IMODE(os.stat(path).st_mode)
    if mode | 0o050 != mode:
        try:
            os.chmod(path, mode | 0o050)
        except OSError:
            pass  # the directory of another owner stays as it is


def _write(path, text):
    directory = os.path.dirname(path)
    fd, temporary = tempfile.mkstemp(prefix=".%s.tmp-" % os.path.basename(path), dir=directory)
    try:
        os.fchmod(fd, 0o660)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        temporary = None
    finally:
        if temporary:
            try:
                os.unlink(temporary)
            except OSError:
                pass


def _design(archive, kind, validate_locations):
    """The wrapper of one bundle entry, checked; None when the bundle has none."""
    # "tar czf bundle.tgz ." writes ./inventory/p2p.json.
    member = {entry.name.removeprefix("./"): entry for entry in archive.getmembers()}.get(member_name(kind))
    if member is None:
        return None
    if not member.isfile() or member.size > MAX_DESIGN_BYTES:
        raise ValueError("the bundle entry is not a regular file of a usable size")
    wrapper = json.loads(archive.extractfile(member).read().decode("utf-8"))
    return _checked_design(wrapper, kind, validate_locations)


def kinds_in(raw):
    """The designs that a bundle has, by the names of its entries."""
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as archive:
        names = {entry.name.removeprefix("./") for entry in archive.getmembers()}
    return [kind for kind in KINDS if member_name(kind) in names]


def in_use(inventory_dir):
    """The kinds of which a design is in use here. A restore puts one of any other kind in use."""
    return [kind for kind in KINDS if _data_in_use(os.path.join(inventory_dir, kind)) is not None]


def validate_ipam_structure(data):
    """Reject unreadable record collections before publishing or backing up."""
    fields = ("fabric", "hosts", "subnets", "l3_links")
    if not isinstance(data, dict) or (data.get("format") != "ipam" and not any(k in data for k in fields)):
        raise ValueError("IPAM JSON must be a parsed ai_ipam design")
    for name in fields:
        rows = data.get(name, [])
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise ValueError(f"IPAM {name} must be a list of records")
    # Identity must survive both role selection and devices.yaml generation.
    # Otherwise a malformed input row can become a proposed switch removal.
    for number, row in enumerate(data.get("fabric", []), 1):
        for field in ("hostname", "device", "role", "mgmt_ip"):
            value = row.get(field)
            if value is not None and not isinstance(value, str):
                raise ValueError(f"IPAM fabric row {number}: {field} must be text")
        if not (row.get("hostname") or row.get("device") or "").strip():
            raise ValueError(f"IPAM fabric row {number}: missing hostname or device")
    for host in data.get("hosts", []):
        assignments = host.get("assignments", [])
        if not isinstance(assignments, list) or not all(isinstance(row, dict) for row in assignments):
            raise ValueError("IPAM host assignments must be a list of records")


def _checked_design(wrapper, kind, validate_locations):
    if not isinstance(wrapper, dict) or wrapper.get("kind") != kind:
        raise ValueError("the bundle entry is not a %s design" % kind)
    data = wrapper.get("data")
    if not isinstance(data, dict):
        raise ValueError("the design has no data")
    filename = str(wrapper.get("filename") or kind + ".json")
    filename = "".join(c for c in filename if c.isprintable())[:255] or kind + ".json"
    stored = data
    if kind == "ipam":
        validate_ipam_structure(data)
    elif kind == "locations":
        data = validate_locations(data, filename)
    elif kind == "p2p":
        import ai_p2p
        # The reader tolerates broken rows by dropping them. A backup must
        # preserve the complete stored design, including unresolved rows.
        if isinstance(data.get("connections"), list):
            groups = [data["connections"]]
        elif isinstance(data.get("connections_by_type"), dict):
            groups = data["connections_by_type"].values()
        else:
            raise ValueError("invalid P2P connection list")
        if any(not isinstance(group, list) or
               any(not isinstance(row, dict) for row in group) for group in groups):
            raise ValueError("invalid P2P connection record")
        try:
            ai_p2p.load_connections(data)
        except (TypeError, AttributeError, KeyError) as exc:
            raise ValueError("invalid P2P data") from exc
    summary = wrapper.get("summary")
    recorded = wrapper.get("sha")
    # Beside the design: what the bundle held before it was checked, and the
    # id the version had on the host it comes from. Neither is written.
    return ({"kind": kind, "filename": filename, "data": data,
             "summary": summary if isinstance(summary, dict) else {}},
            stored, recorded if isinstance(recorded, str) and _SHA_RE.match(recorded) else "")


def _held_version(directory, design, stored, ids):
    """The version of this host that is the design of the bundle, or ''.

    A version is named after the bytes of the workbook it was read from, and
    a bundle carries the design as it was stored, not the workbook: the name
    the design had where it comes from is tried too, and the data decides.
    """
    # Prefer the active version when the same workbook was uploaded twice.
    in_use = _version_in_use(directory)
    names = sorted(os.listdir(directory))
    for name in ([in_use] if in_use in names else []) + [name for name in names if name != in_use]:
        if not _VERSION_RE.fullmatch(name):
            continue
        try:
            held = _load(os.path.join(directory, name))
        except (OSError, ValueError):
            continue
        if (isinstance(held, dict) and held.get("kind") == design["kind"]
                and (name[-13:-5] in ids or str(held.get("sha")) in ids)
                and held.get("data") in (stored, design["data"])):
            return name
    return ""


def _data_in_use(directory):
    version = _version_in_use(directory)
    if not version:
        return None
    try:
        wrapper = _load(os.path.join(directory, version))
    except (OSError, ValueError):
        return None
    return wrapper.get("data") if isinstance(wrapper, dict) else None


def _conflicts(resolve_locations, p2p, locations, only_of=None):
    """Messages of the devices the cabling and the mapping place differently."""
    if resolve_locations is None or not isinstance(p2p, dict) or not isinstance(locations, dict):
        return []
    found = resolve_locations(p2p, locations).get("conflicts", [])
    if only_of is not None:
        rows = only_of.get("locations", [])
        names = {device_locations.hostname_key(row.get("hostname")) for row in rows if isinstance(row, dict)}
        found = [conflict for conflict in found if device_locations.hostname_key(conflict.get("hostname")) in names]
    return [str(conflict.get("message", conflict.get("hostname", ""))) for conflict in found]


def _listed(messages):
    more = len(messages) - 3
    return "; ".join(messages[:3]) + (" and %d more" % more if more > 0 else "")


def restored_any(notes):
    """Whether a restore stored or found at least one design of the bundle."""
    return any(" not restored: " not in note for note in notes)


def restore(raw, inventory_dir, validate_locations, now=None, resolve_locations=None):
    """Store the designs of a bundle; one sentence per kind the bundle carries.

    `resolve_locations` is device_locations.resolve_locations: with it a Rack
    / Unit Mapping is checked against the P2P cabling in use, as the
    Inventory page does before it puts one in use.
    """
    notes = []
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as archive:
        for kind in KINDS:
            label = LABELS[kind]
            try:
                found = _design(archive, kind, validate_locations)
                if found is None:
                    continue
                design, stored, recorded = found
                canonical = json.dumps(design["data"], sort_keys=True, ensure_ascii=False)
                sha = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:8]
                directory = os.path.join(inventory_dir, kind)
                _directory(inventory_dir)
                _directory(directory)
                # Keep the chosen version safe from deletion and pruning until
                # the pointer has been installed.
                with open(os.path.join(inventory_dir, ".activation.lock"), "a") as lock:
                    fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
                    ts = int(time.time() if now is None else now)
                    version = _held_version(directory, design, stored, {sha, recorded} - {""})
                    if not version:
                        design["sha"] = sha
                        version = write_version(directory, design, ts, version_limit())
                    conflicts = []
                    in_use = _version_in_use(directory)
                    broken = False
                    if in_use:
                        try:
                            active_path = os.path.join(directory, in_use)
                            if not stat.S_ISREG(os.lstat(active_path).st_mode):
                                raise ValueError("invalid version")
                            _checked_design(_load(active_path), kind, validate_locations)
                        except (FileNotFoundError, ValueError):
                            in_use = ""
                            broken = True
                    if not in_use:
                        if kind == "locations":
                            conflicts = _conflicts(
                                resolve_locations, _data_in_use(os.path.join(inventory_dir, "p2p")),
                                design["data"], only_of=design["data"])
                        elif kind == "p2p":
                            conflicts = _conflicts(
                                resolve_locations, design["data"],
                                _data_in_use(os.path.join(inventory_dir, "locations")))
                        if not (conflicts and kind == "locations"):
                            _write(os.path.join(directory, "active.json"),
                                   json.dumps({"active": version, "ts": ts}))
                if not in_use and conflicts and kind == "locations":
                    notes.append("%s restored as a version and not put in use, because it places "
                                 "devices elsewhere than the P2P cabling in use (%s); resolve that "
                                 "in Inventory, then choose Use as Design"
                                 % (label, _listed(conflicts)))
                elif not in_use and conflicts:
                    # As on the Inventory page: the cabling is put in use and
                    # the devices in question are left out of the locations.
                    notes.append("%s restored and in use; the Rack / Unit Mapping in use places "
                                 "devices elsewhere (%s)" % (label, _listed(conflicts)))
                elif not in_use:
                    notes.append("%s restored and in use" % label)
                    if broken:
                        notes[-1] += " (replaced an unusable active version)"
                elif in_use == version:
                    notes.append("%s is already the design in use" % label)
                else:
                    notes.append("%s restored as a version; choose Use as Design in Inventory "
                                 "to replace the one in use" % label)
            except Exception as exc:  # one design must not hide the others
                notes.append("%s not restored: %s" % (label, str(exc)[:200]))
    return notes
