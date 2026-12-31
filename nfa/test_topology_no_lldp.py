"""Exercise the live LLDP captures used by both topology layouts."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

GENERATORS = ("generate_topology.py", "generate_topology_full.py")
SOURCE = Path(__file__).resolve().parent


def capture(status, advertisement="", marker=""):
    return (
        f"LLDP neighbors:\n{advertisement}\n{marker}\n"
        f"===PORT_STATUS_START===\nswp1 {status}\n===PORT_STATUS_END===\n"
    )


def neighbor(device, port="swp1"):
    return f"Interface: swp1, via: LLDP\n  SysName: {device}\n  PortID: ifname {port}\n"


class TestNoLLDPTopology(unittest.TestCase):
    def test_staged_graph_and_report_share_the_validators_scan(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            stage = root / "lldp-results" / "run"
            stage.mkdir(parents=True)
            for script in ("lldp-validate.py", *GENERATORS):
                shutil.copyfile(SOURCE / script, root / script)
            (root / "devices.yaml").write_text("devices: {192.0.2.1: leaf-a, 192.0.2.2: leaf-b}\n")
            (root / "topology.dot").write_text('graph { "leaf-a":"swp1" -- "leaf-b":"swp1"; }\n')
            (stage / "leaf-a_lldp_result.ini").write_text(capture("UP"))
            (stage / "leaf-b_lldp_result.ini").write_text(
                capture("UNKNOWN", marker="__NFA_LLDP_UNAVAILABLE__"))
            env = dict(os.environ, PYTHONPATH=str(SOURCE), NFA_LLDP_STAGE_ONLY="1",
                       NFA_LLDP_INPUT_DIR=str(stage), NFA_LLDP_SCAN_ID="0" * 32)
            for mode in ("minimal", "full"):
                with self.subTest(mode=mode):
                    (root / "topology_config.yaml").write_text(f"topology: {mode}\n")
                    result = subprocess.run([sys.executable, "lldp-validate.py"], cwd=root,
                                            env=env, capture_output=True, text=True)
                    self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
                    graph = json.loads((stage / "topology.js").read_text().split(" = ", 1)[1].rstrip(";"))
                    scan = graph["lldpScanId"]
                    self.assertRegex(scan, r"^[0-9a-f]{32}\Z")
                    self.assertEqual((stage / "lldp_results.ini").read_text().splitlines()[1],
                                     f"# NFA LLDP scan: {scan}")
                    self.assertEqual(json.loads((stage / "lldp_neighbors.json").read_text())["scan_id"], scan)
                    self.assertEqual([n["name"] for n in graph["nodes"] if n.get("unreachable")], ["leaf-b"])

    def test_no_unverified_scan_id_in_standalone_or_malformed_handoff(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "devices.yaml").write_text("endpoint_hosts: []\n")
            (root / "topology.dot").write_text("graph {}\n")
            output = root / "topology.js"
            for script in GENERATORS:
                for staged, marker in (("0", "d" * 32), ("1", "A" * 32), ("1", "a" * 31)):
                    with self.subTest(generator=script, marker=marker):
                        env = dict(os.environ, NFA_LLDP_STAGE_ONLY=staged, NFA_LLDP_SCAN_ID=marker)
                        result = subprocess.run([sys.executable, str(SOURCE / script), str(root), str(output)],
                                                cwd=root, env=env, capture_output=True, text=True)
                        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
                        self.assertNotIn("lldpScanId", json.loads(output.read_text().split(" = ", 1)[1].rstrip(";")))

    def test_expected_cables_are_classified_once_in_both_generators(self):
        cases = {
            "empty": (("UP",), ("UP",), "no_lldp"),
            "one": (("UP",), None, "no_lldp"),
            "down": (("UP",), ("DOWN",), "yes"),
            "cached": (("UP", neighbor("cached-b")), ("DOWN",), "yes"),
            "reversed": (("DOWN",), ("UP", neighbor("reversed-a")), "yes"),
            "unpolled": (("UP", neighbor("unpolled-b")), None, "no"),
            "unknown": (("UNKNOWN",), None, "yes"),
            "unavailable": (("UP", "", "__NFA_LLDP_UNAVAILABLE__"), None, "yes"),
            "error": (("UP", "", "__NFA_LLDP_COLLECTION_ERROR__"), None, "yes"),
            "partial": (("UP", "Interface: swp1, via: LLDP\n"), ("UP",), "yes"),
            "wrong": (("UP", neighbor("offdesign")), ("UP",), "yes"),
            "both": (("UP", neighbor("both-b")), ("UP", neighbor("both-a")), "no"),
            "asymmetric": (("UP",), ("UP", neighbor("asymmetric-a")), "no_lldp"),
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            directory = root / "lldp-results"
            directory.mkdir()
            names = ["offdesign"]
            design = []
            for prefix, (a, b, _) in cases.items():
                for side, sample in (("a", a), ("b", b)):
                    name = f"{prefix}-{side}"
                    names.append(name)
                    if sample:
                        (directory / f"{name}_lldp_result.ini").write_text(capture(*sample))
                left, right = f'"{prefix}-a":"swp1"', f'"{prefix}-b":"swp1"'
                design.append(f"{left} -- {right};")
            (root / "topology.dot").write_text("graph {\n" + "\n".join(design) + "\n}\n")
            (root / "devices.yaml").write_text("endpoint_hosts: []\n")
            (root / "assets.ini").write_text("# inventory\n" + "".join(
                f"{name} 192.0.2.1 - - switch v1\n" for name in names
            ))
            for script in GENERATORS:
                with self.subTest(generator=script):
                    output = root / "topology.js"
                    result = subprocess.run(
                        [sys.executable, str(SOURCE / script), str(directory), str(output)],
                        cwd=root, capture_output=True, text=True,
                    )
                    self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
                    links = json.loads(output.read_text().split(" = ", 1)[1].rstrip(";"))["links"]
                    for prefix, (_, _, expected) in cases.items():
                        with self.subTest(cable=prefix):
                            endpoints = {f"{prefix}-a", f"{prefix}-b"}
                            self.assertEqual([link["is_missing"] for link in links
                                              if {link["srcDevice"], link["tgtDevice"]} == endpoints],
                                             [expected])
                    self.assertEqual([link["is_missing"] for link in links if
                                      "offdesign" in (link["srcDevice"], link["tgtDevice"])], ["fail"])

    def test_a_port_that_is_cabled_to_a_stranger(self):
        """"border-02 swp10 Missing, UP" and no word more, while LLDP Results named the router on that port."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "lldp-results").mkdir()
            # border-d hears its planned firewall and, on the same port, the BMC of that firewall; border-e somebody who gives no name
            bmc = neighbor("fw-d", "port1") + "-" * 79 + "\n" + neighbor("bmc-of-fw-d", "nc-si")
            nameless = "Interface: swp1, via: LLDP\n  ChassisID: mac 94:6d:ae:00:00:01\n  PortID: mac 94:6d:ae:00:00:01\n"
            for name, text in (("border-a", neighbor("core-rtr-9", "xe-0/0/1")), ("border-b", neighbor("fw-b", "port7")), ("border-c", ""), ("border-d", bmc), ("border-e", nameless)):
                (root / f"lldp-results/{name}_lldp_result.ini").write_text(capture("UP", text))
            (root / "topology.dot").write_text('graph {"border-a":"swp1" -- "fw-a":"port1"; "border-b":"swp1" -- "fw-b":"port1"; "border-c":"swp1" -- "fw-c":"port1";'
                                              ' "border-d":"swp1" -- "fw-d":"port1"; "border-e":"swp1" -- "fw-e":"port1";}\n')
            (root / "devices.yaml").write_text("devices: {" + ", ".join(f"192.0.2.{number}: border-{one}" for number, one in enumerate("abcde", 1)) + "}\nendpoint_hosts: ['fw-*']\n")
            (root / "assets.ini").write_text("# inventory\n" + "".join(f"border-{one} 192.0.2.{number} - - switch v1\n" for number, one in enumerate("abcde", 1)))
            for script in GENERATORS:
                with self.subTest(generator=script):
                    result = subprocess.run([sys.executable, str(SOURCE / script), str(root / "lldp-results"), str(root / "topology.js")],
                                            cwd=root, capture_output=True, text=True)
                    self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
                    links = json.loads((root / "topology.js").read_text().split(" = ", 1)[1].rstrip(";"))["links"]
                    seen = {}
                    for link in links:
                        if link["is_missing"] in ("yes", "no_lldp"):
                            seen[min(link["srcDevice"], link["tgtDevice"])] = link.get("srcPortSees") or link.get("tgtPortSees")
                    # Another port of the planned device is on the map as a cable of its own
                    self.assertEqual(seen, {"border-a": "core-rtr-9 xe-0/0/1", "border-b": None, "border-c": None,
                                            "border-d": "fw-d port1 as planned, and to bmc-of-fw-d nc-si", "border-e": "a neighbor without a name"})


if __name__ == "__main__":
    unittest.main()
