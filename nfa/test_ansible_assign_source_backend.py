#!/usr/bin/env python3
"""assign-vrfs lets the caller choose the device a VRF is copied from.

A VRF whose copyable definitions differ is not assigned before the request
names one of the devices that have it: the answer lists the choices
(needs_source), one option per distinct definition with the keys that tell it
from the others, and the devices whose definition holds values of their own
(not_offered). A request with sources copies the stanza of the named device
itself. A definition with device-specific values is never copied, a named
device that no longer defines the VRF or whose definition changed since it
was offered is refused, and any refusal leaves the target file as it was. A
request without sources that needs no choice is answered exactly as before.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import re
import shutil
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
    body = re.sub(r"^\$(NFA_[A-Z_]+_DEF)$", lambda m: _bash_single_quoted_var(m.group(1)), body, flags=re.M)
    if "$NFA" in body:
        raise AssertionError("unexpanded bash variable left in heredoc body")
    return body


ASSIGN_VRFS_BODY = _heredoc_body("assign_vrfs() {")


def run_action(body, post_data, ansible_dir):
    """Exec a heredoc body with POST_DATA/ANSIBLE_DIR set; return its JSON."""
    saved = {k: os.environ.get(k) for k in ("POST_DATA", "ANSIBLE_DIR", "NFA_DIR")}
    os.environ["POST_DATA"] = json.dumps(post_data)
    os.environ["ANSIBLE_DIR"] = str(ansible_dir)
    os.environ["NFA_DIR"] = str(ROOT / "nfa")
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


def variant_id(stanza, vlan=None):
    """The id assign-vrfs gives a definition: sha256 of its ASN-neutral JSON,
    followed by the L3VNI VLAN of the device where its own vxlan_int mapping
    gives the VRF another one than the stanza."""
    text = json.dumps(stanza, sort_keys=True) + ("" if vlan is None else " vxlan_int " + json.dumps(vlan))
    return hashlib.sha256(text.encode()).hexdigest()[:12]


DST = """\
# keep me
lo_ip: 10.0.0.9/32
bgp_asn: 65009
vrfs:
  default: {}
"""
# VRF blue has two copyable definitions: leaf-1 imports a route target, leaf-2
# and leaf-3 do not. leaf-2 and leaf-3 hold the same definition written in
# their own way (key order, form of the ASN), so a copy shows whose it is.
LEAF_1 = """\
lo_ip: 10.0.0.1/32
bgp_asn: 65101
vrfs:
  blue:
    l3vni: 5120
    lo: "{{ lo_ip }}"
    route_target:
      import: "65000:5120"
    bgp:
      asn: 65101
      bgp_profile: LEAF
"""
LEAF_2 = """\
lo_ip: 10.0.0.2/32
bgp_asn: 65102
vrfs:
  blue:
    l3vni: 5120
    lo: "{{ lo_ip }}"
    bgp:
      asn: 65102
      bgp_profile: LEAF
"""
LEAF_3 = """\
lo_ip: 10.0.0.3/32
bgp_asn: 65103
vrfs:
  blue:
    bgp:
      bgp_profile: LEAF
      asn: "{{ bgp_asn }}"
    lo: "{{ lo_ip }}"
    l3vni: 5120
"""
# Neighbors belong to the device that has them: never copied
BORDER_1 = """\
lo_ip: 10.0.0.7/32
bgp_asn: 65107
vrfs:
  blue:
    l3vni: 5120
    lo: "{{ lo_ip }}"
    bgp:
      asn: "{{ bgp_asn }}"
      bgp_profile: BORDER
      peers:
        198.51.100.4:
          soft_reconfiguration: true
