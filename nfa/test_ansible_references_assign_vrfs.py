#!/usr/bin/env python3
"""assign-vrfs copies a VRF stanza from another device only when that is safe.

A stanza is copied whole when it is portable to the target device and every
portable definition agrees. A stanza that holds values of its own device
(literal loopback, networks, router-id, RD or SoO source, neighbors in any of
their three forms, static routes, or a variable only that device's host_vars
define) is not portable; when nothing portable is left, or the portable
definitions differ, the whole request is refused and nothing is written. A VRF
no device defines is refused too instead of being invented as an empty stanza.
"""

from __future__ import annotations

import contextlib
import glob
import io
import json
import os
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

from ruamel.yaml import YAML


ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = ROOT / "html" / "fabric-api.sh"
SCRIPT_TEXT = SCRIPT_PATH.read_text(encoding="utf-8")


def _bash_single_quoted_var(name):
    """Extract the value of a NAME='...' bash assignment (no inner quotes)."""
    marker = name + "='"
    start = SCRIPT_TEXT.index(marker) + len(marker)
    return SCRIPT_TEXT[start:SCRIPT_TEXT.index("'", start)]


def _heredoc_body(marker, opener="python3 << PYTHON\n"):
    """Extract the python heredoc body of a function by its opening line."""
    start = SCRIPT_TEXT.index(opener, SCRIPT_TEXT.index(marker)) + len(opener)
    body = SCRIPT_TEXT[start:SCRIPT_TEXT.index("\nPYTHON\n", start)]
    # Expand the shared defs exactly as the unquoted heredoc would
    for var in ("NFA_JSON_EXCEPTHOOK_DEF", "NFA_MODE_FLOOR_DEF", "NFA_ATOMIC_WRITE_DEF",
                "NFA_VALIDATORS_DEF", "NFA_REF_SCAN_DEF"):
        body = body.replace("$" + var, _bash_single_quoted_var(var))
    if "$NFA" in body:
        raise AssertionError("unexpanded bash variable left in heredoc body")
    return body


ASSIGN_VRFS_BODY = _heredoc_body("assign_vrfs() {")


def run_action(body, post_data, ansible_dir):
    """Exec a heredoc body with POST_DATA/ANSIBLE_DIR set; return its JSON."""
    saved = {k: os.environ.get(k) for k in ("POST_DATA", "ANSIBLE_DIR")}
    os.environ["POST_DATA"] = json.dumps(post_data)
    os.environ["ANSIBLE_DIR"] = str(ansible_dir)
    stdout = io.StringIO()
    hook = sys.excepthook
    try:
        with contextlib.redirect_stdout(stdout):
            try:
                exec(compile(body, str(SCRIPT_PATH), "exec"), {"__name__": "__main__"})
            except SystemExit:
                pass
    finally:
        sys.excepthook = hook
        for key, val in saved.items():
            if val is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = val
    return json.loads(stdout.getvalue().strip().splitlines()[-1])


DST = """\
# keep me
lo_ip: 10.0.0.3/32
bgp_asn: 65003
vrfs:
  default: {}
"""
# A stanza made only of references: usable on any device that has lo_ip
PLAIN_SHARED = """\
lo_ip: 10.0.0.%d/32
bgp_asn: %d
vrfs:
  shared:
    l3vni: 5000
    lo: "{{ lo_ip }}"
    bgp:
      asn: "{{ bgp_asn }}"
      bgp_profile: LEAF
      networks:
        - "{{ lo_ip }}"
"""
PLAIN_SHARED_STANZA = {
    "l3vni": 5000,
    "lo": "{{ lo_ip }}",
    "bgp": {"asn": "{{ bgp_asn }}", "bgp_profile": "LEAF", "networks": ["{{ lo_ip }}"]},
}


class AssignVrfsTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ansible_dir = Path(self.tmp.name)
        self.host_vars = self.ansible_dir / "inventory" / "host_vars"
        self.host_vars.mkdir(parents=True)
        self.dst = self.host("dst.yaml", DST)

    def host(self, name, text):
        path = self.host_vars / name
        path.write_text(textwrap.dedent(text))
        return path

    def assign(self, vrfs, device="dst"):
        return run_action(ASSIGN_VRFS_BODY, {"device": device, "vrfs": vrfs}, self.ansible_dir)

    def vrfs_of(self, path=None):
        return YAML(typ="safe").load((path or self.dst).read_text())["vrfs"]

    def assert_refused_unchanged(self, vrfs, fragment):
        before = self.dst.read_bytes()
        result = self.assign(vrfs)
        self.assertFalse(result["success"], result)
        self.assertIn(fragment, result["error"])
        self.assertEqual(self.dst.read_bytes(), before)
        return result


class DeviceSpecificValuesTest(AssignVrfsTestBase):
    """A stanza that holds values of its own device is never copied."""

    def outband(self, last_octet):
        return """\
            lo_ip: 10.0.0.%d/32
            bgp_asn: 6500%d
            vrfs:
              outband:
                l3vni: 5100
                lo: 192.0.2.%d/32
                bgp:
                  asn: "{{ bgp_asn }}"
                  bgp_profile: P
                  networks:
                    - 192.0.2.%d/32
            """ % (last_octet, last_octet % 10, last_octet, last_octet)

    def test_literal_loopback_and_network_are_named_and_nothing_is_written(self):
        self.host("src-a.yaml", self.outband(21))
        self.host("src-b.yaml", self.outband(22))
        result = self.assert_refused_unchanged(
            ["outband"], "src-a: lo 192.0.2.21/32; bgp.networks 192.0.2.21/32")
        self.assertEqual(
            result["error"],
            "Nothing was assigned to dst. VRF outband holds device-specific values on every "
            "device that has it (src-a: lo 192.0.2.21/32; bgp.networks 192.0.2.21/32). "
            "Add the VRF to dst.yaml in Fabric Editor with the values of this device.")

    def test_variable_only_the_source_defines(self):
        self.host("src-a.yaml", """\
            lo_ip: 10.0.0.1/32
            lo_ipv6: 2001:db8::1/128
            bgp_asn: 65009
            vrfs:
              wan:
                l3vni: 5009
                lo:
                  - "{{ lo_ip }}"
                  - "{{ lo_ipv6 }}"
                bgp:
                  asn: 65009
                  bgp_profile: P
            """)
        self.assert_refused_unchanged(["wan"], "{{ lo_ipv6 }}, which dst does not define")

        # Once the target defines the variable the stanza is portable
        self.dst.write_text(DST.replace("bgp_asn:", "lo_ipv6: 2001:db8::3/128\nbgp_asn:"))
        self.assertEqual(self.assign(["wan"]), {"success": True, "added": ["wan"]})
        self.assertEqual(self.vrfs_of()["wan"], {
            "l3vni": 5009,
            "lo": ["{{ lo_ip }}", "{{ lo_ipv6 }}"],
            "bgp": {"asn": 65003, "bgp_profile": "P"},
        })

    def test_neighbors_static_routes_router_id_and_rd_block(self):
        cases = [
            ("bgp:\n      bgp_profile: P\n      peers:\n        198.51.100.4:\n          weight: 10\n",
             "(src-a: bgp.peers)"),
            ("static_routes:\n      - route: 0.0.0.0/0\n        nexthop:\n          - 10.1.1.1\n",
             "(src-a: static_routes)"),
            ("bgp:\n      bgp_profile: P\n      router_id: 192.0.2.9\n", "(src-a: bgp.router_id 192.0.2.9)"),
            ("rd: \"192.0.2.9:5\"\n", "(src-a: rd 192.0.2.9:5)"),
            ("bgp:\n      bgp_profile: P\n      rd: \"192.0.2.9:6\"\n", "(src-a: bgp.rd 192.0.2.9:6)"),
            ("lo_ipv6: 2001:db8::9/128\n", "(src-a: lo_ipv6 2001:db8::9/128)"),
            # The other two ways the role takes neighbors of one VRF, and the
            # literal site-of-origin address (typically the loopback)
            ("bgp:\n      bgp_profile: P\n      peer_group_overrides:\n        External:\n"
             "          peers:\n            198.51.100.4:\n              description: fw-a-only\n",
             "(src-a: bgp.peer_group_overrides)"),
            ("bgp:\n      bgp_profile: P\n      dynamic_neighbor:\n        limit: 128\n"
             "        listen_range:\n          10.100.1.0/24: Cilium\n",
             "(src-a: bgp.dynamic_neighbor.listen_range)"),
            ("bgp:\n      bgp_profile: P\n      bgp_pic:\n        soo_source: 192.0.2.25\n",
             "(src-a: bgp.bgp_pic.soo_source 192.0.2.25)"),
        ]
        for extra, fragment in cases:
            with self.subTest(fragment=fragment):
                self.host("src-a.yaml", "vrfs:\n  red:\n    l3vni: 4001\n    " + extra)
                self.assert_refused_unchanged(["red"], fragment)

    def test_bgp_sections_without_neighbors_or_literal_addresses_stay_portable(self):
        # An override that lists no peer, a dynamic-neighbor limit without a
        # listen range and a referenced SoO address hold nothing of src-a
        self.host("src-a.yaml", """\
            lo_ip: 10.0.0.1/32
            bgp_asn: 65001
            vrfs:
              red:
                l3vni: 4001
                bgp:
                  asn: "{{ bgp_asn }}"
                  bgp_profile: P
                  peer_group_overrides:
                    External:
                      peers: {}
                    Internal:
                  dynamic_neighbor:
                    limit: 128
                  bgp_pic:
                    soo_source: "{{ lo_ip }}"
                    nhg_per_origin: true
            """)
        self.assertEqual(self.assign(["red"]), {"success": True, "added": ["red"]})
        self.assertEqual(self.vrfs_of()["red"], self.vrfs_of(self.host_vars / "src-a.yaml")["red"])

    def test_rd_keywords_are_not_device_values(self):
        # auto / none are keywords of the role, not a route distinguisher
        for keyword in ("auto", "none"):
            with self.subTest(keyword=keyword):
                self.dst.write_text(DST)
                self.host("src-a.yaml", "vrfs:\n  red:\n    l3vni: 4001\n    rd: %s\n" % keyword)
                self.assertEqual(self.assign(["red"]), {"success": True, "added": ["red"]})
                self.assertEqual(self.vrfs_of()["red"], {"l3vni": 4001, "rd": keyword})

    def test_one_refused_vrf_refuses_the_whole_request(self):
        self.host("leaf-1.yaml", PLAIN_SHARED % (1, 65001))
        self.host("src-a.yaml", "vrfs:\n  outband:\n    l3vni: 5100\n    lo: 192.0.2.21/32\n")
        result = self.assert_refused_unchanged(["shared", "outband"], "Nothing was assigned to dst. ")
        self.assertEqual(result["refused"], [
            "VRF outband holds device-specific values on every device that has it "
            "(src-a: lo 192.0.2.21/32)"])
        self.assertNotIn("shared", self.vrfs_of())


