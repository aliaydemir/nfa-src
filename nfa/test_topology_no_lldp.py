"""Exercise the live LLDP captures used by both topology layouts."""
import json
from pathlib import Path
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


if __name__ == "__main__":
    unittest.main()
