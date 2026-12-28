#!/usr/bin/env python3
"""A switch name that devices.yaml accepts must not stop an analysis.

"leaf-01(new)" passed the check of devices.yaml, and the collection wrote its
files.  The BER and the PFC/ECN analysis then refused the name and failed,
and with one failed analysis the reports of all switches stay old.
"""

import sys
import time
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import ber_analyzer  # noqa: E402
import optical_analyzer  # noqa: E402
import parse_devices  # noqa: E402
import process_pfc_ecn_data  # noqa: E402
import process_routes_data  # noqa: E402

NAMES = ("leaf-01", "leaf-01(new)", "DC1_Leaf.01", "10leaf")
PATTERNS = {
    "ber": ber_analyzer.SHARD_HOST_RE,
    "optical history": optical_analyzer.SHARD_HOST_RE,
    "optical details": optical_analyzer.DETAIL_HOST_RE,
    "pfc-ecn": process_pfc_ecn_data.SHARD_HOST_RE,
    "routes": process_routes_data.SHARD_HOST_RE,
}


@pytest.mark.parametrize("name", NAMES)
def test_the_inventory_and_every_analysis_agree(name):
    devices = parse_devices.get_all_devices({"devices": {"192.0.2.1": name}})
    assert [device[2] for device in devices] == [name]
    for analysis, pattern in PATTERNS.items():
        assert pattern.fullmatch(name), analysis


@pytest.mark.parametrize("name", ("../leaf", "a/b", ".leaf", "", "leaf\n", "leaf 01"))
def test_a_name_that_leaves_the_folder_stays_refused(name):
    for analysis, pattern in PATTERNS.items():
        assert not pattern.fullmatch(name), analysis


def test_the_history_of_such_a_switch_is_written(tmp_path):
    analyzer = ber_analyzer.BERAnalyzer(str(tmp_path))
    analyzer.current_ber_stats = {"leaf-01(new):swp1": {"interface": "swp1", "timestamp": time.time()}}
    assert analyzer.save_ber_history()
    assert (tmp_path / "ber-history" / "leaf-01(new).json").is_file()
