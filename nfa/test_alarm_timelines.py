"""Every alarm must have a way to close after its measurement stops.

A gap proves no recovery, so an open alarm waits for the reading that raised
it. In real life that reading often never comes again: the link goes down, the
module is swapped, the neighbor is shut, the sensor is gone. The tests here
walk the whole line: fault, lost measurement, end of the incident, and a second
fault, which has to be announced again.
"""

import contextlib
from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import sys
import time
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import ber_analyzer
import check_alerts
import generate_hardware_html
import process_bgp_data
import process_fabric_check_data
import process_routes_data
from link_flap_analyzer import LinkFlapAnalyzer
from test_audit_beralert_alerts import AlertSiteTestCase, BUSY, HOST
from test_audit_beralert_ber import l1_show
from test_optical_history_shards import (
    DOM_SAMPLE, LEAF1_FILE, OpticalShardAnalyzerRunTests,
)

DAY = 24 * 3600


def titles(alerts):
    return [title for _severity, title, _message in alerts.delivered]


class BerTimelineTests(AlertSiteTestCase):
    def setUp(self):
        super().setUp()
        (self.results / "optical-history").mkdir()
        (self.results / "ber-data").mkdir()
        self.shard = self.results / "ber-history" / f"{HOST}.json"

    def poll(self, ports, phy):
        """``ports`` as {name: (packets, errors)}, ``phy`` as l1-show prints it."""
        path = self.results / "ber-data" / f"{HOST}_l1_show.txt"
        path.write_text(phy if isinstance(phy, str) else l1_show(
            {port: (1, -9, symbols) for port, symbols in phy.items()}))
        self.collect_ber({
            port: (packets, packets, errors, 0)
            for port, (packets, errors) in ports.items()
        })
        return self.immediate()

    def open_alarm(self):
        """Many symbol errors: a few alone send no message."""
        self.poll({"swp1": (BUSY, 0), "swp2": (BUSY, 0)}, {"swp1": 100, "swp2": 5})
        fault = self.poll(
            {"swp1": (2 * BUSY, 0), "swp2": (2 * BUSY, 0)}, {"swp1": 2100, "swp2": 5})
        self.assertEqual(titles(fault), ["BER Critical"])

    def test_a_port_that_goes_down_after_symbol_errors_closes_its_alarm(self):
        self.open_alarm()
        down = self.poll(
            {"swp1": (2 * BUSY, 0), "swp2": (3 * BUSY, 0)}, {"swp1": 2100, "swp2": 5})
        self.assertEqual(titles(down), ["BER Recovered"])
        self.assertIn("1 idle port is not graded", down.delivered[0][2])
        self.assertEqual(down.get_alert_state(HOST, "ber_health"), "OK")

        # The other port fails, recovers and fails again: three messages.
        seen = []
        for cycle, errors in ((4, 200000), (5, 200000), (6, 400000)):
            seen += titles(self.poll(
                {"swp1": (2 * BUSY, 0), "swp2": (cycle * BUSY, errors)},
                {"swp1": 2100, "swp2": 5}))
        self.assertEqual(seen, ["BER Critical", "BER Recovered", "BER Critical"])

    def test_l1_collection_switched_off_ends_the_wait(self):
        for line in ("l1-show skipped\n", "l1-show not available\n"):
            with self.subTest(line=line):
                self.open_alarm()
                off = self.poll({"swp1": (3 * BUSY, 0), "swp2": (3 * BUSY, 0)}, line)
                self.assertEqual(titles(off), ["BER Recovered"])
                for path in (self.root / "alert-states").iterdir():
                    path.unlink()
                self.shard.unlink()
                (self.results / "ber_baseline.json").unlink()

    def test_a_failed_l1_reading_is_waited_for_no_longer_than_a_day(self):
        self.open_alarm()
        gap = self.poll({"swp1": (3 * BUSY, 0), "swp2": (3 * BUSY, 0)}, "l1-show failed\n")
        self.assertEqual(titles(gap), [])
        self.assertNotEqual(gap.get_alert_state(HOST, "ber_health"), "OK")

        document = json.loads(self.shard.read_text())
        record = document["history"][f"{HOST}:swp1"][-1]
        self.assertEqual(record["pending_phy"], ["symbol errors"])
        record["pending_phy_since"]["symbol errors"] -= DAY
        self.shard.write_text(json.dumps(document))
        end = self.poll({"swp1": (4 * BUSY, 0), "swp2": (4 * BUSY, 0)}, "l1-show failed\n")
        self.assertEqual(titles(end), ["BER Recovered"])


def block(name, dom, state="up"):
    return f"--- Interface: {name}\nInterface state: {state}\n{dom}"


def dom(lanes, *, serial=None, faulty=()):
    """One module with ``lanes`` channels; ``faulty`` ones receive no light."""
    head = DOM_SAMPLE.splitlines()
    text = head[:4] + ([f"        Vendor SN : {serial}"] if serial else []) + head[4:6]
    for lane in range(1, lanes + 1):
        for line in head[6:]:
            line = line.replace("Channel 1", f"Channel {lane}")
            if lane in faulty and line.lstrip().startswith("Receiver"):
                line = line.replace("0.6982 mW / -1.56", "0.0010 mW / -30.00")
            text.append(line)
    return "\n".join(text) + "\n"


HEADER = "=== OPTICAL DIAGNOSTICS ===\n"
EMPTY = "No transceiver data\n"
HOT = DOM_SAMPLE.replace("31.50", "90.50")


