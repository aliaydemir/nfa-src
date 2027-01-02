#!/usr/bin/env python3
"""The switches of an MLAG pair, and those of an Ethernet Segment, are never upgraded at the same time.

With two or more at once, or with the second right behind the first, the servers of the pair had no network:
after their start clagd and FRR hold the bonds down for three minutes, and the queue looked at the release alone.
"""

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from nfa.test_dhcp_multi_pool import extract_source  # noqa: E402

MINUTE = 60


def clagd(number, peer, alive=True, single=(), down=()):
    """What ``clagctl -j`` prints (Cumulus Linux 5.0 to 5.19); ``single``: bonds that the peer has not up, ``down``: here neither."""
    bonds = {name: {"clagId": clag_id, "operstate": "down" if name in down else "up", **({"status": "single"} if name in (*single, *down) else {"peerIf": name, "status": "dual"})}
             for name, clag_id in (("bond2", 2), ("bond1", 1), ("vxlan48", 0))}
    return {"clagIntfs": bonds, "status": {"ourId": f"48:b0:2d:00:00:0{number}", "peerId": f"48:b0:2d:00:00:0{peer}" if alive else "00:00:00:00:00:00",
                                           "peerAlive": alive, "ourPriority": 1000, "ourRole": "primary", "peerRole": "secondary", "sysMac": "44:38:39:ff:00:01"}}


class ProbeTests(unittest.TestCase):
    """What the switch is asked, run beside a clagctl that answers like one."""

    def ask(self, answer, interfaces="auto peerlink.4094\niface peerlink.4094\n    clagd-peer-ip linklocal\n"):
        space = {"json": json}
        exec(extract_source("MLAG_PROBE"), space)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "interfaces").write_text(interfaces)
            (root / "clagctl").write_text(f"#!/bin/sh\necho asked >> {root}/calls\ncat <<'JSON_END'\n{answer if isinstance(answer, str) else json.dumps(answer)}\nJSON_END\n")
            (root / "clagctl").chmod(0o755)
            probe = space["MLAG_PROBE"].replace("/etc/network/interfaces.d/*", f"{root}/none/*").replace("/etc/network/interfaces", f"{root}/interfaces")
            for shell in ("bash", "sh"):
                ran = subprocess.run([shell, "-c", "echo OK; " + probe], env={**os.environ, "PATH": f"{root}:{os.environ['PATH']}"}, capture_output=True, text=True, timeout=20)
                self.assertEqual((ran.returncode, ran.stderr), (0, ""))
            lines = ran.stdout.splitlines()[1:]
            return json.loads(lines[0].partition("=")[2]) if lines else "nothing", (root / "calls").exists()

    def test_what_clagd_says(self):
        self.assertEqual(self.ask(clagd(1, 2)), ({"id": "48:b0:2d:00:00:01", "peer": "48:b0:2d:00:00:02", "alive": True, "pair": "44:38:39:ff:00:01", "role": "primary", "both": ["bond1", "bond2"], "alone": []}, True))
        said = self.ask(clagd(1, 2, single=("bond2", "vxlan48"), down=("bond1",)))[0]
        self.assertEqual((said["both"], said["alone"]), ([], ["bond2"]))
        said = self.ask(clagd(1, 2, alive=False))[0]
        self.assertEqual((said["alive"], said["peer"], said["pair"]), (False, "00:00:00:00:00:00", "44:38:39:ff:00:01"))

    def test_a_switch_without_mlag_and_one_whose_clagd_does_not_answer(self):
        self.assertEqual(self.ask(clagd(1, 2), "auto lo\niface lo inet loopback\n"), ("nothing", False))
        self.assertEqual(self.ask({"errorMsg": "Unable to communicate with clagd. Is it running?"}), (None, True))
        self.assertEqual(self.ask(""), (None, True))


