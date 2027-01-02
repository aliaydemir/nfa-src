"""Shared hardware sensor and NVUE power-state evidence for the hardware report and alerts.

PSU efficiency describes the supplies that still deliver power. It cannot
establish whether other supplies failed or the redundancy policy is satisfied.
"""
import json
import math
import re
from pathlib import Path

START = "__NFA_PLATFORM_ENVIRONMENT_START__"
END = "__NFA_PLATFORM_ENVIRONMENT_END__"
SOURCE = "__NFA_HARDWARE_SOURCE_STATUS__:PLATFORM_ENVIRONMENT:"
BAD_STATES = {"bad", "failed", "failure", "fault", "critical", "error"}
ABSENT_STATES = {"absent", "not-present", "not_present"}
ROW = re.compile(r"^\s*(\S+)\s+(psu|ps_r_policy|led|fan|temperature|voltage|leakage)\s+(\S.*?)\s*$", re.I)
# Cumulus Linux 5.6 to 5.8: "[PSU] PSU1          ok", "[SENSOR] TEMP1  ok"
OLD_ROW = re.compile(r"^\s*\[(psu|led|fan|sensor)\]\s+(\S+)\s+(\S.*?)\s*$", re.I)
# Until 5.5 the table has the parts and not their state: "[psu]  PSU1", the first of
# each kind with a description. The words of it are no state.
NAMES_ONLY = re.compile(r"^\[(?:fan|led|psu|sensor)\]\s.*$", re.M)
# 5.7 and 5.8, by their program: the name alone. A supply is "PSU1", its LED "Psu1".
BARE_ROWS = [(kind, re.compile(rf"^\s*({name})\s+(\S+)\s*$")) for kind, name in (
    ("psu", r"PSU\d+"), ("fan", r"(?:PSU\d+)?Fan\d+"), ("temperature", r"(?:PSU\d+)?Temp\d+"),
    ("led", r"System|Psu\d*|Fan(?: Tray \d+)?"))]


def environment_row(line):
    """(name, kind, state) of a line of ``nv show platform environment``, or None without a state."""
    match = OLD_ROW.match(line)     # first: "[LED] FAN  ok" has the shape of a ROW, too
    if match:
        return match[2], "temperature" if match[1].lower() == "sensor" else match[1], match[3]
    match = ROW.match(line)
    if match:
        return match.groups()
    for kind, form in BARE_ROWS:
        match = form.match(line)
        if match:
            return match[1].upper(), kind, match[2]
    return None


# Boundaries between EXCELLENT, GOOD, WARNING and CRITICAL, in that order. Those of the CPU stand just below the limits
# of the switches (95 and 100), which steer their fans to hold it between 70 and 100 degrees; those of the memory are
# the ones of its own watchdog (sysmonitor).
DEFAULT_METRIC_THRESHOLDS = {
    "cpu_temp": (60.0, 90.0, 95.0),
    "asic_temp": (70.0, 95.0, 105.0),
    "memory_usage": (60.0, 90.0, 95.0),
}


def finite_threshold(mapping, key, fallback):
    value = mapping.get(key, fallback) if isinstance(mapping, dict) else fallback
    try:
        value = float(value)
    except (TypeError, ValueError, OverflowError):
        return float(fallback)
    return value if math.isfinite(value) else float(fallback)


def metric_thresholds(configured, key):
    """Use the same temperature and memory thresholds in reports and alerts."""
    defaults = DEFAULT_METRIC_THRESHOLDS[key]
    warning = finite_threshold(configured, key + "_warning", defaults[1])
    critical = finite_threshold(configured, key + "_critical", defaults[2])
    if warning >= critical:
        # Setup asks for the critical limit alone: one of 85 stands below the warning of 90 that NFA comes with. The
        # limit of the administrator counts, and the warning goes below it
        warning = critical - 5.0
    excellent = finite_threshold(
        configured, key + "_excellent", min(defaults[0], warning - 1.0)
    )
    if not 0 <= excellent < warning < critical:
        return defaults
    return excellent, warning, critical