class OpticalTimelineTests(AlertSiteTestCase):
    def setUp(self):
        super().setUp()
        (self.results / "ber-history").mkdir()
        self.worker = OpticalShardAnalyzerRunTests()
        self.worker.result_dir = self.results
        self.worker.data_dir = self.results / "optical-data"
        self.worker.data_dir.mkdir(exist_ok=True)
        self.shard = self.results / "optical-history" / f"{HOST}.json"

    def poll(self, *blocks):
        self.assertTrue(self.worker._run({HOST: "OK"}, {HOST: HEADER + "".join(blocks)}))
        return self.immediate()

    def state(self):
        return self.checker().get_alert_state(HOST, "optical_health").partition(":")[0]

    def coverage(self):
        report = json.loads((self.results / "summary" / "optical-summary.json").read_text())
        return report["collection_status"], report["unknown"]

    def edit_shard(self, change):
        document = json.loads(self.shard.read_text())
        change(document)
        self.shard.write_text(json.dumps(document))

    def assert_rearmed(self, *others):
        """A second fault and its end are announced again."""
        self.assertEqual(titles(self.poll(block("swp1", HOT), *others)), ["Optical Critical"])
        self.assertEqual(titles(self.poll(block("swp1", DOM_SAMPLE), *others)), ["Optical Recovered"])

    def test_one_timeout_on_a_port_without_optics_leaves_nothing_behind(self):
        timeout = "__NFA_COLLECTION_ERROR__:OPTICAL_TIMEOUT:swp2\n" + EMPTY
        budget = "__NFA_COLLECTION_ERROR__:OPTICAL_BUDGET:swp2\n" + EMPTY
        copper = "Passive copper cable, no diagnostics available here today\n"
        for name, failed, answer in (
                ("empty cage", timeout, block("swp2", EMPTY, "down")),
                ("RJ45 with a link", budget, block("swp2", EMPTY)),
                ("identity only", timeout, block("swp2", "\n".join(
                    DOM_SAMPLE.splitlines()[:4]) + "\n")),
                ("copper cable", timeout, block("swp2", copper))):
            with self.subTest(name):
                self.poll(block("swp1", HOT), block("swp2", failed))
                self.assertEqual(self.state(), "CRITICAL+UNKNOWN")
                end = self.poll(block("swp1", DOM_SAMPLE), answer)
                self.assertEqual(titles(end), ["Optical Recovered"])
                self.assertEqual((self.state(), self.coverage()), ("OK", ("complete", 0)))
                self.assert_rearmed(answer)

    def test_an_unknown_row_left_by_an_older_version_is_settled_by_an_answer(self):
        self.poll(block("swp1", HOT), block("swp2", EMPTY))

        def from_0_1_54(document):
            for key in ("pending_conditions", "pending_metrics", "pending_evidence"):
                document.pop(key, None)
            document["current"][f"{HOST}:swp2"] = {"health_status": "unknown"}

        self.edit_shard(from_0_1_54)
        self.assertEqual(titles(self.poll(
            block("swp1", DOM_SAMPLE), block("swp2", EMPTY))), ["Optical Recovered"])
        self.assert_rearmed(block("swp2", EMPTY))

    def test_another_unreadable_port_does_not_keep_a_cleared_critical_open(self):
        timeout = block("swp2", "__NFA_COLLECTION_ERROR__:OPTICAL_TIMEOUT:swp2\n" + EMPTY)
        self.poll(block("swp1", HOT), timeout)
        # swp2 leaves the listing, so nothing settles its condition yet.
        end = self.poll(block("swp1", DOM_SAMPLE))
        self.assertEqual(titles(end), ["Optical Critical Cleared"])
        self.assertIn("still incomplete or unknown", end.delivered[0][2])
        self.assertEqual(self.state(), "WARNING_UNKNOWN")
        self.assertEqual(titles(self.poll(block("swp1", HOT))), ["Optical Critical"])

    def test_a_removed_port_is_forgotten_although_another_one_always_fails(self):
        failing = block("swp9", "__NFA_COLLECTION_ERROR__:OPTICAL_TIMEOUT:swp9\n" + EMPTY)
        self.poll(block("swp1", DOM_SAMPLE), block("swp2", HOT), failing)
        for _poll in range(3):
            self.poll(block("swp1", DOM_SAMPLE), failing)
        document = json.loads(self.shard.read_text())
        self.assertIn(f"{HOST}:swp2", document["pending_metrics"])
        self.assertEqual(list(document["pending_seen"]), [f"{HOST}:swp2"])

        self.edit_shard(lambda document: document["pending_seen"].update(
            {f"{HOST}:swp2": time.time() - DAY - 60}))
        self.poll(block("swp1", DOM_SAMPLE), failing)
        document = json.loads(self.shard.read_text())
        self.assertNotIn("pending_metrics", document)
        self.assertNotIn("pending_seen", document)
        self.assertEqual(titles(self.poll(block("swp1", HOT), failing)), ["Optical Critical"])

    def test_a_replaced_module_does_not_inherit_the_faulty_lane(self):
        self.poll(block("swp1", dom(8, serial="A1", faulty=(6,))))
        self.assertEqual(self.state(), "CRITICAL")
        end = self.poll(block("swp1", dom(4, serial="B2")))
        self.assertEqual(titles(end), ["Optical Recovered"])
        self.assertEqual((self.state(), self.coverage()), ("OK", ("complete", 0)))
        self.assert_rearmed()

    def test_a_replaced_module_with_its_own_fault_keeps_the_alarm_open(self):
        self.poll(block("swp1", dom(8, serial="A1", faulty=(6,))))
        self.assertEqual(titles(self.poll(
            block("swp1", dom(4, serial="B2", faulty=(2,))))), [])
        self.assertEqual(self.state(), "CRITICAL")
        document = json.loads(self.shard.read_text())
        self.assertEqual(document["pending_metrics"], {f"{HOST}:swp1": ["rx_power:2"]})
        self.assertEqual(document["pending_evidence"][f"{HOST}:swp1"]["module"]["sn"], "B2")
        # The lane of the same module still needs its own reading.
        self.assertEqual(titles(self.poll(
            block("swp1", dom(1, serial="B2")))), ["Optical Warning"])
        self.assertEqual(titles(self.poll(
            block("swp1", dom(4, serial="B2")))), ["Optical Recovered"])

    def test_a_lane_that_moved_to_another_breakout_port_is_not_awaited(self):
        # 2x: swp1s0 owns channels 1-4. 4x: channels 3-4 belong to swp1s1.
        wide = dom(8, serial="A1", faulty=(3,))
        self.poll(block("swp1s0", wide), block("swp1s1", wide))
        self.assertEqual(self.state(), "CRITICAL")
        narrow = dom(8, serial="A1")
        end = self.poll(*(block(f"swp1s{index}", narrow) for index in range(4)))
        self.assertEqual(titles(end), ["Optical Recovered"])
        self.assertEqual(self.coverage(), ("complete", 0))

    def test_an_unmeasured_lane_is_waited_for_no_longer_than_a_day(self):
        self.poll(block("swp1", dom(8, faulty=(6,))))
        partial = block("swp1", dom(4))
        self.assertEqual(titles(self.poll(partial)), ["Optical Warning"])
        self.assertEqual(self.state(), "WARNING_UNKNOWN")

        def a_day_later(document):
            document["pending_evidence"][f"{HOST}:swp1"]["at"] -= DAY

        self.edit_shard(a_day_later)
        self.assertEqual(titles(self.poll(partial)), ["Optical Recovered"])
        self.assertEqual(self.coverage(), ("complete", 0))


