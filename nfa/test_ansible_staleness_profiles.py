#!/usr/bin/env python3
"""Edit VLAN / Edit Port Profile / Edit BGP Profile: a form filled from an older file is refused.

The three forms write every field they manage, so a form that was filled
before someone else saved would put its old values back over the newer ones
and still report success. The readers (get-vlan-report, get-device,
get-port-profiles, get-bgp-profiles) hand out the sha256 of the profile file
they parsed, the page posts it back as expected_revision, and update-vlan,
update-port-profile and update-bgp-profile answer with a conflict and write
nothing when the file is no longer that one. A request without
expected_revision is not checked.

The Python of every action is taken verbatim from html/fabric-api.sh.
"""

import contextlib
import copy
import hashlib
import io
import json
import os
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

from ruamel.yaml import YAML

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "nfa"))

from test_fabric_api_integrity import (  # noqa: E402
    SCRIPT_PATH, SCRIPT_TEXT, _bash_single_quoted_var)

SHARED_DEFS = ("NFA_JSON_EXCEPTHOOK_DEF", "NFA_MODE_FLOOR_DEF", "NFA_ATOMIC_WRITE_DEF",
               "NFA_VALIDATORS_DEF", "NFA_REF_SCAN_DEF", "NFA_VLAN_CHECK_DEF")


def _body(marker, opener="python3 << PYTHON\n"):
    """Heredoc body of a function, shared defs expanded as bash would."""
    start = SCRIPT_TEXT.index(opener, SCRIPT_TEXT.index("\n" + marker + "\n")) + len(opener)
    body = SCRIPT_TEXT[start:SCRIPT_TEXT.index("\nPYTHON\n", start)]
    if opener.endswith("<< PYTHON\n"):
        for var in SHARED_DEFS:
            body = body.replace("$" + var, _bash_single_quoted_var(var))
        if "$NFA" in body:
            raise AssertionError("unexpanded bash variable left in heredoc body")
    return body


QUOTED = "python3 << 'PYTHON'\n"
BODIES = {
    "get-vlan-report": _body("get_vlan_report() {", QUOTED),
    "get-device": _body("get_device() {", QUOTED),
    "get-port-profiles": _body("get_port_profiles() {", QUOTED),
    "get-bgp-profiles": _body("get_bgp_profiles() {", QUOTED),
    "update-vlan": _body("update_vlan() {"),
    "update-port-profile": _body("update_port_profile() {"),
    "update-bgp-profile": _body("update_bgp_profile() {"),
}

VLAN_YAML = textwrap.dedent("""\
    # tenant VLANs
    vlan_profiles:
      VLAN_A:
        vrr:
          state: true
        vlans:
          100:
            description: old-desc
            l2vni: 100100
            vrr_vip: 192.0.2.254/24
            even_ip: 192.0.2.252/24
            odd_ip: 192.0.2.253/24
            vrr_vmac: 44:38:39:ff:00:64
            ipv6: false
            vrf: blue
      VLAN_B:
        vrr:
          state: false
        vlans:
          200:
            description: other
            l2vni: 100200
    """)
PORT_YAML = textwrap.dedent("""\
    # server ports
    sw_port_profiles:
      ACCESS_100:
        description: servers
        sw_port_mode: access
        access_vlan: 100
        stp_bpduguard: true
        stp_portadminedge: true
        stp_portautoedgedisable: true
    """)
BGP_YAML = textwrap.dedent("""\
    # exit profiles
    bgp_profiles:
      EXIT:
        ipv4_unicast_af:
          redistribute_connected_routes: true
          redistribute_static_routes: false
        peer_groups:
          FW:
            peer_type: external
            peers:
              198.51.100.4:
    """)

# The bodies the three forms post for an entry that is saved as it is shown
VLAN_FORM = {"original_name": "VLAN_A", "profile_name": "VLAN_A", "vlan_id": 100,
             "description": "old-desc", "l2vni": 100100, "svi_enabled": True, "vrr_enabled": True,
             "vrf": "blue", "vrr_vip": "192.0.2.254/24", "even_ip": "192.0.2.252/24",
             "odd_ip": "192.0.2.253/24", "vrr_vmac": "44:38:39:ff:00:64"}
