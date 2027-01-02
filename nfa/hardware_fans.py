"""Current fan presence, state and speed evidence shared by reports and alerts."""
import re
import statistics
from pathlib import Path

try:
    from .hardware_environment import START, END, SOURCE, BAD_STATES, ABSENT_STATES, NAMES_ONLY, environment_row, parse_platform_environment
except ImportError:
    from hardware_environment import START, END, SOURCE, BAD_STATES, ABSENT_STATES, NAMES_ONLY, environment_row, parse_platform_environment

GRADE_PRIORITY = {"CRITICAL": 4, "WARNING": 3, "GOOD": 2, "EXCELLENT": 1}
FAN_START = "__NFA_PLATFORM_FANS_START__"
FAN_END = "__NFA_PLATFORM_FANS_END__"
FAN_SOURCE = "__NFA_HARDWARE_SOURCE_STATUS__:PLATFORM_FANS:"

# Absolute fan RPM thresholds cannot be trusted across platforms: chassis fans
# idle far below PSU fans and both swing with inlet temperature, so a single
# fleet-wide band both false-flags a cool chassis fan as CRITICAL and always
# grades a fast PSU fan EXCELLENT even as it slows. Grade each fan against the
# median of its own cohort (same fan type, same device); a fan that lags its
# peers - or has stopped while peers spin - is the reliable fault signal. Values
# are CRITICAL/WARNING/GOOD ratio boundaries relative to that cohort baseline.
FAN_COHORT_RATIO_THRESHOLDS = (0.5, 0.7, 0.85)

# The switch itself calls a fan "ok" up to 15 %, newer ones up to 30 %, outside
# the limits of the table, and "low" or "high" beyond.
FAN_LIMIT_TOLERANCE = 0.30
OUT_OF_LIMITS = {"low", "high"}


def _classify_fan(name):
    """Return a coarse cohort key ('psu' or 'system') for a fan by its label."""
    return "psu" if re.search(r"psu| of (?:dps460|pmbus)", str(name), re.I) else "system"


def grade_fans_relative(fans):
    """Grade fans by deviation from their own cohort baseline.

    Returns ``(overall_grade, per_fan_details)`` where ``per_fan_details`` is a
    list of dicts (name/rpm/type/grade/baseline/ratio) that feeds the expandable
    detail panel. ``overall_grade`` is the worst per-fan grade, or ``None`` when
    no fan can be graded (the caller treats that as missing telemetry).
    """
    numeric_fans = []
    for name, rpm in (fans or {}).items():
        if isinstance(rpm, bool) or not isinstance(rpm, (int, float)):
            continue
        if rpm != rpm or abs(rpm) == float("inf"):
            continue
        numeric_fans.append((str(name), float(rpm)))

    cohorts = {}
    for name, rpm in numeric_fans:
        if rpm > 0:
            cohorts.setdefault(_classify_fan(name), []).append(rpm)
    baselines = {
        cohort: statistics.median(values)
        for cohort, values in cohorts.items() if values
    }
    critical_ratio, warning_ratio, good_ratio = FAN_COHORT_RATIO_THRESHOLDS
    details = []
    grades = []
    for name, rpm in numeric_fans:
        cohort = _classify_fan(name)
        baseline = baselines.get(cohort)
        ratio = None
        if rpm <= 0:
            # An empty slot is not reported as a fan at all, so a fan that is
            # reported and reads zero has stopped. Treating an all-zero set as
            # missing telemetry filed a switch whose entire fan tray had
            # failed under "Unknown", alongside boxes that merely lack
            # lm-sensors, and kept it out of the Critical count.
            grade = "CRITICAL"
        elif baseline and baseline > 0:
            ratio = rpm / baseline
            if ratio < critical_ratio:
                grade = "CRITICAL"
            elif ratio < warning_ratio:
                grade = "WARNING"
            elif ratio < good_ratio:
                grade = "GOOD"
            else:
                grade = "EXCELLENT"
        else:
            grade = None
        details.append({
            "name": name,
            "rpm": int(rpm) if float(rpm).is_integer() else round(rpm, 1),
            "type": cohort,
            "grade": grade,
            "baseline": (
                int(baseline) if baseline and float(baseline).is_integer()
                else (round(baseline, 1) if baseline else None)
            ),
            "ratio": round(ratio, 2) if ratio is not None else None,
        })
        if grade:
            grades.append(grade)

    overall = (
        max(grades, key=lambda g: GRADE_PRIORITY.get(g, 0)) if grades else None
    )
    return overall, details