def segment(number, port, vteps=(), flags=("local", "remote", "nonDF")):
    """One of ``show evpn es json``, as a switch with Cumulus Linux 5.19 prints it. 5.9 has "df" for "nonDF"."""
    return {"esi": f"03:44:38:39:ff:02:00:00:00:0{number}", "flags": list(flags), **({"accessPort": port, "state": "up"} if port else {}),
            "vteps": [{"vtep": vtep, "dfAlgorithm": "preference", "dfPreference": 40000, "nexthopId": 268435463} for vtep in vteps]}


class SegmentProbeTests(unittest.TestCase):
    """What a switch is asked about its Ethernet Segments, run beside a vtysh that answers like FRR."""

    def ask(self, answer, config="interface bond1\n evpn mh es-id 1\n evpn mh es-sys-mac 44:38:39:ff:02:00\nexit\n", up=("bond1", "bond2")):
        space = {"json": json}
        exec(extract_source("SEGMENTS_PROBE"), space)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "frr.conf").write_text(config)
            for port in ("bond1", "bond2", "bond3"):
                (root / "net" / port).mkdir(parents=True)
                (root / "net" / port / "operstate").write_text("up\n" if port in up else "down\n")
            (root / "sudo").write_text('#!/bin/sh\n[ "$1" = -n ] || exit 9\nshift\nexec "$@"\n')
            (root / "vtysh").write_text(f"#!/bin/sh\n[ \"$*\" = '-c show evpn es json' ] || exit 9\necho asked >> {root}/calls\ncat <<'JSON_END'\n{answer if isinstance(answer, str) else json.dumps(answer, indent=2)}\nJSON_END\n")
            for name in ("sudo", "vtysh"):
                (root / name).chmod(0o755)
            probe = space["SEGMENTS_PROBE"].replace("/etc/frr/frr.conf", f"{root}/frr.conf").replace("/sys/class/net", f"{root}/net")
            for shell in ("bash", "sh"):
                ran = subprocess.run([shell, "-c", "echo OK; " + probe], env={**os.environ, "PATH": f"{root}:{os.environ['PATH']}"}, capture_output=True, text=True, timeout=20)
                self.assertEqual((ran.returncode, ran.stderr), (0, ""))
            lines = ran.stdout.splitlines()[1:]
            return json.loads(lines[0].partition("=")[2]) if lines else "nothing", (root / "calls").exists()

    def test_what_frr_says(self):
        one, two = (f"03:44:38:39:ff:02:00:00:00:0{number}" for number in (1, 2))
        said = self.ask([segment(1, "bond1", ["10.0.0.2"]), segment(2, "bond3", flags=("local", "df")), segment(3, None, ["10.0.0.7"], flags=("remote",)), segment(4, "bond9", flags=("local",))])[0]
        self.assertEqual(said, {one: {"port": "bond1", "vteps": ["10.0.0.2"], "up": True}, two: {"port": "bond3", "vteps": [], "up": False},
                                "03:44:38:39:ff:02:00:00:00:04": {"port": "bond9", "vteps": [], "up": False}})     # bond9 is in the configuration alone
        old = {**segment(1, "bond1", ["10.0.0.2"]), "type": ["local", "remote"]}
        del old["flags"], old["state"]
        self.assertEqual(self.ask([old])[0], {one: {"port": "bond1", "vteps": ["10.0.0.2"], "up": True}})

    def test_a_switch_without_segments_and_one_whose_frr_does_not_answer(self):
        self.assertEqual(self.ask([], "router bgp 65001\n"), ("nothing", False))
        self.assertEqual(self.ask("[\n]"), ({}, True))
        self.assertEqual(self.ask("zebra is not running"), (None, True))