"""
# VRF red has one definition, written differently on its two devices
LEAF_A = "lo_ip: 10.0.0.11/32\nbgp_asn: 65111\nvrfs:\n  red:\n    l3vni: 5130\n    lo: \"{{ lo_ip }}\"\n"
LEAF_B = "lo_ip: 10.0.0.12/32\nbgp_asn: 65112\nvrfs:\n  red:\n    lo: \"{{ lo_ip }}\"\n    l3vni: 5130\n"

PLAIN_NEUTRAL = {"l3vni": 5120, "lo": "{{ lo_ip }}", "bgp": {"bgp_profile": "LEAF"}}
IMPORT_NEUTRAL = dict(PLAIN_NEUTRAL, route_target={"import": "65000:5120"})
BLUE_OPTIONS = [
    {"device": "leaf-2", "devices": ["leaf-2", "leaf-3"], "variant": variant_id(PLAIN_NEUTRAL),
     "differs": [{"key": "route_target.import", "value": None}]},
    {"device": "leaf-1", "devices": ["leaf-1"], "variant": variant_id(IMPORT_NEUTRAL),
     "differs": [{"key": "route_target.import", "value": "65000:5120"}]},
]
BLUE_DIFFERS = "VRF blue is defined differently on leaf-1 and leaf-2 (+1 more)"
ASK_BLUE = ("Nothing was assigned to dst. " + BLUE_DIFFERS
            + ": choose the device to copy it from (reload this page if it does not ask).")
SOURCES_SHAPE = "sources must map a VRF name to the name of the device to copy it from"
VLAN_KEY = "L3VNI VLAN (vxlan_int)"
NOT_A_MAPPING = "the definition is not a mapping"
FABRIC_EDITOR = " Add the VRF to dst.yaml in Fabric Editor with the values of this device."


class AssignSourceTestBase(unittest.TestCase):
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

    def blue(self):
        self.host("leaf-1.yaml", LEAF_1)
        self.host("leaf-2.yaml", LEAF_2)
        self.host("leaf-3.yaml", LEAF_3)

    def assign(self, vrfs, **extra):
        return run_action(ASSIGN_VRFS_BODY, {"device": "dst", "vrfs": vrfs, **extra}, self.ansible_dir)

    def vrfs_of(self, path=None):
        return YAML(typ="safe").load((path or self.dst).read_text())["vrfs"]

    def key_order(self, vrf):
        """Keys of a stanza on the target, and of its bgp section, as written."""
        stanza = YAML().load(self.dst.read_text())["vrfs"][vrf]
        return list(stanza), list(stanza.get("bgp", {}))

    def refused_unchanged(self, vrfs, **extra):
        before = self.dst.read_bytes()
        result = self.assign(vrfs, **extra)
        self.assertIs(result["success"], False, result)
        self.assertEqual(self.dst.read_bytes(), before)
        return result


class QuestionTest(AssignSourceTestBase):
    """Definitions that differ are offered, not picked and not refused for good."""

    def test_two_definitions_and_no_source_list_the_choices(self):
        self.blue()
        result = self.refused_unchanged(["blue"])
        self.assertEqual(result, {
            "success": False, "error": ASK_BLUE, "refused": [BLUE_DIFFERS],
            "needs_source": {"blue": BLUE_OPTIONS},
        })
        for option in result["needs_source"]["blue"]:
            self.assertRegex(option["variant"], r"^[0-9a-f]{12}$")

    def test_options_come_with_the_most_devices_first_then_by_name(self):
        for name in ("leaf-5", "leaf-4"):
            self.host(name + ".yaml", "vrfs:\n  blue:\n    l3vni: 5120\n    description: " + name + "\n")
        self.blue()
        options = self.refused_unchanged(["blue"])["needs_source"]["blue"]
        self.assertEqual([o["devices"] for o in options],
                         [["leaf-2", "leaf-3"], ["leaf-1"], ["leaf-4"], ["leaf-5"]])
        self.assertEqual([o["device"] for o in options], ["leaf-2", "leaf-1", "leaf-4", "leaf-5"])

    def test_devices_of_an_option_are_in_host_name_order_for_both_extensions(self):
        # The files are read .yaml first: b-leaf before a-leaf
        self.host("a-leaf.yml", LEAF_2)
        self.host("b-leaf.yaml", LEAF_3)
        self.host("c-leaf.yaml", LEAF_1)
        result = self.refused_unchanged(["blue"])
        self.assertEqual(result["refused"], ["VRF blue is defined differently on a-leaf (+1 more) and c-leaf"])
        self.assertEqual([o["devices"] for o in result["needs_source"]["blue"]], [["a-leaf", "b-leaf"], ["c-leaf"]])

    def test_differs_describes_each_option_against_the_others(self):
        stanzas = {
            "leaf-1": {"l3vni": 7, "extra": {},
                       "bgp": {"bgp_profile": "P", "disable_ipv4": True, "networks": ["{{ lo_ip }}"]}},
            "leaf-2": {"l3vni": 7, "bgp": {"bgp_profile": "Q", "limits": {"prefixes": None}}},
            "leaf-3": {"l3vni": 8, "bgp": {"bgp_profile": "P"}, "route_target": {"import": ["auto", "65000:8"]}},
        }
        for name, stanza in stanzas.items():
            self.host(name + ".yaml", json.dumps({"lo_ip": "10.0.0.1/32", "vrfs": {"blue": stanza}}))
        options = self.refused_unchanged(["blue"])["needs_source"]["blue"]
        self.assertEqual([o["device"] for o in options], ["leaf-1", "leaf-2", "leaf-3"])
        differs = [{d["key"]: d["value"] for d in o["differs"]} for o in options]
        # Sorted paths; a list, a number and a boolean as compact JSON, a string
        # as it is, an empty mapping as {}, a null as text, a missing key as None
        self.assertEqual([d["key"] for d in options[0]["differs"]], [
            "bgp.bgp_profile", "bgp.disable_ipv4", "bgp.limits.prefixes", "bgp.networks", "extra", "l3vni",
            "route_target.import"])
        self.assertEqual(differs, [
            {"bgp.bgp_profile": "P", "bgp.disable_ipv4": "true", "bgp.limits.prefixes": None,
             "bgp.networks": '["{{ lo_ip }}"]', "extra": "{}", "l3vni": "7", "route_target.import": None},
            {"bgp.bgp_profile": "Q", "bgp.disable_ipv4": None, "bgp.limits.prefixes": "null",
             "bgp.networks": None, "extra": None, "l3vni": "7", "route_target.import": None},
            {"bgp.bgp_profile": "P", "bgp.disable_ipv4": None, "bgp.limits.prefixes": None,
             "bgp.networks": None, "extra": None, "l3vni": "8", "route_target.import": '["auto","65000:8"]'},
        ])

    def test_values_of_credential_keys_are_hidden(self):
        self.host("leaf-1.yaml", """\
            vrfs:
              blue:
                l3vni: 5120
                password: first-secret
                bgp:
                  bgp_profile: LEAF
                  md5_key: first-key
            """)
        self.host("leaf-2.yaml", """\
            vrfs:
              blue:
                l3vni: 5120
                password: second-secret
                bgp:
                  bgp_profile: SPINE
                  md5_key: second-key
                  auth:
                    - neighbor: uplink
                      Secret: third-secret
            """)
        self.host("leaf-3.yaml", "vrfs:\n  blue:\n    l3vni: 5120\n    bgp:\n      bgp_profile: LEAF\n")
        result = self.refused_unchanged(["blue"])
        differs = {o["device"]: {d["key"]: d["value"] for d in o["differs"]}
                   for o in result["needs_source"]["blue"]}
        self.assertEqual(differs, {
            "leaf-1": {"bgp.auth": None, "bgp.bgp_profile": "LEAF", "bgp.md5_key": "(hidden)", "password": "(hidden)"},
            # A credential inside a list value hides the list
            "leaf-2": {"bgp.auth": "(hidden)", "bgp.bgp_profile": "SPINE", "bgp.md5_key": "(hidden)",
                       "password": "(hidden)"},
            # A key the option does not have is not a hidden value
            "leaf-3": {"bgp.auth": None, "bgp.bgp_profile": "LEAF", "bgp.md5_key": None, "password": None},
        })
        for text in ("first-secret", "second-secret", "third-secret", "first-key", "second-key"):
            self.assertNotIn(text, json.dumps(result))

    def test_devices_with_values_of_their_own_are_listed_as_not_offered(self):
        self.blue()
        self.host("border-1.yaml", BORDER_1)
        self.host("border-2.yaml", BORDER_1.replace("    lo: \"{{ lo_ip }}\"\n", "    lo: 192.0.2.8/32\n"))
        result = self.refused_unchanged(["blue"])
        self.assertEqual(result["needs_source"], {"blue": BLUE_OPTIONS})
        self.assertEqual(result["not_offered"], {"blue": [
            {"device": "border-1", "reasons": ["bgp.peers"]},
            {"device": "border-2", "reasons": ["lo 192.0.2.8/32", "bgp.peers"]},
        ]})
        self.assertEqual(result["error"], ASK_BLUE)

    def test_values_that_differ_in_type_only_are_told_apart(self):
        stanzas = {
            "leaf-1": {"l3vni": 48000, "flag": True, "password": 5, "same": "7"},
            "leaf-2": {"l3vni": "48000", "flag": "true", "password": "5", "same": "7"},
            "leaf-3": {"l3vni": "48001", "flag": True, "password": 5, "same": "7"},
        }
        for name, stanza in stanzas.items():
            self.host(name + ".yaml", json.dumps({"vrfs": {"blue": stanza}}))
        options = self.refused_unchanged(["blue"])["needs_source"]["blue"]
        self.assertEqual([o["device"] for o in options], ["leaf-1", "leaf-2", "leaf-3"])
        # 48000 and '48000' are two definitions that would read alike: at a
        # key where that happens strings come in quotes. A hidden value stays
        # hidden, and a key without such a pair keeps its strings as they are.
        self.assertEqual([{d["key"]: d["value"] for d in o["differs"]} for o in options], [
            {"flag": "true", "l3vni": "48000", "password": "(hidden)"},
            {"flag": '"true"', "l3vni": '"48000"', "password": "(hidden)"},
            {"flag": "true", "l3vni": '"48001"', "password": "(hidden)"},
        ])
        self.assertEqual(len({o["variant"] for o in options}), 3)

        # the device that is chosen gives its own form of the value
        self.host("leaf-4.yaml", "vrfs:\n  red:\n    l3vni: 5130\n")
        self.host("leaf-5.yaml", "vrfs:\n  red:\n    l3vni: '5130'\n")
        differs = [o["differs"] for o in self.refused_unchanged(["red"])["needs_source"]["red"]]
        self.assertEqual(differs, [[{"key": "l3vni", "value": "5130"}], [{"key": "l3vni", "value": '"5130"'}]])
        self.assertIs(self.assign(["red"], sources={"red": "leaf-5"})["success"], True)
        self.assertIn("    l3vni: '5130'\n", self.dst.read_text())

    def test_devices_with_one_stanza_and_different_l3vni_vlans_are_separate_options(self):
        # The L3VNI VLAN of the copy is the entry of the chosen device's own
        # vxlan_int mapping: it is part of what a choice decides
        self.host("leaf-1.yaml", LEAF_1 + "vxlan_int:\n  blue: 3110\n")
        self.host("leaf-2.yaml", LEAF_2 + "vxlan_int:\n  blue: 3120\n  other: 3999\n")
        self.host("leaf-3.yaml", LEAF_3)
        self.host("leaf-4.yaml", LEAF_2 + "vxlan_int:\n  blue: 3120\n")
        result = self.refused_unchanged(["blue"])
        # the text names the stanzas that differ, as before
        self.assertEqual(result["refused"], ["VRF blue is defined differently on leaf-1 and leaf-2 (+2 more)"])
        self.assertEqual(result["needs_source"]["blue"], [
            {"device": "leaf-2", "devices": ["leaf-2", "leaf-4"], "variant": variant_id(PLAIN_NEUTRAL, 3120),
             "differs": [{"key": VLAN_KEY, "value": "3120"}, {"key": "route_target.import", "value": None}]},
            {"device": "leaf-1", "devices": ["leaf-1"], "variant": variant_id(IMPORT_NEUTRAL, 3110),
             "differs": [{"key": VLAN_KEY, "value": "3110"}, {"key": "route_target.import", "value": "65000:5120"}]},
            # no VLAN of its own: the id of the stanza alone
            {"device": "leaf-3", "devices": ["leaf-3"], "variant": variant_id(PLAIN_NEUTRAL),
             "differs": [{"key": VLAN_KEY, "value": None}, {"key": "route_target.import", "value": None}]},
        ])
        for option, vlan in zip(result["needs_source"]["blue"], (3120, 3110, None)):
            with self.subTest(device=option["device"]):
                self.dst.write_text(DST)
                answer = self.assign(["blue"], sources={"blue": option["device"]},
                                     source_variants={"blue": option["variant"]})
                self.assertEqual(answer["copied_from"], {"blue": option["device"]})
                self.assertEqual(YAML(typ="safe").load(self.dst.read_text()).get("vxlan_int"),
                                 None if vlan is None else {"blue": vlan})

    def test_l3vni_vlan_every_option_shares_is_not_listed(self):
        self.host("leaf-1.yaml", LEAF_1 + "vxlan_int:\n  blue: 3120\n")
        self.host("leaf-2.yaml", LEAF_2 + "vxlan_int:\n  blue: 3120\n")
        options = self.refused_unchanged(["blue"])["needs_source"]["blue"]
        self.assertEqual([(o["device"], o["differs"]) for o in options], [
            ("leaf-1", [{"key": "route_target.import", "value": "65000:5120"}]),
            ("leaf-2", [{"key": "route_target.import", "value": None}]),
        ])

    def test_l3vni_vlan_of_the_stanza_is_the_vlan_of_a_device_without_a_mapping(self):
        # Create VRF writes the VLAN into the stanza and into the mapping of
        # the device. A copy records the entry of the mapping, else the key of
        # the stanza: leaf-2 (both, equal) and leaf-3 (the stanza only) give
        # the same copy, leaf-4 (the mapping says 3125) another one.
        stanza = "vrfs:\n  blue:\n    l3vni: 5120\n    vxlan_int: 3120\n"
        self.host("leaf-1.yaml", LEAF_1)
        self.host("leaf-2.yaml", stanza + "vxlan_int:\n  blue: 3120\n")
        self.host("leaf-3.yaml", stanza)
        self.host("leaf-4.yaml", stanza + "vxlan_int:\n  blue: 3125\n")
        neutral = {"l3vni": 5120, "vxlan_int": 3120}
        options = self.refused_unchanged(["blue"])["needs_source"]["blue"]
        self.assertEqual([(o["device"], o["devices"], o["variant"]) for o in options], [
            ("leaf-2", ["leaf-2", "leaf-3"], variant_id(neutral)),
            ("leaf-1", ["leaf-1"], variant_id(IMPORT_NEUTRAL)),
            ("leaf-4", ["leaf-4"], variant_id(neutral, 3125)),
        ])
        # the VLAN of the copy is listed for every option, whichever key gives it
        self.assertEqual([[d["value"] for d in o["differs"] if d["key"] == VLAN_KEY] for o in options],
                         [["3120"], [None], ["3125"]])
        self.assertEqual([[d["value"] for d in o["differs"] if d["key"] == "vxlan_int"] for o in options],
                         [["3120"], [None], ["3120"]])
        for option, vlan in zip(options, (3120, None, 3125)):
            with self.subTest(device=option["device"]):
                self.dst.write_text(DST)
                source = option["devices"][-1]
                answer = self.assign(["blue"], sources={"blue": source}, source_variants={"blue": option["variant"]})
                self.assertEqual(answer, {"success": True, "added": ["blue"], "copied_from": {"blue": source}})
                self.assertEqual(YAML(typ="safe").load(self.dst.read_text()).get("vxlan_int"),
                                 None if vlan is None else {"blue": vlan})

    def test_l3vni_vlan_is_not_listed_apart_while_the_stanzas_say_it(self):
        # No mapping gives another VLAN than the stanza: the vxlan_int key of
        # the stanzas is the difference, and it is listed once
        self.host("leaf-1.yaml", "vrfs:\n  blue:\n    l3vni: 5120\n    vxlan_int: 3110\nvxlan_int:\n  blue: 3110\n")
        self.host("leaf-2.yaml", "vrfs:\n  blue:\n    l3vni: 5120\n    vxlan_int: 3120\n")
        options = self.refused_unchanged(["blue"])["needs_source"]["blue"]
        self.assertEqual(options, [
            {"device": "leaf-1", "devices": ["leaf-1"], "variant": variant_id({"l3vni": 5120, "vxlan_int": 3110}),
             "differs": [{"key": "vxlan_int", "value": "3110"}]},
            {"device": "leaf-2", "devices": ["leaf-2"], "variant": variant_id({"l3vni": 5120, "vxlan_int": 3120}),
             "differs": [{"key": "vxlan_int", "value": "3120"}]},
        ])

    def test_definition_that_is_not_a_mapping_is_not_offered(self):
        # A valueless 'blue:' and a list are definitions of their own, but
        # there is nothing in them to copy
        self.blue()
        self.host("border-1.yaml", BORDER_1)
        self.host("leaf-8.yaml", "vrfs:\n  blue:\n")
        self.host("leaf-9.yaml", "vrfs:\n  blue:\n    - l3vni\n")
        result = self.refused_unchanged(["blue"])
        self.assertEqual(result["refused"],
                         ["VRF blue is defined differently on leaf-1 and leaf-2 (+1 more) and leaf-8 and leaf-9"])
        self.assertEqual(result["needs_source"], {"blue": BLUE_OPTIONS})
        self.assertEqual(result["not_offered"], {"blue": [
            {"device": "border-1", "reasons": ["bgp.peers"]},
            {"device": "leaf-8", "reasons": [NOT_A_MAPPING]},
            {"device": "leaf-9", "reasons": [NOT_A_MAPPING]},
        ]})

    def test_one_mapping_next_to_a_valueless_definition_is_offered_alone(self):
        # Refused before there was a choice, so it is not copied unasked now
        self.host("leaf-2.yaml", LEAF_2)
        self.host("leaf-8.yaml", "vrfs:\n  blue:\n")
        result = self.refused_unchanged(["blue"])
        self.assertEqual(result, {
            "success": False,
            "error": "Nothing was assigned to dst. VRF blue is defined differently on leaf-2 and leaf-8: "
                     "choose the device to copy it from (reload this page if it does not ask).",
            "refused": ["VRF blue is defined differently on leaf-2 and leaf-8"],
            "needs_source": {"blue": [{"device": "leaf-2", "devices": ["leaf-2"],
                                       "variant": variant_id(PLAIN_NEUTRAL), "differs": []}]},
            "not_offered": {"blue": [{"device": "leaf-8", "reasons": [NOT_A_MAPPING]}]},
        })
        result = self.assign(["blue"], sources={"blue": "leaf-2"}, source_variants={"blue": variant_id(PLAIN_NEUTRAL)})
        self.assertEqual(result, {"success": True, "added": ["blue"], "copied_from": {"blue": "leaf-2"}})

    def test_definitions_none_of_which_is_a_mapping_stay_refused(self):
        self.host("leaf-8.yaml", "vrfs:\n  blue:\n")
        self.host("leaf-9.yaml", "vrfs:\n  blue: 5\n")
        differs = "VRF blue is defined differently on leaf-8 and leaf-9"
        # the text from before there was a choice: there is nothing to choose
        self.assertEqual(self.refused_unchanged(["blue"]), {
            "success": False, "error": "Nothing was assigned to dst. " + differs + "." + FABRIC_EDITOR,
            "refused": [differs],
        })

    def test_only_the_vrf_that_needs_a_choice_is_asked_about(self):
        self.blue()
        self.host("leaf-a.yaml", LEAF_A)
        result = self.refused_unchanged(["red", "blue"])
        self.assertEqual(list(result["needs_source"]), ["blue"])
        self.assertEqual(result["error"], ASK_BLUE)
        self.assertNotIn("red", self.vrfs_of())

        with mock.patch("shutil.move", side_effect=shutil.move) as move:
            result = self.assign(["red", "blue"], sources={"blue": "leaf-1"},
                                 source_variants={"blue": BLUE_OPTIONS[1]["variant"]})
        self.assertEqual(result, {"success": True, "added": ["red", "blue"],
                                  "copied_from": {"red": "leaf-a", "blue": "leaf-1"}})
        # Both stanzas arrive in the one write of the target file
        self.assertEqual(move.call_count, 1)
        self.assertEqual(sorted(self.vrfs_of()), ["blue", "default", "red"])

    def test_two_vrfs_that_need_a_choice_are_both_named(self):
        self.blue()
        self.host("leaf-a.yaml", LEAF_A)
        self.host("leaf-b.yaml", LEAF_B.replace("5130", "5131"))
        result = self.refused_unchanged(["blue", "red"])
        self.assertEqual(result["error"], (
            "Nothing was assigned to dst. " + BLUE_DIFFERS + ": choose the device to copy it from; "
            "VRF red is defined differently on leaf-a and leaf-b: choose the device to copy it from "
            "(reload this page if it does not ask)."))
        self.assertEqual(list(result["needs_source"]), ["blue", "red"])
        self.assertNotIn("not_offered", result)

    def test_a_vrf_refused_for_good_keeps_its_text_and_the_fabric_editor_hint(self):
        self.blue()
        self.host("src-a.yaml", "vrfs:\n  outband:\n    l3vni: 5100\n    lo: 192.0.2.21/32\n")
        outband = "VRF outband holds device-specific values on every device that has it (src-a: lo 192.0.2.21/32)"
        result = self.refused_unchanged(["outband", "blue"])
        self.assertEqual(result["error"], ASK_BLUE + " " + outband + "." + FABRIC_EDITOR)
        self.assertEqual(result["refused"], [outband, BLUE_DIFFERS])
        self.assertEqual(list(result["needs_source"]), ["blue"])


class ChosenSourceTest(AssignSourceTestBase):
    """The stanza of the named device is copied, with the ASN of the target."""

    def test_each_offered_device_gives_its_own_stanza(self):
        cases = [
            # device, stanza on the target, key order of the stanza and of its bgp section
            ("leaf-1", dict(IMPORT_NEUTRAL, bgp={"asn": 65009, "bgp_profile": "LEAF"}),
             (["l3vni", "lo", "route_target", "bgp"], ["asn", "bgp_profile"])),
            ("leaf-2", dict(PLAIN_NEUTRAL, bgp={"asn": 65009, "bgp_profile": "LEAF"}),
             (["l3vni", "lo", "bgp"], ["asn", "bgp_profile"])),
            # leaf-3 shares the definition of leaf-2; the reference to the
            # ASN variable and the key order are its own
            ("leaf-3", dict(PLAIN_NEUTRAL, bgp={"asn": "{{ bgp_asn }}", "bgp_profile": "LEAF"}),
             (["bgp", "lo", "l3vni"], ["bgp_profile", "asn"])),
        ]
        self.blue()
        for device, stanza, order in cases:
            with self.subTest(device=device):
                self.dst.write_text(DST)
                result = self.assign(["blue"], sources={"blue": device})
                self.assertEqual(result, {"success": True, "added": ["blue"], "copied_from": {"blue": device}})
                self.assertEqual(self.vrfs_of(), {"default": {}, "blue": stanza})
                self.assertEqual(self.key_order("blue"), order)
                self.assertIn("# keep me", self.dst.read_text())

    def test_l3vni_vlan_of_the_chosen_device_is_recorded(self):
        # One definition, rendered with a different L3VNI VLAN on each device
        self.host("leaf-2.yaml", LEAF_2 + "vxlan_int:\n  blue: 3120\n")
        self.host("leaf-3.yaml", LEAF_3 + "vxlan_int:\n  blue: 3130\n")
        for sources, vlan in (({"blue": "leaf-3"}, 3130), ({"blue": "leaf-2"}, 3120), (None, 3120)):
            with self.subTest(sources=sources):
                self.dst.write_text(DST)
                result = self.assign(["blue"], **({} if sources is None else {"sources": sources}))
                self.assertIs(result["success"], True, result)
                self.assertEqual(YAML(typ="safe").load(self.dst.read_text())["vxlan_int"], {"blue": vlan})

    def test_source_for_a_vrf_with_one_definition_is_honoured(self):
        self.host("leaf-a.yaml", LEAF_A)
        self.host("leaf-b.yaml", LEAF_B)
        result = self.assign(["red"], sources={"red": "leaf-b"})
        self.assertEqual(result, {"success": True, "added": ["red"], "copied_from": {"red": "leaf-b"}})
        self.assertEqual(self.key_order("red")[0], ["lo", "l3vni"])

    def test_request_without_sources_is_answered_as_before(self):
        self.host("leaf-a.yaml", LEAF_A)
        self.host("leaf-b.yaml", LEAF_B)
        self.assertEqual(self.assign(["red"]), {"success": True, "added": ["red"]})
        # The first device in the order the files are read, as before
        self.assertEqual(self.key_order("red")[0], ["l3vni", "lo"])

    def test_empty_sources_names_the_device_that_was_used(self):
        self.host("leaf-a.yaml", LEAF_A)
        self.host("leaf-b.yaml", LEAF_B)
        self.assertEqual(self.assign(["red"], sources={}),
                         {"success": True, "added": ["red"], "copied_from": {"red": "leaf-a"}})

    def test_matching_variant_is_copied_and_a_stale_one_is_refused(self):
        self.blue()
        offered = self.refused_unchanged(["blue"])["needs_source"]["blue"]
        self.assertEqual(offered, BLUE_OPTIONS)

        # leaf-1 is edited between the question and the answer
        self.host("leaf-1.yaml", LEAF_1.replace("65000:5120", "65000:5999"))
        result = self.refused_unchanged(["blue"], sources={"blue": "leaf-1"},
                                        source_variants={"blue": offered[1]["variant"]})
        changed = "VRF blue on leaf-1 was changed after the choice was offered. Choose the device again."
        self.assertEqual(result["error"], "Nothing was assigned to dst. " + changed)
        self.assertEqual(result["refused"], [changed])
        fresh = result["needs_source"]["blue"]
        self.assertEqual([o["device"] for o in fresh], ["leaf-2", "leaf-1"])
        self.assertNotEqual(fresh[1]["variant"], offered[1]["variant"])
        self.assertEqual(fresh[1]["differs"], [{"key": "route_target.import", "value": "65000:5999"}])

        result = self.assign(["blue"], sources={"blue": "leaf-1"}, source_variants={"blue": fresh[1]["variant"]})
        self.assertEqual(result, {"success": True, "added": ["blue"], "copied_from": {"blue": "leaf-1"}})
        self.assertEqual(self.vrfs_of()["blue"]["route_target"], {"import": "65000:5999"})

    def test_variant_of_another_device_with_the_same_definition_matches(self):
        # The id names the definition, which leaf-2 and leaf-3 share
        self.blue()
        result = self.assign(["blue"], sources={"blue": "leaf-3"}, source_variants={"blue": BLUE_OPTIONS[0]["variant"]})
        self.assertEqual(result["copied_from"], {"blue": "leaf-3"})

    def test_l3vni_vlan_changed_after_the_offer_is_refused(self):
        self.host("leaf-1.yaml", LEAF_1)
        self.host("leaf-2.yaml", LEAF_2 + "vxlan_int:\n  blue: 3120\n")
        offered = self.refused_unchanged(["blue"])["needs_source"]["blue"]
        self.assertEqual([(o["device"], o["variant"]) for o in offered], [
            ("leaf-1", variant_id(IMPORT_NEUTRAL)), ("leaf-2", variant_id(PLAIN_NEUTRAL, 3120))])

        # the stanza of leaf-2 stays, the VLAN the copy would record changes
        self.host("leaf-2.yaml", LEAF_2 + "vxlan_int:\n  blue: 3125\n")
        result = self.refused_unchanged(["blue"], sources={"blue": "leaf-2"},
                                        source_variants={"blue": offered[1]["variant"]})
        self.assertEqual(result["refused"],
                         ["VRF blue on leaf-2 was changed after the choice was offered. Choose the device again."])
        fresh = result["needs_source"]["blue"][1]
        self.assertEqual((fresh["device"], fresh["variant"]), ("leaf-2", variant_id(PLAIN_NEUTRAL, 3125)))
        self.assertIn({"key": VLAN_KEY, "value": "3125"}, fresh["differs"])

        result = self.assign(["blue"], sources={"blue": "leaf-2"}, source_variants={"blue": fresh["variant"]})
        self.assertIs(result["success"], True, result)
        self.assertEqual(YAML(typ="safe").load(self.dst.read_text())["vxlan_int"], {"blue": 3125})

    def test_stale_variant_of_a_vrf_with_one_definition_left_asks_nothing(self):
        self.host("leaf-a.yaml", LEAF_A)
        result = self.refused_unchanged(["red"], sources={"red": "leaf-a"}, source_variants={"red": "0" * 12})
        self.assertEqual(result, {
            "success": False,
            "error": "Nothing was assigned to dst. VRF red on leaf-a was changed after the choice was offered. "
                     "Choose the device again.",
            "refused": ["VRF red on leaf-a was changed after the choice was offered. Choose the device again."],
        })


class RefusedSourceTest(AssignSourceTestBase):
    """A source that cannot be copied refuses the request; nothing is forced."""

    def test_device_with_values_of_its_own_cannot_be_chosen(self):
        self.blue()
        self.host("border-1.yaml", BORDER_1)
        blocked = "VRF blue on border-1 holds device-specific values (bgp.peers) and cannot be copied to dst"
        for variants in ({}, {"source_variants": {"blue": BLUE_OPTIONS[0]["variant"]}}):
            with self.subTest(variants=variants):
                result = self.refused_unchanged(["blue"], sources={"blue": "border-1"}, **variants)
                self.assertEqual(result, {
                    "success": False,
                    "error": "Nothing was assigned to dst. " + blocked + "." + FABRIC_EDITOR,
                    "refused": [blocked],
                })

    def test_device_with_values_of_its_own_cannot_be_chosen_for_a_vrf_with_one_definition(self):
        self.host("leaf-2.yaml", LEAF_2)
        self.host("border-1.yaml", BORDER_1)
        result = self.refused_unchanged(["blue"], sources={"blue": "border-1"})
        self.assertIn("VRF blue on border-1 holds device-specific values (bgp.peers)", result["error"])
        # Without the choice the copyable definition is used
        self.assertEqual(self.assign(["blue"]), {"success": True, "added": ["blue"]})

    def test_definition_that_is_not_a_mapping_cannot_be_chosen(self):
        self.blue()
        self.host("leaf-8.yaml", "vrfs:\n  blue:\n")
        self.host("leaf-9.yaml", "vrfs:\n  blue:\n    - l3vni\n")
        for source in ("leaf-8", "leaf-9"):
            with self.subTest(source=source):
                refusal = f"VRF blue on {source} is not a mapping and cannot be copied to dst"
                self.assertEqual(self.refused_unchanged(["blue"], sources={"blue": source}), {
                    "success": False, "error": "Nothing was assigned to dst. " + refusal + "." + FABRIC_EDITOR,
                    "refused": [refusal],
                })

    def test_valueless_definition_cannot_be_chosen_for_a_vrf_with_one_definition(self):
        self.host("leaf-8.yaml", "vrfs:\n  blue:\n")
        result = self.refused_unchanged(["blue"], sources={"blue": "leaf-8"})
        self.assertEqual(result["refused"], ["VRF blue on leaf-8 is not a mapping and cannot be copied to dst"])
        self.assertNotIn("needs_source", result)

    def test_every_definition_device_specific_is_refused_as_before(self):
        self.host("src-a.yaml", "vrfs:\n  outband:\n    l3vni: 5100\n    lo: 192.0.2.21/32\n")
        self.host("src-b.yaml", "vrfs:\n  outband:\n    l3vni: 5100\n    lo: 192.0.2.22/32\n")
        expected = {
            "success": False,
            "error": "Nothing was assigned to dst. VRF outband holds device-specific values on every device "
                     "that has it (src-a: lo 192.0.2.21/32)." + FABRIC_EDITOR,
            "refused": ["VRF outband holds device-specific values on every device that has it "
                        "(src-a: lo 192.0.2.21/32)"],
        }
        self.assertEqual(self.refused_unchanged(["outband"]), expected)
        # Naming one of them does not change that
        self.assertEqual(self.refused_unchanged(["outband"], sources={"outband": "src-b"}), expected)

    def test_device_that_does_not_define_the_vrf_is_refused_and_the_choices_are_repeated(self):
        self.blue()
        self.host("spine-1.yaml", "lo_ip: 10.0.0.20/32\nvrfs:\n  default: {}\n")
        for source in ("nope", "spine-1", "dst"):
            with self.subTest(source=source):
                missing = (f"VRF blue: {source} does not define it (the inventory may have changed). "
                           "Choose the device again.")
                result = self.refused_unchanged(["blue"], sources={"blue": source})
                self.assertEqual(result, {
                    "success": False, "error": "Nothing was assigned to dst. " + missing, "refused": [missing],
                    "needs_source": {"blue": BLUE_OPTIONS},
                })

    def test_unknown_source_of_a_vrf_with_one_definition_is_refused_without_choices(self):
        self.host("leaf-a.yaml", LEAF_A)
        result = self.refused_unchanged(["red"], sources={"red": "nope"})
        self.assertEqual(result["refused"], [
            "VRF red: nope does not define it (the inventory may have changed). Choose the device again."])
        self.assertNotIn("needs_source", result)

    def test_sources_of_the_wrong_shape_are_refused(self):
        self.host("leaf-a.yaml", LEAF_A)
        for sources in (["leaf-a"], "leaf-a", None, {"red": "leaf/a"}, {"red": "../leaf-a"}, {"red": ""},
                        {"red": 5}, {"red": None}, {"red": ["leaf-a"]}, {"red": "leaf-a\n"},
                        # every entry is checked, also one for a VRF that is not requested
                        {"red": "leaf-a", "other": "leaf a"}):
            with self.subTest(sources=sources):
                self.assertEqual(self.refused_unchanged(["red"], sources=sources),
                                 {"success": False, "error": SOURCES_SHAPE})

    def test_request_validation_comes_first(self):
        result = run_action(ASSIGN_VRFS_BODY, {"device": "nope", "vrfs": ["red"], "sources": []}, self.ansible_dir)
        self.assertEqual(result, {"success": False, "error": "Unknown device: nope"})


class ManyDevicesTest(AssignSourceTestBase):
    """The VRF report gives a VRF to hundreds of switches."""

    def test_each_device_gets_what_it_gets_alone(self):
        self.blue()
        self.host("leaf-a.yaml", LEAF_A + "vxlan_int:\n  red: 3130\n")
        self.host("leaf-b.yaml", LEAF_B)
        self.host("new-1.yaml", DST)
        self.host("new-2.yml", DST.replace("65009", "65010"))
        self.host("legacy.yaml", "bgp:\n  asn: 65020\nvrfs:\n  default: {}\nvxlan_int:\n  default: 3000\n")
        self.host("border-1.yaml", BORDER_1)
        devices = ["dst", "leaf-a", "new-1", "new-2", "legacy", "border-1", "nobody", "dst"]
        for request in ({"vrfs": ["red"]}, {"vrfs": ["blue", "red"]}, {"vrfs": ["none"]}, {"vrfs": ["red"], "sources": []},
                        {"vrfs": ["blue"], "sources": {"blue": "leaf-1"}, "source_variants": {"blue": BLUE_OPTIONS[1]["variant"]}}):
            with self.subTest(**request), tempfile.TemporaryDirectory() as tmp:
                files = lambda root: {path.name: path.read_text() for path in (root / "inventory/host_vars").iterdir()}
                together, single, wanted = Path(tmp) / "together", {}, files(self.ansible_dir)
                shutil.copytree(self.ansible_dir, together)
                for name in dict.fromkeys(devices):
                    alone = Path(tmp) / name
                    shutil.copytree(self.ansible_dir, alone)
                    single[name] = run_action(ASSIGN_VRFS_BODY, {"device": name, **request}, alone)
                    wanted.update({file: text for file, text in files(alone).items() if file.startswith(name + ".")})
                answer = run_action(ASSIGN_VRFS_BODY, {"devices": devices, **request}, together)
                self.assertEqual(answer["results"], [dict(one, device=name) for name, one in single.items()])
                self.assertIs(answer["success"], all(one["success"] for one in single.values()))
                self.assertEqual(files(together), wanted)

    def test_a_copy_without_an_asn_is_no_source_for_devices_that_have_one(self):
        """A device without an ASN gets the VRF without the key. It was then
        copied to every device after it, which all lost theirs."""
        self.blue()
        (self.host_vars / "leaf-1.yaml").unlink()
        bare = LEAF_2.replace("bgp_asn: 65102\n", "").replace("      asn: 65102\n", "")
        for form, text in (("reference", LEAF_3), ("number", LEAF_2)):
            for sources in ({}, {"sources": {"blue": "a-first"}}):
                with self.subTest(form=form, **sources):
                    for name in ("leaf-2.yaml", "leaf-3.yaml"):
                        (self.host_vars / name).unlink(missing_ok=True)
                    self.host("a-first.yaml", bare)
                    self.host("leaf-2.yaml", text)
                    self.host("dst.yaml", DST)
                    self.host("dst-2.yaml", DST.replace("bgp_asn: 65009\n", ""))
                    answer = run_action(ASSIGN_VRFS_BODY, {"devices": ["dst", "dst-2"], "vrfs": ["blue"], **sources}, self.ansible_dir)
                    self.assertIs(answer["success"], True, answer)
                    self.assertEqual(self.vrfs_of()["blue"]["bgp"], {
                        "bgp_profile": "LEAF", "asn": "{{ bgp_asn }}" if form == "reference" else 65009})
                    self.assertEqual(self.vrfs_of(self.host_vars / "dst-2.yaml")["blue"]["bgp"], {"bgp_profile": "LEAF"})

    def test_the_asn_is_looked_for_only_where_it_is_missing_and_wanted(self):
        # leaf-0 has the ASN beside bgp as an older NFA wrote it; the copy keeps the form of its source
        commented = LEAF_3.replace('      asn: "{{ bgp_asn }}"\n', '      asn: "{{ bgp_asn }}"\n\n    # who uses it\n')
        self.host("a-first.yaml", commented)
        self.host("leaf-0.yaml", commented.replace("  blue:\n", "  blue:\n    bgp_asn: 65100\n").replace("bgp_asn: 65103", "bgp_asn: 65100"))
        self.host("dst-2.yaml", DST.replace("bgp_asn: 65009\n", ""))
        answer = run_action(ASSIGN_VRFS_BODY, {"devices": ["dst", "dst-2"], "vrfs": ["blue"]}, self.ansible_dir)
        self.assertIs(answer["success"], True, answer)
        self.assertNotIn("bgp_asn", self.vrfs_of()["blue"])
        self.assertEqual(self.vrfs_of()["blue"]["bgp"]["asn"], "{{ bgp_asn }}")
        without = (self.host_vars / "dst-2.yaml").read_text()
        self.assertNotIn("asn", without)
        self.assertIn("# who uses it\n    lo:", without)

    def test_no_device_copies_what_another_one_has_just_been_given(self):
        # The first device is refused before the definitions are needed
        self.host("leaf-a.yaml", LEAF_A)
        for number in range(1, 9):
            self.host(f"new-{number}.yaml", DST)
        body = ASSIGN_VRFS_BODY.replace("def _assign(device):", "_read_plain = _read_inventory_yaml\n"
            "def _read_inventory_yaml(*_a):\n    open(os.environ['ANSIBLE_DIR'] + '/reads', 'a').write('x')\n    return _read_plain(*_a)\n\n"
            "def _assign(device):")
        answer = run_action(body, {"devices": ["nobody"] + [f"new-{n}" for n in range(1, 9)], "vrfs": ["red"]}, self.ansible_dir)
        self.assertEqual([one["success"] for one in answer["results"]], [False] + [True] * 8)
        self.assertEqual(len((self.ansible_dir / "reads").read_text()), 10)    # dst, leaf-a and the eight, once

    def test_the_other_definitions_are_read_once(self):
        self.host("leaf-a.yaml", LEAF_A)
        for number in range(1, 5):
            self.host(f"new-{number}.yaml", DST)
        # Marks each reading of a host file for its definitions, in every process
        body = ASSIGN_VRFS_BODY.replace("def _assign(device):", "_read_plain = _read_inventory_yaml\n"
            "def _read_inventory_yaml(*_a):\n    open(os.environ['ANSIBLE_DIR'] + '/reads', 'a').write('x')\n    return _read_plain(*_a)\n\n"
            "def _assign(device):")
        self.assertNotEqual(body, ASSIGN_VRFS_BODY)
        answer = run_action(body, {"devices": [f"new-{n}" for n in range(1, 5)], "vrfs": ["red"]}, self.ansible_dir)
        self.assertIs(answer["success"], True, answer)
        self.assertEqual(len((self.ansible_dir / "reads").read_text()), 6)    # dst, leaf-a and the four


class IgnoredSourceTest(AssignSourceTestBase):
    def test_source_for_a_vrf_the_device_has_is_ignored(self):
        self.blue()
        before = YAML(typ="safe").load(self.dst.read_text())
        for source in ("leaf-1", "nope"):
            with self.subTest(source=source):
                self.assertEqual(self.assign(["default"], sources={"default": source}),
                                 {"success": True, "added": [], "copied_from": {}})
                self.assertEqual(YAML(typ="safe").load(self.dst.read_text()), before)

    def test_source_for_a_vrf_that_is_not_requested_is_ignored(self):
        self.blue()
        self.host("leaf-a.yaml", LEAF_A)
        result = self.assign(["red"], sources={"blue": "nope"}, source_variants={"blue": "0" * 12, "red": None})
        self.assertEqual(result, {"success": True, "added": ["red"], "copied_from": {"red": "leaf-a"}})
        self.assertNotIn("blue", self.vrfs_of())

    def test_source_variants_that_is_not_a_mapping_is_ignored(self):
        self.blue()
        result = self.assign(["blue"], sources={"blue": "leaf-1"}, source_variants=["0" * 12])
        self.assertEqual(result, {"success": True, "added": ["blue"], "copied_from": {"blue": "leaf-1"}})


if __name__ == "__main__":
    unittest.main()
