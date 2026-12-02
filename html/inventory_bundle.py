"""Inventory designs in a Setup backup bundle.

The Inventory page keeps every uploaded design (P2P cabling, IP allocation,
Rack / Unit Mapping) as a version file, parsed, under the inventory state
directory; the workbook it came from is not kept. A bundle carries the
design in use of each kind as inventory/<kind>.json, in that stored form, so
a move to another host does not need the workbooks again.

A restore stores each design as one more version. Where the host has no
design of that kind in use it becomes the one in use; otherwise it waits in
the version list, to be chosen there. The Inventory page publishes a design
in use that has no published copy the next time it lists its versions.
"""

import fcntl
import hashlib
import io
import json
import os
import re
import tarfile
import tempfile
import time

KINDS = ("p2p", "ipam", "locations")
LABELS = {"p2p": "P2P cabling", "ipam": "IP allocation", "locations": "Rack / Unit Mapping"}
# The limit of an upload on the Inventory page.
MAX_DESIGN_BYTES = 64 * 1024 * 1024
_VERSION_RE = re.compile(r"^\d+-[0-9a-f]{8}\.json$")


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


def collect_active(inventory_dir):
    """[(kind, bytes)] of the design in use of every kind that has one."""
    designs = []
    for kind in KINDS:
        directory = os.path.join(inventory_dir, kind)
        version = _version_in_use(directory)
        if not version:
            continue
        try:
            with open(os.path.join(directory, version), "rb") as handle:
                content = handle.read(MAX_DESIGN_BYTES + 1)
            wrapper = json.loads(content.decode("utf-8"))
        except (OSError, ValueError):
            continue
        if (len(content) > MAX_DESIGN_BYTES or not isinstance(wrapper, dict)
                or not isinstance(wrapper.get("data"), dict)):
            continue
        designs.append((kind, content))
    return designs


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
    try:
        member = archive.getmember(member_name(kind))
    except KeyError:
        return None
    if not member.isfile() or member.size > MAX_DESIGN_BYTES:
        raise ValueError("the bundle entry is not a regular file of a usable size")
    wrapper = json.loads(archive.extractfile(member).read().decode("utf-8"))
    if not isinstance(wrapper, dict) or wrapper.get("kind") != kind:
        raise ValueError("the bundle entry is not a %s design" % kind)
    data = wrapper.get("data")
    if not isinstance(data, dict):
        raise ValueError("the design has no data")
    filename = str(wrapper.get("filename") or kind + ".json")
    filename = "".join(c for c in filename if c.isprintable())[:255] or kind + ".json"
    if kind == "locations":
        data = validate_locations(data, filename)
    summary = wrapper.get("summary")
    return {"kind": kind, "filename": filename, "data": data,
            "summary": summary if isinstance(summary, dict) else {}}


def restore(raw, inventory_dir, validate_locations, now=None):
    """Store the designs of a bundle; one sentence per kind the bundle carries."""
    notes = []
    now = int(time.time() if now is None else now)
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as archive:
        for kind in KINDS:
            label = LABELS[kind]
            try:
                design = _design(archive, kind, validate_locations)
                if design is None:
                    continue
                canonical = json.dumps(design["data"], sort_keys=True, ensure_ascii=False)
                sha = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:8]
                directory = os.path.join(inventory_dir, kind)
                os.makedirs(directory, mode=0o2770, exist_ok=True)
                # The same design restored twice stays one version.
                version = next((name for name in sorted(os.listdir(directory))
                                if _VERSION_RE.match(name) and name.endswith("-%s.json" % sha)), "")
                if not version:
                    version = "%d-%s.json" % (now, sha)
                    design.update(ts=now, sha=sha)
                    _write(os.path.join(directory, version), json.dumps(design, ensure_ascii=False))
                # The lock the Inventory page takes to change the design in use.
                with open(os.path.join(inventory_dir, ".activation.lock"), "a") as lock:
                    fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
                    in_use = _version_in_use(directory)
                    if not in_use:
                        _write(os.path.join(directory, "active.json"),
                               json.dumps({"active": version, "ts": now}))
                if not in_use:
                    notes.append("%s restored and in use" % label)
                elif in_use == version:
                    notes.append("%s is already the design in use" % label)
                else:
                    notes.append("%s restored as a version; choose Use as Design in Inventory "
                                 "to replace the one in use" % label)
            except Exception as exc:  # one design must not hide the others
                notes.append("%s not restored: %s" % (label, str(exc)[:200]))
    return notes
