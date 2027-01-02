"""Regression for Matt's inetsw2: FAN3/1 absent despite a positive sensor RPM."""
import contextlib
import csv
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_alerts
import generate_hardware_html as hardware
from hardware_fans import evaluate_fan_health, FAN_START, FAN_END, FAN_SOURCE
from test_hardware_power_status import SENSORS, section

REPORTED_FANS = '''Name    Fan State  Current Speed (RPM)  Max Speed  Min Speed  Fan Direction
-------- --------- -------------------- ---------- ---------- -------------
FAN1/1   ok        10540                22000      2200       F2B
FAN2/1   ok        10982                22000      2200       F2B
FAN3/1   absent    N/A                  N/A        N/A        N/A
FAN4/1   ok        10374                22000      2200       F2B
PSU1/FAN ok        8112                 16000      2500       F2B
PSU2/FAN ok        8120                 16000      2500       F2B
'''
HEALTHY_FANS = REPORTED_FANS.replace('absent    N/A                  N/A        N/A        N/A',
                                     'ok        10320                22000      2200       F2B')
POWER_OK = section('PSU1 psu ok\nPSU2 psu ok')
PHANTOM_RPM = 'Chassis Fan Drawer-3: 10320 RPM\n'


def fan_section(table, status='OK', closed=True):
    return f'{FAN_START}\n{FAN_SOURCE}{status}\n{table}\n' + (FAN_END if closed else '') + '\n'