def _free_size(token):
    """Read the binary size units emitted by free -h, including zero bytes."""
    match = re.fullmatch(r"(\d{1,20}(?:\.\d{1,12})?)(B|Ki|Mi|Gi|Ti)", token)
    if not match:
        return None
    exponent = ("B", "Ki", "Mi", "Gi", "Ti").index(match[2])
    return float(match[1]) * 1024 ** exponent


def parse_memory_usage(content):
    """Return used memory as a percentage, or None without a valid sample."""
    status = re.findall(r"^__NFA_HARDWARE_SOURCE_STATUS__:MEMORY:([^\r\n]*)", content, re.M)
    if status and status != ["OK"]:
        return None

    exact = re.findall(r"^MEM_KB:([^\r\n]*)", content, re.M)
    if exact:
        # An invalid /proc/meminfo sample cannot establish recovery using
        # the rounded row from the same capture.
        if len(exact) != 1 or not re.fullmatch(r"\s*\d{1,20}\s+\d{1,20}\s*", exact[0]):
            return None
        total, available = map(int, exact[0].split())
    else:
        rows = re.findall(r"^Mem:([^\r\n]*)", content, re.M)
        fields = rows[0].split() if len(rows) == 1 else []
        if len(fields) != 6:
            return None
        total = _free_size(fields[0])
        available = _free_size(fields[5])

    if not total or available is None or not 0 <= available <= total:
        return None
    return 100 * (total - available) / total


def parse_temperatures(content, *, cpu_cores=None, partial=None):
    """Return the hottest positive CPU and ASIC readings in one capture.

    Sensor failures can report zero. Generic temp1 labels can describe disks
    or power supplies. Neither is evidence that a CPU or ASIC cooled down.
    """
    status = re.findall(r"^" + re.escape(SOURCE) + r"([^\r\n]*)", content, re.M)
    platform_failed = bool(status and status != ["OK"])
    # Core numbers are local to a socket. Older, unlabeled output keeps the
    # numeric key, while lm-sensors identifies the adapter above each group.
    adapters = [(m.start(), m[0].strip().lower()) for m in re.finditer(
        r"^coretemp-\S+", content, re.M | re.I)] if cpu_cores is not None else []

    def hottest(patterns, cores=None):
        peak = None
        for pattern in patterns:
            for match in re.finditer(pattern, content, re.MULTILINE | re.IGNORECASE):
                value = float(match["value"])
                if not math.isfinite(value) or value <= 0:
                    continue
                peak = value if peak is None else max(peak, value)
                if cores is not None:
                    # Preserve numeric core IDs used by existing alert states.
                    # A different sensor is not evidence that the hot one cooled.
                    sensor = match.groupdict().get("core") or match["sensor"].lower()
                    if sensor.isdigit() and match["sensor"].lower().startswith("core "):
                        adapter = next((name for offset, name in reversed(adapters)
                                        if offset < match.start()), None)
                        if adapter:
                            sensor = f"{adapter}/{sensor}"
                    # A partial output can warn. Keep the affected sensor
                    # identity, but require a good sample for recovery.
                    if (platform_failed and partial is not None
                            and match["sensor"].lower().startswith("cpu-")):
                        partial.add(sensor)
                    cores[sensor] = max(value, cores.get(sensor, 0.0))
                elif (platform_failed and partial is not None
                      and match[0].strip().lower().startswith("asic-temp-sensor")):
                    partial.add("asic_temp")
        return peak

    cpu = hottest((
        r'(?P<sensor>CPU ACPI temp|Core (?P<core>\d+)|Package id \d+):[ \t]*\+?(?P<value>\d+\.?\d*)[°C]',
        r'^\s*(?P<sensor>HW_MGMT_CPU):[ \t]*\+?(?P<value>\d+\.?\d*)(?=\s|$)',
        r'^\s*(?P<sensor>CPU-(?:Core-Sensor-(?P<core>\d+)|Package-Sensor))[ \t]+(?P<value>\d+\.?\d*)(?=\s|$)',
    ), cpu_cores)
    asic = hottest((
        # Not "PMIC-1 ASIC VCORE_MAIN Temp 1", a voltage regulator of the SN4600
        # and SN4700, which may get as hot as 125 degrees.
        r'^(?![^:\n]*(?:PMIC|VCORE|VDD))[^:\n]*ASIC[^:\n]*temp[^:\n]*:[ \t]*\+?(?P<value>\d+\.?\d*)[°C]',
        r'^\s*(?:HW_MGMT_ASIC|THERMAL_ZONE_ASIC|HWMON_ASIC):[ \t]*\+?(?P<value>\d+\.?\d*)(?=\s|$)',
        r'^\s*Asic-Temp-Sensor[ \t]+(?P<value>\d+\.?\d*)(?=\s|$)',
    ))
    return cpu, asic


