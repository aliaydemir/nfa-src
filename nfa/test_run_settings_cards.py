#!/usr/bin/env python3
"""Setup step-8 cards for collection skips and transceiver-FW settings.

Source-text contracts on setup-api.sh / setup.html (the established pattern
for step-8 settings, see test_nfa_hostname.py) plus functional parity
checks that pin the UI validation ranges to the backup importer so they
cannot drift apart silently.
"""

import importlib.util
import io
import json
import os
import re
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
SETUP_API = SCRIPT_DIR.parent / "html" / "setup-api.sh"
SETUP_HTML = SCRIPT_DIR.parent / "html" / "setup.html"
NFA_CONFIG = SCRIPT_DIR.parent / "bin" / "nfa-config"
INSTALL_SH = SCRIPT_DIR.parent / "install.sh"
README = SCRIPT_DIR.parent / "README.md"

SKIP_KEYS = (
    "SKIP_OPTICAL", "SKIP_L1", "SKIP_DUPLICATE", "SKIP_EVPN_MH",
    "SKIP_PFC_ECN", "SKIP_CONFIG_DRIFT", "SKIP_ROUTES", "SKIP_FABRIC_CHECK",
    "SKIP_PREDICTIVE", "SKIP_ASSETS", "SKIP_LLDP", "SKIP_MONITOR",
    "SKIP_FABRIC_SCAN", "SKIP_ALERTS",
)
NEW_SKIP_KEYS = tuple(k for k in SKIP_KEYS if k not in ("SKIP_OPTICAL", "SKIP_L1"))


