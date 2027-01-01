"""PSU failure/redundancy regression from leaf04; no device or webhook I/O."""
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
import unittest
from unittest import mock

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import check_alerts
import test_alert_delivery_rules as rules  # noqa: E402
import generate_hardware_html as hardware
from hardware_environment import parse_platform_environment, parse_sensor_alarms, START, END, SOURCE


# Includes the wrapped redundancy line in the reported CLI output. Fan and
# temperature absence for PSU3/4 must not hide the parent supplies' bad state.
REPORTED = '''Name                               Type         State
---------------------------------  -----------  -------------------------------------------------------
Asic-Temp-Sensor                    temperature  ok
CPU-Package-Sensor                  temperature  ok
FAN1                               led          green
FAN1/1                             fan          ok
PMIC-1-PSU-13V5-RAIL-IN1            voltage      ok
POWER                              led          amber
PSU1                               psu          ok
PSU1-Temp-Sensor                    temperature  ok
PSU1/FAN                           fan          ok
PSU2                               psu          ok
PSU2-Temp-Sensor                    temperature  ok
PSU2/FAN                           fan          ok
PSU3                               psu          bad
PSU3-Temp-Sensor                    temperature  absent
PSU3/FAN                           fan          absent
PSU4                               psu          bad
PSU4-Temp-Sensor                    temperature  absent
PSU4/FAN                           fan          absent
PSU-1L-12V-RAIL-OUT                 voltage      ok
PSU-2L-12V-RAIL-OUT                 voltage      ok
SYSTEM                             led          amber
ps_r_policy_check                  ps_r_policy  bad : Good PSUs - 2 :: PSU
redundancy Required PSUs - 4
'''
HEALTHY = REPORTED.replace('bad', 'ok').replace('absent', 'ok').replace('amber', 'green').replace('Good PSUs - 2', 'Good PSUs - 4')
SENSORS = '''PLATFORM_VIRT: none
__NFA_HARDWARE_SOURCE_STATUS__:SENSORS:OK
HW_MGMT_CPU: 40.0
HW_MGMT_ASIC: 50.0
PSU-1L-220V Rail Pwr (in): 500 W
PSU-1L-12V Rail Pwr (out): 475 W
PSU-2L-220V Rail Pwr (in): 500 W
PSU-2L-12V Rail Pwr (out): 475 W
Chassis Fan Drawer-1 Tach 1: 8000 RPM
Chassis Fan Drawer-2 Tach 1: 8100 RPM
MEMORY_INFO:
__NFA_HARDWARE_SOURCE_STATUS__:MEMORY:OK
Mem: 8Gi 1Gi 7Gi 0B 0B 7Gi
CPU_INFO:
__NFA_HARDWARE_SOURCE_STATUS__:CPU_LOAD:OK
0.1 0.1 0.1 1/100 123
CPU_CORES: 8
'''


def section(table, status='OK', closed=True):
    return f'{START}\n{SOURCE}{status}\n{table}\n' + (END + '\n' if closed else '')