def parse_platform_environment(content, empty_bays=()):
    """Parse only the bounded current sample; unknown data never means OK.

``empty_bays``: the bays without a supply that are none of a supply that is gone (supply_bays.py). The
amber light of the switch that they bring is ``quiet``: on the page, and in no message.

Explicit failures still count when a command returns partial output. A healthy
verdict needs a complete section, successful command and recognized PSU states.
Empty optional slots are allowed only with an affirmative redundancy verdict.
"""
    result = {"psus": [], "redundancy": [], "leds": [], "issues": [],
              "grade": None, "complete": False, "collection_status": "unavailable",
              "summary": "PSU status unavailable"}
    if START not in content:
        return result
    block = content.split(START, 1)[1]
    closed = END in block
    block = NAMES_ONLY.sub("", block.split(END, 1)[0])
    source_states = re.findall(r"^" + re.escape(SOURCE) + r"(\S+)\s*$", block, re.M)
    source_ok = source_states == ["OK"]
    policy = None
    malformed = False
    supply_leds = []
    for line in block.splitlines():
        found = environment_row(line)
        if not found:
            if re.match(r"^\s*(\S+\s+(psu|ps_r_policy)|\[psu\]\s+\S+)\s*$", line, re.I):
                malformed = True
            # NVUE may wrap the long redundancy explanation after "PSU".
            if policy is not None and line.strip() and not line.startswith("__"):
                policy["detail"] += " " + line.strip()
            continue
        name, kind, detail = found
        kind = kind.lower()
        policy = None
        state = detail.split()[0].lower().rstrip(":") if detail.strip() else "unknown"
        row = {"name": name, "state": state,
               "detail": detail}
        if kind == "psu":
            result["psus"].append(row)
        elif kind == "ps_r_policy":
            result["redundancy"].append(row)
            policy = row
        elif kind == "led" and name.upper() in {"POWER", "SYSTEM"}:
            result["leds"].append(row)
        elif kind == "led" and re.fullmatch(r"PSU\d+", name, re.I):
            supply_leds.append(row)
    if not result["psus"]:
        # SN2010 and SN2100: from 5.9 to 5.13 NVUE writes the LED of a supply
        # over the supply, because both have the name "PSU1".
        for row in supply_leds:
            row["state"] = {"green": "ok", "amber": "bad", "orange": "bad", "red": "bad"}.get(row["state"], row["state"])
            result["psus"].append(row)

    issues = result["issues"]
    def issue(kind, row, severity, message):
        issues.append({"kind": kind, "name": row["name"],
                       "severity": severity, "message": message})

    policies_ok = bool(result["redundancy"])
    known = not malformed
    for row in result["redundancy"]:
        good = re.search(r"Good PSUs\s*-\s*(\d+)", row["detail"], re.I)
        required = re.search(r"Required PSUs\s*-\s*(\d+)", row["detail"], re.I)
        row["good_psus"] = int(good[1]) if good else None
        row["required_psus"] = int(required[1]) if required else None
        counts_present = good is not None and required is not None
        shortage = counts_present and row["good_psus"] < row["required_psus"]
        suffix = (f" ({row['good_psus']} good / {row['required_psus']} required)"
                  if counts_present else "")
        if row["state"] in BAD_STATES or shortage:
            issue("redundancy", row, "CRITICAL", f"{row['name']}: {row['state']}" + suffix)
        elif row["state"] in {"warning", "warn"}:
            issue("redundancy", row, "WARNING", f"{row['name']}: {row['detail']}")
        elif row["state"] != "ok":
            known = False
        if re.search(r"(?:Good|Required) PSUs", row["detail"], re.I) and not counts_present:
            known = False  # A truncated explanation cannot confirm recovery.
            policies_ok = False
        policies_ok = policies_ok and row["state"] == "ok" and not shortage

    for row in result["psus"]:
        state = row["state"]
        if state in BAD_STATES:
            issue("psu", row, "CRITICAL", f"{row['name']}: {state}")
        elif state in {"warning", "warn"}:
            issue("psu", row, "WARNING", f"{row['name']}: {row['detail']}")
        elif state != "ok" and not (state in ABSENT_STATES and (policies_ok or row["name"].upper() in empty_bays)):
            known = False

    absent = [row["name"] for row in result["psus"] if row["state"] in ABSENT_STATES]
    if not result["psus"]:      # 5.0 to 5.5 list none
        absent = sorted(empty_bays)
    only_empty = bool(absent) and {name.upper() for name in absent} <= set(empty_bays) and not issues
    for row in result["leds"]:
        state = row["state"]
        # Up to 5.8 NVUE writes "bad" for every colour but green, amber too. A
        # supply or a fan that has failed is a row of its own.
        if state == "red" or state in BAD_STATES - {"bad"}:
            issue("led", row, "CRITICAL", f"{row['name']} LED: {state}")
        elif state in {"bad", "amber", "orange", "yellow", "warning", "warn"}:     # 5.13 says orange
            issue("led", row, "WARNING", f"{row['name']} LED: {state}" + (f" ({', '.join(absent)} absent)" if absent else ""))
            if only_empty:
                issues[-1]["quiet"] = True
        elif state not in {"green", "ok"}:
            known = False

    for rows in (result["psus"], result["redundancy"], result["leds"]):
        if len({row["name"] for row in rows}) != len(rows):
            known = False
    result["complete"] = closed and source_ok and bool(result["psus"]) and known
    if issues:
        result["grade"] = "CRITICAL" if any(i["severity"] == "CRITICAL" for i in issues) else "WARNING"
        result["summary"] = "; ".join(i["message"] for i in issues)
    elif result["complete"]:
        result["grade"] = "EXCELLENT"
        result["summary"] = "PSU status OK" + ("; redundancy OK" if policies_ok else "")
    if result["complete"]:
        result["collection_status"] = "current"
    elif result["psus"] or result["redundancy"] or result["leds"]:
        result["collection_status"] = "partial"
        if not issues:
            result["summary"] = "PSU status incomplete or unrecognized"
    return result