class Queue(unittest.TestCase):
    """The queue of an upgrade; what a switch says comes from ``self.says``, and a start is only noted."""

    def setUp(self):
        self.says, self.asked, self.at = {}, [], 1_800_000_000
        test = self

        def start(_job, dev, _image, _ztp):
            return {**dev, "status": "upgrading", "launch_attempted_at": int(test.at), "started_at": int(test.at)}

        def observe(dev):
            test.asked.append(dev["hostname"])
            return {"reachable": True, "current_version": "5.14.0", **test.says.get(dev["hostname"], {}), "ip": dev["ip"]}

        class Nothing:
            __enter__ = __exit__ = lambda *_args: None

        self.space = {
            "time": mock.Mock(time=lambda: test.at), "uuid": uuid, "ThreadPoolExecutor": ThreadPoolExecutor, "upgrade_coordinator_lock": Nothing, "upgrade_job_lock": lambda _id: Nothing(),
            "load_upgrade_job": lambda _id: test.job, "observe_upgrade_target": observe, "start_claimed_upgrade": start, "ONIE_ALIAS_NAMES": (), "FILE_DEPLOY_MAP": {},
            **dict.fromkeys(("verify_upgrade_job_image", "verify_upgrade_job_ztp", "verify_onie_alias_ownership", "forget_host_key"), lambda *_args: None), "ensure_onie_symlinks": lambda _name: ()}
        for name in ("mlag_pairs", "goes_first", "and_more", "segment_peers", "PAIR_PATIENCE_SECONDS", "learn_pairs", "may_leave_its_peers", "finalize_upgrade_job", "update_upgrade_job"):
            exec(extract_source(name), self.space)

    def begin(self, *names, **changes):
        for name in names:      # leaf1 and leaf2 are a pair, leaf3 and leaf4 another one; the first one of each is the secondary
            number = int(name[-1])
            self.says[name] = {"mlag": self.mlag(number)} if number <= 4 else {}
        self.job = {"id": "job", "ready": True, "server_ip": "192.0.2.1", "image_name": "image.bin", "target_version": "5.19.0", "batch_size": 10, "stop_on_failure": True, "base_config_after": False,
                    "devices": [{"ip": f"192.0.2.1{name[-1]}", "hostname": name, "status": "queued"} for name in names], **changes}

    @staticmethod
    def mlag(number, alive=True, both=("bond1", "bond2"), alone=()):
        peer = number + 1 if number % 2 else number - 1
        return {"id": f"id{number}", "peer": f"id{peer}" if alive else "00:00:00:00:00:00", "alive": alive, "pair": f"mac{(number + 1) // 2}", "role": "secondary" if number % 2 and alive else "primary",
                "both": list(both) if alive else [], "alone": list(alone)}

    def look(self, minutes=0.25):
        self.at += minutes * MINUTE
        self.job = self.space["update_upgrade_job"](self.job)
        return {dev["hostname"]: dev["status"] for dev in self.job["devices"]}

    def device(self, name):
        return next(dev for dev in self.job["devices"] if dev["hostname"] == name)

    def test_both_are_chosen_and_ten_may_go_at_once(self):
        self.begin("leaf1", "leaf2", "leaf3", "leaf4", "leaf5")
        self.assertEqual(self.look(), {"leaf1": "starting", "leaf2": "queued", "leaf3": "starting", "leaf4": "queued", "leaf5": "starting"})
        self.assertEqual(self.device("leaf2")["message"], "Waits for leaf1, its MLAG peer")
        self.assertEqual(self.look()["leaf2"], "queued")
        # The first is on its new release, and clagd holds its bonds down for three minutes: the second has the servers alone
        self.says["leaf1"] = {"current_version": "5.19.0"}
        for seen in (self.mlag(2, alive=False), self.mlag(2, both=(), alone=("bond1", "bond2")), self.mlag(2, both=("bond1",), alone=("bond2",)), None):
            self.says["leaf2"]["mlag"] = seen
            states = self.look(3)
            self.assertEqual((states["leaf1"], states["leaf2"]), ("done", "queued"))
            self.assertEqual(self.device("leaf2")["message"], "Waits until leaf1 is back in its MLAG pair")
        self.says["leaf2"]["mlag"] = self.mlag(2)
        self.assertEqual(self.look(1)["leaf2"], "starting")
        self.assertNotIn("message", self.device("leaf2"))
        self.assertEqual(self.look()["leaf1"], "done")

    def test_the_secondary_switch_goes_first(self):
        """NVIDIA's guide has it so: the roles change once then. The order of the list is no reason, and neither is a free place."""
        for size in (1, 10):
            self.begin("leaf2", "leaf5", "leaf4", "leaf1", "leaf3", batch_size=size)
            states = self.look()
            self.assertEqual(states, {"leaf2": "queued", "leaf5": "starting", "leaf4": "queued", **dict.fromkeys(("leaf1", "leaf3"), "queued" if size == 1 else "starting")})
            self.assertEqual(self.device("leaf2")["message"], "Waits for leaf1, its MLAG peer: the secondary switch goes first")
        self.assertEqual(self.look()["leaf2"], "queued")
        self.assertEqual(self.device("leaf2")["message"], "Waits for leaf1, its MLAG peer")
        self.says["leaf1"] = {"current_version": "5.19.0"}
        self.assertEqual(self.look()["leaf2"], "starting")
        # Without its secondary among them, with one that could not be started, and where both say the same, it goes as it stands in the list
        self.begin("leaf2", "leaf5")
        self.assertEqual(set(self.look().values()), {"starting"})
        self.begin("leaf2", "leaf1", stop_on_failure=False)
        self.device("leaf1").update(status="failed", error="Could not start")
        self.assertEqual(self.look()["leaf2"], "starting")
        for role in ("primary", None):
            self.begin("leaf2", "leaf1")
            self.says["leaf1"]["mlag"]["role"] = self.says["leaf2"]["mlag"]["role"] = role
            self.assertEqual(self.look(), {"leaf2": "starting", "leaf1": "queued"})

    def test_one_at_a_time_goes_on_with_another_switch_meanwhile(self):
        self.begin("leaf1", "leaf2", "leaf5", batch_size=1)
        self.look(), self.look()
        self.says["leaf1"] = {"current_version": "5.19.0"}
        self.says["leaf2"]["mlag"] = self.mlag(2, alive=False)
        self.assertEqual(self.look(8), {"leaf1": "done", "leaf2": "queued", "leaf5": "starting"})

    def test_the_first_does_not_come_back_into_the_pair(self):
        for said, why in (({"mlag": self.mlag(2, alive=False)}, "clagd sees no peer"), ({"mlag": None}, "clagd gives no answer"), ({}, "clagd gives no answer"),
                          ({"mlag": self.mlag(2, both=("bond2",), alone=("bond1",))}, "bond1 up on this switch alone")):
            with self.subTest(said):
                self.begin("leaf1", "leaf2", "leaf5", batch_size=1)
                self.look(), self.look()
                self.says["leaf1"], self.says["leaf2"] = {"current_version": "5.19.0"}, said
                self.says["leaf5"] = {"reachable": False, "current_version": ""}
                self.assertEqual([self.look(minutes)["leaf2"] for minutes in (8, 7, 7.5)], ["queued"] * 3)
                self.assertEqual(self.look(1)["leaf2"], "failed")
                self.assertEqual(self.device("leaf2")["error"], f"Not upgraded: leaf1 is not back in its MLAG pair 15 minutes after its own upgrade ({why})")
                self.assertNotIn("launch_attempted_at", self.device("leaf2"))

    def test_a_first_one_that_failed(self):
        """Failures do not stop this queue. One that is away stays a reason to wait, one that was never started is none."""
        self.begin("leaf1", "leaf2", stop_on_failure=False)
        self.look(), self.look()
        self.device("leaf1").update(status="failed", error="Upgrade timeout")
        self.says["leaf1"] = {"reachable": False, "current_version": ""}
        self.says["leaf2"]["mlag"] = self.mlag(2, alive=False)
        self.assertEqual(self.look()["leaf2"], "queued")
        self.begin("leaf1", "leaf2", stop_on_failure=False)
        self.look()
        self.device("leaf1").update(status="failed", error="Could not start")
        self.assertEqual(self.look()["leaf2"], "starting")

    def test_a_server_that_was_at_one_switch_before_or_that_is_off_is_no_reason(self):
        self.begin("leaf1", "leaf2")
        self.says["leaf2"] = {"mlag": self.mlag(2, both=("bond1", "bond2", "bond3"), alone=("bond9",))}
        self.look(), self.look()
        self.says["leaf1"] = {"current_version": "5.19.0"}
        self.says["leaf2"] = {"mlag": self.mlag(2, both=("bond1", "bond2"), alone=("bond9",))}      # that of bond3 has no link on either
        self.assertEqual(self.look(8), {"leaf1": "done", "leaf2": "starting"})

    def test_nothing_goes_before_each_switch_has_answered(self):
        """One probe without an answer at the start, and both went at once."""
        for silent in ({"reachable": False, "current_version": ""}, {"mlag": None}):
            self.begin("leaf1", "leaf2")
            answer, self.says["leaf1"] = self.says["leaf1"], silent
            self.assertEqual(set(self.look().values()), {"queued"})
            self.says["leaf1"] = answer
            self.assertEqual(self.look(), {"leaf1": "starting", "leaf2": "queued"})
            # One that never answers holds up the others for a minute, not for good
            self.begin("leaf1", "leaf5")
            self.says["leaf1"] = silent
            self.assertEqual([self.look()["leaf5"] for _ in range(4)], ["queued"] * 3 + ["starting"])

    def test_the_fifteen_minutes_are_over_when_the_first_is_back(self):
        """It waited for a free place then, and one probe without an answer later ended the queue: "leaf1 is not back"."""
        self.begin("leaf1", "leaf2", "leaf5", batch_size=1)
        self.look(), self.look()
        self.says["leaf1"] = {"current_version": "5.19.0"}
        self.says["leaf2"]["mlag"] = self.mlag(2, both=(), alone=("bond1", "bond2"))
        self.assertEqual(self.look(8)["leaf2"], "queued")
        self.says["leaf2"]["mlag"] = self.mlag(2)
        for _ in range(4):
            self.assertEqual(self.look(4)["leaf2"], "queued")
        self.says["leaf2"]["mlag"] = None
        self.assertEqual(self.look()["leaf2"], "queued")

    def test_a_row_waits_for_nobody_when_the_queue_has_ended(self):
        for end in ("cancelled", "blocked"):
            self.begin("leaf1", "leaf2")
            self.look(), self.look()
            self.assertIn("message", self.device("leaf2"))
            self.job.update(cancelled=True) if end == "cancelled" else self.device("leaf1").update(status="failed", error="Upgrade timeout")
            self.assertEqual(self.look()["leaf2"], end)
            self.assertNotIn("message", self.device("leaf2"))

    def test_one_switch_of_a_pair_and_one_switch_alone(self):
        self.begin("leaf1", "leaf3", "leaf5")
        self.assertEqual(set(self.look().values()), {"starting"})
        self.begin("leaf1")
        self.asked.clear()
        self.assertEqual(self.look(), {"leaf1": "starting"})
        self.assertEqual(self.asked, [])        # nothing to ask for