class PowerParsingTests(unittest.TestCase):
    def test_reported_fault_is_critical_despite_healthy_rails_and_fans(self):
        power = parse_platform_environment(SENSORS + section(REPORTED))
        self.assertEqual(power['grade'], 'CRITICAL')
        self.assertTrue(power['complete'])
        self.assertEqual([p['name'] for p in power['psus']], ['PSU1', 'PSU2', 'PSU3', 'PSU4'])
        self.assertEqual(power['redundancy'][0]['good_psus'], 2)
        self.assertEqual(power['redundancy'][0]['required_psus'], 4)
        self.assertIn('PSU3: bad', power['summary'])
        self.assertIn('PSU4: bad', power['summary'])
        self.assertIn('2 good / 4 required', power['summary'])

    def test_the_table_of_cumulus_linux_5_6_to_5_8(self):
        table = '[TYPE] Name         State\n------------------  -----\n[FAN] FAN1          ok\n[LED] POWER         ok\n' \
                '[LED] SYSTEM        ok\n[PSU] PSU1          ok\n[PSU] PSU2          ok\n[SENSOR] TEMP1      ok'
        result = parse_platform_environment(section(table))
        self.assertEqual((result['grade'], result['complete'], [p['name'] for p in result['psus']]),
                         ('EXCELLENT', True, ['PSU1', 'PSU2']))
        result = parse_platform_environment(section(table.replace('PSU2          ok', 'PSU2          bad')))
        self.assertEqual((result['grade'], result['summary']), ('CRITICAL', 'PSU2: bad'))
        # "bad" is every colour of the light but green up to 5.8: a warm sensor makes it amber
        light = parse_platform_environment(section('PSU1  ok\nPSU2  ok\nPsu  ok\nSystem  bad\nTemp2  high'))
        self.assertEqual((light['grade'], light['summary']), ('WARNING', 'SYSTEM LED: bad'))
        self.assertFalse(parse_platform_environment(section(table.replace('PSU2          ok', 'PSU2')))['complete'])

    def test_the_table_of_cumulus_linux_5_7_and_5_8_without_the_brackets(self):
        # By their program the name stands alone; "Psu2" is the LED of "PSU2".
        table = ('[TYPE] Name  State\n-----------  -----\nFan          ok\nFan1         ok\nPSU1         ok\nPsu1         ok\n'
                 'PSU1Temp1    ok\nPSU2         ok\nPsu2         ok\nSystem       ok\nTemp1        ok')
        result = parse_platform_environment(section(table))
        self.assertEqual((result['grade'], result['complete'], [p['name'] for p in result['psus']]), ('EXCELLENT', True, ['PSU1', 'PSU2']))
        self.assertTrue(parse_sensor_alarms(section(table))['complete'])
        result = parse_platform_environment(section(table.replace('PSU2         ok', 'PSU2         bad')))
        self.assertEqual((result['grade'], result['summary']), ('CRITICAL', 'PSU2: bad'))
        result = parse_sensor_alarms(section(table.replace('Temp1        ok', 'Temp1        high')))
        self.assertEqual((result['grade'], result['summary']), ('WARNING', 'TEMP1: high'))

    def test_the_led_that_took_the_place_of_its_supply(self):
        # SN2010 and SN2100 with 5.9 to 5.13: both are "PSU1", and one row is left.
        table = 'FAN1/1  fan  ok\nPSU1    led  green\nPSU2    led  green\nSYSTEM  led  green'
        result = parse_platform_environment(section(table))
        self.assertEqual((result['grade'], result['complete'], result['summary']), ('EXCELLENT', True, 'PSU status OK'))
        for color in ('amber', 'orange', 'red'):        # 5.13 does not turn the last two into amber
            result = parse_platform_environment(section(table.replace('PSU2    led  green', f'PSU2    led  {color}')))
            self.assertEqual((result['grade'], result['summary']), ('CRITICAL', 'PSU2: bad'))
        self.assertFalse(parse_platform_environment(section(table.replace('PSU2    led  green', 'PSU2    led  off')))['complete'])
        # Beside the row of the supply its LED says nothing new.
        result = parse_platform_environment(section(table + '\nPSU1  psu  ok\nPSU2  psu  ok').replace('PSU2    led  green', 'PSU2    led  amber'))
        self.assertEqual(result['grade'], 'EXCELLENT')
        result = parse_platform_environment(section('PSU1  psu  ok\nSYSTEM  led  orange'))
        self.assertEqual((result['grade'], result['summary']), ('WARNING', 'SYSTEM LED: orange'))

    def test_names_without_a_state_say_nothing(self):
        # Until 5.5; until 5.3 the first of each kind has a description: "The" was the state of PSU1.
        for about in ('', '           The PSUs on the switch.'):
            table = (f'          operational       applied{about and "  description"}\n--------  ----------------  -------\n'
                     f'[fan]     Fan1\n[led]     System{about}\n[led]     Fan\n[psu]     PSU1{about}\n[psu]     PSU2\n[sensor]  PSU1 Temp Sensor')
            result = parse_platform_environment(section(table))
            self.assertEqual((result['summary'], result['psus'], result['leds']), ('PSU status unavailable', [], []))

    def test_good_supply_count_is_not_hardcoded_to_four(self):
        power = parse_platform_environment(section('PSU1 psu ok\nPSU2 psu ok\nps_r_policy_check ps_r_policy ok : Good PSUs - 2 :: Required PSUs - 2'))
        self.assertEqual(power['grade'], 'EXCELLENT')
        self.assertTrue(power['complete'])

    def test_optional_absent_slot_requires_an_affirmative_policy(self):
        data = 'PSU1 psu ok\nPSU2 psu absent\n'
        self.assertIsNone(parse_platform_environment(section(data))['grade'])
        power = parse_platform_environment(section(data + 'ps_r_policy_check ps_r_policy ok : Good PSUs - 1 :: Required PSUs - 1'))
        self.assertEqual(power['grade'], 'EXCELLENT')

    def test_the_light_says_which_supply_is_not_there(self):
        power = parse_platform_environment(section('PSU1 psu ok\nPSU2 psu absent\nSYSTEM led amber'))
        self.assertEqual((power['grade'], power['summary']), ('WARNING', 'SYSTEM LED: amber (PSU2 absent)'))

    def test_unknown_partial_empty_and_failed_collections_never_look_healthy(self):
        cases = ['', section(''), section(HEALTHY, status='ERROR'),
                 section(HEALTHY, status='UNAVAILABLE'), section(HEALTHY, closed=False),
                 section('PSU1 psu mystery'), section('PSU1 psu ok\nPSU2 psu'),
                 section('PSU1 psu ok\nPSU1 psu ok'),
                 section('PSU1 psu ok\n' + SOURCE + 'ERROR'),
                 section('PSU1 psu ok\npolicy ps_r_policy ok : Good PSUs - 1 :: Required PSUs -')]
        for raw in cases:
            with self.subTest(raw=raw):
                result = parse_platform_environment(raw)
                self.assertIsNone(result['grade'])
                self.assertFalse(result['complete'])

    def test_explicit_fault_survives_partial_collection(self):
        power = parse_platform_environment(section('PSU3 psu bad', status='ERROR', closed=False))
        self.assertEqual(power['grade'], 'CRITICAL')
        self.assertFalse(power['complete'])

    def test_insufficient_count_overrides_ok_policy_word(self):
        data = 'PSU1 psu ok\npolicy ps_r_policy ok : Good PSUs - 1 :: Required PSUs - 2'
        self.assertEqual(parse_platform_environment(section(data))['grade'], 'CRITICAL')

    def test_led_only_warning_and_fault_grade(self):
        for state, expected in [('green', 'EXCELLENT'), ('amber', 'WARNING'), ('red', 'CRITICAL')]:
            with self.subTest(state=state):
                self.assertEqual(parse_platform_environment(section('PSU1 psu ok\nPOWER led ' + state))['grade'], expected)

    def test_unrelated_sensor_and_psu_rail_states_are_not_psu_records(self):
        result = parse_platform_environment(section('PSU1 psu ok\nPSU1-Temp-Sensor temperature absent\nPSU1/FAN fan absent\nPSU-1L-12V-RAIL-OUT voltage ok'))
        self.assertEqual(len(result['psus']), 1)
        self.assertEqual(result['grade'], 'EXCELLENT')


class PowerPipelineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        previous = Path.cwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, previous)
        self.raw = self.root / 'monitor-results/hardware-data/leaf04_hardware.txt'
        self.raw.parent.mkdir(parents=True)
        (self.root / 'notifications.yaml').write_text('notifications:\n  enabled: true\n  slack:\n    enabled: true\nfrequency:\n  min_interval_minutes: 0\n  retry_interval_minutes: 0\n')
        (self.root / 'devices.yaml').write_text('devices: {}\n')

    def test_grading_rejects_reported_fault_even_at_95_percent_efficiency(self):
        self.raw.write_text(SENSORS + section(REPORTED))
        self.assertEqual(hardware.parse_psu_efficiency_from_hardware_file('leaf04'), 95.0)
        self.assertEqual(hardware.calculate_device_health_grade('leaf04', {}), 'CRITICAL')
        self.raw.write_text(SENSORS + section(HEALTHY))
        self.assertEqual(hardware.calculate_device_health_grade('leaf04', {}), 'EXCELLENT')

    def efficiency(self, sensors):
        self.raw.write_text(sensors)
        return (hardware.parse_psu_efficiency_from_hardware_file('leaf04'),
                hardware.parse_psu_power_in_out_from_hardware_file('leaf04'))

    def test_the_readings_of_one_supply_belong_together(self):
        def supply(name, watts_in, watts_out, rated='1.10 kW', volts=('220V', '12V'), gap=' '):
            return (f'PSU-{name} {volts[0]} Rail Pwr{gap}(in):   {watts_in} W  (max = 1.25 kW)\n'
                    f'PSU-{name} {volts[1]} Rail Pwr{gap}(out):  {watts_out} W  (max = {rated}, crit = 0.00 W)\n')
        two = supply('1(L)', '500.00', '460.00') + supply('2(R)', '400.00', '368.00')
        self.assertEqual(self.efficiency(two), (92.0, (900.0, 828.0)))
        # One line was missing for once: that supply is left out, not half of it.
        lost = '\n'.join(line for line in two.split('\n') if 'PSU-2(R) 12V' not in line)
        self.assertEqual(self.efficiency(lost), (92.0, (500.0, 460.0)))
        self.assertEqual(self.efficiency(supply('1', '60.00', '54.00', '250.00 W', gap='')), (90.0, (60.0, 54.0)))
        self.assertEqual(self.efficiency(supply('1(L)', '1.00', '0.95', '3.00 kW', ('AC', 'DC')).replace('1.00 W', '1.00 kW').replace('0.95 W', '0.95 kW')), (95.0, (1000.0, 950.0)))
        # At 6 % of its rating a supply loses a quarter, and nothing is wrong: shown, not judged.
        self.assertEqual(self.efficiency(supply('1', '46.00', '35.00', '564.00 W')), (76.08695652173914, (46.0, 35.0)))
        self.assertIsNone(hardware.parse_psu_efficiency_from_hardware_file('leaf04', judged=True))
        # One that takes power and delivers none does not make the load of the other a light one.
        self.assertEqual(self.efficiency(supply('1', '400.00', '368.00') + supply('2', '100.00', '0.00')), (73.6, (500.0, 368.0)))
        self.assertEqual(hardware.parse_psu_efficiency_from_hardware_file('leaf04', judged=True), 73.6)

    def test_the_regulators_of_a_switch_without_supplies_are_no_supplies(self):
        # Labels of the SN5600D, fed by the rack: 76 % here would be a warning for a healthy switch.
        regulators = 'PMIC-1 13V5 VDD_M (in):            105.00 W\nPMIC-1 VDD_M Rail Pwr (out1):       79.80 W\n'
        self.assertEqual(self.efficiency(regulators), (76.0, (105.0, 79.8)))
        for feed in ('HSC1 VinDC Pwr (in):  224.49 W\n', 'PDB-1 HSC VinDC Pwr (in):  1.20 kW\n'):
            self.assertEqual(self.efficiency(regulators + feed), (None, (None, None)))

    def test_supplies_without_labels(self):
        # An SN2700, as lm-sensors prints it. It was "Unknown" for good.
        sensors = '''dps460-i2c-10-59
Adapter: i2c-1-mux (chan_id 0)
vin:         +209.25 V  (crit min =  +0.00 V, min =  +0.00 V)
                       (max =  +0.00 V, crit max =  +0.00 V)
fan1:        1830 RPM
pin:         {0} W  (max = 675.00 W)
pout1:       {1} W  (max = 564.00 W, crit =   0.00 W)
                       (cap =   0.00 W)

dps460-i2c-10-58
Adapter: i2c-1-mux (chan_id 0)
pin:         {0} W  (max = 675.00 W)
pout1:       {1} W  (max = 564.00 W, crit =   0.00 W)

tps53679-i2c-5-70
Adapter: i2c-1-mux (chan_id 4)
pin:         10.00 W
pout1:       1.00 W
'''
        self.assertEqual(self.efficiency(sensors.format('200.00', '184.00')), (92.0, (400.0, 368.0)))
        self.assertEqual(self.efficiency(sensors.format('46.25', '34.50')), (74.5945945945946, (92.5, 69.0)))
        others = ''.join(line for line in SENSORS.splitlines(True) if not line.startswith('PSU-'))
        self.raw.write_text(others + '\n' + sensors.format('46.25', '34.50') + section('PSU1 psu ok\nPSU2 psu ok\nFAN1/1 fan ok\nPSU1/FAN fan ok\nPSU2/FAN fan ok'))
        self.assertEqual(hardware.calculate_device_health_grade('leaf04', {}), 'EXCELLENT')

    def test_what_the_switch_says_about_its_other_sensors(self):
        table = HEALTHY + 'Board-Sensor-near-CPU   temperature  ok\nLeakage1   leakage   normal\n'
        self.assertEqual(parse_sensor_alarms(section(table))['grade'], 'EXCELLENT')
        # A broken or missing sensor is no alarm; neither is a table without any.
        for state in ('bad', 'absent', 'lcritical', 'unknown'):
            self.assertEqual(parse_sensor_alarms(section(table.replace('near-CPU   temperature  ok', f'near-CPU temperature {state}')))['issues'], [])
        self.assertIsNone(parse_sensor_alarms(section('PSU1 psu ok'))['grade'])
        for old, new, grade, summary in (
                ('near-CPU   temperature  ok', 'near-CPU temperature high', 'WARNING', 'Board-Sensor-near-CPU: high'),
                ('near-CPU   temperature  ok', 'near-CPU temperature critical', 'CRITICAL', 'Board-Sensor-near-CPU: critical'),
                ('leakage   normal', 'leakage alert', 'CRITICAL', 'Leakage1: alert (leak)'),
                ('leakage   normal', 'leakage leak', 'CRITICAL', 'Leakage1: leak'),
                ('leakage   normal', 'leakage bad', 'CRITICAL', 'Leakage1: bad (leak)'),
                # Cumulus Linux 5.6 to 5.8
                ('Leakage1   leakage   normal', '[SENSOR] TEMP1      high   ', 'WARNING', 'TEMP1: high')):
            with self.subTest(summary=summary):
                alarmed = section(table.replace(old, new))
                self.assertEqual({key: parse_sensor_alarms(alarmed)[key] for key in ('grade', 'summary', 'complete')},
                                 {'grade': grade, 'summary': summary, 'complete': True})
                self.raw.write_text(SENSORS + alarmed)
                self.assertEqual(hardware.calculate_device_health_grade('leaf04', {}), grade)
                # The supplies are not to blame.
                self.assertEqual(parse_platform_environment(alarmed)['issues'], [])

    def test_a_row_without_a_state_is_no_row(self):
        # One such row on one switch ended the report of all switches.
        for row in ('Board-Sensor-near-CPU   temperature      ', 'Leakage1   leakage   ', 'FAN1/1   fan    ',
                    '[SENSOR] TEMP1       ', '[FAN] Fan1       ', '[PSU] PSU1       ', '[LED] Fan        '):
            with self.subTest(row=row):
                table = section(HEALTHY + row + '\n')
                self.assertEqual(parse_sensor_alarms(table)['issues'], [])
                self.raw.write_text(SENSORS + table)
                self.assertIn(hardware.calculate_device_health_grade('leaf04', {}), ('EXCELLENT', 'UNKNOWN'))

    def test_a_sensor_alarm_is_sent_once_and_taken_back(self):
        checker = check_alerts.NFAAlerts(self.root)
        seen = []
        def look(kind, state):
            self.raw.write_text(SENSORS + section(HEALTHY + f'Sensor1   {kind}   {state}\n'))
            os.utime(self.raw, (1000 * len(seen), 1000 * len(seen)))    # another collection
            seen.append(state)
            checker.check_hardware_alerts('leaf04')
        sent = []
        keep = lambda title, message, severity, *_rest: sent.append((title, message, severity)) or True
        recovered = [('Switch Sensor Critical', 'CRITICAL'), ('Switch Sensors Recovered', 'RECOVERED')]
        with mock.patch.object(checker, 'send_notification', side_effect=keep):
            for kind, alarm, good, unread in (('leakage', 'alert', 'normal', 'unknown'), ('temperature', 'critical', 'ok', 'bad')):
                with self.subTest(kind=kind):
                    sent.clear()
                    for state in (good, alarm, alarm):
                        look(kind, state)
                    # A sensor that cannot be read any more is not good again.
                    for _ in range(5):
                        look(kind, unread)
                    self.assertEqual([(title, severity) for title, _message, severity in sent if 'Sensor' in title], recovered[:1], sent)
                    look(kind, good)
                    self.assertEqual([(title, severity) for title, _message, severity in sent if 'Sensor' in title], recovered, sent)

    def test_physical_missing_power_status_is_unknown_but_vx_remains_healthy(self):
        self.raw.write_text(SENSORS)
        self.assertEqual(hardware.calculate_device_health_grade('leaf04', {}), 'UNKNOWN')
        self.raw.write_text(SENSORS.replace('PLATFORM_VIRT: none', 'PLATFORM_VIRT: kvm') + section('', 'UNAVAILABLE'))
        self.assertEqual(hardware.calculate_device_health_grade('leaf04', {}), 'EXCELLENT')

    def test_html_summary_export_and_history_share_the_critical_verdict(self):
        self.raw.write_text(SENSORS + section(REPORTED))
        with mock.patch.object(hardware, 'read_asset_snapshot', return_value=({}, 0, False)), \
                mock.patch.object(hardware, 'read_collection_outcomes', return_value=None), \
                mock.patch.object(hardware, 'is_current_collection', return_value=True), \
                contextlib.redirect_stdout(io.StringIO()):
            hardware.generate_hardware_html()
        results = self.root / 'monitor-results'
        page = (results / 'hardware-analysis.html').read_text()
        self.assertIn('data-status="critical"', page)
        self.assertIn('PSU3: bad', page)
        self.assertIn('2 good / 4 required', page)
        details = json.loads(re.search(r'window.HW_DETAILS = (.*?);</script>', page)[1])
        self.assertEqual(details['leaf04']['power_status']['grade'], 'CRITICAL')
        summary = json.loads((results / 'summary/hardware-summary.json').read_text())
        self.assertEqual(summary['critical'], 1)
        self.assertEqual(summary['excellent'], 0)
        export = json.loads((results / 'export/hardware.json').read_text())
        self.assertEqual(export['rows'][0]['health'], 'CRITICAL')
        self.assertIn('PSU3=bad', export['rows'][0]['psus'])
        csv_rows = list(csv.DictReader(io.StringIO((results / 'export/hardware.csv').read_text())))
        self.assertEqual(csv_rows[0]['psu_status'], 'CRITICAL')
        history = json.loads((results / 'hardware_history.json').read_text())
        self.assertEqual(history['hardware_history']['leaf04'][-1]['overall_grade'], 'CRITICAL')

    def test_an_efficiency_without_a_verdict_stays_on_the_page(self):
        # Predictive and the readers of the export judge the number themselves.
        supplies = "".join(f"PSU-{name} 220V Rail Pwr (in):   93.00 W  (max = 1.25 kW)\n"
                           f"PSU-{name} 12V Rail Pwr (out):  69.00 W  (max = 1.10 kW, crit = 0.00 W)\n" for name in ("1(L)", "2(R)"))
        others = "".join(line for line in SENSORS.splitlines(True) if not line.startswith("PSU-"))
        found = []
        for sensors in (SENSORS, others + supplies):
            self.raw.write_text(sensors + section(HEALTHY))
            with mock.patch.object(hardware, "read_asset_snapshot", return_value=({}, 0, False)), \
                    mock.patch.object(hardware, "read_collection_outcomes", return_value=None), \
                    mock.patch.object(hardware, "is_current_collection", return_value=True), \
                    contextlib.redirect_stdout(io.StringIO()):
                hardware.generate_hardware_html()
            results = self.root / "monitor-results"
            details = json.loads(re.search(r"window.HW_DETAILS = (.*?);</script>", (results / "hardware-analysis.html").read_text())[1])
            row, = json.loads((results / "export/hardware.json").read_text())["rows"]
            history = json.loads((results / "hardware_history.json").read_text())["hardware_history"]["leaf04"][-1]
            found.append((details["leaf04"]["psu_efficiency"], row["psu_efficiency"], history.get("psu_efficiency"), row["psu_out_w"]))
        self.assertEqual(found[0][:3], (95.0, 95.0, 95.0))
        self.assertEqual(found[1], (74.2, None, None, 138.0))

    def test_alerts_deduplicate_preserve_fault_on_missing_data_and_recover(self):
        checker = check_alerts.NFAAlerts(self.root)
        with mock.patch.object(checker, 'send_notification', return_value=True) as send:
            power_calls = lambda: [c for c in send.call_args_list if c.args[4] == 'power_supply']
            for table in (REPORTED, REPORTED):
                self.raw.write_text(section(table))
                checker.check_hardware_alerts('leaf04')
            self.assertEqual(len(power_calls()), 1)
            self.assertEqual(power_calls()[-1].args[2], 'CRITICAL')
            self.assertIn('PSU3: bad', power_calls()[-1].args[1])
            self.raw.write_text(section('', status='ERROR'))
            checker.check_hardware_alerts('leaf04')
            self.assertEqual(len(power_calls()), 1)
            self.assertTrue(checker.get_alert_state('leaf04', 'power_supply').startswith('CRITICAL:'))
            # A policy or failed component disappearing is not proof of recovery.
            self.raw.write_text(section('PSU1 psu ok\nPSU2 psu ok'))
            checker.check_hardware_alerts('leaf04')
            self.assertEqual(len(power_calls()), 1)
            self.raw.write_text(section(HEALTHY))
            checker.check_hardware_alerts('leaf04')
            self.assertEqual(len(power_calls()), 2)
            self.assertEqual(power_calls()[-1].args[2], 'RECOVERED')
            self.assertEqual(checker.get_alert_state('leaf04', 'power_supply'), 'OK')

    def test_disabled_hardware_alerts_do_not_deliver(self):
        checker = check_alerts.NFAAlerts(self.root)
        checker.config['alert_types'] = {'hardware_alerts': False}
        self.raw.write_text(section(REPORTED))
        with mock.patch.object(checker, 'send_notification') as send:
            checker.check_hardware_alerts('leaf04')
        send.assert_not_called()

    def test_partial_warning_does_not_forget_an_earlier_critical_fault(self):
        checker = check_alerts.NFAAlerts(self.root)
        with mock.patch.object(checker, 'send_notification', return_value=True) as send:
            for table in ('PSU1 psu ok\nPSU2 psu bad',
                          'PSU1 psu ok\nPOWER led amber',
                          'PSU1 psu ok\nPOWER led green'):
                self.raw.write_text(section(table))
                checker.check_hardware_alerts('leaf04')
            self.assertEqual(len([c for c in send.call_args_list if c.args[4] == 'power_supply']), 2)
            self.assertEqual(send.call_args.args[2], 'CRITICAL')
            self.assertIn('previous fault not fully rechecked: PSU2', send.call_args.args[1])
            self.assertIn('PSU2', checker.get_alert_state('leaf04', 'power_supply'))
            self.raw.write_text(section('PSU1 psu ok\nPSU2 psu ok\nPOWER led green'))
            checker.check_hardware_alerts('leaf04')
            self.assertEqual(send.call_args.args[2], 'RECOVERED')

    def test_escalation_bypasses_throttle_and_disabled_recovery_is_silent(self):
        checker = check_alerts.NFAAlerts(self.root)
        checker.config['frequency'].update(min_interval_minutes=60, send_recovery=False)
        with mock.patch.object(checker, 'send_notification', return_value=True) as send:
            self.raw.write_text(section('PSU1 psu warning'))
            checker.check_hardware_alerts('leaf04')
            self.raw.write_text(section('PSU1 psu bad'))
            checker.check_hardware_alerts('leaf04')
            self.assertEqual(send.call_count, 2)
            self.assertEqual(send.call_args.args[2], 'CRITICAL')
            self.raw.write_text(section('PSU1 psu ok'))
            checker.check_hardware_alerts('leaf04')
            self.assertEqual(send.call_count, 2)
            self.assertEqual(checker.get_alert_state('leaf04', 'power_supply'), 'OK')
            # The same fault within an hour, and a new one after that
            for minutes, count in ((0, 2), (71, 3)):
                self.raw.write_text(section('PSU1 psu ok'))
                checker.check_hardware_alerts('leaf04')
                rules.AlertSite.age_known(self, 'leaf04', 'power_supply', minutes)
                self.raw.write_text(section('PSU1 psu bad'))
                checker.check_hardware_alerts('leaf04')
                self.assertEqual(send.call_count, count)

    def test_initial_healthy_sample_is_silent_and_failed_delivery_retries(self):
        checker = check_alerts.NFAAlerts(self.root)
        self.raw.write_text(section(HEALTHY))
        with mock.patch.object(checker, 'send_notification', return_value=False) as send:
            checker.check_hardware_alerts('leaf04')
            send.assert_not_called()
            self.raw.write_text(section(REPORTED))
            checker.check_hardware_alerts('leaf04')
            self.assertEqual(checker.get_alert_state('leaf04', 'power_supply'), 'OK')
            checker.check_hardware_alerts('leaf04')
            self.assertEqual(len([c for c in send.call_args_list if c.args[4] == 'power_supply']), 2)