# NFA's own limits know the CPU and the ASIC only. "high" is above the maximum
# of that sensor; at "critical" a switch turns itself off after a minute. A leak
# of the coolant is "leak" or "alert", by the release, and "bad" to smonctl.
SENSOR_ALARMS = {("temperature", "high"): "WARNING", ("temperature", "critical"): "CRITICAL",
                 ("leakage", "alert"): "CRITICAL", ("leakage", "leak"): "CRITICAL",
                 ("leakage", "bad"): "CRITICAL"}
SENSOR_GOOD = {"ok", "good", "normal", "low"}


def parse_sensor_alarms(content):
    """The temperature and leakage sensors that the switch itself calls out of range.

    ``unread`` are the sensors that the switch lists and cannot read ("bad",
    "absent"): they are no alarm, and do not end one either.
    """
    result = {"sensors": [], "unread": [], "issues": [], "grade": None, "complete": False,
              "summary": "Sensors OK"}
    block, closed, _ = content.partition(START)[2].partition(END)
    for line in NAMES_ONLY.sub("", block).splitlines():
        found = environment_row(line)
        if not found or found[1].lower() not in ("temperature", "leakage"):
            continue
        name, kind, state = found[0], found[1].lower(), found[2].split()[0].lower()
        severity = SENSOR_ALARMS.get((kind, state))
        result["sensors" if severity or state in SENSOR_GOOD else "unread"].append(
            {"name": name, "state": state})
        if severity:
            result["issues"].append({"kind": "sensor", "name": name, "severity": severity,
                                     "message": f"{name}: {state}" + (" (leak)" if kind == "leakage" and state != "leak" else "")})
    source_ok = re.findall(r"^" + re.escape(SOURCE) + r"(\S+)\s*$", block, re.M) == ["OK"]
    result["complete"] = bool(closed) and source_ok and bool(result["sensors"])
    if result["issues"]:
        result["grade"] = max((i["severity"] for i in result["issues"]), key=("WARNING", "CRITICAL").index)
        result["summary"] = "; ".join(i["message"] for i in result["issues"])
    elif result["complete"]:
        result["grade"] = "EXCELLENT"
    return result