class FabricCheckTimelineTests(AlertSiteTestCase):
    DEVICES = ("leaf1", "leaf2", "spine1")

    def setUp(self):
        super().setUp()
        self.links = {("leaf1", "swp1"): ("leaf2", "swp1"), ("leaf1", "swp2"): ("spine1", "swp1")}
        self.ports = {
            "leaf1": {"swp1": self.port(1500), "swp2": self.port(), "swp3": self.port(up=False)},
            "leaf2": {"swp1": self.port(), "swp2": self.port(up=False)},
            "spine1": {"swp1": self.port(), "swp2": self.port(up=False)},
        }
        self.summary_file = self.results / "summary" / "fabric-check-summary.json"

    @staticmethod
    def port(mtu=9216, up=True):
        return ({"oper": "UP", "mtu": mtu, "speed": 100000} if up
                else {"oper": "DOWN", "mtu": mtu})

    def poll(self, *, managed=DEVICES, collected=DEVICES):
        neighbors = {}
        for one, other in self.links.items():
            for local, remote in ((one, other), (other, one)):
                if local[0] in collected:
                    neighbors.setdefault(local[0], {})[local[1]] = {
                        "device": remote[0], "port": remote[1]}
        sidecar = self.root / "lldp_neighbors.json"
        sidecar.write_text(json.dumps({
            "neighbors": neighbors,
            "ports": {name: self.ports[name] for name in collected}}))
        with mock.patch.object(process_fabric_check_data, "load_managed_devices",
                               return_value=list(managed)):
            analyzer = process_fabric_check_data.FabricCheckAnalyzer(
                str(self.results), sidecar_path=str(sidecar), configs_dir=str(self.root))
        analyzer.analyze()
        analyzer.export_html(str(self.results / "fabric-check-analysis.html"))
        alerts = self.checker()
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertTrue(alerts.check_fabric_check_alerts())
        self.assertFalse(alerts.had_error)
        return alerts

    def state(self):
        return self.checker().get_alert_state("_fabric", "fabric_check").partition(":")[0]

    def assert_rearmed(self, **options):
        self.links[("leaf1", "swp2")] = ("spine1", "swp1")
        self.ports["leaf1"]["swp2"] = self.port(1500)
        self.ports["spine1"]["swp1"] = self.port()
        self.assertEqual(titles(self.poll(**options)), ["Fabric Link Mismatches"])

    def assert_closes_without_the_link(self):
        self.assertEqual(titles(self.poll()), ["Fabric Link Mismatches"])
        del self.links[("leaf1", "swp1")]
        self.ports["leaf1"].pop("swp1")
        self.ports["leaf1"].update(self.replacement)
        gone = self.poll()
        # Nothing was repaired, so no recovery is claimed.
        self.assertEqual((titles(gone), self.state()), ([], "OK"))
        self.assertEqual(json.loads(self.summary_file.read_text())["collection_status"], "current")
        self.assert_rearmed()

    def test_the_alarm_of_a_pulled_cable_closes(self):
        self.replacement = {"swp1": self.port(1500, up=False)}
        self.assert_closes_without_the_link()

    def test_the_alarm_of_a_port_that_was_split_closes(self):
        self.replacement = {"swp1s0": self.port(up=False), "swp1s1": self.port(up=False)}
        self.assert_closes_without_the_link()

    def test_another_device_that_does_not_answer_does_not_hold_the_alarm(self):
        self.poll()
        self.ports["leaf1"]["swp1"] = self.port()
        fixed = self.poll(collected=("leaf1", "leaf2"))
        self.assertEqual(titles(fixed), ["Fabric Link Mismatches Cleared"])
        self.assertIn("Only 2 of 3 devices were collected.", fixed.delivered[0][2])
        self.ports["leaf2"]["swp1"] = self.port(1500)
        again = self.poll(collected=("leaf1", "leaf2"))
        self.assertEqual(titles(again), ["Fabric Link Mismatches"])

    def test_an_end_that_does_not_answer_holds_the_alarm_for_a_day_at_most(self):
        self.poll()
        half = {"collected": ("leaf1", "spine1")}
        for _poll in range(2):
            self.assertEqual((titles(self.poll(**half)), self.state()), ([], "CRITICAL"))
        document = json.loads(self.summary_file.read_text())
        (kind, ends, since), = document["unverified_since"]
        self.assertEqual((kind, ends), ("mtu-mismatch", [["leaf1", "swp1"], ["leaf2", "swp1"]]))
        document["unverified_since"] = [[kind, ends, since - DAY - 60]]
        self.summary_file.write_text(json.dumps(document))
        self.assertEqual((titles(self.poll(**half)), self.state()), ([], "OK"))
        self.assert_rearmed(**half)