class SourceChoiceTest(AssignVrfsTestBase):
    """Which definition is copied does not depend on the directory order."""

    def test_portable_definition_wins_over_a_device_specific_one(self):
        # a-border sorts first and carries neighbors; the leaves are plain
        self.host("a-border.yaml", """\
            lo_ip: 10.0.0.9/32
            bgp_asn: 65009
            vrfs:
              shared:
                l3vni: 5000
                lo: "{{ lo_ip }}"
                bgp:
                  asn: "{{ bgp_asn }}"
                  bgp_profile: BLEAF
                  peers:
                    198.51.100.4:
                      soft_reconfiguration: true
            """)
        self.host("leaf-1.yaml", PLAIN_SHARED % (1, 65001))
        self.host("leaf-2.yaml", PLAIN_SHARED % (2, 65002))
        self.assertEqual(self.assign(["shared"]), {"success": True, "added": ["shared"]})
        self.assertEqual(self.vrfs_of()["shared"], PLAIN_SHARED_STANZA)
        self.assertIn("# keep me", self.dst.read_text())

    def test_result_is_the_same_for_any_directory_order(self):
        real_glob = glob.glob
        for name, order in (("sorted", sorted), ("reversed", lambda paths: sorted(paths, reverse=True))):
            with self.subTest(order=name):
                self.dst.write_text(DST)
                # zz-first is listed first or last depending on the order
                self.host("zz-first.yaml", "vrfs:\n  shared:\n    l3vni: 5000\n    lo: 192.0.2.50/32\n")
                self.host("leaf-1.yaml", PLAIN_SHARED % (1, 65001))
                with mock.patch("glob.glob", side_effect=lambda pattern, **kw: order(real_glob(pattern, **kw))):
                    result = self.assign(["shared"])
                self.assertEqual(result, {"success": True, "added": ["shared"]})
                self.assertEqual(self.vrfs_of()["shared"], PLAIN_SHARED_STANZA)

    def test_portable_definitions_that_differ_are_refused(self):
        host = ("vrfs:\n  blue:\n    l3vni: 5120\n    lo: \"{{ lo_ip }}\"\n%s"
                "    bgp:\n      asn: %d\n      bgp_profile: LEAF\n")
        self.host("leaf-1.yaml", host % ("    route_target:\n      import: \"65000:5120\"\n", 65101))
        self.host("leaf-2.yaml", host % ("", 65102))
        self.host("leaf-3.yaml", host % ("", 65104))
        self.assert_refused_unchanged(
            ["blue"], "VRF blue is defined differently on leaf-1 and leaf-2 (+1 more)")

        # Definitions that differ only in the ASN are the same definition
        (self.host_vars / "leaf-1.yaml").unlink()
        self.assertEqual(self.assign(["blue"]), {"success": True, "added": ["blue"]})
        self.assertEqual(self.vrfs_of()["blue"], {
            "l3vni": 5120, "lo": "{{ lo_ip }}", "bgp": {"asn": 65003, "bgp_profile": "LEAF"}})

    def test_yaml_wins_over_a_yml_twin(self):
        self.host("leaf-1.yaml", PLAIN_SHARED % (1, 65001))
        self.host("leaf-1.yml", (PLAIN_SHARED % (1, 65001)).replace("5000", "5999"))
        self.assertEqual(self.assign(["shared"]), {"success": True, "added": ["shared"]})
        self.assertEqual(self.vrfs_of()["shared"]["l3vni"], 5000)

    def test_target_with_a_yml_file_is_updated_in_place(self):
        self.dst.unlink()
        target = self.host("dst.yml", DST)
        self.host("leaf-1.yaml", PLAIN_SHARED % (1, 65001))
        self.assertEqual(self.assign(["shared"]), {"success": True, "added": ["shared"]})
        self.assertEqual(self.vrfs_of(target)["shared"], PLAIN_SHARED_STANZA)
        self.assertFalse((self.host_vars / "dst.yaml").exists())