# The limits of the switch's own sysmonitor. It writes a line to the log when
# / passes one of them, and none for as long as the disk stays full.
DISK_LIMITS = ((95, "CRITICAL"), (90, "WARNING"))
# How far inside its limit a disk, a memory, a temperature or an efficiency
# has to be before its Warning or Critical ends.
LIMIT_MARGIN = 3
# A time service needs some minutes to set the clock.
CLOCK_PATIENCE_SECONDS = 30 * 60


def time_off(seconds):
    """"3 minutes ahead" for 190, "2 hours behind" for -7300, None below a minute: the login takes some seconds."""
    for length, unit in ((86400, "day"), (3600, "hour"), (60, "minute")):
        if abs(seconds) >= length * (2 if length > 60 else 1):
            count = abs(seconds) // length
            return f"{count} {unit}{'s' if count > 1 else ''} {'ahead' if seconds > 0 else 'behind'}"
    return None


def held_grade(grade, told, value, warning, critical, share=0):
    """``grade``, or the worse one of the last sample while ``value`` is still near the limit that gave it.

    A value at its limit passes it both ways all day, each time with a
    message. ``share``: near is this part of the limit and not LIMIT_MARGIN.
    Where low values are bad, value and limits are given with a minus.
    """
    rank = {"WARNING": 1, "CRITICAL": 2}
    for limit, was in ((critical, "CRITICAL"), (warning, "WARNING")):
        if (rank.get(told, 0) >= rank[was] > rank.get(grade, 0)
                and value >= limit - (abs(limit) * share or LIMIT_MARGIN)):
            return was
    return grade


def last_grades(history, limits_then=None, limits=None):
    """The Warning and Critical values of a switch in its last entry of hardware_history.json.

    With ``limits``, those of now, a value whose limits were changed since is
    left out: the old limit holds no grade.
    """
    entry = history[-1] if isinstance(history, list) and history else None
    grades = entry.get("grades") if isinstance(entry, dict) else None
    then = limits_then if isinstance(limits_then, dict) else {}
    changed = {name for name, values in (limits or {}).items() if then.get(name) != list(values)}
    return {name: grade for name, grade in grades.items()
            if grade in ("WARNING", "CRITICAL") and name not in changed} if isinstance(grades, dict) else {}


