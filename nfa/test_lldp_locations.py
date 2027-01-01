"""Location enrichment must agree across the table and both CSV downloads."""
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from test_export_artifacts import (
    GOLDEN_INI, GOLDEN_ALIASES, WIRING_REPORT, _csv_rows,
)
import test_export_artifacts as export_tests
import device_locations
import lldp_export
from lldp_report import parse_lldp_report


LOCATIONS = {"format": "nfa-locations-v1", "locations": [
    {"hostname": " LEAF-01 ", "rack": "C1", "unit": "6-7"},
    {"hostname": "spine-01", "rack": "C2", "unit": "12-13"},
    {"hostname": "spine-02", "rack": "C3", "unit": "18"},
]}
P2P = {"connections": [{
    "source_name": "leaf-01", "source_port": "swp1", "source_rack": "C1", "source_ru": "6-7",
    "dest_name": "spine-01", "dest_port": "swp10", "dest_rack": "C2", "dest_ru": "12-13",
    "sheet_name": "Cabling", "row_number": 8, "seq": "20",
}]}


def location_values(row):
    return [row[index] for index in (1, 2, 6, 7, 10, 11)]


class LocationExportTests(unittest.TestCase):
    def setUp(self):
        self.report = parse_lldp_report(GOLDEN_INI)

    def rows(self, **kwargs):
        return _csv_rows(lldp_export.build_csv(self.report, **kwargs))

    def test_wrong_neighbor_has_its_own_location(self):
        rows = self.rows(location_design=LOCATIONS)
        mismatch = next(row for row in rows[1:] if row[3] == 'swp6')
        self.assertEqual(location_values(mismatch), ['C1', '6-7', 'C2', '12-13', 'C3', '18'])
        missing = next(row for row in rows[1:] if row[3] == 'swp4')
        self.assertEqual(location_values(missing), ['C1', '6-7', 'C2', '12-13', '', ''])

    def test_p2p_and_simple_mapping_produce_same_location_columns(self):
        simple = self.rows(location_design=LOCATIONS)
        combined = self.rows(p2p_design=P2P, location_design=LOCATIONS)
        self.assertEqual([location_values(r) for r in simple], [location_values(r) for r in combined])
        self.assertEqual(next(r for r in combined[1:] if r[3] == 'swp1')[15:18], ['Cabling', '8', '20'])
        self.assertEqual(location_values(next(r for r in self.rows(p2p_design=P2P)[1:] if r[3] == 'swp1')),
                         ['C1', '6-7', 'C2', '12-13', 'C2', '12-13'])

    def test_preserved_grouped_backup_keeps_rack_and_sheet_cells(self):
        grouped = {'connections_by_type': {'EW': P2P['connections']}}
        self.assertEqual(self.rows(p2p_design=grouped), self.rows(p2p_design=P2P))
        self.assertNotIn('connections', grouped)

    def test_display_aliases_never_change_location_join(self):
        raw = self.rows(location_design=LOCATIONS)
        aliased = self.rows(location_design=LOCATIONS, aliases=GOLDEN_ALIASES)
        self.assertNotEqual(raw[1][0], aliased[1][0])
        self.assertEqual([location_values(r) for r in raw], [location_values(r) for r in aliased])

    def test_dns_root_dot_preserves_the_display_alias_and_the_device_location(self):
        rows = self.rows(location_design=LOCATIONS, aliases={'devices': {'LEAF-01.': 'ALIAS'}})
        self.assertEqual(rows[1][0:3], ['ALIAS', 'C1', '6-7'])

    def test_conflicts_do_not_choose_an_arbitrary_location(self):
        conflicting = {"locations": [{"hostname": "leaf-01", "rack": "X1", "unit": "9"}]}
        rows = self.rows(p2p_design=P2P, location_design=conflicting)
        self.assertTrue(all(r[1:3] == ['', ''] for r in rows[1:]))
        resolved = device_locations.resolve_locations(P2P, conflicting)
        self.assertEqual(resolved['conflicts'][0]['hostname'], 'leaf-01')

    def test_invalid_optional_json_does_not_break_report(self):
        for malformed in ([], ['invalid'], 'invalid', {'locations': None}):
            with self.subTest(malformed=malformed):
                self.assertEqual(self.rows(location_design=malformed), self.rows())

    def test_dns_root_dot_is_ignored_without_merging_domains(self):
        simple = device_locations.validate_design({
            "format": device_locations.FORMAT,
            "locations": [{"hostname": "LEAF-01.", "rack": "R2", "unit": "9"}],
        })
        self.assertEqual(self.rows(location_design=simple)[1][1:3], ['R2', '9'])
        self.assertEqual(self.rows(p2p_design=P2P, location_design=simple)[1][1:3], ['', ''])
        a = {"hostname": "gpu-01.lab", "rack": "R1", "unit": "1"}
        b = {"hostname": "GPU-01.LAB.", "rack": "R2", "unit": "1"}
        with self.assertRaisesRegex(ValueError, 'conflicting locations'):
            device_locations.validate_design(dict(simple, locations=[a, b]))
        b['hostname'] = 'gpu-01.other.'
        resolved = device_locations.resolve_locations(None, dict(locations=[a,b]))
        self.assertEqual(sorted(resolved['locations']), ['gpu-01.lab','gpu-01.other'])

    def test_a_port_that_the_switch_has_shut_says_so_in_the_file(self):
        """The page and the maps said it. Whoever got the file changed the cable."""
        with tempfile.TemporaryDirectory() as folder:
            neighbors = Path(folder) / 'lldp_neighbors.json'
            neighbors.write_text(json.dumps({'ports': {'LEAF-01.': {
                'swp3': {'shut_by': 'BPDU guard'}, 'swp4': {'shut_by': 'link flap protection'},
                'swp2': {'shut_by': 'BPDU guard'}, 'swp5': {}}, 'leaf-02': {'swp4': {'shut_by': 'MLAG'}}}}))
            with mock.patch.object(lldp_export, 'NEIGHBORS_FILE', neighbors):
                health = {row[3]: row[14] for row in self.rows()[1:]}
                self.assertEqual((health['swp3'], health['swp4']), ('Local Port is DOWN, shut by the switch: BPDU guard',
                                                                    'Local Port is DOWN, shut by the switch: link flap protection'))
                self.assertEqual(health['swp2'], 'No LLDP Response Received')      # up again since that scan
                if shutil.which('node'):
                    self.test_browser_csv_bytes_match_headless_for_each_source_and_alias_mode()
                # A program that reads the export still finds the words it knew
                payload = lldp_export.build_payload(self.report)
                self.assertEqual({row['connection_health'] for row in payload['rows'] if row['port_status'] == 'DOWN'}, {'Local Port is DOWN'})
            neighbors.write_text('{"ports": []}')
            with mock.patch.object(lldp_export, 'NEIGHBORS_FILE', neighbors):
                self.assertEqual({row[3]: row[14] for row in self.rows()[1:]}['swp3'], 'Local Port is DOWN')

    @unittest.skipUnless(shutil.which('node'), 'Node.js required for browser parity')
    def test_browser_csv_bytes_match_headless_for_each_source_and_alias_mode(self):
        functions = WIRING_REPORT[WIRING_REPORT.index("function connectionLocationValues(connection)"):]
        for design in (None, P2P):
            for aliases in (None, GOLDEN_ALIASES):
                with self.subTest(p2p=bool(design), aliases=bool(aliases)):
                    records = []
                    for row, status, health in lldp_export.classified_rows(self.report):
                        records.append(dict(localDevice=row.local_device, localPort=row.local_port,
                            portStatus=row.port_status, expectedDevice=row.expected_device,
                            expectedPort=row.expected_port, actualDevice=row.actual_device,
                            actualPort=row.actual_port, renderedStatus=status, renderedHealth=health))
                    script = '''
const input = JSON.parse(require('fs').readFileSync(0,'utf8'));
const deviceLocations = input.locations, shutPorts = input.shut;
const deviceAliasLc = input.aliases.devices, portAliasLc = input.aliases.interfaces;
const displayValue = v => v == null || ['', 'none', 'n/a'].includes(String(v).trim().toLowerCase()) ? 'N/A' : String(v).trim();
const aliasedLabel = (v, m) => m[displayValue(v).toLowerCase()] || displayValue(v);
const determineLLDPStatus = c => ({status:c.renderedStatus,health:c.renderedHealth});
const activeP2pDesignFor = c => c.localPort === 'swp1' ? input.design : null;
''' + functions + '\nprocess.stdout.write(buildLLDPCSV(input.records));'
                    result = subprocess.run(['node', '-e', script], input=json.dumps({
                        'locations': device_locations.resolve_locations(design, LOCATIONS)['locations'],
                        'shut': device_locations.shut_ports(lldp_export.NEIGHBORS_FILE),
                        'aliases': lldp_export.alias_maps(aliases), 'records': records,
                        'design': design['connections'][0] if design else None,
                    }).encode(), capture_output=True, check=True)
                    self.assertEqual(result.stdout.decode(), lldp_export.build_csv(
                        self.report, p2p_design=design, aliases=aliases, location_design=LOCATIONS))


