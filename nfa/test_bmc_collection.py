"""BMC source isolation, FDB semantics, history and fabric publication tests."""

import json
from datetime import datetime
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
from bmc_collection import merge_snapshots, observe, parse_fdb, parse_links, switch_uplinks
from bmc_results import get_results

ROOT = Path(__file__).resolve().parents[1]
MAC = "02:11:22:33:44:55"
ROW = {"switch": "oob1", "port": "swp1", "expected_mac": MAC,
       "hostname": "server1", "vlan": None, "enabled": True}
LINKS = [{"ifname": "swp1", "flags": ["BROADCAST", "UP", "LOWER_UP"],
          "operstate": "UP", "master": "bridge",
          "linkinfo": {"info_kind": "sx_netdev", "info_slave_kind": "bridge"}},
         {"ifname": "swp2", "flags": ["BROADCAST", "UP", "NO-CARRIER"],
          "operstate": "DOWN"},
         {"ifname": "swp3", "flags": ["BROADCAST"], "operstate": "DOWN"}]


def raw(fdb=None, links=None, route_error=False):
    fdb = f"{MAC} dev swp1 vlan 10 master bridge" if fdb is None else fdb
    links = json.dumps(LINKS) if links is None else links
    return ("===ARP===\n===VRFMAP===\n===IFACEVRF===\n===MAC===\n" + fdb +
            "\n===VTEP===\n===BOND===\n===BMC_LINK===\n" + links +
            "\n===LOOPBACKS===\n===NEXTHOPS===\n===ROUTES===\n" +
            ("__NFA_COLLECTION_ERROR__:ROUTES_DEFAULT\n" if route_error else
             "VRF:default\n") + "===END===\n")