def parse_upkeep(content, told=None):
    """The disks and the clock of the switch, in the shape of its other parts.

    Nothing says whether PTP has set the clock, so such a switch has none in
    the result. The disks are judged without it: how full each is ("/var"),
    how many of its files it can still have ("/var files") and whether it can
    be written at all ("/var mount"). ``told``: the grades that the disks had
    in the last sample. ``what`` and ``off`` of a clock: its message without, and
    alone, how far it is from the clock of this server, which is another number
    with each scan.
    """
    result = {"disks": [], "clocks": [], "unread": [], "issues": [], "grade": None, "complete": False,
              "summary": "Disk OK"}
    for name, used in re.findall(r"^DISK_USE: (\S+) (\d+)$", content, re.M):
        severity = held_grade(
            next((grade for limit, grade in DISK_LIMITS if int(used) >= limit), None),
            (told or {}).get(name), int(used), DISK_LIMITS[1][0], DISK_LIMITS[0][0])
        result["disks"].append({"name": name, "used": int(used)})
        if severity:
            result["issues"].append({"kind": "disk", "name": name, "severity": severity,
                                     "message": f"disk {name} {'(in memory) ' if name == '/run' else ''}is {used}% full"})
    for name, used in re.findall(r"^DISK_FILES: (\S+) (\d+)$", content, re.M):
        severity = held_grade(
            next((grade for limit, grade in DISK_LIMITS if int(used) >= limit), None),
            (told or {}).get(name + " files"), int(used), DISK_LIMITS[1][0], DISK_LIMITS[0][0])
        result["disks"].append({"name": name + " files"})
        if severity:
            result["issues"].append({"kind": "disk", "name": name + " files", "severity": severity, "message":
                                     f"disk {name} has {'hardly any' if int(used) < 100 else 'no'} room for more files ({used}% of its inodes used)"})
    for name, state in re.findall(r"^DISK_MOUNT: (\S+) (ro|rw)$", content, re.M):
        # An upgrade looks at the other system partition below /mnt, read-only, and now and then leaves it there
        if re.match(r"/(mnt|media)(/|$)", name) and name != "/mnt/cl-etc":
            continue
        result["disks"].append({"name": name + " mount"})
        if state == "ro":
            result["issues"].append({"kind": "disk", "name": name + " mount", "severity": "CRITICAL", "message": f"disk {name} is read-only"})
    clock = re.search(r"^CLOCK: (yes|no|unknown) (\S+)(?: (\d+))?$", content, re.M)
    if clock:
        uptime = re.search(r"^UPTIME_SECONDS:(\d+)", content, re.M)
        synced, service, running = clock[1], clock[2], int(clock[3] or (uptime[1] if uptime else 0))
        message = None
        if running >= CLOCK_PATIENCE_SECONDS:
            if service == "none":
                message = "no time service sets the clock"
            elif synced == "no" and service not in ("unknown", "ptp4l", "phc2sys"):
                message = "the clock is not synchronized"
        if message:
            ahead = re.search(r"^CLOCK_AHEAD: (-?\d{1,12})$", content, re.M)
            off = time_off(int(ahead[1])) if ahead else None
            result["issues"].append({"kind": "clock", "name": "clock", "severity": "WARNING", "what": message, "off": off,
                                     "message": message + (f", which is {off}" if off and service == "none" else f" and {off}" if off else "")})
        if message or (synced == "yes" and service not in ("none", "unknown")):
            result["clocks"].append({"name": "clock"})
            result["summary"] = "Disk and clock OK"
        elif service not in ("ptp4l", "phc2sys"):
            result["unread"].append({"name": "clock"})
    result["complete"] = bool(result["disks"])
    if result["issues"]:
        result["grade"] = max((i["severity"] for i in result["issues"]), key=("WARNING", "CRITICAL").index)
        result["summary"] = "; ".join(i["message"] for i in result["issues"])
    elif result["complete"]:
        result["grade"] = "EXCELLENT"
    return result


# What a switch runs. Without frr or switchd it does not forward for long. Without neighmgrd the hosts of an
# EVPN fabric age out of its tables, and without rsyslog its log does not reach the log server. "dhcrelay@RED"
# is the relay of a VRF: new devices behind the switch get no address without it
SERVICES = {"frr": "CRITICAL", "switchd": "CRITICAL", **dict.fromkeys(("nvued", "lldpd", "clagd", "dhcrelay", "neighmgrd", "rsyslog"), "WARNING")}
START_PATIENCE_SECONDS = 600