def _load_backup_import():
    spec = importlib.util.spec_from_file_location(
        "backup_import", SCRIPT_DIR / "backup_import.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class SetupApiContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = SETUP_API.read_text(encoding="utf-8")

    def test_collection_options_actions_exist(self):
        self.assertIn("if action == 'get-collection-options':", self.source)
        self.assertIn("if action == 'set-collection-options':", self.source)
        for key in SKIP_KEYS:
            self.assertIn(f"'{key}'", self.source)

    def test_set_collection_options_requires_json_booleans(self):
        block = self.source.split("if action == 'set-collection-options':", 1)[1]
        block = block.split("if action == 'get-transceiver-fw':", 1)[0]
        self.assertIn("isinstance(v, bool)", block)
        self.assertIn("'true' if v else 'false'", block)

    def test_predictive_option_round_trip_with_legacy_client(self):
        start = self.source.index("COLLECTION_SKIP_KEYS =")
        end = self.source.index("if action == 'get-transceiver-fw':", start)
        handlers = compile(self.source[start:end], str(SETUP_API), "exec")
        conf = {}

        def write_conf(pairs):
            conf.update(pairs)
            return True

        def request(action, **fields):
            output = io.StringIO()
            with redirect_stdout(output), self.assertRaises(SystemExit):
                exec(handlers, {
                    "action": action, "post_data": fields, "read_conf": conf.copy,
                    "write_conf": write_conf, "sys": sys, "json": json,
                })
            return json.loads(output.getvalue())

        fields = {key.lower(): False for key in SKIP_KEYS if key != "SKIP_PREDICTIVE"}
        self.assertFalse(request("get-collection-options")["skip_predictive"])
        conf["SKIP_PREDICTIVE"] = "ON"
        self.assertTrue(request("get-collection-options")["skip_predictive"])
        self.assertTrue(request("set-collection-options", **fields, skip_predictive=True)["success"])
        self.assertTrue(request("set-collection-options", **fields)["success"])
        self.assertTrue(request("get-collection-options")["skip_predictive"])
        self.assertFalse(request("set-collection-options", **fields, skip_predictive="false")["success"])
        self.assertEqual(conf["SKIP_PREDICTIVE"], "true")
        self.assertTrue(request("set-collection-options", **fields, skip_predictive=False)["success"])
        self.assertFalse(request("get-collection-options")["skip_predictive"])
        # Optics on Cumulus Linux 5.11.0 to 5.11.4: off, and a page from before keeps what is set
        self.assertFalse(request("get-collection-options")["read_optics_on_5_11"])
        self.assertTrue(request("set-collection-options", **fields, read_optics_on_5_11=True)["success"])
        self.assertTrue(request("set-collection-options", **fields)["success"])
        self.assertTrue(request("get-collection-options")["read_optics_on_5_11"])
        # The page sends what was changed on it: what another admin switched meanwhile stays
        self.assertTrue(request("set-collection-options", skip_routes=True)["success"])
        options = request("get-collection-options")
        self.assertEqual({key for key, value in options.items() if value} - {"success"}, {"skip_routes", "read_optics_on_5_11"})
        self.assertTrue(request("set-collection-options")["success"])
        self.assertEqual(request("get-collection-options"), options)

    def test_transceiver_actions_and_ranges(self):
        self.assertIn("if action == 'get-transceiver-fw':", self.source)
        self.assertIn("if action == 'set-transceiver-fw':", self.source)
        block = self.source.split("if action == 'set-transceiver-fw':", 1)[1]
        self.assertIn("('TRANSCEIVER_FW_MAX_PARALLEL', 1, 1000)", block)
        self.assertIn("('TRANSCEIVER_FW_MIN_INTERVAL', 0, 604800)", block)
        self.assertIn("('TRANSCEIVER_FW_SSH_TIMEOUT', 1, 86400)", block)
        # The collector splits on whitespace only; commas must be normalized.
        self.assertIn(r"re.split(r'[\s,]+', skip_models)", block)
        # The policy enum is run|skip; "collect" would be silently coerced.
        self.assertIn("('skip', 'run')", block)

    def test_new_skip_keys_ride_backup_bundles(self):
        prefs = self.source.split("NFA_PREF_KEYS = (", 1)[1].split(")", 1)[0]
        for key in (*SKIP_KEYS, "READ_OPTICS_ON_5_11"):
            self.assertIn(f"'{key}'", prefs)


class ChangedFieldsOnlyTests(unittest.TestCase):
    """Two admins have step 8 open: what one of them did not touch stays as the other left it."""

    def setUp(self):
        self.conf = {"MONITOR_MAX_PARALLEL": "50", "TRANSCEIVER_FW_SKIP_MODELS": "SN2700"}
        self.cron = "0 0 31 2 * nfa /usr/local/bin/nfa\n0 */12 * * * nfa /usr/local/bin/get-conf\n17 * * * * root run-parts /etc/cron.hourly\n"

    def request(self, action, **fields):
        source = SETUP_API.read_text(encoding="utf-8")
        cards = "def parallel_answer():" + source.split("def parallel_answer():", 1)[1].split("\n# ─── Update from inside", 1)[0]
        schedules = "def cron_command(parts):" + source.split("def cron_command(parts):", 1)[1].split("\n# ─── Action: Read notifications", 1)[0]

        def install(content, target, temporary, mode):
            self.cron = content
            return True

        def write_conf(pairs):
            self.conf.update((key, str(value)) for key, value in pairs.items())
            return True

        output = io.StringIO()
        with redirect_stdout(output), self.assertRaises(SystemExit):
            exec(cards + "\n" + schedules, {
                "action": action, "post_data": fields, "json": json, "sys": sys, "re": re, "os": os, "CRON_OFF": "0 0 31 2 *", "NFA_PREF_KEYS": (), "NFA_PREF_DEFAULTS": {},
                "FABRIC_SCAN_INTERVALS": (300, 900), "ensure_configuration_lock": lambda: None, "valid_cron_schedule": lambda text: True,
                "read_conf": self.conf.copy, "write_conf": write_conf, "install_text_as_root": install, "open": lambda *path: io.StringIO(self.cron),
            })
        return json.loads(output.getvalue())

    def test_what_the_page_did_not_send_stays(self):
        cron, conf = self.cron, dict(self.conf)
        # The collection is off: another interval of the fabric scan does not start it again
        in_force = {"NFA_CRON": "0 0 31 2 *", "GETCONF_CRON": "0 */12 * * *"}
        self.assertTrue(self.request("set-schedules", fabric_scan_seconds=900)["success"])
        self.assertEqual((self.cron, self.conf), (cron, dict(conf, FABRIC_SCAN_MIN_INTERVAL_SECONDS="900", **in_force)))
        self.assertEqual(self.request("set-schedules", getconf_hours=24)["getconf_cron"], "0 0 * * *")
        self.assertEqual(self.cron, cron.replace("0 */12", "0 0"))
        self.assertEqual(self.conf["GETCONF_CRON"], "0 0 * * *")
        self.assertTrue(self.request("set-parallel", lldp=250)["success"])
        self.assertTrue(self.request("set-transceiver-fw", min_interval=60)["success"])
        self.assertEqual({key: self.conf[key] for key in ("MONITOR_MAX_PARALLEL", "LLDP_MAX_PARALLEL", "TRANSCEIVER_FW_SKIP_MODELS", "TRANSCEIVER_FW_MIN_INTERVAL")},
                         {"MONITOR_MAX_PARALLEL": "50", "LLDP_MAX_PARALLEL": "250", "TRANSCEIVER_FW_SKIP_MODELS": "SN2700", "TRANSCEIVER_FW_MIN_INTERVAL": "60"})
        # An emptied field is a change
        self.assertEqual(self.request("set-transceiver-fw", skip_models="")["skip_models"], "")
        self.assertEqual(self.conf["TRANSCEIVER_FW_SKIP_MODELS"], "")

    def test_a_save_answers_with_all_that_is_in_force(self):
        """The page showed what it had read when it was opened, and called that saved."""
        self.conf.update(SKIP_ROUTES="true", MONITOR_MAX_PARALLEL="2000", TRANSCEIVER_FW_UNKNOWN_MODEL_POLICY="run")
        for name, field in (("schedules", {"getconf_hours": 24}), ("parallel", {"lldp": 250}), ("collection-options", {"skip_l1": True}), ("transceiver-fw", {"min_interval": 60})):
            with self.subTest(name):
                saved = self.request("set-" + name, **field)
                self.assertEqual(saved, self.request("get-" + name))
                self.assertEqual(saved | field, saved)
        self.assertEqual((saved["unknown_model_policy"], self.request("get-parallel")["monitor"], self.request("get-collection-options")["skip_routes"]), ("run", 2000, True))

    def test_a_schedule_that_was_changed_in_cron_goes_to_the_settings(self):
        """nfa.conf kept the old one, and the next update put it back."""
        self.conf["NFA_CRON"] = "*/10 * * * *"
        self.cron = self.cron.replace("0 0 31 2 *", "*/30 * * * *")
        cron = self.cron
        self.assertEqual(self.request("set-schedules")["nfa_minutes"], 30)
        self.assertEqual((self.cron, self.conf["NFA_CRON"], self.conf["GETCONF_CRON"]), (cron, "*/30 * * * *", "0 */12 * * *"))
        # A line that Setup does not know leaves the setting as it is
        self.cron = cron.replace("nfa /usr/local/bin/nfa", "nfa nice -n 10 /usr/local/bin/nfa").replace("*/30", "*/20")
        self.assertEqual(self.request("set-schedules", getconf_hours=6)["nfa_cron"], "")
        self.assertEqual((self.conf["NFA_CRON"], self.conf["GETCONF_CRON"]), ("*/30 * * * *", "0 */6 * * *"))

    def test_a_page_from_before_sends_all_and_a_wrong_value_changes_nothing(self):
        self.assertEqual(self.request("set-schedules", nfa_minutes=5, getconf_hours=0, fabric_scan_seconds=300)["nfa_cron"], "*/5 * * * *")
        cron, conf = self.cron, dict(self.conf)
        for action, fields in (("set-schedules", {"nfa_minutes": 7}), ("set-schedules", {"getconf_hours": None}), ("set-parallel", {"lldp": "many"}), ("set-parallel", {"lldp": None}),
                               ("set-transceiver-fw", {"unknown_model_policy": ""}), ("set-transceiver-fw", {"skip_models": None}), ("set-transceiver-fw", {"ssh_timeout": None})):
            with self.subTest(action=action, fields=fields):
                self.assertFalse(self.request(action, **fields)["success"])
                self.assertEqual((self.cron, self.conf), (cron, conf))


class SetupHtmlContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = SETUP_HTML.read_text(encoding="utf-8")

    def test_collection_card_elements(self):
        for element_id in (
            "co-skip-optical", "co-skip-l1", "co-skip-duplicate",
            "co-skip-evpn-mh", "co-skip-pfc-ecn", "co-skip-assets",
            "co-skip-predictive", "co-skip-lldp", "co-skip-monitor", "co-skip-fabric-scan",
            "co-skip-alerts", "co-read-optics-5-11", "save-collect-btn", "co-status", "co-core-warn",
        ):
            self.assertIn(f'id="{element_id}"', self.source)
        self.assertIn("async function loadCollectionOptions()", self.source)
        self.assertIn("async function saveCollectionOptions()", self.source)

    def test_core_stage_warning_reacts_to_toggle(self):
        # The staleness warning must appear on change, not only after save.
        self.assertIn("function updateCoreSkipWarning()", self.source)
        self.assertIn("el.addEventListener('change', updateCoreSkipWarning);",
                      self.source)
        warn_block = self.source.split('id="co-core-warn"', 1)[0]
        self.assertIn('class="note danger-note"', warn_block.rsplit("<div", 1)[1])

    def test_transceiver_card_elements(self):
        for element_id in (
            "tfw-skip-models", "tfw-policy", "tfw-max-parallel",
            "tfw-min-interval", "tfw-ssh-timeout", "save-tfw-btn", "tfw-status",
        ):
            self.assertIn(f'id="{element_id}"', self.source)
        self.assertIn("async function loadTransceiverFw()", self.source)
        self.assertIn("async function saveTransceiverFw()", self.source)
        # UI must post the collector's real enum value, never "collect".
        self.assertIn('<option value="run">collect anyway</option>', self.source)

    def test_cards_load_on_step_entry_and_reset_on_restore(self):
        self.assertIn("collectOptsLoaded = true; loadCollectionOptions();",
                      self.source)
        self.assertIn("transceiverFwLoaded = true; loadTransceiverFw();",
                      self.source)
        restored = self.source.split("collectOptsLoaded=false; transceiverFwLoaded=false;", 1)[1][:300]
        self.assertIn("runDirty.clear(); RUN_CARDS.forEach(id => runCardRead(id, false));", restored)


class WiringCoverageTests(unittest.TestCase):
    """Every new key must exist in every layer or it silently disappears."""

    def test_config_helper_allowlist(self):
        source = NFA_CONFIG.read_text(encoding="utf-8")
        for key in NEW_SKIP_KEYS:
            self.assertIn(f'"{key}"', source)

    def test_installer_renders_and_preserves(self):
        source = INSTALL_SH.read_text(encoding="utf-8")
        for key in NEW_SKIP_KEYS:
            self.assertIn(key, source)
        # Update-mode preservation allowlist and clean-install caller-intent
        # guard both enumerate the keys.
        self.assertIn("SKIP_DUPLICATE|", source)
        self.assertIn("_CALLER_SKIP_KEYS=(SKIP_L1 SKIP_OPTICAL SKIP_DUPLICATE",
                      source)

    def test_readme_documents_the_toggles(self):
        source = README.read_text(encoding="utf-8")
        for key in NEW_SKIP_KEYS:
            self.assertIn(key, source)


class BackupImportParityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.backup_import = _load_backup_import()

    def test_skip_keys_validate_as_booleans(self):
        for key in SKIP_KEYS:
            self.assertIn(key, self.backup_import._PORTABLE_BOOLEAN_KEYS)
            self.assertEqual(
                self.backup_import._validate_portable_preference(
                    key, "TRUE", lambda value: True),
                "true",
            )

    def test_predictive_backup_preserves_hand_edited_switch(self):
        validate = self.backup_import._validate_portable_preference
        for saved, expected in (("ON", "true"), ("0", "false")):
            with self.subTest(saved=saved):
                self.assertEqual(validate("SKIP_PREDICTIVE", saved, None), expected)
        with self.assertRaises(self.backup_import.BackupImportError):
            validate("SKIP_PREDICTIVE", "sometimes", None)

    def test_transceiver_ranges_match_the_ui(self):
        ranges = self.backup_import._PORTABLE_INTEGER_RANGES
        self.assertEqual(ranges["TRANSCEIVER_FW_MAX_PARALLEL"], (1, 1000))
        self.assertEqual(ranges["TRANSCEIVER_FW_MIN_INTERVAL"], (0, 604800))
        self.assertEqual(ranges["TRANSCEIVER_FW_SSH_TIMEOUT"], (1, 86400))

    def test_unknown_model_policy_enum(self):
        def validate(key, value):
            return self.backup_import._validate_portable_preference(
                key, value, lambda cron: True)

        self.assertEqual(
            validate("TRANSCEIVER_FW_UNKNOWN_MODEL_POLICY", "RUN"), "run")
        with self.assertRaises(Exception):
            validate("TRANSCEIVER_FW_UNKNOWN_MODEL_POLICY", "collect")


if __name__ == "__main__":
    unittest.main()