class CopiedAsnTest(AssignVrfsTestBase):
    """Only the exact '{{ bgp_asn }}' reference is kept; any other ASN value
    becomes the target device's own."""

    def source(self, asn):
        self.host("src-a.yaml", """\
            lo_ip: 10.0.0.1/32
            bgp_asn: 65001
            bgp_asn_green: 65066
            vrfs:
              green:
                l3vni: 5006
                bgp:
                  asn: %s
                  bgp_profile: P
            """ % asn)

    def test_other_variable_is_replaced_by_the_device_asn(self):
        self.source('"{{ bgp_asn_green }}"')
        self.assertEqual(self.assign(["green"]), {"success": True, "added": ["green"]})
        self.assertEqual(self.vrfs_of()["green"]["bgp"]["asn"], 65003)
        self.assertNotIn("bgp_asn_green", self.dst.read_text())

    def test_exact_reference_is_kept_verbatim(self):
        for reference in ('"{{ bgp_asn }}"', '"{{bgp_asn}}"'):
            with self.subTest(reference=reference):
                self.dst.write_text(DST)
                self.source(reference)
                self.assertEqual(self.assign(["green"]), {"success": True, "added": ["green"]})
                self.assertIn("asn: " + reference, self.dst.read_text())

    def test_target_with_only_the_legacy_asn_key_gets_the_asn_written(self):
        # No bgp_asn variable on the target: the reference would not resolve
        # there, so every source form becomes the ASN of the legacy bgp.asn
        for asn in ('"{{ bgp_asn }}"', '"{{ bgp_asn_green }}"', "65001"):
            with self.subTest(asn=asn):
                self.dst.write_text("lo_ip: 10.0.0.3/32\nbgp:\n  asn: 65003\nvrfs:\n  default: {}\n")
                self.source(asn)
                self.assertEqual(self.assign(["green"]), {"success": True, "added": ["green"]})
                self.assertEqual(self.vrfs_of()["green"]["bgp"]["asn"], 65003)
                self.assertNotIn("{{", self.dst.read_text())

    def test_target_without_an_asn_gets_no_asn_key(self):
        for asn in ('"{{ bgp_asn }}"', '"{{ bgp_asn_green }}"', "65001"):
            with self.subTest(asn=asn):
                self.dst.write_text("lo_ip: 10.0.0.3/32\nvrfs:\n  default: {}\n")
                self.source(asn)
                self.assertEqual(self.assign(["green"]), {"success": True, "added": ["green"]})
                self.assertEqual(self.vrfs_of()["green"], {"l3vni": 5006, "bgp": {"bgp_profile": "P"}})