def parse_services(content):
    """The services that start with the switch and do not run now, in the shape of its other parts.

    One that runs and hangs is named as well, for the two that were asked something. One that
    somebody switched off is not missed. clagd is needed on a switch with an MLAG peer,
    whatever systemd says of it: without one it ends by itself, with status 5. None of these has a
    condition, so "no" is a service that nobody has started since the boot: one that it needs failed.
    """
    result = {"services": [], "issues": [], "grade": None, "complete": False, "summary": "All services run"}
    section = content.partition("===SYS_WATCHDOG_START===")[2].partition("===SYS_WATCHDOG_END===")[0]
    peers = re.search(r"^CLAGD_PEERS: (\d+)$", section, re.M)
    uptime = re.search(r"^UPTIME_SECONDS:(\d+)", section, re.M)
    hang = re.findall(r"^NO_ANSWER: (\w+)$", section, re.M)
    kind = lambda name: "dhcrelay" if name.startswith("dhcrelay") else name
    for block in re.split(r"\n\s*\n", section):
        fields = dict(re.findall(r"^(\w+)=(.*?)\s*$", block, re.M))
        name = fields.get("Id", "").replace(".service", "")
        if kind(name) not in SERVICES or "ActiveState" not in fields:
            continue
        result["services"].append({"name": name})
        wanted = fields.get("UnitFileState", "").startswith("enabled")
        if name == "clagd":
            wanted = bool(peers and int(peers[1])) and fields.get("ExecMainStatus") != "5"
        started = fields.get("ConditionResult") == "yes"
        if (wanted and fields["ActiveState"] in ("inactive", "failed")
                and (started or uptime and int(uptime[1]) >= START_PATIENCE_SECONDS)):
            result["issues"].append({
                "kind": "service", "name": name, "severity": SERVICES[kind(name)],
                "message": f"{name} {'is not running' if started else 'has not started since the boot'}"
                           + (" (failed)" if fields["ActiveState"] == "failed" else "")})
        elif name in hang and fields["ActiveState"] == "active":
            result["issues"].append({"kind": "service", "name": name, "severity": SERVICES[name], "message": f"{name} does not answer"})
    result["complete"] = bool(result["services"])
    if result["issues"]:
        result["issues"].sort(key=lambda issue: list(SERVICES).index(kind(issue["name"])))
        result["grade"] = min((i["severity"] for i in result["issues"]), key=("CRITICAL", "WARNING").index)
        result["summary"] = "; ".join(i["message"] for i in result["issues"])
    elif result["complete"]:
        result["grade"] = "EXCELLENT"
    return result


# Reasons of "nv show system health" that NFA judges itself, and "process", which repeats one of the others
JUDGED_HERE = {"routing", "nvue", "lldpd", "rsyslog", "process", "disk", "var-log", "memory", "cpu", "transceiver"}
SECOND_LOOK_SECONDS = 240


def own_verdict(content):
    """{reason: its words} when the switch calls its own health "Not OK", without what NFA judges itself; None without an answer.

    What is left are services that no page knows (the one that turns the fans up as it gets hot) and the ASIC. A
    virtual switch has few of these services, and up to 5.17 calls each of them a fault. A switch cooled by liquid
    has no fans to control, which 5.16 and 5.17 call one as well.

    A voltage says nothing: NVUE calls rails "failed" on healthy switches of at least seven models. The chips of the
    SN3700's supplies have no such limit, those of SN2700, SN2410 and SN2740 give a limit of 0 V, and SN5400, SN5600
    and SN5600D read one of their processor wrong at the start (known issues 5409916 and 5358735). Of the parts NVUE
    writes the names in capitals, of the services in small letters.
    """
    section, closed, _ = content.partition("===SYSTEM_HEALTH_START===")[2].partition("===SYSTEM_HEALTH_END===")
    try:
        answer = json.loads(section)
        if not closed or answer["status"].upper() not in ("OK", "NOT OK"):
            return None
        # 5.10 to 5.12 follow the light of the switch, and have issues beside an "OK"
        reasons = {} if answer["status"].upper() == "OK" else {name: str(row["issue"]) for name, row in (answer.get("issues") or {}).items()}
    except (ValueError, KeyError, TypeError, AttributeError):
        return None
    virtual = re.search(r"^PLATFORM_VIRT:\s*(\S+)", content, re.M)
    if virtual and virtual[1] not in ("none", "unknown"):
        return {}
    block = NAMES_ONLY.sub("", content.partition(START)[2].partition(END)[0])
    kinds = {row[0]: row[1].lower() for row in map(environment_row, block.splitlines()) if row}
    uptime = re.search(r"^UPTIME_SECONDS:(\d+)", content, re.M)
    stopped = {issue["name"] for issue in parse_services(content)["issues"]}
    found = {}
    for name, state in reasons.items():
        # A part of the switch, by the table of the same scan or by its name
        if (name in JUDGED_HERE or name != "ASIC" and (name in kinds or re.search(r"[A-Z]|psu|fan|temp|sensor|leak|led\b", name))
                or name == "hw-management-tc" and "fan" not in kinds.values()):
            continue
        reset = re.fullmatch(r"Not OK\[\((.*)\)\]", state)
        # Why it started the last time stands in a register until it starts again
        if reset and uptime and int(uptime[1]) > 86400:
            continue
        if name == "forwarding":
            # switchd or the SDK below it. NVUE gives the state of switchd for both: "active (running) since ..."
            if "switchd" not in stopped:
                found[name] = f"sx_sdk is {state}" if state.isalpha() else "sx_sdk is not running"
        else:
            found[name] = f"{name}: {reset[1]}" if reset else f"{name} is {state}" if name not in kinds and state.isalpha() else f"{name}: {state}"
    return found


