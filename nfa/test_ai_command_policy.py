#!/usr/bin/env python3
"""Tests for the Ask-AI read-only command policy."""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HTML = ROOT / "html"
sys.path.insert(0, str(HTML))

import ai_audit_packs  # noqa: E402
from ai_command_policy import as_root, leave_modules_alone, validate_ai_readonly_command  # noqa: E402


class ReadOnlyPolicyTest(unittest.TestCase):
    def assert_allowed(self, command):
        ok, reason = validate_ai_readonly_command(command)
        self.assertTrue(ok, "%r should be allowed (%s)" % (command, reason))

    def assert_rejected(self, command):
        ok, _reason = validate_ai_readonly_command(command)
        self.assertFalse(ok, "%r should be rejected" % command)

    def test_existing_diagnostics_stay_allowed(self):
        for command in (
            "nv show interface",
            "sudo vtysh -c 'show bgp l2vpn evpn summary'",
            "ethtool -m swp1",
            "ethtool -S swp1",
            "ip -6 route show",
            "ip link show swp1",
            "cat /proc/net/bonding/bond0",
            "sudo l1-show swp1",
        ):
            self.assert_allowed(command)

    def test_kb_runbook_readonly_forms_are_allowed(self):
        # The KB runbooks instruct these exact read-only forms (ber-fec and
        # mtu-fabric sections); the policy must accept what the KB teaches.
        self.assert_allowed("ethtool --show-fec swp1")
        self.assert_allowed("sudo ethtool --show-fec swp1s2")
        self.assert_allowed("ip -d link show swp1")
        self.assert_allowed("cat /sys/class/net/swp1/mtu")
        self.assert_allowed("cat /sys/class/net/swp1s0/mtu")

    def test_new_forms_stay_tight(self):
        self.assert_rejected("ethtool --show-fec")
        self.assert_rejected("ethtool --show-fec -w")
        self.assert_rejected("ethtool --show-fec swp1 swp2")
        self.assert_rejected("ip -d")
        self.assert_rejected("ip -d route flush 10.0.0.0/8")
        self.assert_rejected("cat /sys/class/net/../mtu")
        self.assert_rejected("cat /sys/class/net/.hidden/mtu")
        self.assert_rejected("cat /sys/class/net/swp1/address")
        self.assert_rejected("cat /sys/class/net/swp1/mtu /etc/passwd")
        self.assert_rejected("cat /etc/passwd")

    def test_ping_remains_rejected(self):
        # The mtu-fabric runbook presents ping as an operator-manual step;
        # the model-facing policy never runs it.
        self.assert_rejected("ping -M do -s 8972 10.0.0.1")
        self.assert_rejected("ping 10.0.0.1")

    def test_shell_composition_is_rejected(self):
        self.assert_rejected("ethtool --show-fec swp1; reboot")
        self.assert_rejected("cat /sys/class/net/swp1/mtu > /tmp/x")

    def test_words_the_device_runner_forbids_are_rejected(self):
        # fabric-api.sh rejects these words anywhere in a command, even as an
        # argument or filter; allowing them here would only make [DRYRUN:]
        # promise what [RUN:] then refuses.
        for command in (
            "nv show interface reboot",
            "nv show system ztp",
            "nv config find shutdown",
            "sudo vtysh -c 'show running-config | include shutdown'",
            "journalctl --no-pager -n 100 -g reboot",
            'journalctl --no-pager -n 50 -g "nv config apply"',
        ):
            self.assert_rejected(command)
        ok, reason = validate_ai_readonly_command(
            "journalctl --no-pager -n 100 -g reboot"
        )
        self.assertFalse(ok)
        self.assertEqual(
            reason,
            "'reboot' is not allowed by the device command runner, even as an "
            "argument or filter",
        )
        # Whole words only: neighbouring diagnostics are unaffected.
        self.assert_allowed("journalctl --no-pager -n 100 -g rebooted")
        # With --since, -n gives the oldest lines of that time; the prompt says to add -r
        self.assert_allowed("journalctl --no-pager -n 200 -r --since '1 hour ago' -u frr")
        # The reboot reason and history are read, not done.
        self.assert_allowed("nv show system reboot reason")
        self.assert_allowed("nv show system")


class RightsTests(unittest.TestCase):
    """"bridge fdb show" was "command not found" on every switch, and the journal of switchd always empty."""

    def test_what_a_switch_gives_only_root_is_asked_with_sudo(self):
        for command in ("bridge fdb show", "/sbin/bridge vlan show", "ethtool -S swp1", "lldpctl", "lldpctl -f keyvalue", "smonctl",
                        "decode-syseeprom", "cl-resource-query", "vtysh -c 'show bgp summary'", "l1-show swp1", "dmesg -T",
                        "journalctl --no-pager -n 200 -u switchd"):
            with self.subTest(command):
                self.assertEqual(as_root(command), "sudo -n " + command)
                # Nothing that the policy does not allow with sudo in front.
                for form in (command, "sudo " + command):
                    self.assertEqual(validate_ai_readonly_command(form), (True, ""))

    def test_other_commands_are_as_they_were(self):
        for command in ("nv show interface", "nv config diff", "ip -d link show swp1", "sudo l1-show swp1", "sudo clagctl", "clagctl", "nvt",
                        "sensors", "uptime", "cat /sys/class/net/swp1/mtu"):
            self.assertEqual(as_root(command), command)

    def test_a_pack_asks_for_nothing_that_needs_it_without_sudo(self):
        for pack, entries in ai_audit_packs.PACKS.items():
            for _section, command in entries:
                self.assertEqual(as_root(command), command, pack)


