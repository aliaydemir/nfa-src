"""BGP per-session thresholds shared by the analyzer and Slack alerts."""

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


def grade(limits, metric, value):
    """Grade a count or rate using the resolved limits."""
    for severity in ("critical", "warning"):
        limit = limits[metric + "_" + severity]
        if limit > 0 and value >= limit:
            return severity
    return None