PORT_FORM = {"original_name": "ACCESS_100", "profile_name": "ACCESS_100", "description": "servers",
             "sw_port_mode": "access", "access_vlan": 100, "stp_bpduguard": True,
             "stp_portadminedge": True, "stp_portautoedgedisable": True}
BGP_FORM = {"original_name": "EXIT", "profile_name": "EXIT", "redistribute_connected": True,
            "redistribute_static": False, "export_to_evpn_type5": False, "enable_evpn": False,
            "peer_groups": {"FW": {"peer_type": "external", "enable_bfd": False, "enable_evpn": False,
                                   "peers": {"198.51.100.4": {}}}},
            "removed_peer_groups": []}
WRITERS = (("update-vlan", VLAN_FORM, "vlan_profiles.yaml"),
           ("update-port-profile", PORT_FORM, "sw_port_profiles.yaml"),
           ("update-bgp-profile", BGP_FORM, "bgp_profiles.yaml"))


def conflict_text(filename):
    return (filename + " was changed on the server after this page loaded it. Nothing was saved. "
            "Reload to see the current values, then repeat your change.")


class ProfileRevisionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ansible_dir = Path(self.tmp.name)
        inventory = self.ansible_dir / "inventory"
        self.all = inventory / "group_vars" / "all"
        self.all.mkdir(parents=True)
        (inventory / "host_vars").mkdir()
        (inventory / "hosts").write_text("[leaf]\nleaf1 ansible_host=192.0.2.1\n", encoding="utf-8")
        (inventory / "host_vars" / "leaf1.yaml").write_text("vlan_templates:\n  - VLAN_A\n", encoding="utf-8")
        (self.all / "vlan_profiles.yaml").write_text(VLAN_YAML, encoding="utf-8")
        (self.all / "sw_port_profiles.yaml").write_text(PORT_YAML, encoding="utf-8")
        (self.all / "bgp_profiles.yaml").write_text(BGP_YAML, encoding="utf-8")
        # update_port_profile installs the shared JSON excepthook
        self.addCleanup(setattr, sys, "excepthook", sys.excepthook)

    def call(self, action, post=None, hostname=None):
        """Exec the heredoc of an action with its environment set; return its JSON."""
        env = {"ANSIBLE_DIR": str(self.ansible_dir), "POST_DATA": None, "DEVICE_HOSTNAME": hostname}
        if post is not None:
            env["POST_DATA"] = json.dumps(post)
        saved = {key: os.environ.get(key) for key in env}
        for key, val in env.items():
            if val is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = val
        stdout = io.StringIO()
        try:
            with contextlib.redirect_stdout(stdout):
                try:
                    exec(compile(BODIES[action], str(SCRIPT_PATH), "exec"), {"__name__": "__main__"})
                except SystemExit:
                    pass
        finally:
            for key, val in saved.items():
                if val is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = val
        return json.loads(stdout.getvalue().strip().splitlines()[-1])

    def raw(self, filename):
        return (self.all / filename).read_bytes()

    def sha(self, filename):
        return hashlib.sha256(self.raw(filename)).hexdigest()

    def load(self, filename):
        return YAML(typ="safe").load(self.raw(filename))

    def as_json(self, value):
        """The value as a reader returns it: JSON has string keys only."""
        return json.loads(json.dumps(value))

    def assert_conflict(self, result, filename):
        self.assertEqual(result, {"success": False, "conflict": True, "current_revision": self.sha(filename),
                                  "error": conflict_text(filename)})

    # ---- the readers hand out the revision of the file they parsed

    def test_readers_return_the_sha256_of_the_profile_file(self):
        self.assertEqual(self.call("get-vlan-report")["vlan_profiles_revision"], self.sha("vlan_profiles.yaml"))
        self.assertEqual(self.call("get-device", hostname="leaf1")["vlan_profiles_revision"],
                         self.sha("vlan_profiles.yaml"))
        self.assertEqual(self.call("get-port-profiles")["port_profiles_revision"], self.sha("sw_port_profiles.yaml"))
        self.assertEqual(self.call("get-bgp-profiles")["bgp_profiles_revision"], self.sha("bgp_profiles.yaml"))

    def test_missing_vlan_profiles_file_has_an_empty_revision(self):
        (self.all / "vlan_profiles.yaml").unlink()
        report = self.call("get-vlan-report")
        self.assertEqual((report["success"], report["vlan_profiles"], report["vlan_profiles_revision"]),
                         (True, {}, ""))
        device = self.call("get-device", hostname="leaf1")
        self.assertEqual((device["success"], device["vlan_profiles"], device["vlan_profiles_revision"]),
                         (True, {}, ""))

    def test_readers_keep_what_they_returned(self):
        report = self.call("get-vlan-report")
        self.assertEqual(report["vlan_profiles"], self.as_json(self.load("vlan_profiles.yaml")["vlan_profiles"]))
        self.assertEqual(report["vlan_device_map"], {"VLAN_A": ["leaf1"], "VLAN_B": []})
        self.assertEqual((report["device_count"], report["vrf_count"], report["host_vlans"]), (1, 1, []))
        self.assertEqual(self.call("get-port-profiles")["port_profiles"],
                         self.as_json(self.load("sw_port_profiles.yaml")["sw_port_profiles"]))
        bgp = self.call("get-bgp-profiles")
        self.assertEqual(bgp["bgp_profiles"], self.as_json(self.load("bgp_profiles.yaml")["bgp_profiles"]))
        self.assertEqual((bgp["profiles"], bgp["infra_vrfs"]), ([{"name": "EXIT"}], ["default"]))
        device = self.call("get-device", hostname="leaf1")
        self.assertEqual(device["vlan_profiles"]["VLAN_A"]["vlan_id"], "100")
        self.assertEqual(device["vlan_to_vrf"], {"100": "blue"})

    def test_a_yaml_error_names_the_profile_file(self):
        # The readers parse the bytes they hash. Parsed as a bare byte string
        # the error would read 'in "<byte string>", line N': get-device, which
        # also parses the device's host_vars, would not say which file it is.
        for action, filename, hostname in (("get-device", "vlan_profiles.yaml", "leaf1"),
                                           ("get-port-profiles", "sw_port_profiles.yaml", None),
                                           ("get-bgp-profiles", "bgp_profiles.yaml", None)):
            with self.subTest(action=action):
                with open(self.all / filename, "a", encoding="utf-8") as handle:
                    handle.write("\tbroken: [\n")
                answer = self.call(action, hostname=hostname)
                self.assertIs(answer["success"], False, answer)
                self.assertIn('in "%s", line ' % (self.all / filename), answer["error"])
                self.assertNotIn("<byte string>", answer["error"])

    def test_a_yaml_error_in_the_vlan_report_names_the_file_in_the_traceback(self):
        # get-vlan-report does not catch the error: its text is all the web
        # server's error log has to say about the empty answer
        with open(self.all / "vlan_profiles.yaml", "a", encoding="utf-8") as handle:
            handle.write("\tbroken: [\n")
        with self.assertRaises(Exception) as raised:
            self.call("get-vlan-report")
        self.assertIn('in "%s", line ' % (self.all / "vlan_profiles.yaml"), str(raised.exception))
        self.assertNotIn("<byte string>", str(raised.exception))

    # ---- a form filled before someone else saved

    def test_stale_vlan_form_is_refused_and_the_other_save_stays(self):
        rev = self.call("get-vlan-report")["vlan_profiles_revision"]   # both pages load here
        first = self.call("update-vlan", dict(VLAN_FORM, description="changed-by-A", expected_revision=rev))
        self.assertIs(first["success"], True, first)
        after_first = self.raw("vlan_profiles.yaml")
        # The second form still shows the old description and changes the VMAC only
        stale = self.call("update-vlan", dict(VLAN_FORM, vrr_vmac="44:38:39:ff:0b:0b", expected_revision=rev))
        self.assert_conflict(stale, "vlan_profiles.yaml")
        self.assertEqual(self.raw("vlan_profiles.yaml"), after_first)
        # Reopened on the current file, both changes are kept
        rev = self.call("get-vlan-report")["vlan_profiles_revision"]
        again = self.call("update-vlan", dict(VLAN_FORM, description="changed-by-A",
                                              vrr_vmac="44:38:39:ff:0b:0b", expected_revision=rev))
        self.assertIs(again["success"], True, again)
        entry = self.load("vlan_profiles.yaml")["vlan_profiles"]["VLAN_A"]["vlans"][100]
        self.assertEqual((entry["description"], entry["vrr_vmac"]), ("changed-by-A", "44:38:39:ff:0b:0b"))

    def test_revision_from_get_device_is_accepted_by_update_vlan(self):
        rev = self.call("get-device", hostname="leaf1")["vlan_profiles_revision"]   # Fabric Config
        self.assertIs(self.call("update-vlan", dict(VLAN_FORM, description="one", expected_revision=rev))["success"],
                      True)
        stale = self.call("update-vlan", dict(VLAN_FORM, description="two", expected_revision=rev))
        self.assert_conflict(stale, "vlan_profiles.yaml")

    def test_stale_port_profile_form_is_refused(self):
        rev = self.call("get-port-profiles")["port_profiles_revision"]
        first = self.call("update-port-profile", dict(PORT_FORM, access_vlan=200, expected_revision=rev))
        self.assertIs(first["success"], True, first)
        after_first = self.raw("sw_port_profiles.yaml")
        stale = self.call("update-port-profile", dict(PORT_FORM, description="B", expected_revision=rev))
        self.assert_conflict(stale, "sw_port_profiles.yaml")
        self.assertEqual(self.raw("sw_port_profiles.yaml"), after_first)
        entry = self.load("sw_port_profiles.yaml")["sw_port_profiles"]["ACCESS_100"]
        self.assertEqual((entry["access_vlan"], entry["description"]), (200, "servers"))

    def test_stale_bgp_profile_form_is_refused(self):
        rev = self.call("get-bgp-profiles")["bgp_profiles_revision"]
        with_peer = copy.deepcopy(BGP_FORM)
        with_peer["peer_groups"]["FW"]["peers"]["198.51.100.5"] = {}
        first = self.call("update-bgp-profile", dict(with_peer, expected_revision=rev))
        self.assertIs(first["success"], True, first)
        after_first = self.raw("bgp_profiles.yaml")
        # The second form still lists one peer and ticks redistribute static
        stale = self.call("update-bgp-profile", dict(copy.deepcopy(BGP_FORM), redistribute_static=True,
                                                     expected_revision=rev))
        self.assert_conflict(stale, "bgp_profiles.yaml")
        self.assertEqual(self.raw("bgp_profiles.yaml"), after_first)
        profile = self.load("bgp_profiles.yaml")["bgp_profiles"]["EXIT"]
        self.assertEqual(sorted(profile["peer_groups"]["FW"]["peers"]), ["198.51.100.4", "198.51.100.5"])
        self.assertIs(profile["ipv4_unicast_af"]["redistribute_static_routes"], False)

    # ---- the revision is the file, not the profile

    def test_a_save_of_another_profile_in_the_file_refuses_as_well(self):
        rev = self.call("get-vlan-report")["vlan_profiles_revision"]
        other = {"original_name": "VLAN_B", "profile_name": "VLAN_B", "vlan_id": 200, "description": "other2",
                 "l2vni": 100200, "svi_enabled": False, "vrr_enabled": False}
        self.assertIs(self.call("update-vlan", dict(other, expected_revision=rev))["success"], True)
        self.assert_conflict(self.call("update-vlan", dict(VLAN_FORM, description="x", expected_revision=rev)),
                             "vlan_profiles.yaml")

    def test_a_change_made_outside_the_page_refuses_as_well(self):
        rev = self.call("get-port-profiles")["port_profiles_revision"]
        (self.all / "sw_port_profiles.yaml").write_text(PORT_YAML + "# edited by hand\n", encoding="utf-8")
        self.assert_conflict(self.call("update-port-profile", dict(PORT_FORM, expected_revision=rev)),
                             "sw_port_profiles.yaml")

    def test_a_stale_form_of_a_removed_profile_is_a_conflict_not_a_missing_profile(self):
        gone = {"original_name": "GONE", "profile_name": "GONE"}
        for action, form, filename in WRITERS:
            with self.subTest(action=action):
                self.assert_conflict(self.call(action, dict(form, **gone, expected_revision="0" * 64)), filename)
        self.assertEqual(self.call("update-vlan", dict(VLAN_FORM, **gone)),
                         {"success": False, "error": "VLAN profile GONE not found"})
        self.assertEqual(self.call("update-port-profile", dict(PORT_FORM, **gone)),
                         {"success": False, "error": "Profile GONE not found"})
        self.assertEqual(self.call("update-bgp-profile", dict(BGP_FORM, **gone)),
                         {"success": False, "error": "Profile GONE not found"})

    # ---- what stays as it is

    def test_requests_without_expected_revision_are_not_checked(self):
        for action, form, filename in WRITERS:
            with self.subTest(action=action):
                for description in ("first", "second"):
                    # No reload in between: the second save is made on a file the caller never read
                    post = copy.deepcopy(form)
                    if "description" in post:
                        post["description"] = description
                    result = self.call(action, post)
                    self.assertIs(result["success"], True, result)
                    self.assertNotIn("conflict", result)

    def test_a_matching_revision_writes_what_a_request_without_one_writes(self):
        changes = {"update-vlan": {"description": "same"}, "update-port-profile": {"access_vlan": 200},
                   "update-bgp-profile": {"redistribute_static": True}}
        for action, form, filename in WRITERS:
            with self.subTest(action=action):
                original = self.raw(filename)
                unchecked = self.call(action, dict(copy.deepcopy(form), **changes[action]))
                written = self.raw(filename)
                (self.all / filename).write_bytes(original)
                checked = self.call(action, dict(copy.deepcopy(form), **changes[action],
                                                 expected_revision=self.sha(filename)))
                self.assertIs(checked["success"], True, checked)
                self.assertEqual(checked, unchecked)
                self.assertEqual(self.raw(filename), written)
                self.assertNotEqual(written, original)
                self.assertTrue(written.startswith(b"# "), written[:40])   # the leading comment stays

    def test_expected_revision_that_is_not_a_string_is_refused_without_writing(self):
        for action, form, filename in WRITERS:
            before = self.raw(filename)
            for bad in (123, True, ["x"], {"a": 1}):
                with self.subTest(action=action, bad=bad):
                    self.assertEqual(self.call(action, dict(copy.deepcopy(form), expected_revision=bad)),
                                     {"success": False, "error": "Invalid expected_revision"})
            self.assertEqual(self.raw(filename), before)

    def test_input_errors_are_reported_before_the_revision_is_looked_at(self):
        stale = {"expected_revision": "0" * 64}
        self.assertEqual(self.call("update-vlan", dict(VLAN_FORM, vrr_vip="not-an-ip", **stale)),
                         {"success": False, "error": "Invalid VRR VIP: not-an-ip"})
        self.assertEqual(self.call("update-vlan", dict(VLAN_FORM, profile_name="bad name", **stale)),
                         {"success": False, "error": "Invalid profile name (allowed: letters, digits, _ . -)"})
        self.assertEqual(self.call("update-port-profile", dict(PORT_FORM, profile_name="", **stale)),
                         {"success": False, "error": "Profile name is required"})
        self.assertEqual(self.call("update-bgp-profile", dict(BGP_FORM, profile_name="bad name", **stale)),
                         {"success": False, "error": "Invalid profile name (allowed: letters, digits, _ . -)"})


if __name__ == "__main__":
    unittest.main()
