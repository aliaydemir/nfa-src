#!/usr/bin/env python3
"""No module is read on Cumulus Linux 5.11.0 to 5.11.4.

"ethtool -m" can crash switchd there (NVIDIA issue 4683602, fixed in 5.11.5), and NVUE reads
the module as well when it is asked for the PFC/ECN counters of a port. NFA did both in every
scan. The two reports say why a switch has no values; READ_OPTICS_ON_5_11=true reads them.
"""

import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import collection_bundle  # noqa: E402
import collection_freshness  # noqa: E402
import process_transceiver_data as transceivers  # noqa: E402
import test_audit_col_inventory as collector  # noqa: E402
import test_optical_collection_isolation as optical_report  # noqa: E402
import test_pfc_ecn_collection_isolation as pfc_report  # noqa: E402

LEFT_OUT = {"5.11.0": True, "5.11.4": True, "5.11.3.0042": True, "5.10.1": False, "5.11.5": False, "5.11.40": False, "5.19.0": False}


class CollectorTests(unittest.TestCase):
    def run_on(self, scope, release, setting="false"):
        with tempfile.NamedTemporaryFile("w", suffix="-lsb-release") as described:
            described.write(f'DISTRIB_ID="Cumulus Linux"\nDISTRIB_RELEASE={release}\nDISTRIB_DESCRIPTION="Cumulus Linux {release}"\n')
            described.flush()
            script = collector.remote_script(scope, read_optics_on_5_11=setting).replace("/etc/lsb-release", described.name)
            with mock.patch.object(collector, "remote_script", return_value=script):
                return collector.run_collector(self, scope, {"swp1": collector.Port(), "swp2": collector.Port()})

    def test_no_module_is_read_on_the_releases_that_crash(self):
        for release, left_out in LEFT_OUT.items():
            for setting in ("false", "true"):
                with self.subTest(release=release, setting=setting):
                    run = self.run_on("optical", release, setting)
                    marker = f"__NFA_COLLECTION_ERROR__:OPTICAL_RELEASE:{release}"
                    self.assertEqual(marker in run.stdout.splitlines(), left_out and setting == "false")
                    self.assertEqual(bool(run.ethtool_calls), not left_out or setting == "true")

    def test_the_other_sections_of_the_switch_are_kept(self):
        # The note of the optical section was no known one for the program that
        # splits a collection, and the whole switch was thrown away with it.
        for scope in ("all", "optical"):
            for setting in ("false", "true"):
                with self.subTest(scope=scope, setting=setting), tempfile.TemporaryDirectory() as folder:
                    raw = Path(folder) / "raw"
                    raw.write_text(self.run_on(scope, "5.11.2", setting).stdout)
                    outputs = {section: Path(folder) / f"{section}.txt" for section in collection_bundle.SECTIONS}
                    collection_bundle.split_collection_bundle(raw, outputs)
                    self.assertTrue(all(path.is_file() for path in outputs.values()))
                    self.assertEqual("OPTICAL_RELEASE:5.11.2" in outputs["OPTICAL_DATA"].read_text(), setting == "false")

    def test_no_counter_is_asked_there_either(self):
        for release, left_out in LEFT_OUT.items():
            with self.subTest(release=release):
                lines = self.run_on("pfc-ecn", release).stdout.splitlines()
                self.assertEqual(f"__NFA_PFC_ECN_NOT_READ__:{release}" in lines, left_out)
                self.assertEqual(any("__NFA_PFC_ECN_PORT_START__" in line for line in lines), not left_out)

    def test_the_firmware_of_the_modules_is_left_out_too(self):
        source = (SCRIPT_DIR / "collect-transceiver-fw.sh").read_text(encoding="utf-8")
        remote = source.split("<<'REMOTE_SCRIPT' 2>/dev/null\n", 1)[1].split("\nREMOTE_SCRIPT\n", 1)[0]
        with tempfile.TemporaryDirectory() as temporary:
            described = Path(temporary) / "lsb-release"
            for release, left_out in LEFT_OUT.items():
                for setting in ("false", "true"):
                    described.write_text(f"DISTRIB_RELEASE={release}\n")
                    # A model that is always left out ends the script before anything is read
                    ran = subprocess.run(["bash", "-s", "--", "SN2010", "skip", "SN2010", setting], capture_output=True, text=True, timeout=20,
                                         input="get_model() { :; }\n" + remote.replace("/etc/lsb-release", str(described)).replace("$(get_model)", "SN2010"))
                    said = ran.stdout.splitlines()[0]
                    self.assertEqual("4683602" in said, left_out and setting == "false", said)
                    self.assertTrue(said.startswith("__NFA_SKIPPED_MODEL__|"))

    def test_every_argument_reaches_the_switch(self):
        # An unknown model was an empty word. ssh joins the words with blanks,
        # so the setting arrived as the model, and mlxlink ran on a switch that
        # may be one it resets.
        source = (SCRIPT_DIR / "collect-transceiver-fw.sh").read_text(encoding="utf-8")
        call = source[source.index('    output=$(timeout "$TRANSCEIVER_FW_SSH_TIMEOUT" ssh'):source.index(" <<'REMOTE_SCRIPT'")]
        for model, arrives in (("", "unknown"), ("SN5600", "SN5600")):
            script = ('SSH_OPTS=(-o BatchMode=yes) TRANSCEIVER_FW_SSH_TIMEOUT=9 user=cumulus device=192.0.2.1 SKIP_MODEL_PATTERN=2010,2100 '
                      f'TRANSCEIVER_FW_UNKNOWN_MODEL_POLICY=skip READ_OPTICS_ON_5_11=false known_model="{model}"\n'
                      'timeout() { shift; "$@"; }\n'
                      'ssh() { shift 4; eval "set -- $*"; shift 3; printf "%s|" "$@"; }\n' + call + ')\necho "$output"')
            ran = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=20)
            self.assertEqual(ran.stdout.strip(), f"2010,2100|skip|{arrives}|false|", ran.stderr)