class PowerCollectorTests(unittest.TestCase):
    def test_collector_publishes_bounded_success_failure_and_missing_states(self):
        source = (SCRIPT_DIR / 'monitor.sh').read_text()
        start = source.index('        echo "' + START + '"')
        end = source.index('        echo "__NFA_PLATFORM_FANS_START__"', start)
        block = source[start:end]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            nv = root / 'nv'
            nv.write_text('#!/bin/sh\nprintf "PSU1 psu ok\\n"\nexit "${NV_RC:-0}"\n')
            nv.chmod(0o755)
            calls = root / 'calls'
            helper = '_nfa_run_bounded() { printf "%s\\n" "$*" > "$CALLS"; "$@"; }\n'
            for rc, expected in [(0, 'OK'), (1, 'ERROR'), (124, 'ERROR')]:
                result = subprocess.run(['/bin/sh'], input=helper + block, text=True,
                                        capture_output=True, env={'PATH': str(root), 'NV_RC': str(rc), 'CALLS': str(calls)}, timeout=5)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(SOURCE + expected, result.stdout)
                self.assertIn(START, result.stdout)
                self.assertIn(END, result.stdout)
                self.assertEqual(parse_platform_environment(result.stdout)['complete'], rc == 0)
                self.assertEqual(calls.read_text().strip(), 'nv show platform environment')
            nv.unlink()
            result = subprocess.run(['/bin/sh'], input=helper + block, text=True,
                                    capture_output=True, env={'PATH': str(root)}, timeout=5)
            self.assertIn(SOURCE + 'UNAVAILABLE', result.stdout)
            self.assertIsNone(parse_platform_environment(result.stdout)['grade'])