class FanStateTests(unittest.TestCase):
    def test_reported_absent_fan_overrides_positive_sensor_rpm(self):
        result = evaluate_fan_health(fan_section(REPORTED_FANS) + PHANTOM_RPM)
        self.assertEqual(result['grade'], 'CRITICAL')
        self.assertTrue(result['complete'])
        self.assertEqual(result['summary'], 'FAN3/1: absent')
        self.assertEqual(len(result['fans']), 6)
        fan = next(f for f in result['fans'] if f['name'] == 'FAN3/1')
        self.assertEqual(fan['grade'], 'CRITICAL')
        self.assertIsNone(fan['rpm'])

    def test_parent_environment_state_also_overrides_sensor_rpm(self):
        result = evaluate_fan_health(section('FAN3/1 fan absent') + PHANTOM_RPM)
        self.assertEqual(result['grade'], 'CRITICAL')
        self.assertIsNone(result['fans'][0]['rpm'])

    def test_parent_state_uses_unambiguous_current_sensor_aliases(self):
        raw = section('FAN3/1 fan ok\nPSU1/FAN fan ok') + PHANTOM_RPM + 'PSU-1(L) Fan 1: 8112 RPM\n'
        result = evaluate_fan_health(raw)
        self.assertEqual(result['grade'], 'EXCELLENT')
        self.assertEqual([f['rpm'] for f in result['fans']], [10320, 8112])

    def test_healthy_then_stopped_slow_or_out_of_platform_limits(self):
        self.assertEqual(evaluate_fan_health(fan_section(HEALTHY_FANS))['grade'], 'EXCELLENT')
        for rpm, grade in (('0', 'CRITICAL'), ('2000', 'CRITICAL'), ('3000', 'CRITICAL'), ('30000', 'WARNING')):
            with self.subTest(rpm=rpm):
                result = evaluate_fan_health(fan_section(HEALTHY_FANS.replace('10320', rpm)))
                self.assertEqual(result['grade'], grade)
                self.assertIn('FAN3/1:', result['summary'])

    def test_a_fan_outside_its_limits_is_a_warning_and_one_that_hardly_turns_is_critical(self):
        # NVIDIA calls "speed out of range" a warning. It was "Fan stopped", and a message at once
        for fans, grade in (('low 1500', 'WARNING'), ('ok 1500', 'WARNING'), ('ok 1600', 'EXCELLENT'), ('high 30000', 'WARNING'), ('ok 30000', 'WARNING'),
                            ('low 1000', 'CRITICAL'), ('ok 1000', 'CRITICAL'), ('low 0', 'CRITICAL'), ('ok 0', 'CRITICAL'), ('bad 9000', 'CRITICAL'),
                            ('low N/A', 'CRITICAL'), ('high N/A', 'WARNING')):
            # All of them alike: the speed of the others says nothing
            result = evaluate_fan_health(fan_section(''.join(f'FAN{number}/1 {fans} 22000 2200 F2B\n' for number in range(1, 5))))
            self.assertEqual(result['grade'], grade, fans)

    def test_a_fan_that_the_switch_calls_ok_a_little_outside_its_limits_is_fine(self):
        # Readings of an SN2700: a supply fan under its minimum, a chassis fan
        # over its maximum. smond allows 15 or 30 %.
        raw = fan_section('''FAN1/1   ok 21459 21000 6300 F2B
FAN1/2   ok 18100 18000 5400 F2B
FAN2/1   ok 21013 21000 6300 F2B
FAN2/2   ok 18100 18000 5400 F2B
PSU1/FAN ok 1830  20000 2000 F2B
PSU2/FAN ok 1800  20000 2000 F2B''')
        result = evaluate_fan_health(raw)
        self.assertEqual((result['grade'], result['complete'], result['summary']), ('EXCELLENT', True, 'Fans OK'))
        for state in ('low', 'high'):
            result = evaluate_fan_health(raw.replace('PSU2/FAN ok 1800 ', f'PSU2/FAN {state} 1800 '))
            self.assertEqual((result['grade'], result['complete'], result['summary']),
                             ('WARNING', True, f'PSU2/FAN: 1800 RPM (state: {state})'))

    def test_the_fan_table_of_the_first_releases(self):
        # "Fan Name" until 5.3, beside a table that has names only until 5.5: no fan could be read.
        names = '          operational  applied\n--------  -----------  -------\n[fan]     Fan1\n[fan]     Fan2\n[led]     System\n[led]     Fan\n[psu]     PSU1'
        table = '''Fan Name  Limit variance  Max Speed  Min Speed  Current Speed (RPM)  Fan State
--------  --------------  ---------  ---------  -------------------  ---------
Fan1                      29000      2500       9100                 ok
Fan2                      29000      2500       8300                 ok'''
        result = evaluate_fan_health(section(names) + fan_section(table))
        self.assertEqual((result['grade'], result['complete'], [f['name'] for f in result['fans']]), ('EXCELLENT', True, ['FAN1', 'FAN2']))
        result = evaluate_fan_health(section(names) + fan_section(table.replace('8300                 ok', '0                    bad')))
        self.assertEqual((result['grade'], result['summary']), ('CRITICAL', 'FAN2: bad'))

    def test_the_tables_of_cumulus_linux_before_5_9(self):
        # Other columns in another order, one of them empty until 5.5, and other
        # names. "15" was read as the speed and "F2B" as the state.
        environment = '''[TYPE] Name         State
------------------  -----
[FAN] FAN1          ok   
[FAN] FAN2          ok   
[FAN] PSU1FAN1      ok   
[FAN] PSU2FAN1      ok   
[LED] FAN           ok   
[LED] POWER         ok   
[LED] SYSTEM        ok   
[PSU] PSU1          ok   
[PSU] PSU2          ok   
[SENSOR] PSU1TEMP1  ok   '''
        to_5_8 = '''Name      Fan Direction  Limit variance  Max Speed  Min Speed  Current Speed (RPM)  Fan State
--------  -------------  --------------  ---------  ---------  -------------------  ---------
Fan1      F2B            15              29000      2500       6000                 ok       
Fan2      F2B            15              29000      2500       6100                 ok       
PSU1Fan1  F2B            15              29000      2500       6000                 ok       
PSU2Fan1  F2B            15              29000      2500       6000                 ok'''
        to_5_5 = '''Name      Limit variance  Max Speed  Min Speed  Current Speed (RPM)  Fan State
--------  --------------  ---------  ---------  -------------------  ---------
Fan1                      29000      2500       6000                 ok       
Fan2                      29000      2500       6100                 ok       
PSU1Fan1                  29000      2500       6000                 ok       
PSU2Fan1                  29000      2500       6000                 ok'''
        for table in (to_5_8, to_5_5):
            for general in (section(environment), ''):
                result = evaluate_fan_health(general + fan_section(table))
                self.assertEqual((result['grade'], result['complete']), ('EXCELLENT', True), result['summary'])
                self.assertEqual([(f['name'], f['rpm'], f['min_rpm'], f['max_rpm'], f['type']) for f in result['fans']],
                                 [('FAN1', 6000, 2500, 29000, 'system'), ('FAN2', 6100, 2500, 29000, 'system'),
                                  ('PSU1FAN1', 6000, 2500, 29000, 'psu'), ('PSU2FAN1', 6000, 2500, 29000, 'psu')])
            bad = evaluate_fan_health(section(environment) + fan_section(table.replace('6100                 ok', '6100                 bad')))
            self.assertEqual((bad['grade'], bad['summary']), ('CRITICAL', 'FAN2: bad'))
        absent = section(environment.replace('PSU2FAN1      ok', 'PSU2FAN1      absent').replace('PSU2          ok', 'PSU2          absent')
                         + '\npolicy ps_r_policy ok : Good PSUs - 1 :: Required PSUs - 1')
        result = evaluate_fan_health(absent)
        self.assertEqual((result['grade'], [f['optional'] for f in result['fans']]), ('EXCELLENT', [False, False, False, True]))

    def test_platform_limits_prevent_generic_rpm_false_alarm(self):
        raw = fan_section('FAN1/1 ok 2500 22000 2200 F2B\nFAN2/1 ok 2500 22000 2200 F2B')
        result = evaluate_fan_health(raw, {'fan_rpm_critical': 3000, 'fan_rpm_warning': 4000})
        self.assertEqual(result['grade'], 'EXCELLENT')

    def test_the_no_data_placeholder_of_a_fanless_platform_is_not_a_fan(self):
        # A virtual switch answers the fan table with these two words.
        result = evaluate_fan_health(fan_section('No Data'))
        self.assertEqual(result['fans'], [])
        self.assertIsNone(result['grade'])
        self.assertEqual(result['collection_status'], 'unavailable')

    def test_partial_unrecognized_and_malformed_data_cannot_look_healthy(self):
        cases = [fan_section(HEALTHY_FANS, status='ERROR'), fan_section(HEALTHY_FANS, closed=False),
                 fan_section(''), fan_section('FAN1/1 mystery 9000 22000 2200 F2B'),
                 fan_section('FAN1/1 ok N/A 22000 2200 F2B'), fan_section('FAN1/1 ok'),
                 fan_section(HEALTHY_FANS + 'FAN1/1 ok 10540 22000 2200 F2B'),
                 fan_section(HEALTHY_FANS + FAN_SOURCE + 'ERROR')]
        for raw in cases:
            with self.subTest(raw=raw):
                result = evaluate_fan_health(raw + PHANTOM_RPM)
                self.assertIsNone(result['grade'])
                self.assertFalse(result['complete'])

    def test_failure_survives_timeout_or_conflicting_parent_state(self):
        raw = fan_section(REPORTED_FANS, status='ERROR', closed=False)
        self.assertEqual(evaluate_fan_health(raw)['grade'], 'CRITICAL')
        raw = section('FAN3/1 fan absent') + fan_section(HEALTHY_FANS)
        result = evaluate_fan_health(raw)
        self.assertEqual(result['grade'], 'CRITICAL')
        self.assertFalse(result['complete'])
        for state in ('absent', 'bad'):
            result = evaluate_fan_health(fan_section(f'FAN3/1 {state}', status='ERROR', closed=False))
            self.assertEqual(result['grade'], 'CRITICAL')
            self.assertFalse(result['complete'])

    def test_optional_absent_psu_fan_needs_confirmed_optional_psu(self):
        fans = fan_section('FAN1/1 ok 9000 22000 2200 F2B\nPSU2/FAN absent N/A N/A N/A N/A')
        self.assertEqual(evaluate_fan_health(fans)['grade'], 'CRITICAL')
        power = section('PSU1 psu ok\nPSU2 psu absent\npolicy ps_r_policy ok : Good PSUs - 1 :: Required PSUs - 1')
        result = evaluate_fan_health(power + fans)
        self.assertEqual(result['grade'], 'EXCELLENT')
        self.assertTrue(result['fans'][1]['optional'])

    def test_a_scan_in_which_nvue_gives_no_answer(self):
        """The speeds of `sensors` are all there is, and healthy fans turn as slowly as NVIDIA lets them."""
        limits = {'fan_rpm_critical': 3000, 'fan_rpm_warning': 4000}
        silent = section('', status='ERROR') + fan_section('', status='ERROR')
        for name, speeds in (('SN4600C', 'Chassis Fan Drawer-1 Tach 1:  3100 RPM\nChassis Fan Drawer-2 Tach 1:  3100 RPM\n'),
                             ('SN2700', 'mlxsw-i2c-2-48\nAdapter: i2c-1-mux (chan_id 1)\n' + ''.join(f'fan{number}:  {rpm} RPM\n' for number, rpm in enumerate((6300, 5400) * 4, 1))
                              + 'dps460-i2c-10-59\nAdapter: i2c-1-mux (chan_id 9)\nfan1:  1830 RPM\n\ndps460-i2c-10-58\nAdapter: i2c-1-mux (chan_id 9)\nfan1:  1830 RPM\n')):
            with self.subTest(name):
                result = evaluate_fan_health(silent + speeds, limits)
                self.assertEqual((result['grade'], result['issues'], result['summary']), (None, [], 'Fan status incomplete or unavailable'))
        # One that stands still, or that is much slower than the others like it, is a fault all the same
        for speeds, said in (('Chassis Fan Drawer-1:  0 RPM\nChassis Fan Drawer-2:  5400 RPM\n', 'Chassis Fan Drawer-1: 0 RPM'), ('fan1:  5400 RPM\ndps460-i2c-10-59\nfan1:  0 RPM\n', 'fan1 of dps460-i2c-10-59: 0 RPM'), ('Chassis Fan Drawer-1:  2000 RPM\nChassis Fan Drawer-2:  6400 RPM\nChassis Fan Drawer-3:  6400 RPM\n', 'Chassis Fan Drawer-1: 2000 RPM')):
            result = evaluate_fan_health(silent + speeds, limits)
            self.assertEqual((result['grade'], result['summary']), ('CRITICAL', said + ' (state: not reported)'))
        # Limits that somebody typed are for these very switches, as where nvued is off for good
        slow = silent + 'Chassis Fan Drawer-1 Tach 1:  1500 RPM\nChassis Fan Drawer-2 Tach 1:  1500 RPM\n'
        self.assertEqual([evaluate_fan_health(slow, {'fan_rpm_critical': critical, 'fan_rpm_warning': 4000})['grade'] for critical in (3000, 2000, 1000)], [None, 'CRITICAL', 'WARNING'])

    def test_a_supply_that_is_gone_is_told_at_once(self):
        """As every release prints it: no row calls the bay optional, and a supply that was pulled looks like one that never was."""
        fans = fan_section('FAN1/1 ok 9000 22000 2200 F2B\nPSU1/FAN ok 9000 22000 2200 F2B\nPSU2/FAN absent N/A N/A N/A N/A')
        bays = 'FAN1/1 fan ok\nPSU1 psu ok\nPSU1/FAN fan ok\nPSU2 psu absent\nPSU2/FAN fan absent\nSYSTEM led amber'
        # Pulled, without mains, and on 5.0 to 5.5, which have a table of fans and no supply in the other one. 5.9 leaves the limits of an absent fan empty
        for content in (section(bays) + fans, section(bays.replace('PSU2 psu absent', 'PSU2 psu bad')) + fans, section('FAN1 fan ok') + fans,
                        section(bays) + fans.replace('absent N/A N/A N/A N/A', 'absent     0                            None')):
            result = evaluate_fan_health(content)
            self.assertEqual((result['grade'], result['summary']), ('CRITICAL', 'PSU2/FAN: absent'))
        # The fan of a supply that is there, and a fan of the switch itself
        for name, other in (('PSU1/FAN', bays), ('FAN1/1', bays)):
            broken = evaluate_fan_health(section(other.replace(f'{name} fan ok', f'{name} fan absent')) + fans.replace(f'{name} ok 9000 22000 2200 F2B', f'{name} absent N/A N/A N/A N/A'))
            self.assertEqual((broken['grade'], broken['summary']), ('CRITICAL', f'{name}: absent; PSU2/FAN: absent'))

    def test_legacy_and_virtual_current_rpms_still_work(self):
        self.assertEqual(evaluate_fan_health(PHANTOM_RPM)['grade'], 'EXCELLENT')
        raw = 'PLATFORM_VIRT: kvm\n' + fan_section('', status='UNAVAILABLE') + PHANTOM_RPM
        self.assertEqual(evaluate_fan_health(raw)['grade'], 'EXCELLENT')
        self.assertIsNone(evaluate_fan_health(raw.replace('kvm', 'none'))['grade'])


class FanPipelineTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        previous = Path.cwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, previous)
        self.raw = self.root / 'monitor-results/hardware-data/inetsw2_hardware.txt'
        self.raw.parent.mkdir(parents=True)
        (self.root / 'notifications.yaml').write_text('notifications:\n  enabled: true\n  slack:\n    enabled: true\nfrequency:\n  min_interval_minutes: 0\n  retry_interval_minutes: 0\n')
        (self.root / 'devices.yaml').write_text('devices: {}\n')

    def test_current_fan_state_overrides_history_in_all_report_outputs(self):
        self.raw.write_text(SENSORS + POWER_OK + fan_section(REPORTED_FANS) + PHANTOM_RPM)
        history = {'fans': {'Chassis Fan Drawer-3': 10320}}
        self.assertEqual(hardware.calculate_device_health_grade('inetsw2', history), 'CRITICAL')
        with mock.patch.object(hardware, 'read_asset_snapshot', return_value=({}, 0, False)), \
                mock.patch.object(hardware, 'read_collection_outcomes', return_value=None), \
                mock.patch.object(hardware, 'fresh_history_entry', return_value=history), \
                mock.patch.object(hardware, 'is_current_collection', return_value=True), \
                contextlib.redirect_stdout(io.StringIO()):
            hardware.generate_hardware_html()
        results = self.root / 'monitor-results'
        page = (results / 'hardware-analysis.html').read_text()
        details = json.loads(re.search(r'window.HW_DETAILS = (.*?);</script>', page)[1])['inetsw2']
        self.assertEqual(details['health'], 'CRITICAL')
        self.assertEqual(details['fan_health']['summary'], 'FAN3/1: absent')
        self.assertNotIn('Chassis Fan Drawer-3', [f['name'] for f in details['fans']])
        summary = json.loads((results / 'summary/hardware-summary.json').read_text())
        self.assertEqual(summary['critical'], 1)
        exported = json.loads((results / 'export/hardware.json').read_text())['rows'][0]
        self.assertEqual(exported['fan_status'], 'CRITICAL')
        self.assertIn('FAN3/1=absent', exported['fan_states'])
        rows = list(csv.DictReader(io.StringIO((results / 'export/hardware.csv').read_text())))
        self.assertEqual(rows[0]['fan_status_detail'], 'FAN3/1: absent')
        recorded = json.loads((results / 'hardware_history.json').read_text())
        self.assertEqual(recorded['hardware_history']['inetsw2'][-1]['overall_grade'], 'CRITICAL')
        self.assertEqual([summary['critical_devices'], summary['warning_devices']], [['inetsw2'], []])

    def test_history_rpm_cannot_hide_current_stopped_or_missing_sensors(self):
        history = {'fans': {'Chassis Fan Drawer-3': 10320}}
        self.raw.write_text(SENSORS.replace('8000 RPM', '0 RPM').replace('8100 RPM', '0 RPM') + POWER_OK)
        self.assertEqual(hardware.calculate_device_health_grade('inetsw2', history), 'CRITICAL')
        self.raw.write_text(re.sub(r'^.*RPM\n', '', SENSORS, flags=re.M) + POWER_OK)
        self.assertEqual(hardware.calculate_device_health_grade('inetsw2', history), 'UNKNOWN')

    def test_fault_deduplicates_and_requires_observed_recovery(self):
        checker = check_alerts.NFAAlerts(self.root)
        with mock.patch.object(checker, 'send_notification', return_value=True) as send:
            self.raw.write_text(fan_section(HEALTHY_FANS))
            checker.check_hardware_alerts('inetsw2')
            send.assert_not_called()
            for _ in range(2):
                self.raw.write_text(fan_section(REPORTED_FANS) + PHANTOM_RPM)
                checker.check_hardware_alerts('inetsw2')
            self.assertEqual(send.call_count, 1)
            self.assertIn('FAN3/1: absent', send.call_args.args[1])
            self.assertEqual(send.call_args.args[2], 'CRITICAL')
            for raw in [fan_section('', status='ERROR') + PHANTOM_RPM,
                        fan_section(HEALTHY_FANS, status='ERROR'),
                        fan_section(re.sub(r'^FAN3/1.*\n', '', HEALTHY_FANS, flags=re.M))]:
                self.raw.write_text(raw)
                checker.check_hardware_alerts('inetsw2')
            self.assertEqual(send.call_count, 1)
            self.raw.write_text(fan_section(HEALTHY_FANS))
            checker.check_hardware_alerts('inetsw2')
            self.assertEqual(send.call_count, 2)
            self.assertEqual(send.call_args.args[2], 'RECOVERED')
            self.assertEqual(checker.get_alert_state('inetsw2', 'fan_speed'), 'OK')

    def test_a_fan_that_stops_again_and_again(self):
        """Within an hour it is the same fault, told once: with the settings NFA is shipped with that were 48 messages a day."""
        for story, told in (
                (((0, 0), (10, 6000), (20, 0), (30, 10320), (40, 0), (50, 10320), (90, 10320), (101, 10320)), ['CRITICAL', 'RECOVERED']),
                # From then on slow now and then, which does not go out at once: the end does not wait for that
                (((0, 0), (10, 6000), (20, 0), *((minute, 10320 if minute % 20 else 6000) for minute in range(30, 120, 10))), ['CRITICAL', 'RECOVERED']),
                # Only slow for an hour, and then it stands still: that is another one
                (((0, 0), (10, 6000), (80, 6000), (90, 0), (100, 10320)), ['CRITICAL', 'CRITICAL', 'RECOVERED'])):
            with self.subTest(story):
                checker = check_alerts.NFAAlerts(self.root)
                checker.config['alert_strategy'] = {'always_immediate': ['fan_critical_failure']}
                checker.config['frequency'] = {'min_interval_minutes': 5}
                begin = time.time()
                with mock.patch.object(checker, 'send_notification', return_value=True) as send:
                    for minute, rpm in story:
                        self.raw.write_text(fan_section(HEALTHY_FANS.replace('10320', str(rpm))))
                        with mock.patch('time.time', return_value=begin + 60 * minute):
                            checker.check_always_immediate_alerts(['inetsw2'])
                    self.assertEqual([c.args[2] for c in send.call_args_list], told)
                for path in checker.state_dir.iterdir():
                    path.unlink()

    def test_a_second_fan_beside_one_that_stands_still(self):
        """With the settings NFA is shipped with a slow fan counted as told beside a dead one. When it stopped as well nobody
        heard of it, and each time that it was slow the dead one was told again: 100 messages in three days."""
        dead, slow, well = 0, 6000, 10374
        both = 'CRITICAL:[["fan","FAN3/1"],["fan","FAN4/1"]]'
        for title, speeds, told, before in (
                ("slow, then it stops", [well, slow, slow, slow, dead, dead], [(0, "FAN3/1"), (4, "FAN4/1")], None),
                ("slow in every second scan", [slow, well] * 72, [(0, "FAN3/1")], None),
                ("slow for an hour, well for an hour", ([slow] * 6 + [well] * 6) * 12, [(0, "FAN3/1")], None),
                # What 0.1.85 has left: both of them, and no word which one was only slow. The dead one is told once more
                ("slow at the update, then it stops", [slow, slow, dead, dead], [(0, "FAN3/1"), (3, "FAN4/1")], both)):
            with self.subTest(title):
                checker = check_alerts.NFAAlerts(self.root)
                checker.config['alert_strategy'] = {'always_immediate': ['fan_critical_failure']}
                checker.config['frequency'] = {'min_interval_minutes': 30}
                if before:
                    checker.set_alert_state('inetsw2', 'fan_speed', before)
                begin, sent = time.time(), []
                for scan, speed in enumerate(speeds):
                    self.raw.write_text(fan_section(HEALTHY_FANS.replace('10320', '0').replace('10374', str(speed))))
                    with mock.patch('time.time', return_value=begin + 600 * scan), mock.patch.object(
                            checker, 'send_notification', side_effect=lambda _title, text, *_args: sent.append((scan, text)) or True):
                        checker.check_always_immediate_alerts(['inetsw2'])
                self.assertEqual([scan for scan, _text in sent], [scan for scan, _fan in told], sent)
                for (_scan, fan), (_when, text) in zip(told, sent):
                    self.assertIn(fan, text)
                for path in checker.state_dir.iterdir():
                    path.unlink()

    def test_alert_delivery_retries_and_stale_data_cannot_notify(self):
        checker = check_alerts.NFAAlerts(self.root)
        self.raw.write_text(fan_section(REPORTED_FANS))
        with mock.patch.object(checker, 'send_notification', return_value=False) as send:
            checker.check_hardware_alerts('inetsw2')
            checker.check_hardware_alerts('inetsw2')
            self.assertEqual(send.call_count, 2)
            self.assertEqual(checker.get_alert_state('inetsw2', 'fan_speed'), 'UNKNOWN')
            checker.run_manifest = {'pipeline_complete': True, 'pipeline_started_at': time.time() + 60,
                                    'completed_at': '2030-01-01T00:00:00+00:00'}
            with contextlib.redirect_stdout(io.StringIO()):
                checker.check_hardware_alerts('inetsw2')
            self.assertEqual(send.call_count, 2)
            self.assertTrue(checker.had_error)