class RouteTimelineTests(AlertSiteTestCase):
    def setUp(self):
        super().setUp()
        self.tables = self.results / "fabric-tables"
        self.tables.mkdir()
        self.start = int(time.time()) - 4 * DAY

    def poll(self, at, counts):
        stamp = datetime.fromtimestamp(self.start + at, timezone.utc).isoformat()
        for host, count in counts.items():
            current = count is not None
            (self.tables / f"{host}.json").write_text(json.dumps({
                "routes": {"default": [
                    {"prefix": f"10.0.{index}.0/24", "protocol": "bgp"}
                    for index in range(count or 0)]},
                "_collection": {"status": "current" if current else "unavailable",
                                "last_success": stamp}}))
        (self.tables / "summary.json").write_text(json.dumps({"timestamp": stamp}))
        with mock.patch.object(process_routes_data, "load_managed_devices",
                               return_value=sorted(counts)):
            analyzer = process_routes_data.RoutesAnalyzer(
                str(self.results), now=self.start + at + 5)
        analyzer.analyze()
        analyzer.save_state()
        analyzer.export_html(str(self.results / "routes-analysis.html"))
        alerts = self.checker()
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertTrue(alerts.check_routes_alerts())
        self.assertFalse(alerts.had_error)
        return alerts

    def test_another_device_that_does_not_answer_does_not_hold_the_alarm(self):
        self.poll(0, {"leaf1": 200, "leaf2": 200})
        self.assertEqual(titles(self.poll(600, {"leaf1": 0, "leaf2": 200})),
                         ["Route Table Anomalies"])
        day_later = 600 + DAY + 600
        end = self.poll(1200, {"leaf1": 200, "leaf2": None})
        self.assertEqual(titles(end), ["Route Table Anomalies Cleared"])
        self.assertIn("Only 1 of 2 devices were collected.", end.delivered[0][2])
        # The count of uncollected devices is not news.
        self.assertEqual(titles(self.poll(day_later, {"leaf1": 200, "leaf2": None})), [])
        self.assertEqual(titles(self.poll(day_later + 600, {"leaf1": 200, "leaf2": 200})), [])
        self.assertEqual(titles(self.poll(day_later + 1200, {"leaf1": 0, "leaf2": None})),
                         ["Route Table Anomalies"])

    def test_the_device_that_lost_its_routes_holds_the_alarm_for_a_day_more(self):
        self.poll(0, {"leaf1": 200, "leaf2": 200})
        self.poll(600, {"leaf1": 0, "leaf2": 200})
        gone = {"leaf1": None, "leaf2": 200}
        held = self.poll(600 + DAY + 600, gone)
        self.assertEqual(titles(held), [])
        self.assertTrue(held.get_alert_state("_fabric", "routes").startswith("CRITICAL"))
        end = self.poll(600 + 2 * DAY + 600, gone)
        self.assertEqual(titles(end), ["Route Table Anomalies Cleared"])