class SegmentQueue(Queue):
    """The same queue with leaves that have Ethernet Segments in common: leaf1 and leaf2 two, leaf3, leaf4 and leaf6 one."""

    SHARED = ({"leaf1", "leaf2"}, {"leaf1", "leaf2"}, {"leaf3", "leaf4", "leaf6"})

    def begin(self, *names, **changes):
        super().begin(*names, **changes)
        for name in names:
            self.says[name] = {"segments": self.segments(name)}

    def segments(self, name, away=(), down=()):
        """{ESI: ...} of a leaf while others are away; ``down``: the numbers of its bonds that have no link."""
        return {f"esi{number}": {"port": f"bond{number}", "up": number not in down, "vteps": [f"vtep-{other}" for other in sorted(leaves - {name}) if other not in away]}
                for number, leaves in enumerate(self.SHARED, 1) if name in leaves} or {}

    def test_both_are_chosen_and_ten_may_go_at_once(self):
        self.begin("leaf1", "leaf2", "leaf3", "leaf4", "leaf5", "leaf6")
        self.assertEqual(self.look(), {**dict.fromkeys(("leaf1", "leaf3", "leaf5"), "starting"), **dict.fromkeys(("leaf2", "leaf4", "leaf6"), "queued")})
        self.assertEqual(self.device("leaf2")["message"], "Waits for leaf1, which has the same Ethernet Segments")
        self.assertEqual(self.look()["leaf2"], "queued")
        # The first is on its new release, and FRR holds its bonds down for three minutes: the second has the servers alone
        self.says["leaf1"] = {"current_version": "5.19.0"}
        half = self.segments("leaf2")
        half["esi2"]["vteps"] = []
        for seen in (self.segments("leaf2", away=("leaf1",)), half, None):
            self.says["leaf2"] = {"segments": seen}
            states = self.look(3)
            self.assertEqual((states["leaf1"], states["leaf2"]), ("done", "queued"))
            self.assertEqual(self.device("leaf2")["message"], "Waits until leaf1 is back in the Ethernet Segments that both have")
        self.says["leaf2"] = {"segments": self.segments("leaf2")}
        self.assertEqual(self.look(1)["leaf2"], "starting")
        self.assertNotIn("message", self.device("leaf2"))

    def test_three_switches_of_one_segment_go_one_by_one(self):
        self.begin("leaf3", "leaf4", "leaf6")
        self.assertEqual(self.look(), {"leaf3": "starting", "leaf4": "queued", "leaf6": "queued"})
        self.look()
        self.says["leaf3"] = {"current_version": "5.19.0"}
        for name in ("leaf4", "leaf6"):     # each still sees the other one of them, and not leaf3
            self.says[name] = {"segments": self.segments(name, away=("leaf3",))}
        self.assertEqual(self.look(3), {"leaf3": "done", "leaf4": "queued", "leaf6": "queued"})
        for name in ("leaf4", "leaf6"):
            self.says[name] = {"segments": self.segments(name)}
        self.assertEqual(self.look(1), {"leaf3": "done", "leaf4": "starting", "leaf6": "queued"})
        self.assertEqual(self.device("leaf6")["message"], "Waits for leaf4, which has the same Ethernet Segments")
        self.look()
        self.says["leaf4"] = {"current_version": "5.19.0"}
        self.assertEqual(self.look(), {"leaf3": "done", "leaf4": "done", "leaf6": "starting"})

    def test_the_first_does_not_come_back_into_the_pair(self):
        for seen, why in ((self.segments("leaf2", away=("leaf1",)), "bond1, bond2 up on this switch alone"), (self.segments("leaf2", away=("leaf1",), down=(1,)), "bond2 up on this switch alone"),
                          (None, "FRR gives no answer")):
            with self.subTest(why):
                self.begin("leaf1", "leaf2")
                self.look(), self.look()
                self.says["leaf1"], self.says["leaf2"] = {"current_version": "5.19.0"}, {"segments": seen}
                self.assertEqual([self.look(minutes)["leaf2"] for minutes in (8, 7, 7.5)], ["queued"] * 3)
                self.assertEqual(self.look(1)["leaf2"], "failed")
                self.assertEqual(self.device("leaf2")["error"], f"Not upgraded: leaf1 is not back in the Ethernet Segments that both have 15 minutes after its own upgrade ({why})")
                self.assertNotIn("launch_attempted_at", self.device("leaf2"))

    def test_a_server_that_was_at_one_switch_before_or_that_is_off_is_no_reason(self):
        self.begin("leaf1", "leaf2")
        self.says["leaf2"]["segments"]["esi2"]["vteps"] = []        # the link of leaf1 to that server was down before
        self.look(), self.look()
        self.says["leaf1"] = {"current_version": "5.19.0"}
        gone = self.segments("leaf2", away=("leaf1",), down=(1,))   # and the server of bond1 was switched off meanwhile
        self.says["leaf2"] = {"segments": gone}
        self.assertEqual(self.look(8), {"leaf1": "done", "leaf2": "starting"})

    def test_a_first_one_that_failed(self):
        self.begin("leaf1", "leaf2", stop_on_failure=False)
        self.look(), self.look()
        self.device("leaf1").update(status="failed", error="Upgrade timeout")
        self.says["leaf1"] = {"reachable": False, "current_version": ""}
        self.says["leaf2"] = {"segments": self.segments("leaf2", away=("leaf1",))}
        self.assertEqual(self.look()["leaf2"], "queued")
        self.begin("leaf1", "leaf2", stop_on_failure=False)
        self.look()
        self.device("leaf1").update(status="failed", error="Could not start")
        self.assertEqual(self.look()["leaf2"], "starting")

    def test_nothing_goes_before_each_switch_has_answered(self):
        for silent in ({"reachable": False, "current_version": ""}, {"segments": None}):
            self.begin("leaf1", "leaf2")
            answer, self.says["leaf1"] = self.says["leaf1"], silent
            self.assertEqual(set(self.look().values()), {"queued"})
            self.says["leaf1"] = answer
            self.assertEqual(self.look(), {"leaf1": "starting", "leaf2": "queued"})

    def test_one_switch_of_a_pair_and_one_switch_alone(self):
        self.begin("leaf1", "leaf3", "leaf5")
        self.assertEqual(set(self.look().values()), {"starting"})

    # Of an MLAG pair alone
    test_the_secondary_switch_goes_first = test_one_at_a_time_goes_on_with_another_switch_meanwhile = None
    test_the_fifteen_minutes_are_over_when_the_first_is_back = test_a_row_waits_for_nobody_when_the_queue_has_ended = None