class LocationCgiTests(unittest.TestCase):
    setUp = export_tests.LLDPExportCgiTests.setUp
    _get = export_tests.LLDPExportCgiTests._get

    def test_installed_export_reads_published_location_mapping(self):
        directory = self.web / 'monitor-results'
        directory.mkdir()
        (directory / 'active-locations.json').write_text(json.dumps(LOCATIONS))
        # Use the existing CGI harness to exercise real configuration/path handling.
        _headers, output = self._get()
        self.assertIn(['C1', '6-7', 'C2', '12-13', 'C3', '18'],
                      [location_values(row) for row in _csv_rows(output)[1:]])

    def seed_selection(self, kind, data):
        directory = self.web.parent / 'ai' / 'inventory' / kind
        directory.mkdir(parents=True)
        version = '1793025608-12345678.json'
        (directory / 'active.json').write_text(json.dumps({'active': version}))
        (directory / version).write_text(json.dumps({'data': data}))

    def test_durable_inventory_selection_survives_report_tree_replacement(self):
        self.seed_selection('locations', LOCATIONS)
        self.seed_selection('p2p', P2P)
        # No public active files: a full monitoring run just replaced the tree.
        _headers, output = self._get()
        expected = lldp_export.build_csv(parse_lldp_report(GOLDEN_INI),
            p2p_design=P2P, location_design=LOCATIONS)
        self.assertEqual(output, expected)

    def test_durable_selection_wins_over_an_old_published_cache(self):
        self.seed_selection('locations', LOCATIONS)
        directory = self.web / 'monitor-results'
        directory.mkdir()
        (directory / 'active-locations.json').write_text(json.dumps({
            'locations': [{'hostname': 'leaf-01', 'rack': 'OLD', 'unit': '1'}]}))
        _headers, output = self._get()
        self.assertNotIn('OLD', output)
        self.assertIn(['C1', '6-7', 'C2', '12-13', 'C3', '18'],
                      [location_values(row) for row in _csv_rows(output)[1:]])


if __name__ == '__main__':
    unittest.main()