class FanCollectorTests(unittest.TestCase):
    def test_detailed_fan_command_is_bounded_and_records_collection_failure(self):
        source = (Path(__file__).parent / 'monitor.sh').read_text()
        start = source.index('        echo "' + FAN_START + '"')
        block = source[start:source.index('        echo "HARDWARE_HEALTH:"', start)]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            nv = root / 'nv'
            nv.write_text('#!/bin/sh\nprintf "FAN3/1 absent N/A N/A N/A N/A\\n"\nexit "${NV_RC:-0}"\n')
            nv.chmod(0o755)
            helper = '_nfa_run_bounded() { printf "%s\\n" "$*" > "$CALLS"; "$@"; }\n'
            for rc, status in [(0, 'OK'), (1, 'ERROR'), (124, 'ERROR')]:
                result = subprocess.run(['/bin/sh'], input=helper + block, text=True, capture_output=True,
                                        env={'PATH': str(root), 'CALLS': str(root / 'calls'), 'NV_RC': str(rc)}, timeout=5)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual((root / 'calls').read_text().strip(), 'nv show platform environment fan')
                self.assertIn(FAN_SOURCE + status, result.stdout)
                self.assertEqual(evaluate_fan_health(result.stdout)['grade'], 'CRITICAL')
            nv.unlink()
            result = subprocess.run(['/bin/sh'], input=helper + block, text=True, capture_output=True,
                                    env={'PATH': str(root)}, timeout=5)
            self.assertIn(FAN_SOURCE + 'UNAVAILABLE', result.stdout)
            self.assertIsNone(evaluate_fan_health(result.stdout)['grade'])
