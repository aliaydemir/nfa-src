#!/usr/bin/env python3
"""Materialize the active Inventory designs in an unpublished monitor generation."""
import json
import os
from pathlib import Path
import re
import stat
import sys


def read_json(directory, name):
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    with os.fdopen(fd, encoding="utf-8") as stream:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError(f"Expected a regular inventory file: {name}")
        return json.load(stream)


def stage_active_designs(inventory_dir, stage_dir):
    for kind in ("p2p", "ipam", "locations"):
        target = stage_dir / f"active-{kind}.json"
        # Scoped staging may link an older generation. Never edit that inode.
        target.unlink(missing_ok=True)
        try:
            directory = os.open(inventory_dir / kind, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except FileNotFoundError:
            continue
        try:
            try:
                pointer = read_json(directory, "active.json")
            except FileNotFoundError:
                continue
            version = pointer["active"]
            if not isinstance(version, str) or not re.fullmatch(r"[0-9]+-[0-9a-f]{8}\.json", version):
                raise ValueError(f"Invalid active {kind} version")
            wrapper = read_json(directory, version)
        finally:
            os.close(directory)
        if wrapper.get("kind") != kind or not isinstance(wrapper.get("data"), dict):
            raise ValueError(f"Invalid active {kind} design")
        # Same public payload as inventory-api.sh; the private wrapper stays private.
        public = dict(wrapper["data"], _active_version=version,
                      _activated_at=pointer.get("ts", wrapper.get("ts", 0)),
                      _source_file=wrapper.get("filename", ""))
        with target.open("x", encoding="utf-8") as stream:
            json.dump(public, stream, ensure_ascii=False)
            os.fchmod(stream.fileno(), 0o644)


if __name__ == "__main__":
    stage_active_designs(Path(sys.argv[1]), Path(sys.argv[2]))