class ReportTests(unittest.TestCase):
    def test_the_inventory_of_modules_says_why_a_switch_has_none(self):
        with tempfile.TemporaryDirectory() as folder:
            optics = Path(folder) / "optical-data"
            optics.mkdir()
            (optics / "leaf-01_optical.txt").write_text(
                "=== OPTICAL DIAGNOSTICS ===\n__NFA_COLLECTION_ERROR__:OPTICAL_RELEASE:5.11.2\n")
            (optics / "leaf-02_optical.txt").write_text("=== OPTICAL DIAGNOSTICS ===\n")
            with mock.patch.object(transceivers, "_inventory_hostnames", return_value={"leaf-01", "leaf-02"}), \
                    contextlib.redirect_stdout(io.StringIO()):
                transceivers.process_transceiver_data(str(optics), folder, folder)
            inventory, export = (json.loads((Path(folder) / f"transceiver{name}.json").read_text()) for name in ("_inventory", "-export"))
        self.assertEqual(inventory["left_out"], {"leaf-01": collection_freshness.optics_left_out("5.11.2")})
        self.assertEqual((inventory["missing_optical"], export["collection_status"]), ([], "partial"))

    def test_both_reports_say_why_once_for_all_switches(self):
        hosts = [f"leaf-{number:02d}" for number in range(1, 10)]
        named = "leaf-01, leaf-02, leaf-03, leaf-04, leaf-05, leaf-06 and 3 more"
        reason = collection_freshness.optics_left_out("5.11.3").replace(">", "&gt;")
        done, folder = optical_report.OpticalCollectionIsolationTests._run(
            self, dict.fromkeys(hosts, "OK"), dict.fromkeys(hosts, "=== OPTICAL DIAGNOSTICS ===\n__NFA_COLLECTION_ERROR__:OPTICAL_RELEASE:5.11.3\n"))
        self.assertTrue(done)
        page = (folder / "optical-analysis.html").read_text()
        self.assertEqual(page.count(f"<strong>{named}</strong>: Optics are {reason}"), 1)
        done, page = pfc_report.PfcEcnCollectionIsolationTests._process(
            self, dict.fromkeys(hosts, "OK"), dict.fromkeys(hosts, "__NFA_PFC_ECN_NOT_READ__:5.11.3\n"))
        self.assertTrue(done)
        self.assertEqual(page.count(f"{named}: {reason}"), 1)


if __name__ == "__main__":
    unittest.main()