def _section(content, start, end, source):
    if start not in content:
        return "", False, False
    block = content.split(start, 1)[1]
    closed = end in block
    block = block.split(end, 1)[0]
    statuses = re.findall(r"^" + re.escape(source) + r"(\S+)\s*$", block, re.M)
    return block, closed and statuses == ["OK"], True


def _sensor_identity(name):
    """Map only unambiguous sensor labels; never infer a fan from RPM/order."""
    match = re.fullmatch(r"Chassis Fan Drawer-(\d+)(?: Tach (\d+))?", name, re.I)
    if match:
        return f"FAN{match[1]}/{match[2] or '1'}"
    match = re.fullmatch(r"PSU-?(\d+)(?:\([LR]\)|[LR])?\s*Fan\s*1", name, re.I)
    return f"PSU{match[1]}/FAN" if match else name


def _number(value):
    return int(value) if re.fullmatch(r"\d+", value) else None


def _fan_rows(table):
    """The cells of each fan: name, state, speed, maximum, minimum, direction.

    Until Cumulus Linux 5.8 the columns stood in another order, one of them
    could be empty, and a fan was "Fan1" here and "FAN1" in the other table.
    """
    columns, header = None, ""
    for line in table.splitlines():
        if re.fullmatch(r"\s*-+(?:\s+-+)+\s*", line):
            starts = [match.start() for match in re.finditer(r"-+", line)]
            spans = list(zip(starts, starts[1:] + [None]))
            columns = None if header.split()[1:3] == ["Fan", "State"] else {
                header[a:b].strip().lower(): slice(a, b) for a, b in spans}
            if columns and "fan name" in columns:     # until 5.3
                columns["name"] = columns["fan name"]
        header = line
        parts = line.split()
        if not parts or parts[0] == 'Name' or parts[:2] == ['Fan', 'Name'] or parts[0].startswith(('---', '__')):
            continue
        if columns:
            parts = [line[columns.get(title, slice(0))].strip() for title in (
                "name", "fan state", "current speed (rpm)", "max speed", "min speed", "fan direction")]
            parts[0] = parts[0].upper()
        yield parts


