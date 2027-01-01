"""BGP per-session and link-flap thresholds shared by the analyzers and Slack alerts."""

import math


DEFAULTS = {
    "bgp_flaps_warning": 1,
    "bgp_flaps_critical": 3,
    "bgp_update_storm_warning": 30,
    "bgp_update_storm_critical": 120,
}


def resolve(configured, warn=None):
    """Zero disables a grade. Clamp inverted enabled grades at warning."""
    limits = DEFAULTS.copy()
    if not isinstance(configured, dict):
        return limits
    for key, fallback in DEFAULTS.items():
        raw = configured.get(key, fallback)
        try:
            value = float(raw)
        except (TypeError, ValueError, OverflowError):
            value = -1
        if not isinstance(raw, bool) and math.isfinite(value) and value >= 0:
            limits[key] = value
        elif warn:
            warn(f"Invalid {key}. Using the default of {fallback}.")
    for metric in ("bgp_flaps", "bgp_update_storm"):
        warning = limits[metric + "_warning"]
        critical = metric + "_critical"
        if 0 < limits[critical] < warning:
            limits[critical] = warning
            if warn:
                warn(f"{critical} is lower than warning. Using {warning:g} for both.")
    return limits


def storm_excess(limits, rate, quiet):
    """Keep an exact threshold hit when subtracting two rounded rates."""
    excess = rate - quiet
    if excess > 0 and math.isfinite(excess):
        # Bound the correction by input precision, never by display digits.
        tolerance = math.ulp(rate) + math.ulp(quiet)
        for tier in ("critical", "warning"):
            limit = limits["bgp_update_storm_" + tier]
            if 0 < limit - excess <= tolerance:
                return limit
    return excess


def source_text(source):
    """"172.31.79.0/31 from leaf-06 comes and goes" of the source of an update storm."""
    (network, origin), count = source["routes"][0], source["count"]
    return f"{network} from {origin} comes and goes" if count == 1 else f"{count} routes come and go, such as {network} from {origin}"


def grade(limits, metric, value):
    """Grade a count or rate using the resolved limits."""
    for severity in ("critical", "warning"):
        limit = limits[metric + "_" + severity]
        if limit > 0 and value >= limit:
            return severity
    return None


def link_flap_limits(configured, warning=10, critical=20):
    """Return the (warning, critical) flaps per hour; zero disables a grade.

    Whole numbers, as the Flap page counts. An enabled critical limit under
    the warning one is raised to it. Raises on a value that is no number.
    """
    values = []
    for key, fallback in (("link_flaps_per_hour", warning), ("link_flaps_critical", critical)):
        value = int(float(configured.get(key, fallback)))
        values.append(value if value >= 0 else fallback)
    warning, critical = values
    return warning, max(critical, warning) if critical else 0