def follow_own_verdicts(samples, before, expected=()):
    """{switch: {"open": {reason: [first, last look]}, "over": {reason: when}}} after this scan.

    *samples*: {switch: (time, text)}. A reason counts once two scans in a row have seen it, and is "over" for a
    day, for who told it. Of a switch that was not read what counts stays; what was seen once begins anew.
    """
    kept = {}
    for host in {*before, *samples}:
        was = before.get(host) or {}
        opened, over = was.get("open") or {}, was.get("over") or {}
        at, reasons = (samples[host][0], own_verdict(samples[host][1])) if host in samples else (None, None)
        if reasons is None:
            opened = {name: looks for name, looks in opened.items() if looks[1] - looks[0] >= SECOND_LOOK_SECONDS}
        else:
            over = {name: when for name, when in {**over, **dict.fromkeys(opened, at)}.items() if name not in reasons and at - when < 86400}
            opened = {name: [opened.get(name, [at])[0], at] for name in reasons}
        if (opened or over) and (host in samples or not expected or host in expected):
            kept[host] = {"open": opened, "over": over}
    return kept


def judge_own_verdict(content, seen=None):
    """The reasons of own_verdict() that count, in the shape of the other parts. *seen*: what follow_own_verdicts() keeps of the switch."""
    reasons, seen = own_verdict(content), seen or {"open": {}, "over": {}}
    counts = [name for name, (first, last) in seen["open"].items() if last - first >= SECOND_LOOK_SECONDS and name in (reasons or ())]
    result = {"verdicts": [{"name": name} for name in (*counts, *seen["over"])], "unread": [{"name": name} for name in seen["open"] if name not in counts],
              "issues": [{"kind": "verdict", "name": name, "severity": "WARNING", "message": "The switch says: " + reasons[name]} for name in sorted(counts)],
              "grade": None, "complete": reasons is not None, "summary": "The switch calls itself healthy"}
    if result["issues"]:
        result["grade"] = "WARNING"
        result["summary"] = "The switch says: " + "; ".join(reasons[name] for name in sorted(counts))
    elif result["complete"]:
        result["grade"] = "EXCELLENT"
    return result


def read_services(path):
    try:
        return parse_services(Path(path).read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return parse_services("")


def read_upkeep(path, told=None):
    try:
        return parse_upkeep(Path(path).read_text(encoding="utf-8", errors="replace"), told)
    except OSError:
        return parse_upkeep("")


def read_sensor_alarms(path):
    try:
        return parse_sensor_alarms(Path(path).read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return parse_sensor_alarms("")


def read_platform_environment(path, empty_bays=()):
    try:
        return parse_platform_environment(Path(path).read_text(encoding="utf-8", errors="replace"), empty_bays)
    except OSError:
        return parse_platform_environment("")