def evaluate_fan_health(content, thresholds=None, empty_bays=()):
    """Use current NVUE presence/state before RPM; never use historical fans.

``empty_bays``: bays that never had a supply, or that somebody has marked as empty (supply_bays.py). Their
fan is a warning that is ``quiet``: on the page, and in no message.

The detailed table supplies speed and platform limits. The parent environment
table is a state fallback. Any explicit failure wins over a conflicting OK or
cached lm-sensors RPM. Legacy files can still use current sensor readings.
"""
    general, general_ok, general_present = _section(content, START, END, SOURCE)
    detailed, detailed_ok, detailed_present = _section(content, FAN_START, FAN_END, FAN_SOURCE)
    rows = {}
    malformed = False
    for line in NAMES_ONLY.sub('', general).splitlines():
        found = environment_row(line)
        if found and found[1].lower() == 'fan':
            name, _, detail = found
            if name in rows:
                malformed = True
            rows.setdefault(name, {'name': name, 'states': [], 'source': 'NVUE'})['states'].append(detail.split()[0].lower())
        elif re.match(r'^\s*\S+\s+fan\s*$', line, re.I):
            malformed = True
    general_names = set(rows)
    detailed_names = set()
    for parts in _fan_rows(detailed):
        # NVUE prints this instead of a table on a platform without fans
        # (a virtual switch); it is not a fan called "No".
        if [part.lower() for part in parts] == ['no', 'data']:
            continue
        if len(parts) != 6:
            if len(parts) < 2:
                malformed = True
                continue
            if parts[1].lower() not in ABSENT_STATES:     # 5.9 leaves the limits of an absent fan empty
                malformed = True
            # Preserve an explicit absent/bad state even when the command
            # stopped before it printed the speed columns.
            parts = (parts + ['N/A'] * 6)[:6]
        name, state, rpm, maximum, minimum, direction = parts
        if name in detailed_names:
            malformed = True
        detailed_names.add(name)
        row = rows.setdefault(name, {'name': name, 'states': [], 'source': 'NVUE'})
        row['states'].append(state.lower())
        row.update(rpm=_number(rpm), min_rpm=_number(minimum), max_rpm=_number(maximum), direction=direction)

    # Explicitly optional, absent PSU slots do not have fans to monitor. Without the row that calls it optional nobody
    # can tell a bay that was always empty from one whose supply was pulled, or died, a minute ago: the fan is all
    # that makes that critical at once.
    power = parse_platform_environment(content)
    optional_psus = {p['name'].upper() for p in power['psus'] if power['complete'] and p['state'] in ABSENT_STATES}
    sensor_rpms = {}
    counts = {}
    chip = ''
    for alone, name, rpm in re.findall(r'^(?:([a-z][\w.]*-\S+)|([^\n:]*fan[^\n:]*):[ \t]*(\d+)[ \t]*RPM\b.*)$', content, re.I | re.M):
        if alone:
            chip = alone
            continue
        name = name.strip()
        # An SN2700 calls the fans of its supplies "fan1", as the first of its own, and they turn at a third of the speed
        if re.fullmatch(r'fan\d+', name) and re.match(r'dps460|pmbus', chip):
            name += f' of {chip}'
        counts[name] = counts.get(name, 0) + 1
        if counts[name] > 1:
            name += f"#{counts[name]}"
        sensor_rpms[name] = int(rpm)
    # NVUE inventory replaces the differently named sensor inventory. Known
    # aliases only provide RPM when the detailed NVUE table is absent.
    if rows:
        aliases = {_sensor_identity(name): rpm for name, rpm in sensor_rpms.items()}
        for name, row in rows.items():
            if not detailed_present:
                row['rpm'] = aliases.get(name)
    else:
        rows = {name: {'name': name, 'states': [], 'rpm': rpm, 'source': 'lm-sensors'}
                for name, rpm in sensor_rpms.items()}

    has_states = bool(general_names or detailed_names)
    virt = re.search(r'^PLATFORM_VIRT:\s*(\S+)', content, re.M)
    virtual = bool(virt and virt[1].lower() not in ('none', 'unknown'))
    if detailed_present:
        complete = detailed_ok and bool(detailed_names) and general_names.issubset(detailed_names)
    elif has_states:
        complete = general_ok
    else:
        complete = bool(rows) and (virtual or not (general_present or detailed_present))
    if virtual and not has_states:
        complete = bool(rows)
    if has_states and general_names and not general_ok:
        complete = False
    if not has_states and re.search(r'^__NFA_HARDWARE_SOURCE_STATUS__:SENSORS:(?:ERROR|UNAVAILABLE)', content, re.M):
        complete = False
    complete = complete and not malformed
    # NVUE has limits for every model. Where it gave no answer this time, the speed alone says nothing: the slowest step
    # of NVIDIA's own control is 3,100 RPM on an SN4600C and 1,830 on the supplies of an SN2700. Other limits than the shipped
    # ones were typed by somebody who knows the switches, as where nvued is off for good.
    no_answer = general_present and not general_ok or detailed_present and not detailed_ok
    for row in rows.values():
        states = row.pop('states')
        known_states = {'ok', 'warn', 'warning'} | OUT_OF_LIMITS | BAD_STATES | ABSENT_STATES
        if any(state not in known_states for state in states) or len(set(states)) > 1:
            complete = False
        row['state'] = next((s for s in states if s in BAD_STATES | ABSENT_STATES),
                            next((s for s in states if s != 'ok'), 'ok' if states else 'not reported'))
        psu = re.match(r'PSU\d+', row['name'], re.I)
        row['optional'] = row['state'] in ABSENT_STATES and bool(psu) and psu[0].upper() in optional_psus
        if row['state'] in BAD_STATES | ABSENT_STATES:
            row['rpm'] = None  # Do not show a phantom positive RPM for an absent fan.
        if row['name'] in detailed_names and row['state'] == 'ok' and row.get('rpm') is None:
            complete = False

    _, speeds = grade_fans_relative({name: row.get('rpm') for name, row in rows.items()})
    speeds = {row['name']: row for row in speeds}
    issues = []
    grades = []
    for name, row in rows.items():
        detail = speeds.get(name, {'type': _classify_fan(name), 'rpm': None, 'grade': None, 'baseline': None, 'ratio': None})
        row.update(detail)
        grade = row['grade']
        reason = f"{name}: {row['state']}"
        state = row['state']
        bay = re.match(r'PSU\d+', name, re.I)
        quiet = state in ABSENT_STATES and bool(bay) and bay[0].upper() in empty_bays
        if row['optional']:
            grade = None
        elif quiet:
            grade = 'WARNING'
            reason += ', an empty bay'
        elif state in BAD_STATES | ABSENT_STATES or state == 'low' and row.get('rpm') is None:
            grade = 'CRITICAL'      # "low" without a speed can be a fan that stands still
        elif state in OUT_OF_LIMITS and grade != 'CRITICAL':
            grade = 'WARNING'
        elif state in ('warn', 'warning') and grade != 'CRITICAL':
            grade = 'WARNING'
        elif state not in ('ok', 'not reported') and grade not in ('WARNING', 'CRITICAL'):
            grade = None
        elif state == 'ok' and grade is None and (name not in detailed_names):
            grade = 'EXCELLENT'
        rpm = row.get('rpm')
        if rpm is not None and not row['optional']:
            minimum, maximum = row.get('min_rpm'), row.get('max_rpm')
            if ((minimum is not None and rpm < minimum * (1 - FAN_LIMIT_TOLERANCE))
                    or (maximum is not None and rpm > maximum * (1 + FAN_LIMIT_TOLERANCE))) and grade != 'CRITICAL':
                # It turns, and NVIDIA calls that a warning. At less than half of the limit, or of the speed of the
                # others (grade_fans_relative), it cools as little as one that stands still
                slow = minimum is not None and rpm < minimum * FAN_COHORT_RATIO_THRESHOLDS[0]
                grade = 'CRITICAL' if slow else 'WARNING'
            if thresholds is not None and minimum is None and (not no_answer or (
                    thresholds.get('fan_rpm_critical', 3000), thresholds.get('fan_rpm_warning', 4000)) != (3000, 4000)):
                # Configured RPM bands are the fallback for sensors without
                # platform limits; NVUE's model-specific minimum takes priority.
                if rpm < thresholds.get('fan_rpm_critical', 3000):
                    grade = 'CRITICAL'
                elif rpm < thresholds.get('fan_rpm_warning', 4000) and grade != 'CRITICAL':
                    grade = 'WARNING'
            reason = f"{name}: {rpm} RPM (state: {state})"
        row['grade'] = grade
        if grade:
            grades.append(grade)
        if grade in ('WARNING', 'CRITICAL'):
            issues.append({'kind': 'fan', 'name': name, 'severity': grade, 'message': reason, **({'quiet': True} if quiet and not row['optional'] else {})})
    grade = max(grades, key=GRADE_PRIORITY.get) if grades else None
    if not complete and grade not in ('WARNING', 'CRITICAL'):
        grade = None
    summary = '; '.join(i['message'] for i in issues) if issues else ('Fans OK' if grade else 'Fan status incomplete or unavailable')
    return {'fans': list(rows.values()), 'issues': issues, 'grade': grade, 'complete': complete,
            'summary': summary, 'collection_status': 'current' if complete else 'partial' if rows else 'unavailable'}


def read_fan_health(path, empty_bays=()):
    try:
        return evaluate_fan_health(Path(path).read_text(encoding='utf-8', errors='replace'), empty_bays=empty_bays)
    except OSError:
        return evaluate_fan_health('')