class BmcObservationTests(unittest.TestCase):
    def test_created_timestamp_prevents_copied_lldp_from_appearing_current(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "lldp.json"
            for delta in (-7200, 0, 7200):  # an hour is nothing in the night in which summer time ends
                created = datetime.fromtimestamp(time.time() + delta)
                path.write_text(json.dumps({"created": created.strftime("%Y-%m-%d %H-%M-%S"),
                                            "neighbors": {}}))
                self.assertEqual(switch_uplinks(path, {"oob1"}), None if delta else {})
            path.write_text(json.dumps({"neighbors": {}}))
            self.assertEqual(switch_uplinks(path, {"oob1"}), {})

    def test_lldp_stays_current_for_two_collection_periods(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "lldp.json"
            for minutes, window, current in ((20, "", True), (31, "", False), (40, "60", True), (61, "60", False)):
                with self.subTest(minutes=minutes, window=window), \
                        patch.dict(os.environ, {"MONITOR_DATA_MAX_AGE_MINUTES": window}):
                    collected = datetime.fromtimestamp(time.time() - minutes * 60)
                    path.write_text(json.dumps({"created": collected.strftime("%Y-%m-%d %H-%M-%S"), "neighbors": {}}))
                    os.utime(path, (collected.timestamp(), collected.timestamp()))
                    self.assertEqual(switch_uplinks(path, {"oob1"}), {} if current else None)

    def test_remote_port_from_unilateral_lldp_is_also_an_uplink(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "lldp.json"
            path.write_text(json.dumps({"neighbors": {"spine1": {"swp3": {
                "device": "OOB1", "port": "swp1"}}}}))
            self.assertEqual(switch_uplinks(path, {"spine1", "oob1.site"}),
                             {"spine1": {"swp3"}, "oob1.site": {"swp1"}})
            self.assertEqual(switch_uplinks(path, {"spine1", "oob1.site", "oob1.lab"}),
                             {"spine1": {"swp3"}})

    def test_incomplete_or_disputed_lldp_switch_cannot_be_a_direct_bmc(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "lldp.json"
            for record in ("neighbors", "ambiguous_neighbors", "incomplete_neighbors"):
                peers = {"device": "SPINE1.site", "port": "Unknown"}
                if record == "ambiguous_neighbors":
                    peers = [{"device": "other", "port": "p1"}, peers]
                value = {"neighbors": {}}
                value[record] = {"oob1": {"swp1": peers}}
                path.write_text(json.dumps(value))
                self.assertEqual(switch_uplinks(path, {"oob1.site", "spine1"}), {"oob1.site": {"swp1"}})
            with patch.object(Path, "read_text", side_effect=OSError("read failed")):
                self.assertIsNone(switch_uplinks(path, {"oob1", "spine1"}))
            result = observe(raw(), {}, [ROW], uplinks_known=False)
            self.assertTrue(result["uplink_error"])
            self.assertFalse(result["last_seen"])

    def test_unrelated_route_failure_does_not_invalidate_bmc(self):
        result = observe(raw(route_error=True), {}, [ROW])
        self.assertEqual(result["fdb_status"], "ok")
        self.assertEqual(result["link_status"], "ok")
        self.assertEqual(result["macs"][0]["port"], "swp1")

    def test_empty_fdb_is_current_but_failed_fdb_is_unknown(self):
        empty = observe(raw(fdb=""), {}, [ROW])
        failed = observe(raw(fdb="__NFA_COLLECTION_ERROR__:FDB"), {}, [ROW])
        self.assertEqual(empty["fdb_status"], "ok")
        self.assertEqual(empty["macs"], [])
        self.assertEqual(failed["fdb_status"], "error")
        self.assertEqual(failed["link_status"], "ok")

    def test_failed_link_keeps_successful_fdb_separate(self):
        result = observe(raw(links="__NFA_COLLECTION_ERROR__:BMC_LINK"), {}, [ROW])
        self.assertEqual(result["fdb_status"], "ok")
        self.assertEqual(result["link_status"], "error")
        self.assertEqual(result["ports"], {})

    def test_truncated_or_malformed_source_is_unknown(self):
        for incomplete in ("===MAC===\n" + MAC + " dev swp1", "===MAC===\nbad\n===END==="):
            self.assertEqual(observe(incomplete, {}, [ROW])["fdb_status"], "error")
        for bad in ("", "{}", "[]", '[{"ifname":"swp1"}]'):
            self.assertEqual(observe(raw(links=bad), {}, [ROW])["link_status"], "error")

    def test_fdb_flags_and_non_edge_entries_are_preserved_but_not_eligible(self):
        entries = parse_fdb([
            f"{MAC} dev swp1 vlan 10 master bridge offload",
            f"{MAC} dev swp1 self permanent",
            f"{MAC} dev swp1 master bridge static",
            f"{MAC} dev vxlan100 dst 10.1.1.1 self extern_learn",
            f"{MAC} dev swp1 master bridge extern_learn",
            f"{MAC} dev bond1 vlan 10 master bridge",
            "01:00:5e:00:00:01 dev swp1 self",
        ])
        self.assertTrue(entries[0]["is_local"])
        self.assertIn("master", entries[0]["flags"])
        self.assertIn("offload", entries[0]["flags"])
        self.assertTrue(entries[1]["is_static"])
        self.assertTrue(entries[3]["is_remote"])
        self.assertTrue(all(not entry["is_local"] for entry in entries[1:]))

    def test_link_states_distinguish_admin_and_carrier(self):
        ports = parse_links([json.dumps(LINKS)], {"swp1"})
        self.assertEqual((ports["swp1"]["admin_up"], ports["swp1"]["carrier"]), (True, True))
        self.assertEqual((ports["swp2"]["admin_up"], ports["swp2"]["carrier"]), (True, False))
        self.assertEqual((ports["swp3"]["admin_up"], ports["swp3"]["carrier"]), (False, False))
        self.assertTrue(ports["swp1"]["is_uplink"])
        self.assertTrue(ports["swp1"]["is_physical"])

    def test_spectrum_physical_driver_is_accepted_but_virtual_kind_is_not(self):
        hardware = parse_links([json.dumps(LINKS)], set())
        self.assertEqual(hardware["swp1"]["kind"], "sx_netdev")
        self.assertTrue(hardware["swp1"]["is_physical"])
        virtual = dict(LINKS[0], linkinfo={"info_kind": "vlan"})
        self.assertFalse(parse_links([json.dumps([virtual])], set())["swp1"]["is_physical"])

    def test_last_seen_survives_absence_and_failure_without_refreshing(self):
        first = observe(raw(), {}, [ROW], checked_at="2026-10-20T01:00:00+00:00")
        self.assertEqual(first["last_seen"], {f"swp1|{MAC}|10": first["checked_at"]})
        missing = observe(raw(fdb=""), first, [ROW], checked_at="2026-10-20T01:05:00+00:00")
        failure = observe("", missing, [ROW], checked_at="2026-10-20T01:10:00+00:00")
        self.assertEqual(failure["last_seen"], first["last_seen"])
        self.assertEqual(failure["macs"], [])
        self.assertEqual(failure["fdb_status"], "error")
        self.assertEqual(failure["link_status"], "error")

    def test_history_prunes_removed_mappings_and_rejects_static_or_uplink(self):
        first = observe(raw(), {}, [ROW])
        self.assertEqual(observe(raw(), first, [])["last_seen"], {})
        self.assertEqual(observe(raw(), {}, [ROW], uplinks={"swp1"})["last_seen"], {})
        self.assertEqual(observe(raw(fdb=f"{MAC} dev swp1 self permanent"), {}, [ROW])["last_seen"], {})

    def test_virtual_bonded_and_down_ports_cannot_refresh_an_older_observation(self):
        previous = observe(raw(), {}, [ROW], checked_at="2026-10-20T01:00:00+00:00")
        for rows in ([dict(LINKS[0], linkinfo={"info_kind": "vxlan"})],
                     [dict(LINKS[0], linkinfo={"info_slave_kind": "bond"})],
                     [dict(LINKS[0], master="team1"),
                      {"ifname": "team1", "flags": [], "linkinfo": {"info_kind": "bond"}}],
                     [dict(LINKS[0], operstate="DOWN", flags=["UP", "NO-CARRIER"])]):
            with self.subTest(rows=rows):
                result = observe(raw(links=json.dumps(rows)), previous, [ROW])
                self.assertEqual(result["last_seen"], previous["last_seen"])
                self.assertTrue(result["macs"][0]["is_local"])

    def test_explicit_vlan_history_does_not_accept_other_vlan(self):
        self.assertEqual(observe(raw(), {}, [dict(ROW, vlan=20)])["last_seen"], {})

    def test_unreadable_mappings_freeze_history_until_an_explicit_removal(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            raw_dir, staged, previous = [root / name for name in ("raw", "staged", "previous")]
            for path in (raw_dir, staged, previous):
                path.mkdir()
            inventory = root / "inventory.tsv"
            inventory.write_text("10.0.0.1\tcumulus\toob1\n")
            config = root / "bmc.yaml"
            old = observe(raw(), {}, [ROW], checked_at="2026-10-20T01:00:00+00:00")
            (previous / "oob1.json").write_text(json.dumps({"bmc": old}))
            (raw_dir / "oob1.txt").write_text(raw(fdb=""))
            for value in (None, "mappings: [", "mappings: [{}]", "mappings: []"):
                if value is not None:
                    config.write_text(value)
                merge_snapshots(inventory, raw_dir, staged, previous, config, root / "lldp.json")
                bmc = json.loads((staged / "oob1.json").read_text())["bmc"]
                self.assertEqual(bmc["last_seen"], {} if value == "mappings: []" else old["last_seen"])
                self.assertEqual(bmc["fdb_status"], "ok")

    def test_merge_preserves_fabric_stale_status_and_fresh_bmc(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            raw_dir, staged, previous = [root / name for name in ("raw", "staged", "previous")]
            for path in (raw_dir, staged, previous):
                path.mkdir()
            inventory = root / "inventory.tsv"
            inventory.write_text("10.0.0.1\tcumulus\toob1\n10.0.0.2\tcumulus\toob2\n")
            config = root / "bmc.yaml"
            config.write_text("version: 1\nmappings: " + json.dumps([ROW]) + "\n")
            old = {"arp": [{"ip": "old"}], "_collection": {"status": "stale"}}
            (staged / "oob1.json").write_text(json.dumps(old))
            (raw_dir / "oob1.txt").write_text(raw(route_error=True))
            lldp = root / "lldp.json"
            lldp.write_text(json.dumps({"neighbors": {"oob1": {"swp2": {"device": "oob2"}}}}))
            merge_snapshots(inventory, raw_dir, staged, previous, config, lldp)
            result = json.loads((staged / "oob1.json").read_text())
            self.assertEqual(result["arp"], old["arp"])
            self.assertEqual(result["_collection"]["status"], "stale")
            self.assertEqual(result["bmc"]["fdb_status"], "ok")
            self.assertTrue(result["bmc"]["ports"]["swp2"]["is_uplink"])
            unavailable = json.loads((staged / "oob2.json").read_text())
            self.assertEqual(unavailable["_collection"]["status"], "unavailable")
            self.assertEqual(unavailable["bmc"]["fdb_status"], "error")


@unittest.skipUnless(shutil.which("flock") and shutil.which("timeout"), "requires util-linux flock and timeout")
class BmcFabricIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        (self.root / "monitor-results").mkdir()
        (self.root / "devices.yaml").write_text("devices:\n  10.0.0.1: oob1\n")
        (self.root / "bmc.yaml").write_text("version: 1\nmappings: " + json.dumps([ROW]) + "\n")
        self.snapshot = self.root / "remote.txt"
        self.snapshot.write_text(raw())
        # No SSH or switch access: the executable only emits the test fixture.
        (self.bin / "ssh").write_text('#!/bin/sh\ncat "$BMC_TEST_REMOTE"\n')
        (self.bin / "ping").write_text("#!/bin/sh\nexit 0\n")
        for path in self.bin.iterdir():
            path.chmod(0o755)
        self.env = dict(os.environ, PATH=str(self.bin) + os.pathsep + os.environ["PATH"],
                        NFA_DIR=str(self.root), NFA_CONFIG_HELPER=str(self.root / "no-config"),
                        FABRIC_SCAN_MIN_INTERVAL_SECONDS="0", NFA_MONITOR_LOCK_FILE=str(self.root / "global.lock"),
                        FABRIC_SCAN_LOCK_FILE=str(self.root / "fabric.lock"), BMC_TEST_REMOTE=str(self.snapshot))
        self.env.pop("NFA_MONITOR_LOCK_HELD", None)

    def scan(self):
        completed = subprocess.run([shutil.which("bash"), str(ROOT / "nfa/fabric-scan.sh")],
                                   env=self.env, text=True, capture_output=True, timeout=25)
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        output = self.root / "monitor-results/fabric-tables"
        return json.loads((output / "oob1.json").read_text()), json.loads((output / "summary.json").read_text())

    def test_future_last_success_does_not_skip_scan(self):
        self.scan()
        self.snapshot.write_text(raw(fdb=""))
        self.env.update(FABRIC_SCAN_MIN_INTERVAL_SECONDS="300", NFA_FABRIC_SCAN_FORCE="0")
        stamp = self.root / "monitor-results/.fabric-scan-last-success"
        stamp.write_text(str(int(time.time()) - 10))
        os.utime(self.root / "devices.yaml", (time.time() - 60,) * 2)  # saved before that scan
        self.assertTrue(self.scan()[0]["bmc"]["macs"])
        stamp.write_text(str(int(time.time()) + 86400))
        self.assertFalse(self.scan()[0]["bmc"]["macs"])

    def test_a_device_list_saved_during_a_scan_is_scanned_by_the_next(self):
        """The scan reads the list at its start and noted the time at its end: a
        switch added in between stayed unknown for a whole interval."""
        self.env.update(FABRIC_SCAN_MIN_INTERVAL_SECONDS="300", NFA_FABRIC_SCAN_FORCE="0")
        devices, ssh = self.root / "devices.yaml", self.bin / "ssh"
        os.utime(devices, (time.time() - 60,) * 2)
        answer = ssh.read_text()
        ssh.write_text(answer + 'grep -q oob2 "$NFA_DIR/devices.yaml" || '
                                'echo "  10.0.0.2: oob2" >> "$NFA_DIR/devices.yaml"\n')
        self.assertEqual([row["hostname"] for row in self.scan()[1]["devices"]], ["oob1"])
        ssh.write_text(answer)
        self.assertEqual([row["hostname"] for row in self.scan()[1]["devices"]], ["oob1", "oob2"])
        # A list from a clock that was ahead does not count as saved meanwhile.
        os.utime(devices, (time.time() + 86400,) * 2)
        self.env.update(NFA_FABRIC_SCAN_FORCE="1")
        started = int(time.time())
        self.scan()
        self.assertGreaterEqual(int((self.root / "monitor-results/.fabric-scan-last-success").read_text()), started)

    def test_real_scan_keeps_fresh_bmc_when_routes_fail_then_marks_transport_unknown(self):
        first, summary = self.scan()
        self.assertTrue(summary["complete"])
        self.assertEqual(first["bmc"]["fdb_status"], "ok")
        results = get_results(self.root / "devices.yaml", self.root / "bmc.yaml",
                              self.root / "monitor-results/fabric-tables")
        self.assertEqual(results["rows"][0]["status"], "MATCH")
        self.snapshot.write_text(raw(route_error=True))
        second, summary = self.scan()
        self.assertFalse(summary["complete"])
        self.assertEqual(second["_collection"]["status"], "stale")
        self.assertEqual(second["bmc"]["fdb_status"], "ok")
        self.assertEqual(second["bmc"]["link_status"], "ok")
        self.snapshot.write_text("")
        third, summary = self.scan()
        self.assertEqual(third["bmc"]["fdb_status"], "error")
        self.assertEqual(third["bmc"]["last_seen"], second["bmc"]["last_seen"])
        self.assertEqual(third["bmc"]["macs"], [])

    def test_new_host_with_route_failure_stays_fabric_unavailable_across_scans(self):
        self.snapshot.write_text(raw(route_error=True))
        for _ in range(2):
            snapshot, summary = self.scan()
            self.assertEqual(summary["devices"][0]["status"], "unavailable")
            self.assertEqual(snapshot["_collection"]["status"], "unavailable")
            self.assertEqual(snapshot["bmc"]["fdb_status"], "ok")

    def test_same_name_at_new_address_cannot_inherit_observations(self):
        first, _ = self.scan()
        self.assertTrue(first["bmc"]["last_seen"])
        devices = self.root / "devices.yaml"
        devices.write_text("devices:\n  10.0.0.9: oob1\n")
        results = get_results(devices, self.root / "bmc.yaml", self.root / "monitor-results/fabric-tables")
        self.assertEqual(results["rows"][0]["status"], "UNKNOWN")
        self.assertIsNone(results["rows"][0]["last_seen"])
        self.snapshot.write_text(raw(route_error=True, fdb=""))
        changed, summary = self.scan()
        self.assertEqual(summary["devices"][0]["status"], "unavailable")
        self.assertEqual(changed["_collection"]["address"], "10.0.0.9")
        self.assertFalse(changed.get("routes"))
        self.assertFalse(changed["bmc"]["last_seen"])

    def test_inventory_append_error_or_silent_loss_preserves_the_previous_generation(self):
        (self.root / "devices.yaml").write_text("devices:\n  10.0.0.1: oob1\n  10.0.0.2: oob2\n")
        _, summary = self.scan()
        self.assertEqual(len(summary["devices"]), 2)
        published = self.root / "monitor-results/fabric-tables"
        previous = {p.name: p.read_bytes() for p in published.glob("*.json")}
        hook = self.root / "printf.sh"
        hook.write_text(r"""function printf() {
    if [[ "$1" == '%s\t%s\t%s\n' && "$4" == oob2 ]]; then
        echo "inventory fault" >&2
        return "$FAULT_STATUS"
    fi
    builtin printf "$@"
}
""")
        for status in ("1", "0"):
            result = subprocess.run([shutil.which("bash"), str(ROOT / "nfa/fabric-scan.sh")],
                                    env=dict(self.env, BASH_ENV=str(hook), FAULT_STATUS=status),
                                    text=True, capture_output=True, timeout=25)
            self.assertIn("inventory fault", result.stderr)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual({p.name: p.read_bytes() for p in published.glob("*.json")}, previous)

    def test_one_unreadable_file_never_replaces_the_last_complete_scan(self):
        first, summary = self.scan()
        published = self.root / "monitor-results/fabric-tables"
        # Inject a single read failure inside the scan subprocess, before
        # the file is opened by either pathlib or the inline scan helpers.
        (self.bin / "sitecustomize.py").write_text("""
import errno, os, sys
def fail_read(event, args):
    if event != "open" or args[1] != "r" or getattr(sys, "audit_failed", False) or len(sys.argv) < 2:
        return
    phase = os.environ.get("TEST_FAULT")
    if phase == "merge":
        match = sys.argv[0].endswith("bmc_collection.py")
    elif phase == "summary":
        match = sys.argv[0] == "-" and sys.argv[-1].endswith("/summary.json")
    else:
        match = sys.argv[0] == "-" and sys.argv[1].endswith("/fabric-tables/oob1.json")
    directory = "fabric-tables" if phase == "fallback" else "data"
    if match and str(args[0]).endswith("/" + directory + "/oob1.json"):
        sys.audit_failed = True
        raise OSError(errno.EIO, "simulated fabric read failure")
sys.addaudithook(fail_read)
""")
        for phase in ("merge", "fallback", "summary"):
            with self.subTest(phase=phase):
                self.snapshot.write_text(raw(route_error=phase == "fallback"))
                env = dict(self.env, TEST_FAULT=phase,
                           PYTHONPATH=os.pathsep.join([str(self.bin), str(Path(yaml.__file__).parent.parent),
                                                      self.env.get("PYTHONPATH", "")]))
                result = subprocess.run([shutil.which("bash"), str(ROOT / "nfa/fabric-scan.sh")],
                                        env=env, text=True, capture_output=True, timeout=25)
                self.assertIn("simulated fabric read failure", result.stderr)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(first, json.loads((published / "oob1.json").read_text()))
                self.assertEqual(summary, json.loads((published / "summary.json").read_text()))

    def test_missing_json_link_support_does_not_break_existing_fabric(self):
        self.snapshot.write_text(raw(links="__NFA_COLLECTION_ERROR__:BMC_LINK"))
        snapshot, summary = self.scan()
        self.assertTrue(summary["complete"])
        self.assertEqual(snapshot["bmc"]["link_status"], "error")
        self.assertEqual(snapshot["bmc"]["fdb_status"], "ok")


class BmcDeploymentTests(unittest.TestCase):
    def test_update_preserves_config_and_web_write_mode(self):
        source = (ROOT / "install.sh").read_text()
        self.assertIn('sudo cp -a "$NFA_INSTALL_DIR/bmc.yaml" "$_preserved_dir/"', source)
        self.assertIn('sudo cp "$_preserved_dir/bmc.yaml" "$NFA_INSTALL_DIR/"', source)
        self.assertIn('sources+=("$NFA_INSTALL_DIR/bmc.yaml")', source)
        self.assertIn('sudo chmod 664 "$NFA_INSTALL_DIR/bmc.yaml"', source)

    def test_native_update_drains_bmc_writer_before_preserving_configuration(self):
        source = (ROOT / "install.sh").read_text()
        quiesce = source[source.index("own_namespace_pgrep() {"):source.index("\nsnapshot_update_file()")]
        with tempfile.TemporaryDirectory() as temporary:
            # Simulate one in-flight CGI: the first wait drains it.  An
            # installer that forgets BMC would return without ever waiting.
            script = r'''
INSTALL_MODE=update
WEB_ROOT=/web
NFA_PROC_ROOT="$BMC_TEST_DRAIN/proc"
NFA_UPDATE_LOCK_TIMEOUT=2
touch "$BMC_TEST_DRAIN/active"
systemctl() { return 1; }
ps() {
    if [[ "$2" == 424242 ]]; then printf '/web/bmc-api.sh\n'; else printf '1\n'; fi
}
pgrep() {
    if [[ "$3" == /web/bmc-api.sh && -f "$BMC_TEST_DRAIN/active" ]]; then printf '424242\n'; fi
}
sleep() { touch "$BMC_TEST_DRAIN/waited"; rm "$BMC_TEST_DRAIN/active"; }
'''
            result = subprocess.run(["bash", "-c", script + quiesce +
                                     '\nquiesce_update_web && test -f "$BMC_TEST_DRAIN/waited"'],
                                    env=dict(os.environ, BMC_TEST_DRAIN=temporary),
                                    text=True, capture_output=True, timeout=5)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertLess(source.index("quiesce_update_web || exit 1"),
                        source.index('sudo cp -a "$NFA_INSTALL_DIR/bmc.yaml" "$_preserved_dir/"'))

    def test_docker_persistent_config_uses_existing_non_destructive_seeder(self):
        source = (ROOT / "docker/docker-entrypoint.sh").read_text()
        self.assertIn('_setup_config_file bmc.yaml', source)
        self.assertIn('if [ ! -f /home/nfa/nfa/bmc.yaml ]; then', source)
        self.assertIn('chmod 664 /home/nfa/nfa/bmc.yaml', source)


if __name__ == "__main__":
    unittest.main()