class PrecheckTests(unittest.TestCase):
    def test_who_has_a_segment_in_common(self):
        space = {"json": json}
        exec(extract_source("segment_peers"), space)
        one = lambda *vteps: {"port": "bond1", "up": True, "vteps": list(vteps)}
        infos = [{"ip": "a", "segments": {"e1": one("vb", "vc"), "e2": one("vb")}}, {"ip": "b", "segments": {"e1": one("va", "vc"), "e2": one()}}, {"ip": "c", "segments": {"e3": one()}},
                 {"ip": "d", "segments": None}, {"ip": "e"}, {"ip": "f", "segments": {}}]
        # c was not chosen for e1, and b does not see a in e2
        self.assertEqual(space["segment_peers"](infos), {"a": {"b": {"e1": ["vb"], "e2": ["vb"]}}, "b": {"a": {"e1": ["va"], "e2": []}}})

    def test_what_precheck_says_of_segments(self):
        one = lambda port, *vteps, up=True: {"port": port, "up": up, "vteps": list(vteps)}
        answers = {"leaf1": {f"e{n}": one(f"bond{n}", "v2") for n in range(1, 5)}, "leaf2": {**{f"e{n}": one(f"bond{n}", "v1") for n in range(1, 5)}, "e9": one("bond9")}, "leaf3": {"e5": one("bond5", "v4")},
                   "leaf4": {"e5": one("bond5", "v3"), "e6": one("bond6", up=False)}, "leaf5": None, "leaf6": {}, "leaf7": "none"}
        said = {}
        space = {"json": json, "ThreadPoolExecutor": ThreadPoolExecutor, "as_completed": as_completed, "INPUT_DATA": "", "result_json": said.update, "upgrade_revision": lambda *_args: "r",
                 "run_upgrade_precheck": lambda dev, *_args: {**dev, "precheck_ok": True, "checks": ["OK"], **({"segments": answers[dev["hostname"]]} if answers[dev["hostname"]] != "none" else {})}}
        for name in ("mlag_pairs", "goes_first", "and_more", "segment_peers"):
            exec(extract_source(name), space)
        source = extract_source("action_upgrade_precheck")
        exec("def last_part(canonical_devices, inputs=None, target_version='', image_name='', server_ip=''):\n" + source[source.index("    results = []\n"):], space)
        space["last_part"]([{"ip": name, "hostname": name} for name in answers])
        both = "one after the other, the second when the first is back in "
        self.assertEqual({row["hostname"]: row["checks"][1:] for row in said["results"]}, {
            "leaf1": ["leaf1 and leaf2 have the Ethernet Segments of bond1, bond2, bond3 and more: " + both + "them"],
            "leaf2": ["leaf2 and leaf1 have the Ethernet Segments of bond1, bond2, bond3 and more: " + both + "them",
                      "Ethernet Segments that no other switch has up: bond9. No network there while it is upgraded"],
            "leaf3": ["leaf3 and leaf4 have the Ethernet Segment of bond5: " + both + "it"], "leaf4": ["leaf4 and leaf3 have the Ethernet Segment of bond5: " + both + "it"],
            "leaf5": ["FRR gives no answer: whether another one of these switches has its Ethernet Segments is not known, and both can be upgraded at the same time"], "leaf6": [], "leaf7": []})

    def test_the_pairs_by_name(self):
        space = {"json": json, "ThreadPoolExecutor": ThreadPoolExecutor}
        exec(extract_source("mlag_pairs"), space)
        infos = [{"ip": "a", "mlag": Queue.mlag(1)}, {"ip": "b", "mlag": Queue.mlag(2)}, {"ip": "c", "mlag": Queue.mlag(3)}, {"ip": "d"}, {"ip": "e", "mlag": None}]
        self.assertEqual(space["mlag_pairs"](infos), {"a": "b", "b": "a"})
        # Only one of them sees the other at this moment, then none
        infos[1]["mlag"] = Queue.mlag(2, alive=False)
        self.assertEqual(space["mlag_pairs"](infos), {"a": "b", "b": "a"})
        infos[0]["mlag"] = Queue.mlag(1, alive=False)
        self.assertEqual(space["mlag_pairs"](infos), {"a": "b", "b": "a"})
        # Two pairs with the same system MAC, one switch of each
        infos = [{"ip": "a", "mlag": {**Queue.mlag(1), "pair": "mac"}}, {"ip": "c", "mlag": {**Queue.mlag(3), "pair": "mac"}}]
        self.assertEqual(space["mlag_pairs"](infos), {})
        self.assertEqual(space["mlag_pairs"]([]), {})

    def test_what_precheck_says(self):
        """Also of a switch whose peer is not chosen: after a queue that stopped it can be the second one alone."""
        answers = {"leaf1": Queue.mlag(1), "leaf2": Queue.mlag(2), "leaf3": Queue.mlag(3, alive=False), "leaf5": Queue.mlag(5, both=(), alone=("b1", "b2", "b3", "b4")), "leaf7": None, "leaf8": "no MLAG"}
        said = {}
        space = {"json": json, "ThreadPoolExecutor": ThreadPoolExecutor, "as_completed": as_completed, "INPUT_DATA": "", "result_json": said.update,
                 "upgrade_revision": lambda *_args: "r", "run_upgrade_precheck": lambda dev, *_args: {**dev, "precheck_ok": True, "checks": ["OK"], **({"mlag": answers[dev["hostname"]]} if answers[dev["hostname"]] != "no MLAG" else {})}}
        source = extract_source("action_upgrade_precheck")
        for name in ("mlag_pairs", "goes_first", "and_more", "segment_peers"):
            exec(extract_source(name), space)
        body = source[source.index("    results = []\n"):]
        exec("def last_part(canonical_devices, inputs=None, target_version='', image_name='', server_ip=''):\n" + body, space)
        space["last_part"]([{"ip": name, "hostname": name} for name in answers])
        checks = {row["hostname"]: row["checks"][1:] for row in said["results"]}
        self.assertEqual(checks, {
            "leaf1": ["leaf1 and leaf2 are an MLAG pair: one after the other, leaf1 first, the secondary one, and the second when the first is back in it"],
            "leaf2": ["leaf2 and leaf1 are an MLAG pair: one after the other, leaf1 first, the secondary one, and the second when the first is back in it"],
            "leaf3": ["clagd does not see its MLAG peer: no server of the pair has network while this switch is upgraded"],
            "leaf5": ["Up on this switch alone, and not on its MLAG peer: b1, b2, b3 and more. No network there while it is upgraded"], 
            "leaf7": ["clagd gives no answer: whether its MLAG peer is among these switches is not known, and both can be upgraded at the same time"], "leaf8": []})


if __name__ == "__main__":
    unittest.main()