class ModulesTests(unittest.TestCase):
    """The hourly analysis read modules where that can crash switchd (5.11.0 to 5.11.4)."""

    def on(self, release, command):
        with tempfile.TemporaryDirectory() as folder:
            described = Path(folder) / "lsb-release"
            described.write_text(f'DISTRIB_ID="Cumulus Linux"\nDISTRIB_RELEASE={release}\n')
            tools = "".join(f"{name}() {{ echo ran {name} $*; }}\n" for name in ("sudo", "nv"))
            return subprocess.run(["bash", "-c", tools + command.replace("/etc/lsb-release", str(described))],
                                  capture_output=True, text=True, timeout=20, check=True).stdout

    def test_the_ai_does_not_read_a_module_on_the_releases_that_crash(self):
        for command in ("sudo l1-show swp7", "nv show platform transceiver", "nv show interface swp7 transceiver",
                        "nv show interface swp7 counters", "sudo ethtool -m swp7"):
            guarded = leave_modules_alone(command)
            for release, left_out in (("5.11.0", True), ('"5.11.4"', True), ("5.11.3.0042", True), ("5.10.1", False),
                                      ("5.11.5", False), ("5.11.40", False), ("5.19.0", False)):
                with self.subTest(command=command, release=release):
                    self.assertEqual(self.on(release, guarded).startswith("ran "), not left_out)
                    self.assertTrue(self.on(release, leave_modules_alone(command, "true")).startswith("ran "))

    def test_other_questions_are_as_they_were(self):
        for command in ("nv show interface", "nv show interface swp7 link", "sudo ethtool swp7", "sudo smonctl"):
            self.assertEqual(leave_modules_alone(command), command)

    def test_a_pack_goes_on_behind_what_is_left_out(self):
        told = self.on("5.11.2", ai_audit_packs.build_compound("optical"))
        self.assertIn("===SECTION transceivers===\nnot read: ", told)
        self.assertIn("===SECTION interfaces===\nran nv show interface\n", told)
        self.assertNotIn("ran nv show platform transceiver", told)
        # Its own question was not asked: "CLEAN_OR_REVIEW, medium" of modules that nobody looked at
        self.assertEqual((ai_audit_packs.analyze("optical", told)["verdict"], ai_audit_packs.analyze("optical", told)["limitations"][0][:30]), ("UNKNOWN", "section transceivers: not read:"[:30]))
        self.assertIn("ran nv show platform transceiver", self.on("5.11.2", ai_audit_packs.build_compound("optical", "true")))

    def test_the_optical_pack_says_what_it_does_not_see(self):
        """The list of a switch has no alarms: of a module without light it said "clean", with high confidence."""
        def verdict(modules):
            sections = {"transceivers": modules, "interfaces": "swp1  up  up  400G\n", "carrier-stats": "swp1  up  1  0  1  2026/12/10 18:00:22.205\n"}
            return ai_audit_packs.analyze("optical", "".join(f"===SECTION {name}===\n{body}===RC {name} 0===\n" for name, body in sections.items()))

        listed = ("Transceiver  Identifier  Vendor name  Vendor PN  Vendor SN\n-----------  ----------  -----------  ---------  ---------\n"
                  "swp1         OSFP        EXAMPLE      EX-400     0001\n")
        for modules in (listed, "No Data\n"):
            answer = verdict(modules)
            self.assertEqual((answer["verdict"], answer["confidence"]), ("CLEAN_OR_REVIEW", "medium"))
            self.assertEqual(answer["limitations"], ["no power levels and no alarms of the modules here; NFA's optical report has them"])
        # Read in detail, as each release words it: a threshold is no alarm
        detail = ("swp1:\n  identifier                : OSFP\n  vendor-name               : EXAMPLE\n  temperature:\n    temperature             : 54.0 C\n"
                  "    high-alarm-threshold    : 75.0 C\n    alarm                   : {}\n")
        self.assertEqual([verdict(detail.format(alarm))[key] for alarm in ("Off", "high") for key in ("verdict", "confidence", "limitations")],
                         ["CLEAN_OR_REVIEW", "high", [], "WARNING", "medium", []])

    def test_a_healthy_switch_has_no_warning(self):
        """Every switch had one for its hardware: the kernel's lines of the start stay for months ("fail to add MMCONFIG
        information"). So had a leaf with a port for a server to come, and a session that is shut on purpose was CONFIRMED."""
        def audit(pack, **sections):
            return ai_audit_packs.analyze(pack, "".join(f"===SECTION {name}===\n{sections.get(name.replace('-', '_'), 'nothing to see')}\n===RC {name} 0===\n"
                                                        for name, _command in ai_audit_packs.PACKS[pack]))
        for pack, entries in ai_audit_packs.PACKS.items():
            for section, command in entries:
                self.assertNotIn("dmesg", command)
                if "journalctl" in command:
                    self.assertIn(" --since -24h -r -n ", command, section)
        answer = audit("hardware", sensors="Fan1 (Fan Tray 1) :  OK\nPSU1 :  OK", kernel_log="-- No entries --")
        self.assertEqual((answer["verdict"], answer["confidence"]), ("CLEAN_OR_REVIEW", "high"))
        answer = audit("mtu-path", links_mtu="3: swp1: <NO-CARRIER,BROADCAST,MULTICAST,UP> mtu 9216 state DOWN\n4: swp2: <BROADCAST,MULTICAST,UP,LOWER_UP> mtu 9216 state UP",
                       lldp_peers="lldp.swp2.via=LLDP")
        self.assertEqual((answer["verdict"], answer["limitations"]), ("CLEAN_OR_REVIEW", ["interfaces without a carrier (no cable, or the far end is off) are not judged"]))
        # As FRR 8.4 and 10.6 print them
        head = "Neighbor        V         AS   MsgRcvd   MsgSent   TblVer  InQ OutQ  Up/Down State/PfxRcd   PfxSnt Desc\n"
        up = "spine-01(swp51) 4      65199     26000     26000      120    0    0 01w2d22h           12       14 N/A\n"
        shut = "192.0.2.10      4      65010         0         0        0    0    0    never Idle (Admin)        0 N/A\n"
        down = "192.0.2.9       4      65009        12        14        0    0    0 01:12:33       Active        0 N/A\n"
        never = down.replace("01:12:33", "   never")
        total = "\nTotal number of neighbors 2\n"
        failed = "Neighbor        EstdCnt DropCnt ResetTime Reason\n192.0.2.10            0       0     never No AFI/SAFI activated for peer\n"
        for pack, first in (("bgp", "bgp_summary"), ("evpn", "evpn_summary")):
            for rows, verdict, limits in ((up + shut, "CLEAN_OR_REVIEW", 1), (up + down, "CONFIRMED", 0), (shut + down, "CONFIRMED", 1), (up + never, "WARNING", 0)):
                with self.subTest(pack, rows=rows):
                    answer = audit(pack, **{first: head + rows + total, "bgp_failed": failed})
                    self.assertEqual((answer["verdict"], sum("shut down on purpose" in text for text in answer["limitations"])), (verdict, limits))

    def test_a_pack_whose_own_question_failed_is_not_clean(self):
        """A dead BGP daemon was "CLEAN_OR_REVIEW, medium": the journal of FRR could be read, and had no warning."""
        def verdict(pack, failed, body="nothing to see\n"):
            return ai_audit_packs.analyze(pack, "".join(
                f"===SECTION {name}===\n{'bgpd is not running' if name in failed else body}\n===RC {name} {1 if name in failed else 0}===\n"
                for name, _command in ai_audit_packs.PACKS[pack]))["verdict"]

        self.assertEqual(verdict("bgp", ("bgp-summary", "bgp-failed", "route-summary")), "UNKNOWN")
        self.assertEqual(verdict("hardware", ("sensors",)), "UNKNOWN")
        # zebra and the kernel go on answering
        self.assertEqual(verdict("evpn", ("evpn-summary",), "VNI 10100 L2 vxlan48\n48: vxlan48: <UP> mtu 9216\n"), "UNKNOWN")
        self.assertEqual(verdict("bgp", ()), "CLEAN_OR_REVIEW")
        # The one that shows it is there: another one may fail
        self.assertEqual(verdict("bgp", ("route-summary",), "Total number of neighbors 4\n"), "CLEAN_OR_REVIEW")

    def test_the_model_takes_no_design_for_a_mistake(self):
        """It was told that switches of one role have one ASN. With eBGP each leaf has its own, as in NVIDIA's designs."""
        told = (HTML / "ai-api.sh").read_text(encoding="utf-8").split("## Config consistency:", 1)[1].split("##", 1)[0]
        self.assertNotIn("same ASN", told)
        self.assertIn("each leaf (or MLAG pair) has an ASN of its own", told)

    def test_the_server_puts_it_in_front_of_both_kinds_of_questions(self):
        api = (HTML / "fabric-api.sh").read_text(encoding="utf-8")
        self.assertIn("execution_command = leave_modules_alone(as_root(command), nfa_conf.get('READ_OPTICS_ON_5_11'))", api)
        self.assertIn("command = build_compound(pack, nfa_conf.get('READ_OPTICS_ON_5_11'))", api)


if __name__ == "__main__":
    unittest.main()