class BgpTimelineTests(AlertSiteTestCase):
    HEAD = """
IPv4 Unicast Summary:
BGP router identifier 10.0.0.1, local AS number 65001 vrf-id 0

Neighbor        V         AS MsgRcvd MsgSent   TblVer  InQ OutQ  Up/Down State/PfxRcd   PfxSnt Desc
"""
    ALWAYS = ["bgp_neighbors_down", "bgp_session_flaps"]

    def setUp(self):
        super().setUp()
        self.raw = self.results / "bgp-data" / f"{HOST}_bgp.txt"
        self.raw.parent.mkdir()
        evpn = self.results / "evpn-data" / f"{HOST}_evpn.txt"
        evpn.parent.mkdir()
        evpn.write_text("=== EVPN VNI SUMMARY ===\n=== EVPN TYPE COUNTS ===\n")
        self.start = int(time.time()) - DAY

    @staticmethod
    def up(seconds, dropped=0, received=100):
        return {"state": "Established", "for": seconds, "dropped": dropped, "received": received}

    @staticmethod
    def down(seconds, state="Active", dropped=0, received=100):
        return {"state": state, "for": seconds, "dropped": dropped, "received": received}

    def poll(self, minute, summary=False, **sessions):
        """One collection and its alert step, ``minute`` minutes into the day."""
        text, peers = self.HEAD, {}
        for name, row in sessions.items():
            age = row["for"]
            stamp = "never" if age is None else "%02d:%02d:%02d" % (
                age // 3600, age % 3600 // 60, age % 60)
            shown = 5 if row["state"] == "Established" else row["state"]
            text += (f"{name} 4 65002 {row['received']} 100 0 0 0 {stamp} {shown}"
                     f" {5 if shown == 5 else 0} far\n")
            peers[name] = {
                "remoteAs": 65002, "state": row["state"], "peerUptime": stamp,
                "peerUptimeMsec": (age or 0) * 1000, "connectionsDropped": row["dropped"],
                "connectionsEstablished": row["dropped"] + 1, "msgRcvd": row["received"]}
        document = {"default": {"ipv4Unicast": {
            "routerId": "10.0.0.1", "as": 65001, "vrfName": "default",
            "peers": peers, "totalPeers": len(peers)}}}
        text += f"\nTotal number of neighbors {len(peers)}"
        if not peers:       # what FRR 10 prints for VRFs without neighbors
            text = "".join(f"% No BGP neighbors found in VRF {vrf}\n" for vrf in ("default", "RED"))
            document = {"default": {}, "RED": {}}
        self.raw.write_text(
            f"{text}\n===BGP_JSON_START===\n{json.dumps(document)}\n===BGP_JSON_END===\n")
        now = self.start + minute * 60
        os.utime(self.raw, (now, now))
        with contextlib.redirect_stdout(io.StringIO()), \
                mock.patch("time.time", return_value=now + 5):
            process_bgp_data.process_bgp_data_files(self.raw.parent)
            alerts = self.checker()
            if summary:
                alerts.config["alert_strategy"] = {
                    "mode": "summary", "always_immediate": self.ALWAYS}
                alerts.check_always_immediate_alerts([HOST])
            else:
                alerts.get_device_flap_counts = lambda *a, **k: None
                alerts.check_processed_network_alerts = lambda *a, **k: True
                alerts.check_network_alerts(HOST)
        self.assertFalse(alerts.had_error)
        return alerts

    def assert_flaps_again(self, minute, **others):
        self.poll(minute, swp1=self.up(600, dropped=20), **others)
        self.assertEqual(titles(self.poll(
            minute + 10, swp1=self.up(60, dropped=25), **others)), ["⚡ Critical BGP Session Flapping"])

    def test_the_flap_alarm_of_a_session_that_was_shut_closes_with_its_hour(self):
        for name, after in (
                ("shut", {"state": "Idle (Admin)"}), ("never up since a restart", {})):
            with self.subTest(name):
                self.poll(0, swp1=self.up(7200), swp2=self.up(7200))
                self.assertEqual(titles(self.poll(
                    10, swp1=self.up(60, dropped=6), swp2=self.up(7800))),
                    ["⚡ Critical BGP Session Flapping"])
                seen = []
                for minute in range(20, 100, 10):
                    alerts = self.poll(
                        minute, swp2=self.up(7200 + 60 * minute),
                        swp1=self.down((minute - 15) * 60 if after else None,
                                       dropped=7 if after else 0, **after))
                    seen += [row for row in alerts.delivered if "Flap" in row[1] or "Stab" in row[1]]
                self.assertEqual([title for _severity, title, _message in seen],
                                 ["BGP Sessions Stabilized"])
                self.assertIn("Not established now: default/swp1", seen[0][2])
                self.assertEqual("administratively" in seen[0][2], bool(after))
                self.assert_flaps_again(200, swp2=self.up(20000))
                for path in [*(self.root / "alert-states").iterdir(),
                             self.results / "bgp_history.json"]:
                    path.unlink()

    def test_a_session_that_is_up_is_not_named_when_its_flaps_end(self):
        self.poll(0, swp1=self.up(7200))
        self.poll(10, swp1=self.up(60, dropped=6))
        end = self.poll(80, swp1=self.up(4260, dropped=6))
        self.assertEqual(end.delivered, [(
            "RECOVERED", "BGP Sessions Stabilized",
            "Affected sessions are below the flap thresholds")])

    def test_a_storm_ends_when_its_session_goes_down(self):
        received = 100
        for minute, step in ((0, 0), (10, 100), (20, 9000)):
            received += step
            alerts = self.poll(minute, swp1=self.up(7200 + 60 * minute, received=received))
        self.assertEqual(titles(alerts), ["⚡ Critical BGP Update Storm"])
        seen = []
        for minute in range(30, 100, 10):
            seen += titles(self.poll(minute, swp1=self.down((minute - 25) * 60, dropped=1)))
        self.assertEqual([title for title in seen if "Update" in title],
                         ["BGP Update Rates Normal"])

    def test_an_hourly_schedule_reports_flaps(self):
        # Two collections of such a schedule are never exactly an hour apart.
        self.poll(0, swp1=self.up(7200))
        self.assertEqual(titles(self.poll(60.5, swp1=self.up(60, dropped=6))),
                         ["⚡ Critical BGP Session Flapping"])
        self.assertEqual(titles(self.poll(124, swp1=self.up(60, dropped=12))), [])
        self.assertEqual(titles(self.poll(185, swp1=self.up(3700, dropped=12))),
                         ["BGP Sessions Stabilized"])

    def test_a_neighbor_that_was_shut_does_not_hold_the_recovery_of_another(self):
        shut = self.down(9000, state="Idle (Admin)")
        self.poll(0, True, swp1=self.up(7200), swp2=shut)
        self.assertEqual(titles(self.poll(10, True, swp1=self.down(480, dropped=1), swp2=shut)),
                         ["BGP Neighbors Down"])
        back = self.poll(20, True, swp1=self.up(300, dropped=1), swp2=shut)
        self.assertEqual(back.delivered, [(
            "RECOVERED", "BGP Neighbors Recovered",
            "All BGP neighbors established, except 1 administratively shut down")])
        self.assertEqual(titles(self.poll(30, True, swp1=self.up(900, dropped=1), swp2=shut)), [])
        self.assertEqual(titles(self.poll(40, True, swp1=self.down(480, dropped=2), swp2=shut)),
                         ["BGP Neighbors Down"])

    def test_removing_the_last_neighbors_of_a_switch_closes_their_alarms(self):
        for summary in (False, True):
            with self.subTest(summary=summary):
                self.poll(0, summary, swp1=self.up(7200))
                down = self.poll(10, summary, swp1=self.down(480, dropped=6))
                self.assertIn("BGP Neighbors Down", titles(down))
                # One read without neighbors can be a miss.
                held = self.poll(20, summary)
                self.assertEqual(held.get_alert_state(HOST, "bgp_neighbors"), "CRITICAL")
                self.poll(30, summary)
                self.assertEqual(self.checker().get_alert_state(HOST, "bgp_neighbors"), "OK")
                # The flaps stay reported for their hour.
                seen = [title for minute in (40, 60, 80) for title in titles(self.poll(minute, summary))]
                self.assertEqual(seen, [])
                for alarm in ("bgp_neighbors", "bgp_session_flaps"):
                    self.assertIn(self.checker().get_alert_state(HOST, alarm), ("OK", "UNKNOWN"))
                for path in [*(self.root / "alert-states").iterdir(),
                             self.results / "bgp_history.json"]:
                    path.unlink()

    def test_a_shut_neighbor_hides_no_other_problem(self):
        shut = self.down(9000, state="Idle (Admin)")
        self.poll(0, True, swp1=self.up(7200), swp2=shut)
        self.poll(10, True, swp1=self.down(480, dropped=1), swp2=shut)
        # swp1 went down again a minute ago: a warning still, not a recovery.
        self.assertEqual(titles(self.poll(20, True, swp1=self.down(60, dropped=2), swp2=shut)), [])
        self.assertEqual(titles(self.poll(30, True, swp1=self.up(60, dropped=2), swp2=shut)),
                         ["BGP Neighbors Recovered"])


class HardwareTimelineTests(AlertSiteTestCase):
    CORES = "coretemp-isa-0000\nCore 0: +50°C\n"
    HOT_CORE = "Core 9: +95°C\n"
    BYPASS = ["cpu_temp_critical", "asic_temp_critical", "fan_critical_failure"]

    def setUp(self):
        super().setUp()
        self.raw = self.results / "hardware-data" / f"{HOST}_hardware.txt"
        self.raw.parent.mkdir()
        self.sample = int(time.time()) - 6 * 3600

    @staticmethod
    def environment(*rows, status="OK"):
        return ("__NFA_PLATFORM_ENVIRONMENT_START__\n"
                f"__NFA_HARDWARE_SOURCE_STATUS__:PLATFORM_ENVIRONMENT:{status}\n"
                + "\n".join(rows) + "\n__NFA_PLATFORM_ENVIRONMENT_END__\n")

    @staticmethod
    def fans(*rows):
        return ("__NFA_PLATFORM_FANS_START__\n__NFA_HARDWARE_SOURCE_STATUS__:PLATFORM_FANS:OK\n"
                + "\n".join(f"{name} {state} {rpm} 20000 3000 F2B" for name, state, rpm in rows)
                + "\n__NFA_PLATFORM_FANS_END__\n")

    def poll(self, text, *, summary=False, new=True):
        if new:
            self.raw.write_text(text)
            self.sample += 600
            os.utime(self.raw, (self.sample, self.sample))
        alerts = self.checker()
        with contextlib.redirect_stdout(io.StringIO()):
            if summary:
                alerts.config["alert_strategy"] = {
                    "mode": "summary", "always_immediate": self.BYPASS}
                alerts.check_always_immediate_alerts([HOST])
            else:
                alerts.check_hardware_alerts(HOST)
        self.assertFalse(alerts.had_error)
        return alerts

    def test_a_sensor_that_is_not_reported_any_more_ends_its_alarm(self):
        for summary in (False, True):
            with self.subTest(summary=summary):
                hot = self.poll(self.CORES + self.HOT_CORE, summary=summary)
                self.assertEqual(titles(hot), ["🔥 Critical CPU Temperature"])
                seen = []
                for _poll in range(2):
                    seen += titles(self.poll(self.CORES, summary=summary))
                    # Evaluated again without a new sample.
                    seen += titles(self.poll(self.CORES, summary=summary, new=False))
                self.assertEqual(seen, [])
                end = self.poll(self.CORES, summary=summary)
                self.assertEqual(end.delivered, [(
                    "RECOVERED", "CPU Temperature Recovered",
                    "CPU temperature: 50.0°C (back to normal; "
                    "no longer reported: coretemp-isa-0000/core 9)")])
                self.assertEqual(titles(self.poll(
                    self.CORES + self.HOT_CORE, summary=summary)), ["🔥 Critical CPU Temperature"])
                self.assertEqual(titles(self.poll(
                    self.CORES + "Core 9: +55°C\n", summary=summary)), ["CPU Temperature Recovered"])

    def test_a_sensor_that_comes_back_was_not_gone(self):
        self.poll(self.CORES + self.HOT_CORE)
        for text in (self.CORES, self.CORES, self.CORES + "Core 9: +90°C\n",
                     self.CORES, self.CORES):
            self.assertEqual(titles(self.poll(text)), [])

    def test_failed_reads_do_not_count_as_a_removed_sensor(self):
        failed = "__NFA_HARDWARE_SOURCE_STATUS__:SENSORS:ERROR\n" + self.CORES
        self.poll(self.CORES + self.HOT_CORE)
        for _poll in range(5):
            self.assertEqual(titles(self.poll(failed)), [])
        marker = self.root / "alert-states" / f"{HOST}_cpu_temp.unseen"
        waiting = json.loads(marker.read_text())
        for row in waiting.values():
            row[0] -= DAY
        marker.write_text(json.dumps(waiting))
        self.assertEqual(titles(self.poll(failed)), ["CPU Temperature Recovered"])

    def test_a_removed_psu_or_fan_ends_its_alarm(self):
        good = ("PSU1 psu ok", "PSU2 psu ok", "PS-Redundancy ps_r_policy ok")
        cases = (
            ("PSU", self.environment(*good, "PSU3 psu bad"), self.environment(*good),
             "Power Supply / Redundancy Critical", "Power Supplies Recovered", "PSU3"),
            ("fan", self.fans(("FAN1/1", "ok", 9000), ("FAN2/1", "bad", 0)),
             self.fans(("FAN1/1", "ok", 9000)),
             "Fan State / Speed Critical", "Fans Recovered", "FAN2/1"),
        )
        for name, failed, without, fault, end, part in cases:
            with self.subTest(name):
                self.assertEqual(titles(self.poll(failed)), [fault])
                self.assertEqual(titles(self.poll(without)) + titles(self.poll(without)), [])
                last = self.poll(without)
                self.assertEqual(titles(last), [end])
                self.assertIn(f"no longer reported: {part}", last.delivered[0][2])
                self.assertEqual(titles(self.poll(failed)), [fault])

    def test_a_removed_psu_does_not_stay_in_the_alarm_of_another(self):
        self.poll(self.environment("PSU1 psu ok", "PSU2 psu bad"))
        amber = self.environment("PSU1 psu ok", "POWER led amber")
        held = self.poll(amber)
        self.assertIn("previous fault not fully rechecked: PSU2", held.delivered[0][2])
        self.assertEqual(titles(self.poll(amber)), [])
        own = self.poll(amber)
        self.assertEqual(own.delivered, [(
            "WARNING", "Power Supply / Redundancy Warning", "POWER LED: amber")])

    def test_an_alarm_without_a_readable_sample_for_a_day_is_dropped(self):
        self.poll(self.environment("PSU1 psu ok", "PSU2 psu bad"))
        unreadable = self.environment(status="ERROR")
        self.assertEqual(titles(self.poll(unreadable)), [])
        marker = self.root / "alert-states" / f"{HOST}_power_supply.unseen"
        waiting = json.loads(marker.read_text())
        self.assertEqual(list(waiting), ["psu PSU2"])
        waiting["psu PSU2"][0] -= DAY
        marker.write_text(json.dumps(waiting))
        end = self.poll(unreadable)
        self.assertEqual((titles(end), end.get_alert_state(HOST, "power_supply")), ([], "OK"))
        self.assertEqual(titles(self.poll(self.environment("PSU1 psu ok", "PSU2 psu bad"))),
                         ["Power Supply / Redundancy Critical"])

    def test_an_alarm_from_before_the_receipts_gets_one_closing_message(self):
        fan = 'CRITICAL:[["fan","FAN1/1"]]'
        cool = self.CORES + self.fans(("FAN1/1", "ok", 9000))
        for summary in (False, True):
            with self.subTest(summary=summary):
                for key, state in (("cpu_temp", "CRITICAL"), ("fan_speed", fan)):
                    for path in (self.root / "alert-states").glob(f"{HOST}_{key}.*"):
                        path.unlink()
                    (self.root / "alert-states").mkdir(exist_ok=True)
                    (self.root / "alert-states" / f"{HOST}_{key}.state").write_text(state)
                    (self.root / "alert-states" / f"{HOST}_{key}.timestamp").write_text("1")
                end = self.poll(cool, summary=summary)
                self.assertEqual([row[:2] for row in end.delivered], [
                    ("INFO", "CPU Temperature Recovered"), ("INFO", "Fans Recovered")])
                self.assertTrue(all(
                    "kept no delivery receipt" in row[2] for row in end.delivered))
                self.assertEqual(self.poll(cool, summary=summary).delivered, [])


class WatchdogTimelineTests(AlertSiteTestCase):
    def setUp(self):
        super().setUp()
        self.now = int(time.time()) - 6 * 3600
        self.state_file = self.results / "system-watchdog-state.json"

    def collect(self, seconds, uptime, **units):
        self.now += seconds
        with contextlib.redirect_stdout(io.StringIO()):
            generate_hardware_html.update_system_watchdog(
                {HOST: ({"uptime_seconds": uptime, "services": {
                    f"{unit}.service": count for unit, count in units.items()}}, self.now)},
                {HOST}, state_path=str(self.state_file), now=self.now)

    def alerts(self):
        with contextlib.redirect_stdout(io.StringIO()), \
                mock.patch("time.time", return_value=self.now + 30):
            checker = self.checker()
            checker.check_system_watchdog_alerts(HOST)
        self.assertFalse(checker.had_error)
        return checker

    def test_events_recorded_by_run_analysis_reach_the_next_alert_run(self):
        self.collect(0, 90000, frr=1)
        self.alerts()
        self.collect(300, 120, frr=0)       # Run Analysis: rebooted, no alert step
        self.collect(300, 420, frr=0)
        alerts = self.alerts()
        self.assertEqual(titles(alerts), ["⚠️ Device Rebooted"])
        self.collect(300, 720, frr=1)       # again, and frr restarted
        self.collect(300, 1020, frr=1)
        self.assertEqual(titles(self.alerts()),
                         ["Device Uptime Normal", "🔥 Critical Service Restart"])
        self.assertEqual(titles(self.alerts()), [])
        self.collect(600, 1620, frr=1)
        self.assertEqual(titles(self.alerts()), ["Services Stable"])

    def test_events_of_a_long_pause_are_not_news(self):
        self.collect(0, 90000, frr=1)
        self.alerts()
        self.collect(600, 90600, frr=2)
        for _poll in range(12):
            self.collect(600, 100000, frr=2)
        self.assertEqual(titles(self.alerts()), [])

    def test_a_unit_that_is_gone_does_not_keep_its_alarm_open(self):
        def raw():
            path = self.results / "hardware-data" / f"{HOST}_hardware.txt"
            path.parent.mkdir(exist_ok=True)
            path.write_text("sample")
            os.utime(path, (self.now, self.now))

        self.collect(0, 90000, frr=1, clagd=1)
        self.alerts()
        self.collect(600, 90600, frr=1, clagd=2)
        self.assertEqual(titles(self.alerts()), ["⚠️ Service Restart"])
        seen = []
        for cycle in range(3):
            self.collect(600, 91200 + 600 * cycle, frr=1)
            raw()
            seen.append(titles(self.alerts()))
        self.assertEqual(seen, [[], [], ["Services Stable"]])


class AlertConfigTests(AlertSiteTestCase):
    def config(self, text):
        (self.root / "notifications.yaml").write_text(text)
        with contextlib.redirect_stdout(io.StringIO()):
            return check_alerts.NFAAlerts(str(self.root))

    def test_an_empty_section_means_its_defaults(self):
        head = "notifications:\n  enabled: true\n  slack:\n"
        for sections in ("thresholds:\nalert_types:\nalert_strategy:\nfrequency:\n",
                         "thresholds:\n  network:\n  hardware:\nalert_strategy:\n  mode:\n"):
            with self.subTest(sections):
                alerts = self.config(head + sections)
                self.assertFalse(alerts.config_error)
                for path in alerts.state_dir.iterdir():
                    path.unlink()
                raw = self.results / "hardware-data" / f"{HOST}_hardware.txt"
                raw.parent.mkdir(exist_ok=True)
                raw.write_text("Core 0: +95°C\n")
                alerts.config["notifications"]["slack"].update(enabled=True, webhook="x")
                sent = []
                alerts.send_slack_message = lambda title, *_rest: sent.append(title) or True
                with contextlib.redirect_stdout(io.StringIO()):
                    alerts.check_hardware_alerts(HOST)
                    alerts.check_system_alerts(HOST)
                    alerts.check_always_immediate_alerts([HOST])
                    self.assertFalse(alerts.had_error)
                    alerts.check_network_alerts(HOST)
                self.assertEqual(sent[0], "🔥 Critical CPU Temperature")

    def test_a_section_that_is_no_mapping_is_named(self):
        output = io.StringIO()
        (self.root / "notifications.yaml").write_text(
            "notifications:\n  enabled: true\nthresholds:\n  network: [10]\n")
        with contextlib.redirect_stdout(output):
            alerts = check_alerts.NFAAlerts(str(self.root))
        self.assertTrue(alerts.config_error)
        self.assertIn("thresholds.network must be a mapping", output.getvalue())

    def test_the_ber_report_survives_an_empty_section(self):
        for text in ("thresholds:\n", "thresholds:\n  network:\n", "- 1\n"):
            with self.subTest(text):
                (self.root / "notifications.yaml").write_text(text)
                with mock.patch.object(ber_analyzer, "__file__", str(self.root / "ber_analyzer.py")):
                    self.collect_ber({"swp1": (BUSY, BUSY, 0, 0)})

    def test_the_flap_page_and_the_alerts_read_the_same_limits(self):
        for warning, critical, expected in (
                (10, 20, (10, 20)), (10, 0, (10, 0)), (0, 0, (0, 0)), (10, 5, (10, 10)),
                (2.5, 4.5, (2, 4))):
            with self.subTest(warning=warning, critical=critical):
                alerts = self.config(
                    "notifications:\n  enabled: true\nthresholds:\n  network:\n"
                    f"    link_flaps_per_hour: {warning}\n    link_flaps_critical: {critical}\n")
                with contextlib.redirect_stdout(io.StringIO()):
                    page = LinkFlapAnalyzer(str(self.results)).thresholds
                self.assertEqual((page["warning_flaps_per_hour"],
                                  page["critical_flaps_per_hour"]), expected)
                counts = {"swp1": expected[1] or 500}
                alerts.get_device_flap_counts = lambda *a, **k: counts
                alerts.get_device_flap_day_warnings = lambda *a, **k: {}
                alerts._flap_device_coverage_current = lambda *a, **k: True
                self.assertEqual(alerts.get_device_flap_status(HOST), (
                    "critical" if expected[1] else "warnings" if expected[0] else "stable"))


class RemovedDeviceTests(AlertSiteTestCase):
    def test_a_device_that_left_the_inventory_starts_over(self):
        alerts = self.checker()
        kept = {"leaf-1_cpu_temp.state", "_fabric_routes.state", "_fabric_reachability.state",
                "network_summary.state", "network_summary_change_metrics.json",
                ".check-alerts.lock"}
        for name in kept | {"leaf-2_cpu_temp.state", "leaf-2_cpu_temp.delivered",
                            "leaf_3_bgp_session_flaps.peers", "leaf-1.old_link_flaps.ports"}:
            (alerts.state_dir / name).write_text("CRITICAL")
        alerts._forget_removed_devices(["leaf-1"])
        self.assertEqual({path.name for path in alerts.state_dir.iterdir()}, kept)


if __name__ == "__main__":
    import unittest
    unittest.main()