class UndefinedVrfTest(AssignVrfsTestBase):
    """A VRF no device defines is refused, not created as an empty stanza."""

    UNDEFINED = ('VRF "wan" is not defined on any device (it may have been deleted). '
                 "Reload the page and try again.")

    def test_undefined_vrf_is_refused_and_nothing_is_written(self):
        self.host("leaf-1.yaml", PLAIN_SHARED % (1, 65001))
        for vrfs in (["wan"], ["shared", "wan"], ["wan", "shared"]):
            with self.subTest(vrfs=vrfs):
                before = self.dst.read_bytes()
                self.assertEqual(self.assign(vrfs), {"success": False, "error": self.UNDEFINED})
                self.assertEqual(self.dst.read_bytes(), before)

    def test_undefined_vrf_is_reported_before_a_device_specific_one(self):
        # The page that sent it is out of date, so reloading comes first
        self.host("src-a.yaml", "vrfs:\n  outband:\n    l3vni: 5100\n    lo: 192.0.2.21/32\n")
        self.assertEqual(self.assign(["outband", "wan"]), {"success": False, "error": self.UNDEFINED})

    def test_unparseable_host_vars_keep_their_own_refusal(self):
        self.host("broken.yaml", "vrfs: [\n")
        before = self.dst.read_bytes()
        result = self.assign(["wan"])
        self.assertFalse(result["success"])
        self.assertTrue(result["error"].startswith(
            "VRF wan not found, but some host_vars could not be parsed: "), result)
        self.assertIn("broken.yaml", result["parse_errors"])
        self.assertEqual(self.dst.read_bytes(), before)


class UnchangedBehaviourTest(AssignVrfsTestBase):
    def test_vrf_already_on_the_device_is_skipped(self):
        before = self.dst.read_text()
        self.assertEqual(self.assign(["default"]), {"success": True, "added": []})
        self.assertEqual(YAML(typ="safe").load(self.dst.read_text()), YAML(typ="safe").load(before))

    def test_request_validation(self):
        self.assertEqual(self.assign(["shared"], device="nope"),
                         {"success": False, "error": "Unknown device: nope"})
        self.assertEqual(self.assign(["shared"], device="bad name"),
                         {"success": False, "error": "Invalid device name"})
        self.assertEqual(self.assign([]),
                         {"success": False, "error": "Device and VRF names are required"})

    def test_keys_no_form_shows_are_copied(self):
        self.host("leaf-1.yaml", """\
            lo_ip: 10.0.0.1/32
            bgp_asn: 65001
            vrfs:
              blue:
                l3vni: 4002
                vxlan_int: 3002
                route_target: "65000:4002"
                lo: "{{ lo_ip }}"
                bgp:
                  asn: "{{ bgp_asn }}"
                  bgp_profile: LEAF
                  disable_ipv4: true
                  aggregate_routes:
                    - 10.20.0.0/16
                  networks:
                    - "{{ lo_ip }}"
            """)
        self.assertEqual(self.assign(["blue"]), {"success": True, "added": ["blue"]})
        self.assertEqual(self.vrfs_of()["blue"], self.vrfs_of(self.host_vars / "leaf-1.yaml")["blue"])


if __name__ == "__main__":
    unittest.main()
