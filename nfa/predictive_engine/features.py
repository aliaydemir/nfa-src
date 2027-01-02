"""NFA ``monitor-results/`` loader and temporal/cross-entity feature extractor.

Parses real NFA persisted JSON artifacts across all 12 monitoring domains +
BMC + Prometheus/OTEL telemetry (gracefully tolerating missing or partial files
just like ``html/ai_correlate.py``) and computes fixed-order feature vectors
per ``(entity_key, family)``:
  - Rolling OLS slopes & acceleration across short/medium/long windows
  - Log-BER velocity (``d(log10(BER))/dt``)
  - Peer-group anomaly Z-score & robust MAD-score (operational on Day 1 with
    ZERO labeled historical failures)
  - Cross-domain interaction features (``rx_drop * ber_climb``,
    ``fan_rpm_ratio * temp_delta``, ``pfc_pause_accel * hoq_discards``)

Standard library only.
"""

from __future__ import annotations

from array import array
import bisect
from dataclasses import dataclass, field
from datetime import datetime
import itertools
import json
import math
import os
from pathlib import Path
import re
import statistics
import time
from typing import Any, Callable, Mapping, Sequence

from .port_history import TAIL, PortHistory
from .schemas import (
    CongestionPortSample,
    FAMILY_CONGESTION,
    FAMILY_HARDWARE_CONTROL,
    FAMILY_PHYSICAL,
    HardwareControlSample,
    HardwareSensorReading,
    NFASnapshot,
    PhysicalPortSample,
)

# ---------------------------------------------------------------------------
# Fixed-Order Feature Schemas per Domain Family
# ---------------------------------------------------------------------------

PHYSICAL_FEATURE_NAMES: tuple[str, ...] = (
    "rx_power_dbm",
    "tx_power_dbm",
    "link_margin_db",
    "bias_current_ma",
    "module_temp_c",
    "voltage_dev_v",
    "rx_power_slope_24h",
    "rx_power_accel",
    "bias_current_slope_24h",
    "temp_slope_24h",
    "log10_raw_ber",
    "log10_eff_ber",
    "log10_ber_slope_24h",
    "symbol_error_rate_log1p",
    "crc_fcs_error_rate_log1p",
    "flaps_1h",
    "flaps_24h",
    "fabric_mismatch_flags",
    "peer_rx_mad_zscore",
    "cross_rx_drop_x_ber_climb",
)

CONGESTION_FEATURE_NAMES: tuple[str, ...] = (
    "rx_pause_rate_log1p",
    "tx_pause_rate_log1p",
    "rx_pause_slope_1h",
    "tx_pause_slope_1h",
    "pfc_pause_accel",
    "ecn_marked_rate_log1p",
    "ecn_share_percent",
    "ecn_slope_1h",
    "loss_delta_log1p",
    "rx_buffer_full_rate_log1p",
    "rx_buffer_almost_full_rate_log1p",
    "egress_hoq_rate_log1p",
    "egress_hoq_stall_rate_log1p",
    "if_discards_rate_log1p",
    "tx_wait_rate_log1p",
    "culprit_asymmetry",
    "peer_congestion_mad_zscore",
    "cross_pfc_accel_x_hoq",
)

HARDWARE_CONTROL_FEATURE_NAMES: tuple[str, ...] = (
    "max_temp_c",
    "tlimit_margin_c",
    "temp_delta_above_ambient",
    "temp_slope_24h",
    "thermal_resistance_c_per_w",
    "peer_temp_mad_zscore",
    "peer_rth_mad_zscore",
    "fan_rpm_ratio",
    "fan_min_cohort_ratio",
    "fan_failed_count",
    "cross_fan_rpm_x_temp_delta",
    "psu_efficiency_deficit",
    "psu_fault_flag",
    "load_per_core",
    "memory_pct",
    "bmc_anomaly_count",
    "bgp_down_ratio",
    "bgp_flap_velocity",
    "evpn_mh_desync_count",
    "route_churn_score",
    "dup_mac_ip_rate",
    "syslog_error_velocity",
)

FEATURE_NAMES_BY_FAMILY: dict[str, tuple[str, ...]] = {
    FAMILY_PHYSICAL: PHYSICAL_FEATURE_NAMES,
    FAMILY_CONGESTION: CONGESTION_FEATURE_NAMES,
    FAMILY_HARDWARE_CONTROL: HARDWARE_CONTROL_FEATURE_NAMES,
}

# Regex matching topology.dot edges identically to html/ai_correlate.py
_DOT_ENDPOINT = r'(?:"([^"]+)"|([A-Za-z0-9_.\-]+))\s*:\s*(?:"([^"]+)"|([A-Za-z0-9_./\-]+))'
_DOT_EDGE_RE = re.compile(_DOT_ENDPOINT + r"\s*--\s*" + _DOT_ENDPOINT)


# ---------------------------------------------------------------------------
# Small safe parsers (aligned with ai_correlate.py)
# ---------------------------------------------------------------------------


def _load_json(path: Path) -> Any:
    try:
        with path.open("r", encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, UnicodeError, ValueError):
        return None


def _port_history_shards(root, directory, legacy_file, legacy_history, legacy_current=None, ports_of=None):
    """Yield one switch's history and current records, or the old single-file layout.

    With ``ports_of`` only those of the switches that it names.
    """
    shard_dir = root / directory
    sharded = shard_dir.is_dir()
    paths = sorted(shard_dir.glob("*.json")) if sharded else (root / legacy_file,)
    for path in paths:
        if sharded and ports_of is not None and path.stem not in ports_of:
            continue
        payload = _load_json(path)
        if not isinstance(payload, dict):
            continue
        history = payload.get("history" if sharded else legacy_history)
        current = payload.get("current" if sharded else legacy_current)
        history = history if isinstance(history, dict) else {}
        current = current if isinstance(current, dict) else {}
        if ports_of is not None and not sharded:
            history, current = (
                {key: rec for key, rec in records.items() if _split_port_key(key)[0] in ports_of}
                for records in (history, current)
            )
        yield history, current


def _num(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        res = float(value)
    except (OverflowError, TypeError, ValueError):
        return None
    return res if math.isfinite(res) else None


# A session idling on 3 s keepalives receives 20 msgs/min, and the BGP
# analyzer used to record that plus ordinary churn as an "update storm".
# Storm events written since carry the rate above the session's quiet rate;
# an older one counts only when it was at least 30 above those keepalives.
_LEGACY_STORM_MIN_RATE = 50.0

# The quiet rate the BGP analyzer once assumed for a session until it fell
# under it. A session that never did was a storm in every collection: on a
# fabric of 572 switches the same 792 sessions were, at a steady 82 msgs/min,
# and 235 devices carried the full score for "update storm velocity". The
# analyzer now holds a session against its own lowest rate and records that
# rate with the storm; a storm recorded without it and exactly this far above
# quiet was judged against the assumption and does not count.
_ASSUMED_STORM_QUIET_RATE = 20.0


def _storm_above_keepalives(above_quiet: Any, rate: Any, quiet: Any = None) -> bool:
    if above_quiet is None:
        value = _num(rate)
        return value is not None and value >= _LEGACY_STORM_MIN_RATE
    if quiet is not None:
        return True
    total, above = _num(rate), _num(above_quiet)
    if total is None or above is None:
        return True
    return abs(total - above - _ASSUMED_STORM_QUIET_RATE) >= 0.15


def _gap_before(collections: Sequence[float], ts: float) -> float | None:
    """Seconds from the collection before the one at ``ts`` to ``ts``."""
    earlier = [t for t in collections if t < ts - 60.0]
    return ts - max(earlier) if earlier else None


def _share_of_last_hour(gap_seconds: float | None) -> float:
    """The share of what a collection found that belongs to its last hour.

    A collection counts the sessions that dropped since the one before it.
    Ten minutes apart, those are drops of the last hour. On a fabric whose
    collections were started by hand, one came 10.3 hours after the last:
    five drops of a session in that time were "5 flaps in the last hour" and
    made a finding critical. Drops found over more than an hour are taken to
    be spread evenly over it.
    """
    if gap_seconds is None or gap_seconds <= 3600.0:
        return 1.0
    return 3600.0 / gap_seconds


def _int(value: Any) -> int | None:
    n = _num(value)
    if n is None:
        return None
    return int(round(n))


def _epoch(value: Any, fallback: float | None = None) -> float | None:
    n = _num(value)
    if n is not None:
        if n > 10_000_000_000:
            n /= 1000.0
        return n if n > 0 else fallback
    text = str(value or "").strip()
    if not text:
        return fallback
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(text).timestamp()
    except (ValueError, OverflowError, OSError):
        return fallback


def _measured(entries: Sequence[Any], ref_now: float) -> list[tuple[float, Mapping[str, Any]]]:
    """The entries of a history with their times, but none of a clock that was ahead.

    Entries are appended as they are taken. One dated later than an entry behind
    it, or in the future, is of a time when the clock of the server was ahead.
    The newest sample of a port says what is recent, so it would make every
    present reading look old until that time comes.
    """
    latest = ref_now + SAME_COLLECTION_SECONDS
    found = []
    for entry in reversed(entries):
        ts = _epoch(entry.get("timestamp"), ref_now) if isinstance(entry, dict) else None
        if ts is not None and ts <= latest:
            latest = ts
            found.append((ts, entry))
    found.reverse()
    return found


def _split_port_key(key: str) -> tuple[str, str]:
    text = str(key or "")
    if ":" in text:
        dev, port = text.split(":", 1)
        return dev.strip(), port.strip()
    return text.strip(), ""


def _norm_grade(value: Any) -> str:
    text = str(value or "").strip().lower()
    if "." in text:
        prefix, rest = text.split(".", 1)
        if prefix in ("opticalhealth", "bergrade", "bgpstate", "flapstatus"):
            return rest
    # An optical port that is shut or was never connected has no link: for a trend that is "down"
    return "down" if text == "unused" else text


def _infer_role(device: str) -> str:
    """Return a neutral default role without hostname-pattern heuristics.

    Peer grouping uses hardware ``device_model`` whenever available, falling
    back to this generic bucket so the engine stays topology- and naming-agnostic.
    """
    _ = device
    return "device"


def _parse_float_list(value: Any) -> list[float]:
    if isinstance(value, list):
        out = []
        for item in value:
            v = _num(item)
            if v is not None:
                out.append(v)
        return out
    if isinstance(value, str):
        out = []
        for tok in value.replace(",", " ").split():
            v = _num(tok)
            if v is not None:
                out.append(v)
        return out
    return []


# ---------------------------------------------------------------------------
# Statistical / Temporal Math Primitives (Pure Python)
# ---------------------------------------------------------------------------


def safe_log10_ber(ber: float | None, floor: float = 1e-15) -> float:
    """Convert raw/effective BER into log10 space (``1e-12 -> -12.0``)."""
    if ber is None or not math.isfinite(ber) or ber <= 0.0:
        return math.log10(floor)
    return math.log10(max(ber, floor))


# The BER from which a reading is a point of a trend. One error in 10^12 bits
# is what a link is asked to stay under; a reading below it says the link is
# cleaner than that, by how much depends on how long the switch has counted.
# On a fabric whose links had come up again in the night three ports read
# 1e-14 in the first collections after it and 1e-13 to 8e-13 in the evening:
# "climbing BER velocity (+2.02 decades/24h)", 11 to 16 points each, and with
# the flaps of that night a finding.
BER_TREND_FLOOR = 1e-12


def ber_was_measured(ber: float | None, floor: float = 1e-15) -> bool:
    """Whether a BER reading is an error ratio a switch measured.

    A reading of zero, or of the 15E-255 a switch prints for it, says that no
    errors were counted since the link came up or its counters were cleared.
    How far under the next reading the BER was, it does not say: read as
    10^-15 it turns the reading after it into a climb of eight decades. On a
    fabric with real transceivers a port read zero once and then 2e-7 five
    times and 9e-8 three times; its BER had fallen all day, "climbed 6.95
    decades a day" and made the port a critical finding. Such a reading is
    no point of a trend.
    """
    return ber is not None and math.isfinite(ber) and ber > floor


def linear_slope(timestamps: Sequence[float], values: Sequence[float], *, unit_seconds: float = 86400.0) -> float:
    """Ordinary least-squares slope expressed in value-change per ``unit_seconds``."""
    pairs = [
        (float(t), float(v))
        for t, v in zip(timestamps, values)
        if t is not None and v is not None and math.isfinite(t) and math.isfinite(v)
    ]
    if len(pairs) < 2:
        return 0.0
    pairs.sort(key=lambda p: p[0])
    return _fitted_slope(pairs, unit_seconds)


def _fitted_slope(pairs: Sequence[tuple[float, float]], unit_seconds: float) -> float:
    """The least-squares slope of two or more finite ``(time, value)`` pairs
    in time order: what linear_slope makes of them, without reading them
    again. The windows of a series are fitted many times over."""
    t0 = pairs[0][0]
    xs = [(t - t0) / unit_seconds for t, _ in pairs]
    ys = [v for _, v in pairs]
    span = xs[-1] - xs[0]
    if span <= 1e-6:
        return 0.0
    n = len(xs)
    mx = sum(xs) / n
    my = sum(ys) / n
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    den = sum((x - mx) ** 2 for x in xs)
    if den <= 1e-12:
        return 0.0
    return num / den


def slope_standard_error(
    timestamps: Sequence[float],
    values: Sequence[float],
    *,
    unit_seconds: float = 86400.0,
    min_scatter: float = 0.0,
) -> float:
    """Standard error of the least-squares slope, in value-change per ``unit_seconds``.

    The scatter of the values about the fitted line is taken to be at least
    ``min_scatter``. Two samples leave no scatter to measure: for them it is
    ``min_scatter`` alone.
    """
    pairs = [
        (float(t), float(v))
        for t, v in zip(timestamps, values)
        if t is not None and v is not None and math.isfinite(t) and math.isfinite(v)
    ]
    if len(pairs) < 2:
        return 0.0
    pairs.sort(key=lambda p: p[0])
    t0 = pairs[0][0]
    xs = [(t - t0) / unit_seconds for t, _ in pairs]
    ys = [v for _, v in pairs]
    n = len(xs)
    mx = sum(xs) / n
    my = sum(ys) / n
    den = sum((x - mx) ** 2 for x in xs)
    if den <= 1e-12:
        return 0.0
    slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / den
    scatter = 0.0
    if n > 2:
        residual = sum((y - my - slope * (x - mx)) ** 2 for x, y in zip(xs, ys))
        scatter = math.sqrt(residual / (n - 2))
    return max(scatter, min_scatter) / math.sqrt(den)


# The least time the samples behind a per-day slope have to span.
DAILY_SLOPE_MIN_SPAN_SECONDS = 2 * 3600.0

# The longest time the counters of a PFC/ECN sample may span for the sample to
# say what a port does now. Its rates are counts divided by that time. On a
# fabric whose collections were hours apart a night of load, over before the
# next collection, read as 14 pause frames a second "now" on 16,006 ports;
# the 21 ports of one switch that the collection after it was the first to
# read (their counters then spanned 8.6 hours, their neighbours' nine
# minutes) stood out against a quiet fabric and were graded critical.
CONGESTION_SAMPLE_MAX_SPAN_SECONDS = 2 * 3600.0


def spans_too_long(sample: CongestionPortSample) -> bool:
    """Whether a PFC/ECN sample covers too long a time to be a reading of now.

    Such a sample is an average over hours: the port is not scored on it, it
    is no peer of ports that were read over minutes, and it is no point of a
    trend.
    """
    return sample.sample_duration_seconds > CONGESTION_SAMPLE_MAX_SPAN_SECONDS


def _usable_congestion(sample: CongestionPortSample) -> bool:
    return (sample.sample_status not in {"collection_error", "first_sample"}
            and sample.signal not in {"collection_error", "first_sample"}
            and not spans_too_long(sample))


# The readings an entry of the optical history holds for a sample.
_OPTICAL_HISTORY_READINGS = (
    "rx_power_dbm",
    "tx_power_dbm",
    "bias_current_ma",
    "temperature_c",
    "voltage_v",
    "link_margin_db",
    "link_margin_ref_dbm",
)

# Only an actual congestion measurement can advance that family's latest
# reading. The same telemetry feed can carry CRC, octets and unrelated data.
_CONGESTION_RATES = {
    "rx_buffer_full": "rx_buffer_full_rate",
    "rx_buffer_almost_full": "rx_buffer_almost_full_rate",
    "discards_egress_hoq": "egress_hoq_rate",
    "discards_egress_hoq_stall": "egress_hoq_stall_rate",
    "if_in_discards": "if_in_discards_rate",
    "if_out_discards": "if_out_discards_rate",
    "ether_stats_drop_events": "drop_events_rate",
    "tx_wait": "tx_wait_rate",
    "dot3_in_pause_frames": "rx_pause_rate",
    "dot3_out_pause_frames": "tx_pause_rate",
    "performance_marked_packets": "ecn_marked_rate",
}
_STRUCTURED_RATES = {
    **{field: "cumulus_nvswitch_interface_" + suffix for suffix, field in _CONGESTION_RATES.items()},
    "ar_congestion_changes_rate": "cumulus_nvswitch_ar_congestion_changes_total",
}


# The counters of a PFC/ECN history record that a quiet port has at zero.
_PLAIN_QUIET_COUNTERS = (
    "rx_pause_frames",
    "tx_pause_frames",
    "ecn_marked_frames",
    "tx_uc_buffer_discards",
    "wred_discards",
)

# The fewest leading records of a port's PFC/ECN history that are worth
# putting away unbuilt.
_PLAIN_QUIET_MIN_RECORDS = 8


def _plain_quiet_seconds(rec: Any) -> float | None:
    """The length of a PFC/ECN history record that says nothing but that the
    port was quiet over it, ``None`` for any other record.

    Such a record makes a sample that differs from an empty one by its time
    and its length alone, and that counts as a reading: it was analyzed and
    spans no more than CONGESTION_SAMPLE_MAX_SPAN_SECONDS.
    """
    if not isinstance(rec, dict):
        return None
    if rec.get("sample_status") != "analyzed" or rec.get("signal") != "quiet":
        return None
    if rec.get("ecn_share_percent") or rec.get("loss_delta") or rec.get("rates"):
        return None
    deltas = rec.get("deltas")
    if deltas:
        if not isinstance(deltas, dict):
            return None
        for name in _PLAIN_QUIET_COUNTERS:
            if deltas.get(name):
                return None
    seconds = max(_num(rec.get("sample_duration_seconds")) or 600.0, 1.0)
    if seconds > CONGESTION_SAMPLE_MAX_SPAN_SECONDS:
        return None
    return seconds


def _plain_quiet_samples(stored: tuple[str, str, Sequence[float], Sequence[float]]) -> list[CongestionPortSample]:
    """The samples that the plain quiet records of a port's history make."""
    device, port, stamps, lengths = stored
    role = _infer_role(device)
    samples = []
    for stamp, seconds in zip(stamps, lengths):
        sample = CongestionPortSample(device=device, port=port, timestamp=stamp, device_role=role)
        sample.sample_duration_seconds = seconds
        samples.append(sample)
    return samples


_PFC_RATE_FIELDS = ("rx_pause", "tx_pause", "ecn_marked")

# Pause frames a second that a port may have all day. One frame holds a port of
# 400 Gb/s for 84 microseconds at most, a hundred of them for 1 % of the time: a
# lossless fabric with traffic does that, and 17 of its 640 ports were a warning.
HEALTHY_PAUSE_RATE = 100.0


def _pauses(*rates: float) -> float:
    """log1p of the pause frames a second above what a healthy port has."""
    return math.log1p(sum(max(0.0, rate - HEALTHY_PAUSE_RATE) for rate in rates))


def _rate_span_seconds(row: Mapping[str, Any]) -> float:
    """The time the rates of a PFC/ECN export row were measured over.

    A counter can have an older baseline than the port. The count divided
    by its rate gives that counter's span, even on older exports that did
    not carry the port's measurement interval.
    """
    spans = []
    for field in _PFC_RATE_FIELDS:
        count, rate = _num(row.get(field + "_delta")), _num(row.get(field + "_rate"))
        if count and rate and count > 0 and rate > 0:
            spans.append(count / rate)
    return max(spans, default=0.0)


def _pfc_export_time(
    row: Mapping[str, Any], generated_at: float, snapshot: NFASnapshot, key: str
) -> float:
    """Prefer the switch reading's time to the time the report was written."""
    stamp = _epoch(row.get("timestamp"))
    if stamp is not None:
        return stamp
    # Older reports have no measurement timestamp. Reuse an active history
    # record only when the complete set of counters and its status agree.
    # Silence alone cannot identify a reading.
    counters = ("rx_pause_delta", "tx_pause_delta", "ecn_marked_delta", "loss_delta")
    if not all(name in row for name in counters) or not any(row[name] for name in counters):
        return generated_at
    series = snapshot.congestion.get(key)
    if not series:
        return generated_at
    latest = series[-1]
    if (latest.timestamp > generated_at
            or latest.sample_status != row.get("sample_status")
            or latest.signal != row.get("signal")
            or any(getattr(latest, name) != _int(row[name]) for name in counters)):
        return generated_at
    # Identical counts over different intervals are different observations.
    # History rounds a duration to milliseconds before recomputing the rate.
    for name in ("rx_pause_rate", "tx_pause_rate", "ecn_marked_rate"):
        rate = _num(row.get(name))
        if rate is not None and not math.isclose(rate, getattr(latest, name) or 0.0, rel_tol=0.001):
            return generated_at
    return latest.timestamp


# A laser bias slope counts when it is this many standard errors of its own
# fit from zero, and the readings are taken to scatter by at least this share
# of their level. On a fabric with real transceivers the readings of healthy
# lasers scattered by up to about 0.6% of their level (2 mA at 320 mA) within
# forty minutes; a slope of more than 1 mA a day was read out of that on
# 4,479 of 32,726 ports, as often falling as rising.
BIAS_SLOPE_MIN_STANDARD_ERRORS = 3.0
BIAS_READING_SCATTER_FRACTION = 0.005

# An RX power slope counts when it is this many standard errors of its own
# fit from zero, with the readings taken to scatter by at least this many dB.
# On a fabric with real transceivers RX readings scattered about their line
# by a median 0.007 dB (0.044 dB at the 99.9th percentile), and six of the
# ten findings that cited a falling RX power had moved less than 0.2 dB all
# day: a step or two of the reading, read as a decay per day.
RX_SLOPE_MIN_STANDARD_ERRORS = 3.0
RX_READING_MIN_SCATTER_DB = 0.05


def link_was_down(sample: PhysicalPortSample) -> bool:
    """Whether a sample was taken while the port's link was down.

    Its receiver then reads the dark floor (-40 dBm) and its counters no
    errors: not a reading of a working link, so not a point of a trend. A
    port that came up during the day otherwise climbed tens of dB of RX
    power and decades of BER a day.
    """
    return sample.health_status == "down" or str(sample.link_state or "").strip().lower() == "down"


# The analyzers of one collection stamp their readings of a port seconds
# apart, and the loader takes readings this close for one sample.
SAME_COLLECTION_SECONDS = 120.0


def since_the_last_flap(
    samples: Sequence[PhysicalPortSample], last_flap: float | None
) -> list[PhysicalPortSample]:
    """The samples of a port's link as it now is: those from its last flap on.

    A link that came up again has trained anew, and what its BER then reads
    is another level, not the next point of a trend. On a fabric with real
    transceivers 108 BER readings differed from the one before with a flap
    of the port between the two, 54 up and 54 down, 66 of them by more than
    one step of the reading; of the 210 that differed with no flap between,
    none moved more than one step. A port to a server that was being
    installed read 5e-12 three times, 1e-10 three times and 1e-11 twice, each
    level after more flaps, and the line through them was "climbing BER
    velocity (+0.59 decades/24h)".

    ``last_flap`` is the time of the collection that counted the port's
    newest flap: its own readings were taken with the link up again, the
    ones before it were not.
    """
    if last_flap is None:
        return list(samples)
    return [s for s in samples if s.timestamp >= last_flap - SAME_COLLECTION_SECONDS]


def ber_reading_step(log10_ber: float) -> float:
    """The step, in decades, from a BER reading up to the next one a switch reports.

    A switch reports its raw BER as a whole coefficient and a power of ten:
    2e-7, then 3e-7, with nothing between them. Readings one such step apart
    may differ by next to nothing, so they are no trend. On a fabric with
    real transceivers 21 of the 59 ports whose BER climbed more than 0.45
    decades a day had moved one step, and a single step in the newest reading
    (2e-7 to 3e-7) was read as +1.15 decades a day and made a finding
    critical.

    A reading that carries more digits (a ratio of two counters) has no step:
    ``0.0``.
    """
    if not math.isfinite(log10_ber):
        return 0.0
    mantissa = 10.0 ** (log10_ber - math.floor(log10_ber))
    digit = round(mantissa)
    if abs(mantissa - digit) > 1e-6:
        return 0.0
    if digit >= 10:
        # 1eN, a hair under the next power of ten in floating point.
        digit = 1
    return math.log10((digit + 1) / digit)


def windowed_slopes(
    timestamps: Sequence[float],
    values: Sequence[float],
    *,
    unit_seconds: float = 86400.0,
    min_standard_errors: float = 0.0,
    scatter_fraction: float = 0.0,
    min_scatter: float = 0.0,
    reading_step: Callable[[float], float] | None = None,
    hold_one_out: bool = False,
    one_move_is_no_slope: bool = False,
) -> tuple[float, float, float, float]:
    """Return ``(short_slope, medium_slope, long_slope, acceleration)``.

    - ``short``: last 6 hours (or newest 3 samples if sparse)
    - ``medium``: last 24 hours (or full series)
    - ``long``: last 72 hours (or full series)
    - ``acceleration``: ``recent_half_slope - earlier_half_slope``

    A per-day slope whose samples span less than
    ``DAILY_SLOPE_MIN_SPAN_SECONDS`` is ``0.0``.

    With ``min_standard_errors`` a slope of a window is ``0.0`` unless it is
    that many standard errors of its fit from zero; the samples of the window
    are taken to scatter by at least ``min_scatter``, or ``scatter_fraction``
    of their median when that is more.

    With ``reading_step`` a slope of a window is ``0.0`` unless its readings
    differ by more than one step of the reading: what the function gives for
    the lowest reading of the window.

    With ``hold_one_out`` a slope of a window is ``0.0`` unless it stands, by
    all of the above and with the same sign, on every set of the window's
    samples that leaves one of them out: one reading does not make a trend.
    With ``one_move_is_no_slope`` too, each of those sets has to be more than
    one move: a second move rests on no single reading either.

    With ``one_move_is_no_slope`` a slope of a window is ``0.0`` when its
    readings sit on two levels: those before one of them and those from it
    on each spread by no more than twice the scatter of a reading
    (``min_scatter``, or ``scatter_fraction`` of their median when that is
    more) or, with ``reading_step``, by no more than one step of the reading,
    and the two levels tell the readings at least as well as the line does.
    The level moved once and has held since: nothing is on its way anywhere.

    The acceleration is held to none of these.
    """
    pairs = [
        (float(t), float(v))
        for t, v in zip(timestamps, values)
        if t is not None and v is not None and math.isfinite(t) and math.isfinite(v)
    ]
    if len(pairs) < 2:
        return 0.0, 0.0, 0.0, 0.0
    pairs.sort(key=lambda p: p[0])
    t_end = pairs[-1][0]

    # A slope per day (86400s) needs samples at least two hours apart. Two
    # collections ten minutes apart multiply one 0.01 dB step of a
    # transceiver's reading by 135: every port whose reading moved one step
    # down then showed a decay of 1.35 dB a day. Samples that span less are
    # no slope, in every window, whether a deployment is new or a gap in the
    # history left only its newest samples.
    min_span = DAILY_SLOPE_MIN_SPAN_SECONDS if unit_seconds >= 86400.0 else 0.0

    def _spans_enough(sub: Sequence[tuple[float, float]]) -> bool:
        return min_span <= 0.0 or (len(sub) >= 2 and (sub[-1][0] - sub[0][0]) >= min_span)

    def _judged_slope(sub: Sequence[tuple[float, float]]) -> float:
        """The slope of these samples, ``0.0`` when it does not stand."""
        if not _spans_enough(sub):
            return 0.0
        slope = _fitted_slope(sub, unit_seconds) if len(sub) >= 2 else 0.0
        if slope == 0.0:
            return slope
        times = [p[0] for p in sub]
        readings = [p[1] for p in sub]
        if reading_step is not None and slope != 0.0:
            lowest = min(readings)
            if max(readings) - lowest <= reading_step(lowest) + 1e-9:
                return 0.0
        if min_standard_errors > 0.0 and slope != 0.0:
            error = slope_standard_error(
                times,
                readings,
                unit_seconds=unit_seconds,
                min_scatter=max(min_scatter, scatter_fraction * abs(statistics.median(readings))),
            )
            if abs(slope) < min_standard_errors * error:
                return 0.0
        return slope

    def _moved_once(sub: Sequence[tuple[float, float]]) -> bool:
        """Whether these samples are two levels rather than a line."""
        count = len(sub)
        if count < 3:
            return False
        readings = [p[1] for p in sub]
        spread = 2.0 * max(min_scatter, scatter_fraction * abs(statistics.median(readings)))
        xs = [(p[0] - sub[0][0]) / unit_seconds for p in sub]
        slope = _fitted_slope(sub, unit_seconds)
        mx = sum(xs) / count
        my = sum(readings) / count
        off_the_line = sum((y - my - slope * (x - mx)) ** 2 for x, y in zip(xs, readings))

        # Every cut is judged from running lows, highs and sums: the window
        # is read once, however many samples it holds.
        low_to, high_to, sum_to, squares_to = [0.0] * count, [0.0] * count, [0.0] * count, [0.0] * count
        low = high = readings[0]
        total = squares = 0.0
        for index, reading in enumerate(readings):
            low, high = min(low, reading), max(high, reading)
            centered = reading - my
            total += centered
            squares += centered * centered
            low_to[index], high_to[index], sum_to[index], squares_to[index] = low, high, total, squares
        low_from, high_from = [0.0] * count, [0.0] * count
        low = high = readings[-1]
        for index in range(count - 1, -1, -1):
            low, high = min(low, readings[index]), max(high, readings[index])
            low_from[index], high_from[index] = low, high

        def _is_level(lowest: float, highest: float) -> bool:
            allowed = spread
            if reading_step is not None:
                allowed = max(allowed, reading_step(lowest) + 1e-9)
            return highest - lowest <= allowed

        for cut in range(1, count):
            if not _is_level(low_to[cut - 1], high_to[cut - 1]) or not _is_level(low_from[cut], high_from[cut]):
                continue
            before, after = cut, count - cut
            sum_before, sum_after = sum_to[cut - 1], total - sum_to[cut - 1]
            off_the_levels = (
                squares_to[cut - 1] - sum_before * sum_before / before
                + (squares - squares_to[cut - 1]) - sum_after * sum_after / after
            )
            if off_the_levels <= off_the_line + 1e-12:
                return True
        return False

    def _slice_slope(window_sec: float, min_pts: int = 2) -> float:
        sub = [p for p in pairs if t_end - p[0] <= window_sec]
        if len(sub) < min_pts or not _spans_enough(sub):
            sub = [p for p in pairs if t_end - p[0] <= max(window_sec, 24 * 3600.0)]
            if len(sub) < min_pts:
                sub = pairs[-min(len(pairs), max(min_pts, 3)) :]
        slope = _judged_slope(sub)
        if one_move_is_no_slope and slope != 0.0 and _moved_once(sub):
            # A receiver that read 3.93 dBm five times and 2.52 dBm in the
            # three collections after, the last of them eight hours on, was
            # "sloping down 3.07 dB a day": one move, told as a line.
            return 0.0
        if hold_one_out and slope != 0.0:
            # A receiver that read 1.3 dB high once and then its usual level
            # again had "fallen" 14 dB a day: three readings in the window,
            # the slope all in the first. Without any one reading the rest
            # must still say the same.
            #
            # And the rest must be more than one move. A port's BER read
            # 5e-12 three times, 1e-10 three times and then, the link having come
            # up again, 1e-11: no longer two levels, and "+1.52 decades a
            # day" by a line through a rise and a fall. Without the newest
            # reading it was one move, as it had been the collection before.
            for skip in range(len(sub)):
                held = sub[:skip] + sub[skip + 1 :]
                rest = _judged_slope(held)
                if rest == 0.0 or (rest > 0.0) != (slope > 0.0):
                    return 0.0
                if one_move_is_no_slope and _moved_once(held):
                    return 0.0
        return slope

    short_s = _slice_slope(6 * 3600.0, min_pts=2)
    med_s = _slice_slope(24 * 3600.0, min_pts=2)
    long_s = _slice_slope(72 * 3600.0, min_pts=2)

    accel = 0.0
    if len(pairs) >= 4:
        mid = len(pairs) // 2
        early = pairs[: mid + 1]
        late = pairs[mid:]
        if _spans_enough(early) and _spans_enough(late):
            s_early = _fitted_slope(early, unit_seconds)
            s_late = _fitted_slope(late, unit_seconds)
            accel = s_late - s_early
    return short_s, med_s, long_s, accel


# A switch is a thermal outlier among its peers when it is one of a few: no
# more than this many others may be as hot, which is within this many degrees
# of it or hotter. Peers are the switches of one hardware model, and a model
# can do two jobs. On a fabric whose leaves and spines were the same model
# (370 switches) the 72 spines ran at 74 to 79 °C and the leaves at 63 to
# 70 °C: every spine was "7 to 12 °C above its peers" and a localized cooling
# fault, 32 to 38 points that stayed under the list until a second reason
# came, and then made 35 of them critical findings at once.
THERMAL_AS_HOT_WITHIN_C = 3.0
THERMAL_OUTLIER_MAX_AS_HOT = 2

# The fewest routes a table had to have for the loss of some of them to be a
# drop: what the routes analysis asks before it records one
# (process_routes_data.DROP_MIN_ROUTES). The spines above had three routes
# and then one: "66.7% of the routing table", the most points a drop gives.
ROUTE_DROP_MIN_ROUTES = 50


def switch_link_ports(
    links: Sequence[Mapping[str, str]],
    heard: Sequence[tuple[str, str, str, str]],
    ports: set[str],
) -> set[str]:
    """The ports of the links between two switches, as ``device:port``.

    A link is one between two switches when the port at each of its ends is
    among ``ports``, the ports NFA reads: a server, a BMC and the management
    port of a switch have none there. The link is known from the design
    (``links``, the edges of ``topology.dot``) or from what LLDP heard on a
    port (``heard``: device, port, neighbor device, neighbor port).
    """
    found: set[str] = set()

    def both_read(a_dev: str, a_port: str, b_dev: str, b_port: str) -> None:
        a, b = f"{a_dev}:{a_port}", f"{b_dev}:{b_port}"
        if a_dev != b_dev and a in ports and b in ports:
            found.update((a, b))

    for link in links:
        both_read(link["a_dev"], link["a_port"], link["b_dev"], link["b_port"])
    for edge in heard:
        both_read(*edge)
    return found


def links_heard(
    heard: Sequence[tuple[str, str, str, str]], devices: set[str]
) -> list[dict[str, str]]:
    """The links between two of these switches that LLDP heard, each once."""
    links: list[dict[str, str]] = []
    seen_edges: set[tuple[tuple[str, str], tuple[str, str]]] = set()
    for d1, p1, d2, p2 in heard:
        if d2 not in devices or d1 == d2:
            continue
        ep_a, ep_b = (d1, p1), (d2, p2)
        canon = (ep_a, ep_b) if ep_a <= ep_b else (ep_b, ep_a)
        if canon in seen_edges:
            continue
        seen_edges.add(canon)
        links.append(
            {
                "a_dev": canon[0][0],
                "a_port": canon[0][1],
                "b_dev": canon[1][0],
                "b_port": canon[1][1],
            }
        )
    return links


def neighbors_by_port(links: Sequence[Mapping[str, str]]) -> dict[tuple[str, str], tuple[str, str]]:
    neighbor_map: dict[tuple[str, str], tuple[str, str]] = {}
    for link in links:
        neighbor_map[(link["a_dev"], link["a_port"])] = (link["b_dev"], link["b_port"])
        neighbor_map[(link["b_dev"], link["b_port"])] = (link["a_dev"], link["a_port"])
    return neighbor_map


def peers_as_hot(temps_by_entity: Mapping[str, float]) -> dict[str, int]:
    """For every entity, how many others are within
    ``THERMAL_AS_HOT_WITHIN_C`` of its temperature or hotter."""
    ordered = sorted(float(t) for t in temps_by_entity.values())
    return {
        entity: len(ordered) - bisect.bisect_left(ordered, float(temp) - THERMAL_AS_HOT_WITHIN_C) - 1
        for entity, temp in temps_by_entity.items()
    }


def peer_group_z_and_mad(
    values_by_entity: Mapping[str, float],
    *,
    mad_floor: float = 1.0,
) -> dict[str, tuple[float, float, float]]:
    """Compute ``(classical_z, robust_mad_z, delta_from_median)`` per entity.

    Robust MAD-score uses ``1.4826 * MAD`` floored by ``mad_floor`` so even
    identical healthy peers (MAD=0) yield stable, non-singular outlier scores
    when 1–2 peers deviate sharply (e.g., 6 GPUs at 32 °C + 2 GPUs at 55 °C).
    """
    valid = {
        k: float(v)
        for k, v in values_by_entity.items()
        if v is not None and math.isfinite(float(v))
    }
    if len(valid) < 2:
        return {k: (0.0, 0.0, 0.0) for k in valid}
    vals = list(valid.values())
    med = statistics.median(vals)
    abs_devs = [abs(v - med) for v in vals]
    mad = statistics.median(abs_devs)
    robust_sigma = max(1.4826 * mad, mad_floor)

    mean = sum(vals) / len(vals)
    var = sum((v - mean) ** 2 for v in vals) / max(len(vals) - 1, 1)
    std = max(math.sqrt(var), mad_floor)

    out: dict[str, tuple[float, float, float]] = {}
    for k, v in valid.items():
        delta = v - med
        z = (v - mean) / std
        mad_z = delta / robust_sigma
        out[k] = (z, mad_z, delta)
    return out


# ---------------------------------------------------------------------------
# NFASnapshotLoader (real monitor-results/ reader)
# ---------------------------------------------------------------------------


class NFASnapshotLoader:
    """Read-only parser for NFA ``monitor-results/`` directories.

    Supports both current sharded layouts (``optical-history/``,
    ``ber-history/``, ``pfc-ecn-history/``, ``routes-history/``) and legacy
    monoliths plus ``export/*.json``, ``summary/*.json``, BMC, and Prometheus
    telemetry exports. Missing or corrupt files are skipped cleanly.
    """

    def _infer_snapshot_now(self, root: Path) -> float | None:
        """Infer producer reference epoch from lightweight summary/event/export timestamps."""
        stamps: list[float] = []
        for sub in ("summary", "events"):
            sdir = root / sub
            if sdir.is_dir():
                for p in sorted(sdir.glob("*.json")):
                    doc = _load_json(p)
                    if isinstance(doc, dict):
                        ts = _epoch(doc.get("generated_at") or doc.get("updated_at"))
                        if ts is not None:
                            stamps.append(ts)
        if not stamps:
            for fname in ("system-watchdog-state.json", "hardware_history.json", "flap_history.json", "log_summary.json"):
                doc = _load_json(root / fname)
                if isinstance(doc, dict):
                    ts = _epoch(doc.get("last_update") or doc.get("generated_at") or doc.get("updated_at"))
                    if ts is not None:
                        stamps.append(ts)
        if not stamps:
            exp_dir = root / "export"
            if exp_dir.is_dir():
                for p in sorted(exp_dir.glob("*.json"))[:3]:
                    doc = _load_json(p)
                    if isinstance(doc, dict):
                        ts = _epoch(doc.get("generated_at"))
                        if ts is not None:
                            stamps.append(ts)
        # A summary written while the clock of this server was ahead is not the
        # present either.
        return min(max(stamps), time.time()) if stamps else None

    def reference_time(self, root: Path) -> float:
        inferred_now = self._infer_snapshot_now(root)
        return float(inferred_now if inferred_now is not None else time.time())

    def load(
        self,
        mr_dir: str | Path,
        *,
        now: float | None = None,
        topology_path: str | Path | None = None,
        port_spool=None,
        skipped_domains=(),
        ports_of=None,
    ) -> NFASnapshot:
        """``ports_of`` is for a fabric whose ports are read in several
        processes: with the names of some switches only their ports are
        loaded, with an empty set everything but ports."""
        root = Path(mr_dir)
        ref_now = self.reference_time(root) if now is None else float(now)
        snapshot = NFASnapshot(timestamp=ref_now, ports_of=ports_of)
        if port_spool is not None:
            snapshot.physical = PortHistory(port_spool)
            snapshot.congestion = PortHistory(port_spool)
        devices_seen: set[str] = set()
        ber_neighbor_edges = snapshot.heard

        if not ports_of:
            snapshot.links = self._load_topology(root, topology_path)
        for edge in snapshot.links:
            devices_seen.add(edge["a_dev"])
            devices_seen.add(edge["b_dev"])

        # Family A: optical, ber, flap, fabric-check
        if "optical" not in skipped_domains:
            self._load_optical(root, snapshot, devices_seen, ref_now)
        self._load_ber(root, snapshot, devices_seen, ref_now, ber_neighbor_edges)
        self._load_flaps(root, snapshot, devices_seen, ref_now)
        if "fabric-check" not in skipped_domains:
            self._load_fabric_check(root, snapshot, devices_seen, ref_now)

        # Family B: pfc-ecn + prometheus/otel
        if "pfc-ecn" not in skipped_domains:
            self._load_pfc_ecn(root, snapshot, devices_seen, ref_now)
        self._load_prometheus_otel(root, snapshot, devices_seen, ref_now)

        def in_time_order(series):
            series.sort(key=lambda sample: sample.timestamp)

        if ports_of:
            # What ties these ports to the rest of the fabric is told apart (``extract_shares``).
            snapshot.devices = sorted(d for d in devices_seen if d)
            for history in (snapshot.physical, snapshot.congestion):
                if port_spool is not None:
                    history.finalize = in_time_order
                    history.flush()
                else:
                    for series in history.values():
                        in_time_order(series)
            return snapshot

        # Family C: hardware, sensors, watchdog, bmc, bgp, evpn-mh, routes, duplicate, logs, config-drift
        self._load_hardware(root, snapshot, devices_seen, ref_now)
        self._load_sensors(root, snapshot, devices_seen, ref_now)
        self._load_system_watchdog(root, snapshot, devices_seen, ref_now)
        self._load_bmc(root, snapshot, devices_seen, ref_now)
        self._load_bgp(root, snapshot, devices_seen, ref_now)
        if "evpn-mh" not in skipped_domains:
            self._load_evpn_mh(root, snapshot, devices_seen, ref_now)
        if "routes" not in skipped_domains:
            self._load_routes(root, snapshot, devices_seen, ref_now)
        if "duplicate" not in skipped_domains:
            self._load_duplicate(root, snapshot, devices_seen, ref_now)
        self._load_logs(root, snapshot, devices_seen, ref_now)
        if "config-drift" not in skipped_domains:
            self._load_config_drift(root, snapshot, devices_seen, ref_now)

        # Fallback: when topology.dot is absent, recover switch-to-switch links from export/ber.json LLDP neighbors
        if not snapshot.links and ports_of is None:
            snapshot.links = links_heard(ber_neighbor_edges, devices_seen)

        # Sort every time series chronologically
        for series in snapshot.hardware_control.values():
            series.sort(key=lambda s: s.timestamp)
        for series in snapshot.sensors.values():
            series.sort(key=lambda s: s.timestamp)

        # Attach neighbor hints from topology.dot / BER LLDP neighbors onto congestion samples
        neighbor_map = neighbors_by_port(snapshot.links)

        def in_time_order_with_neighbors(series):
            series.sort(key=lambda sample: sample.timestamp)
            for sample in series:
                peer = neighbor_map.get((sample.device, sample.port))
                if peer and not sample.neighbor_device:
                    sample.neighbor_device, sample.neighbor_port = peer

        if port_spool is not None:
            # On disk a series is put in order as it is read: ordering every
            # port here read and wrote each of them once more.
            snapshot.physical.finalize = in_time_order
            snapshot.congestion.finalize = in_time_order_with_neighbors
        else:
            for series in snapshot.physical.values():
                in_time_order(series)
            for series in snapshot.congestion.values():
                in_time_order_with_neighbors(series)

        snapshot.switch_link_ports = switch_link_ports(
            snapshot.links, ber_neighbor_edges, set(snapshot.physical)
        )

        if port_spool is not None:
            snapshot.physical.flush()
            snapshot.congestion.flush()
        snapshot.devices = sorted(d for d in devices_seen if d)
        return snapshot

    # ---- Topology ----

    def _load_topology(self, root: Path, topology_path: str | Path | None) -> list[dict[str, str]]:
        candidates: list[Path] = []
        if topology_path:
            candidates.append(Path(topology_path))
        candidates.append(root / "topology.dot")
        candidates.append(root.parent / "topology.dot")
        for cand in candidates:
            if not cand.is_file():
                continue
            try:
                text = cand.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            stripped = re.sub(r"/\*.*?\*/", " ", text, flags=re.DOTALL)
            stripped = re.sub(r"(?m)(?://|#).*$", " ", stripped)
            links: list[dict[str, str]] = []
            for m in _DOT_EDGE_RE.finditer(stripped):
                g = m.groups()
                a_dev, a_port = g[0] or g[1], g[2] or g[3]
                b_dev, b_port = g[4] or g[5], g[6] or g[7]
                if a_dev and a_port and b_dev and b_port:
                    links.append(
                        {"a_dev": a_dev, "a_port": a_port, "b_dev": b_dev, "b_port": b_port}
                    )
            if links:
                return links
        return []

    # ---- Helper to merge/upsert samples at close timestamps ----

    @staticmethod
    def _upsert_physical(
        snapshot: NFASnapshot, device: str, port: str, ts: float, *,
        optical_unavailable: bool | None = None,
    ) -> PhysicalPortSample:
        if snapshot.ports_of is not None and device not in snapshot.ports_of:
            return PhysicalPortSample(device=device, port=port, timestamp=ts)  # kept nowhere
        key = f"{device}:{port}"
        history = snapshot.physical
        if isinstance(history, PortHistory):
            existing = history.near(key, ts, SAME_COLLECTION_SECONDS)
        else:
            series = history.setdefault(key, [])
            existing = next((s for s in reversed(series)
                             if abs(s.timestamp - ts) <= SAME_COLLECTION_SECONDS), None)
        # A module can disappear between two polls within the merge window.
        # Preserve its last actual reading separately from the empty one.
        if existing is not None and (optical_unavailable is None or
                                     existing.optical_unavailable == optical_unavailable):
            return existing
        sample = PhysicalPortSample(
            device=device, port=port, timestamp=ts, device_role=_infer_role(device),
            optical_unavailable=bool(optical_unavailable),
        )
        if isinstance(history, PortHistory):
            history.add(key, sample)
        else:
            series.append(sample)
        return sample

    @staticmethod
    def _upsert_congestion(
        snapshot: NFASnapshot, device: str, port: str, ts: float, *, telemetry: bool = False
    ) -> CongestionPortSample:
        if snapshot.ports_of is not None and device not in snapshot.ports_of:
            return CongestionPortSample(device=device, port=port, timestamp=ts)  # kept nowhere
        key = f"{device}:{port}"
        history = snapshot.congestion
        if isinstance(history, PortHistory):
            existing = history.near(key, ts, 120.0)
        else:
            series = history.setdefault(key, [])
            existing = next((s for s in reversed(series) if abs(s.timestamp - ts) <= 120.0), None)
        if existing is not None:
            if not telemetry or _usable_congestion(existing):
                return existing
            # The PFC time span and collection status only describe its own
            # counters. Keep the invalid sample out of trends and give the
            # independent readings their own sample at the end of this slot.
            ts = max(ts, existing.timestamp)
        sample = CongestionPortSample(
            device=device, port=port, timestamp=ts, device_role=_infer_role(device)
        )
        if isinstance(history, PortHistory):
            history.add(key, sample)
        else:
            series.append(sample)
        return sample

    @staticmethod
    def _upsert_hw(snapshot: NFASnapshot, device: str, ts: float) -> HardwareControlSample:
        series = snapshot.hardware_control.setdefault(device, [])
        for existing in reversed(series):
            if abs(existing.timestamp - ts) <= 120.0:
                return existing
        sample = HardwareControlSample(
            device=device, timestamp=ts, device_role=_infer_role(device)
        )
        series.append(sample)
        return sample

    # ---- Family A Loaders ----

    def _load_optical(
        self, root: Path, snapshot: NFASnapshot, devices: set[str], ref_now: float
    ) -> None:
        def observation(dev, port, ts, rec):
            grade = _norm_grade(rec.get("health_status") or rec.get("health"))
            absent = grade == "unplugged" or (
                grade == "unknown" and not any(
                    _num(rec.get(name)) is not None for name in _OPTICAL_HISTORY_READINGS
                )
            )
            s = self._upsert_physical(snapshot, dev, port, ts, optical_unavailable=absent)
            if absent:
                s.health_status = grade
                return None
            return s

        def current_of(key: str, rec: Any) -> None:
            if not isinstance(rec, dict):
                return
            dev, port = _split_port_key(key)
            if not dev or not port:
                return
            devices.add(dev)
            ts = _epoch(rec.get("last_updated") or rec.get("timestamp"), ref_now) or ref_now
            s = observation(dev, port, ts, rec)
            if s is None:
                return
            if rec.get("rx_power_dbm") is not None:
                s.rx_power_dbm = _num(rec.get("rx_power_dbm"))
            if rec.get("tx_power_dbm") is not None:
                s.tx_power_dbm = _num(rec.get("tx_power_dbm"))
            if rec.get("bias_current_ma") is not None:
                s.bias_current_ma = _num(rec.get("bias_current_ma"))
            if rec.get("temperature_c") is not None:
                s.temperature_c = _num(rec.get("temperature_c"))
            if rec.get("voltage_v") is not None:
                s.voltage_v = _num(rec.get("voltage_v"))
            if rec.get("link_margin_db") is not None:
                s.link_margin_db = _num(rec.get("link_margin_db"))
            if rec.get("health_status"):
                s.health_status = _norm_grade(rec.get("health_status"))
            if isinstance(rec.get("health_causes"), list):
                s.health_causes = [str(c) for c in rec["health_causes"]]
            if rec.get("link_state"):
                s.link_state = str(rec["link_state"])
            s.rx_power_lanes_dbm = _parse_float_list(rec.get("rx_power_lanes_dbm")) or s.rx_power_lanes_dbm
            s.tx_power_lanes_dbm = _parse_float_list(rec.get("tx_power_lanes_dbm")) or s.tx_power_lanes_dbm
            s.bias_current_lanes_ma = _parse_float_list(rec.get("bias_current_lanes_ma")) or s.bias_current_lanes_ma
            bias_thr = rec.get("bias_thresholds_ma")
            if isinstance(bias_thr, dict):
                s.bias_high_warning_ma = _num(bias_thr.get("high_warning"))
                s.bias_high_alarm_ma = _num(bias_thr.get("high_alarm"))

        loaded_history = False
        for histories, currents in _port_history_shards(
            root, "optical-history", "optical_history.json", "optical_history", "current_optical_stats",
            snapshot.ports_of,
        ):
            loaded_history |= bool(histories or currents)
            # A port's current reading follows its history at once, while the
            # port is at hand: taken after the histories of the whole switch,
            # every port was fetched from the working file a second time.
            for key, entries in histories.items():
                dev, port = _split_port_key(key) if isinstance(entries, list) else ("", "")
                if dev and port:
                    devices.add(dev)
                    for ts, entry in _measured(entries, ref_now):
                        s = observation(dev, port, ts, entry)
                        if s is None:
                            continue
                        for name in _OPTICAL_HISTORY_READINGS:
                            value = entry.get(name)
                            if value is not None:
                                setattr(s, name, _num(value))
                        health = entry.get("health_status") or entry.get("health")
                        if health:
                            s.health_status = _norm_grade(health)
                if key in currents:
                    current_of(key, currents[key])
            for key, rec in currents.items():
                if key not in histories:
                    current_of(key, rec)

        # Enrich from export/optical.json if present
        exp = _load_json(root / "export" / "optical.json")
        if isinstance(exp, dict) and isinstance(exp.get("rows"), list):
            ts = _epoch(exp.get("generated_at"), ref_now) or ref_now
            for row in exp["rows"]:
                if not isinstance(row, dict):
                    continue
                dev = str(row.get("device") or "").strip()
                port = str(row.get("interface") or "").strip()
                if not dev or not port:
                    continue
                devices.add(dev)
                s = observation(dev, port, ts, row)
                if s is None:
                    continue
                if s.rx_power_dbm is None:
                    s.rx_power_dbm = _num(row.get("rx_power_dbm"))
                if s.tx_power_dbm is None:
                    s.tx_power_dbm = _num(row.get("tx_power_dbm"))
                if s.bias_current_ma is None:
                    s.bias_current_ma = _num(row.get("bias_current_ma"))
                if s.temperature_c is None:
                    s.temperature_c = _num(row.get("temperature_c"))
                if s.voltage_v is None:
                    s.voltage_v = _num(row.get("voltage_v"))
                if s.link_margin_db is None:
                    s.link_margin_db = _num(row.get("link_margin_db"))
                if s.health_status == "unknown" and row.get("health"):
                    s.health_status = _norm_grade(row.get("health"))

        if loaded_history or exp:
            snapshot.domain_coverage["optical"] = "loaded"

    def _load_ber(
        self,
        root: Path,
        snapshot: NFASnapshot,
        devices: set[str],
        ref_now: float,
        neighbor_edges: list[tuple[str, str, str, str]] | None = None,
    ) -> None:
        def current_of(key: str, rec: Any) -> None:
            if not isinstance(rec, dict):
                return
            dev, port = _split_port_key(key)
            if not dev or not port:
                return
            devices.add(dev)
            ts = _epoch(rec.get("timestamp"), ref_now) or ref_now
            s = self._upsert_physical(snapshot, dev, port, ts)
            if rec.get("raw_ber") is not None:
                s.raw_ber = _num(rec.get("raw_ber"))
            if rec.get("effective_ber") is not None:
                s.effective_ber = _num(rec.get("effective_ber"))
            if rec.get("frame_error_density") is not None or rec.get("ber_value") is not None:
                s.frame_error_density = _num(
                    rec.get("frame_error_density", rec.get("ber_value"))
                )
            if rec.get("symbol_errors") is not None:
                s.symbol_errors = _int(rec.get("symbol_errors"))
            if rec.get("symbol_error_delta") is not None:
                s.symbol_error_delta = _int(rec.get("symbol_error_delta")) or 0
            s.delta_rx_errors = _int(rec.get("delta_rx_errors")) or s.delta_rx_errors
            s.delta_tx_errors = _int(rec.get("delta_tx_errors")) or s.delta_tx_errors
            s.delta_rx_dropped = _int(rec.get("delta_rx_dropped")) or s.delta_rx_dropped
            s.delta_tx_dropped = _int(rec.get("delta_tx_dropped")) or s.delta_tx_dropped
            s.delta_packets = _int(rec.get("delta_packets")) or s.delta_packets
            grade = rec.get("status") or rec.get("effective_grade") or rec.get("grade")
            if grade:
                s.ber_grade = _norm_grade(grade)

        loaded_history = False
        for histories, currents in _port_history_shards(
            root, "ber-history", "ber_history.json", "ber_history", "current_ber_stats", snapshot.ports_of
        ):
            loaded_history |= bool(histories or currents)
            # A port's current reading follows its history at once, as in
            # the optical history.
            for key, entries in histories.items():
                dev, port = _split_port_key(key) if isinstance(entries, list) else ("", "")
                if dev and port:
                    devices.add(dev)
                    prev_sym: int | None = None
                    for ts, entry in _measured(entries, ref_now):
                        s = self._upsert_physical(snapshot, dev, port, ts)
                        if entry.get("raw_ber") is not None:
                            s.raw_ber = _num(entry.get("raw_ber"))
                        if entry.get("effective_ber") is not None:
                            s.effective_ber = _num(entry.get("effective_ber"))
                        if entry.get("ber_value") is not None or entry.get("frame_error_density") is not None:
                            s.frame_error_density = _num(
                                entry.get("frame_error_density", entry.get("ber_value"))
                            )
                        if isinstance(entry.get("ber_hours"), list):
                            hours = [(_num(point[0]), _num(point[1])) for point in entry["ber_hours"]
                                     if isinstance(point, list) and len(point) == 2]
                            s.ber_hours = [(at, ber) for at, ber in hours if at is not None and ber is not None]
                        sym = _int(entry.get("symbol_errors"))
                        if sym is not None:
                            s.symbol_errors = sym
                            if prev_sym is not None and sym >= prev_sym:
                                s.symbol_error_delta = max(s.symbol_error_delta, sym - prev_sym)
                            prev_sym = sym
                        if entry.get("symbol_error_delta") is not None:
                            s.symbol_error_delta = max(s.symbol_error_delta, _int(entry.get("symbol_error_delta")) or 0)
                        if entry.get("delta_errors") is not None:
                            s.delta_rx_errors = max(s.delta_rx_errors, _int(entry.get("delta_errors")) or 0)
                        if entry.get("fec_uncorrectable_delta") is not None:
                            s.fec_uncorrectable_delta = max(
                                s.fec_uncorrectable_delta, _int(entry.get("fec_uncorrectable_delta")) or 0
                            )
                        grade = entry.get("status") or entry.get("grade")
                        if grade:
                            s.ber_grade = _norm_grade(grade)
                if key in currents:
                    current_of(key, currents[key])
            for key, rec in currents.items():
                if key not in histories:
                    current_of(key, rec)

        exp = _load_json(root / "export" / "ber.json")
        if isinstance(exp, dict) and isinstance(exp.get("rows"), list):
            ts = _epoch(exp.get("generated_at"), ref_now) or ref_now
            for row in exp["rows"]:
                if not isinstance(row, dict):
                    continue
                dev = str(row.get("device") or "").strip()
                port = str(row.get("interface") or "").strip()
                if not dev or not port:
                    continue
                devices.add(dev)
                s = self._upsert_physical(snapshot, dev, port, ts)
                if s.raw_ber is None:
                    s.raw_ber = _num(row.get("raw_ber"))
                if s.effective_ber is None:
                    s.effective_ber = _num(row.get("effective_ber"))
                if s.frame_error_density is None:
                    s.frame_error_density = _num(row.get("frame_error_density"))
                if s.symbol_error_delta == 0 and row.get("symbol_error_delta") is not None:
                    s.symbol_error_delta = _int(row.get("symbol_error_delta")) or 0
                if s.symbol_errors is None and row.get("symbol_errors") is not None:
                    s.symbol_errors = _int(row.get("symbol_errors"))
                if s.ber_grade == "unknown" and row.get("status"):
                    s.ber_grade = _norm_grade(row.get("status"))
                if neighbor_edges is not None:
                    ndev = str(row.get("neighbor_device") or "").strip()
                    nport = str(row.get("neighbor_port") or "").strip()
                    if ndev and nport:
                        neighbor_edges.append((dev, port, ndev, nport))

        if loaded_history or exp:
            snapshot.domain_coverage["ber"] = "loaded"

    def _load_flaps(
        self, root: Path, snapshot: NFASnapshot, devices: set[str], ref_now: float
    ) -> None:
        doc = _load_json(root / "flap_history.json")
        # Whether the numbers of the Flap report itself were read: its
        # history of collection intervals, or the columns it published.
        counted = False
        if isinstance(doc, dict):
            ref = _epoch(doc.get("last_update"), ref_now) or ref_now
            hist = doc.get("flapping_hist")
            stats = doc.get("carrier_transitions_stats") or {}
            if isinstance(hist, dict):
                counted = True
                for key, series in hist.items():
                    if not isinstance(series, list):
                        continue
                    dev, port = _split_port_key(str(key))
                    if not dev or not port:
                        continue
                    devices.add(dev)
                    f5m = 0
                    hour = 0.0
                    day = 0.0
                    last_flap = None
                    for item in series:
                        stamp = count = interval_s = None
                        if isinstance(item, (list, tuple)) and len(item) >= 3:
                            stamp = _num(item[0])
                            count = _int(item[2])
                            if len(item) >= 5:
                                interval_s = _num(item[4])
                        elif isinstance(item, dict):
                            stamp = _num(item.get("timestamp"))
                            count = _int(item.get("flaps") or item.get("count"))
                            interval_s = _num(item.get("interval_seconds"))
                        if stamp is None or count is None or count <= 0:
                            continue
                        age = ref - stamp
                        if age < -300:
                            continue
                        if age <= 300 and (interval_s is None or interval_s <= 600.0):
                            f5m += count
                        past = max(0.0, age)
                        # The last hour as the Flap report counts it. Every
                        # interval read within the hour once counted whole:
                        # at a collection every ten minutes that reached up
                        # to seventy minutes back, while the report, which
                        # counted an interval only when the whole of it lay
                        # within the hour, often had fifty. A leaf-spine
                        # link read "2 flaps/1h" here beside a 0 there. An
                        # interval shorter than an hour that began before
                        # the hour now gives the part of its flaps that lies
                        # within it, in both.
                        if interval_s is None:
                            if age <= 3600:
                                hour += count
                        else:
                            length = max(0.0, interval_s)
                            if past + length <= 3600.0:
                                hour += float(count)
                            elif length < 3600.0:
                                if past < 3600.0:
                                    hour += count * (3600.0 - past) / length
                            elif length <= 4200.0 and age <= 3600:
                                # A collection every hour, some minutes late.
                                hour += count
                        # The flaps of a collection interval are of the last
                        # 24 hours by the part of the interval that lies
                        # within them, as the Flap report counts them, from
                        # the instant it saved this history with. Counted
                        # whole, an interval of 14.75 hours that had ended 23
                        # hours 46 minutes before gave its flaps to "the last
                        # 24 hours" of 9,398 ports, and 32 of them were a
                        # WARNING at 20 to 26 a day that the report showed at
                        # 0 to 17. Left out because it had begun three
                        # minutes before those 24 hours, an interval of 409
                        # minutes took 147 flaps from a port that had read
                        # 151 twenty minutes earlier, and its row with them.
                        if interval_s is None:
                            if age <= 86400:
                                day += count
                        else:
                            length = max(0.0, interval_s)
                            if past + length <= 86400.0:
                                day += float(count)
                            elif past < 86400.0:
                                day += count * (86400 - past) / length
                        if last_flap is None or stamp > last_flap:
                            last_flap = stamp
                    if last_flap is not None:
                        snapshot.last_flap[f"{dev}:{port}"] = last_flap
                    s = self._upsert_physical(snapshot, dev, port, ref)
                    s.flaps_5m = max(s.flaps_5m, f5m)
                    s.flaps_1h = max(s.flaps_1h, int(hour + 0.5))
                    s.flaps_24h = max(s.flaps_24h, int(day + 0.5))
                    if isinstance(stats, dict) and key in stats:
                        s.carrier_transitions = _int(stats[key]) or s.carrier_transitions
            snapshot.domain_coverage["flap"] = "loaded"

        exp = _load_json(root / "export" / "flap.json")
        if isinstance(exp, dict) and isinstance(exp.get("rows"), list):
            counted = True
            ts = _epoch(exp.get("generated_at"), ref_now) or ref_now
            for row in exp["rows"]:
                if not isinstance(row, dict):
                    continue
                dev = str(row.get("device") or "").strip()
                port = str(row.get("interface") or "").strip()
                if not dev or not port:
                    continue
                devices.add(dev)
                s = self._upsert_physical(snapshot, dev, port, ts)
                s.flaps_5m = max(s.flaps_5m, _int(row.get("flaps_5m")) or 0)
                s.flaps_1h = max(s.flaps_1h, _int(row.get("flaps_1h")) or 0)
                s.flaps_24h = max(s.flaps_24h, _int(row.get("flaps_24h")) or 0)
                s.flap_status = str(row.get("status") or "")
                s.carrier_transitions = max(
                    s.carrier_transitions, _int(row.get("total_transitions")) or 0
                )
            snapshot.domain_coverage["flap"] = "loaded"

        # The timeline holds one event for each collection that counted
        # flaps on a port, stamped when the collection ended: it says neither
        # how many they were nor when in the interval before they fell. A
        # link that had flapped three times in 7.5 hours and not at all in the
        # 57 minutes since read "1 flaps/1h" beside the 0 of the Flap report.
        # So the events count only where the report's own numbers are not.
        ev_doc = None if counted else _load_json(root / "events" / "flap.json")
        if isinstance(ev_doc, dict) and isinstance(ev_doc.get("events"), list):
            ev_ref = _epoch(ev_doc.get("updated_at"), ref_now) or ref_now
            per_port: dict[tuple[str, str], list[int]] = {}
            for ev in ev_doc["events"]:
                if not isinstance(ev, dict):
                    continue
                dev = str(ev.get("device") or "").strip()
                port = str(ev.get("object") or ev.get("interface") or "").strip()
                ts = _epoch(ev.get("ts") or ev.get("timestamp"), ev_ref)
                if not dev or not port or ts is None:
                    continue
                age = ev_ref - ts
                if age < -300 or age > 86400:
                    continue
                devices.add(dev)
                counts = per_port.setdefault((dev, port), [0, 0, 0])
                if age <= 300:
                    counts[0] += 1
                if age <= 3600:
                    counts[1] += 1
                counts[2] += 1
            for (dev, port), (c5m, c1h, c24h) in per_port.items():
                s = self._upsert_physical(snapshot, dev, port, ev_ref)
                s.flaps_5m = max(s.flaps_5m, c5m)
                s.flaps_1h = max(s.flaps_1h, c1h)
                s.flaps_24h = max(s.flaps_24h, c24h)
            if per_port or ev_doc.get("events") is not None:
                snapshot.domain_coverage["flap"] = "loaded"

    def _load_fabric_check(
        self, root: Path, snapshot: NFASnapshot, devices: set[str], ref_now: float
    ) -> None:
        exp = _load_json(root / "export" / "fabric-check.json")
        if not isinstance(exp, dict) or not isinstance(exp.get("rows"), list):
            return
        ts = _epoch(exp.get("generated_at"), ref_now) or ref_now
        for row in exp["rows"]:
            if not isinstance(row, dict):
                continue
            check = str(row.get("check") or "").strip().lower()
            if not check.endswith("-mismatch"):
                continue    # no sign of a port that fails; it can be a bond, or the whole switch
            endpoints = [
                (str(row.get("device_a") or "").strip(), str(row.get("port_a") or "").strip()),
                (str(row.get("device_b") or "").strip(), str(row.get("port_b") or "").strip()),
            ]
            for dev, port in endpoints:
                if not dev or not port:
                    continue
                devices.add(dev)
                s = self._upsert_physical(snapshot, dev, port, ts)
                if check == "mtu-mismatch":
                    s.mtu_mismatch = True
                elif check == "speed-mismatch":
                    s.speed_mismatch = True
                elif check == "fec-mismatch":
                    s.fec_mismatch = True
                elif check == "autoneg-mismatch":
                    s.autoneg_mismatch = True
                elif check == "config-mtu-mismatch":
                    s.config_mtu_mismatch = True
        snapshot.domain_coverage["fabric-check"] = "loaded"

    # ---- Family B Loaders ----

    @staticmethod
    def _put_away_plain_quiet(
        history: PortHistory, device: str, port: str, entries: list[Any], ref_now: float
    ) -> int:
        """Put away the leading plain quiet records of a port's PFC/ECN
        history without building their samples; how many they were.

        A day of congestion history is 144 records for every port of a
        fabric collected every ten minutes, and on most ports every one of
        them says that the port was quiet: 7.3 million samples on a fabric
        of 51,000 ports, built, written to the working file and read back
        to find that none has a trend. Their times and lengths are kept
        instead, and the samples are built from them only when a reading
        falls among them or the port has something to fit a trend to.

        Only for a port that has no sample yet, and only records in time
        order more than the two minutes apart within which a reading
        belongs to an existing sample. The newest records stay samples.
        """
        key = f"{device}:{port}"
        limit = len(entries) - TAIL
        if limit < _PLAIN_QUIET_MIN_RECORDS or key in history:
            return 0
        stamps = array("d")
        lengths = array("d")
        previous = None
        for rec in entries[: limit + 1]:
            seconds = _plain_quiet_seconds(rec)
            if seconds is None:
                break
            stamp = _epoch(rec.get("timestamp"), ref_now)
            if stamp is None or (previous is not None and not stamp - previous > 120.0):
                break
            stamps.append(stamp)
            lengths.append(seconds)
            previous = stamp
        # The last record of the run stays a sample: the record after it may
        # be a reading that belongs to it.
        count = min(len(stamps) - 1, limit)
        if count < _PLAIN_QUIET_MIN_RECORDS:
            return 0
        history.put_away_plain(
            key,
            (device, port, stamps[:count], lengths[:count]),
            count,
            stamps[0],
            stamps[count - 1],
            _plain_quiet_samples,
        )
        return count

    def _load_pfc_ecn(
        self, root: Path, snapshot: NFASnapshot, devices: set[str], ref_now: float
    ) -> None:
        loaded_history = False
        on_disk = snapshot.congestion if isinstance(snapshot.congestion, PortHistory) else None
        for histories, _ in _port_history_shards(
            root, "pfc-ecn-history", "pfc_ecn_history.json", "history", ports_of=snapshot.ports_of
        ):
            loaded_history |= bool(histories)
            for key, entries in histories.items():
                if not isinstance(entries, list):
                    continue
                dev, port = _split_port_key(key)
                if not dev or not port:
                    continue
                devices.add(dev)
                if on_disk is not None:
                    put_away = self._put_away_plain_quiet(on_disk, dev, port, entries, ref_now)
                    if put_away:
                        entries = entries[put_away:]
                for rec in entries:
                    if not isinstance(rec, dict):
                        continue
                    ts = _epoch(rec.get("timestamp"), ref_now)
                    if ts is None:
                        continue
                    dur = max(_num(rec.get("sample_duration_seconds")) or 600.0, 1.0)
                    deltas = rec.get("deltas") if isinstance(rec.get("deltas"), dict) else {}
                    rates = rec.get("rates") if isinstance(rec.get("rates"), dict) else {}
                    s = self._upsert_congestion(snapshot, dev, port, ts)
                    s.sample_duration_seconds = dur
                    s.sample_status = str(rec.get("sample_status") or "analyzed")
                    s.signal = _norm_grade(rec.get("signal") or "quiet")
                    s.rx_pause_delta = _int(deltas.get("rx_pause_frames")) or 0
                    s.tx_pause_delta = _int(deltas.get("tx_pause_frames")) or 0
                    s.ecn_marked_delta = _int(deltas.get("ecn_marked_frames")) or 0
                    s.rx_pause_rate = s.rx_pause_delta / dur
                    s.tx_pause_rate = s.tx_pause_delta / dur
                    s.ecn_marked_rate = s.ecn_marked_delta / dur
                    if rates:
                        for field in _PFC_RATE_FIELDS:
                            rate = _num(rates.get(field + "_frames"))
                            if rate is not None and rate >= 0:
                                setattr(s, field + "_rate", rate)
                                if rate > 0:
                                    span = getattr(s, field + "_delta") / rate
                                    s.sample_duration_seconds = max(s.sample_duration_seconds, span)
                    s.ecn_share_percent = _num(rec.get("ecn_share_percent")) or 0.0
                    s.tx_uc_buffer_discards = _int(deltas.get("tx_uc_buffer_discards")) or 0
                    s.wred_discards = _int(deltas.get("wred_discards")) or 0
                    # The PFC total already includes both discard counters.
                    # Fall back to the observed components only without a total.
                    total = _int(rec.get("loss_delta"))
                    s.loss_delta = (total if total is not None and total >= 0 else
                                    max(0, s.tx_uc_buffer_discards) + max(0, s.wred_discards))

        exp = _load_json(root / "export" / "pfc-ecn.json")
        if isinstance(exp, dict) and isinstance(exp.get("rows"), list):
            generated_at = _epoch(exp.get("generated_at"), ref_now) or ref_now
            for row in exp["rows"]:
                if not isinstance(row, dict):
                    continue
                dev = str(row.get("device") or "").strip()
                port = str(row.get("interface") or "").strip()
                if not dev or not port:
                    continue
                devices.add(dev)
                ts = _pfc_export_time(row, generated_at, snapshot, f"{dev}:{port}")
                s = self._upsert_congestion(snapshot, dev, port, ts)
                duration = _num(row.get("sample_duration_seconds"))
                if duration and duration > 0:
                    s.sample_duration_seconds = duration
                s.sample_duration_seconds = max(s.sample_duration_seconds, _rate_span_seconds(row))
                # The export used each counter's own baseline. A legacy slim
                # history may have reconstructed all rates from the port span.
                for field in _PFC_RATE_FIELDS:
                    count_key, rate_key = field + "_delta", field + "_rate"
                    count, rate = _int(row.get(count_key)), _num(row.get(rate_key))
                    if getattr(s, count_key) == 0 and count is not None:
                        setattr(s, count_key, count)
                    if (rate is not None and rate >= 0
                            and (getattr(s, rate_key) == 0 or
                                 (s.timestamp == ts and count == getattr(s, count_key)))):
                        setattr(s, rate_key, rate)
                if s.loss_delta == 0 and row.get("loss_delta") is not None:
                    s.loss_delta = _int(row.get("loss_delta")) or 0
                if s.ecn_share_percent == 0.0 and row.get("ecn_share_percent") is not None:
                    s.ecn_share_percent = _num(row.get("ecn_share_percent")) or 0.0
                if row.get("sample_status"):
                    s.sample_status = _norm_grade(row.get("sample_status"))
                if row.get("signal"):
                    s.signal = _norm_grade(row.get("signal"))

        if loaded_history or exp:
            snapshot.domain_coverage["pfc-ecn"] = "loaded"

    def _load_prometheus_otel(
        self, root: Path, snapshot: NFASnapshot, devices: set[str], ref_now: float
    ) -> None:
        """Load optional Prometheus / Cumulus OTEL telemetry matching alert_rules.yaml."""
        for fname in ("prometheus_telemetry.json", "otel_telemetry.json", "telemetry-series.json"):
            payload = _load_json(root / fname)
            if not isinstance(payload, dict):
                continue

            # Format 1: structured {"ports": {"dev:port": [sample_dicts...]}}
            if isinstance(payload.get("ports"), dict):
                for key, records in payload["ports"].items():
                    dev, port = _split_port_key(str(key))
                    if not dev or not port or not isinstance(records, list):
                        continue
                    devices.add(dev)
                    for rec in records:
                        if not isinstance(rec, dict):
                            continue
                        ts = _epoch(rec.get("timestamp"), ref_now) or ref_now
                        c = None
                        for field, alias in _STRUCTURED_RATES.items():
                            value = _num(rec.get(field))
                            if value is None:
                                value = _num(rec.get(alias))
                            if value is None or value < 0:
                                continue
                            if c is None:
                                c = self._upsert_congestion(snapshot, dev, port, ts, telemetry=True)
                            setattr(c, field, max(getattr(c, field), value))
                        # Also propagate CRC/FCS rates onto Physical family
                        crc = _num(rec.get("crc_errors_rate") or rec.get("cumulus_nvswitch_interface_ether_stats_crc_align_errors")) or 0.0
                        fcs = _num(rec.get("fcs_errors_rate") or rec.get("cumulus_nvswitch_interface_dot3_stats_fcs_errors")) or 0.0
                        if crc > 0 or fcs > 0:
                            p = self._upsert_physical(snapshot, dev, port, ts)
                            p.crc_errors_rate = max(p.crc_errors_rate, crc)
                            p.fcs_errors_rate = max(p.fcs_errors_rate, fcs)

            # Format 2: native Prometheus query_range {"data": {"result": [...]}}
            data_block = payload.get("data") if isinstance(payload.get("data"), dict) else {}
            results = data_block.get("result") if isinstance(data_block.get("result"), list) else []
            for series in results:
                if not isinstance(series, dict):
                    continue
                metric = series.get("metric") if isinstance(series.get("metric"), dict) else {}
                mname = str(metric.get("__name__") or "")
                dev = str(metric.get("net_host_name") or metric.get("host") or "").strip()
                port = str(metric.get("interface") or "").strip()
                if not dev or not port:
                    continue
                devices.add(dev)
                physical = "crc_align_errors" in mname or "fcs_errors" in mname
                field = next((name for suffix, name in _CONGESTION_RATES.items()
                              if mname.endswith(suffix)), None)
                if not physical and field is None:
                    continue
                points = series.get("values") or ([series["value"]] if "value" in series else [])
                for pt in points:
                    if not isinstance(pt, (list, tuple)) or len(pt) < 2:
                        continue
                    ts = _epoch(pt[0], ref_now)
                    val = _num(pt[1])
                    if ts is None or val is None or val < 0:
                        continue
                    if physical:
                        p = self._upsert_physical(snapshot, dev, port, ts)
                        if "crc" in mname:
                            p.crc_errors_rate = max(p.crc_errors_rate, val)
                        else:
                            p.fcs_errors_rate = max(p.fcs_errors_rate, val)
                    else:
                        c = self._upsert_congestion(snapshot, dev, port, ts, telemetry=True)
                        setattr(c, field, max(getattr(c, field), val))

            snapshot.domain_coverage["prometheus_otel"] = "loaded"

    # ---- Family C Loaders ----

    def _load_hardware(
        self, root: Path, snapshot: NFASnapshot, devices: set[str], ref_now: float
    ) -> None:
        hist_doc = _load_json(root / "hardware_history.json")
        if isinstance(hist_doc, dict) and isinstance(hist_doc.get("hardware_history"), dict):
            for dev, entries in hist_doc["hardware_history"].items():
                if not isinstance(entries, list):
                    continue
                devices.add(str(dev))
                for ts, entry in _measured(entries, ref_now):
                    s = self._upsert_hw(snapshot, str(dev), ts)
                    if entry.get("overall_grade"):
                        s.overall_grade = _norm_grade(entry.get("overall_grade"))
                    if entry.get("cpu_temp_c") is not None:
                        s.cpu_temp_c = _num(entry.get("cpu_temp_c"))
                    if entry.get("asic_temp_c") is not None:
                        s.asic_temp_c = _num(entry.get("asic_temp_c"))
                    if entry.get("ambient_temp_c") is not None:
                        s.ambient_temp_c = _num(entry.get("ambient_temp_c"))
                    if entry.get("memory_pct") is not None:
                        s.memory_pct = _num(entry.get("memory_pct"))
                    if entry.get("load_per_core") is not None:
                        s.load_per_core = _num(entry.get("load_per_core"))
                    if entry.get("psu_efficiency") is not None:
                        s.psu_efficiency = _num(entry.get("psu_efficiency"))
                    if isinstance(entry.get("fan_rpms"), dict):
                        s.fan_rpms = {
                            str(fn): float(fv)
                            for fn, fv in entry["fan_rpms"].items()
                            if _num(fv) is not None
                        }
            snapshot.domain_coverage["hardware"] = "loaded"

        exp = _load_json(root / "export" / "hardware.json")
        if isinstance(exp, dict) and isinstance(exp.get("rows"), list):
            ts = _epoch(exp.get("generated_at"), ref_now) or ref_now
            for row in exp["rows"]:
                if not isinstance(row, dict):
                    continue
                dev = str(row.get("device") or "").strip()
                if not dev:
                    continue
                devices.add(dev)
                s = self._upsert_hw(snapshot, dev, ts)
                if row.get("model"):
                    s.device_model = str(row.get("model")).strip()
                if row.get("health"):
                    s.overall_grade = _norm_grade(row.get("health"))
                if row.get("cpu_temp_c") is not None:
                    s.cpu_temp_c = _num(row.get("cpu_temp_c"))
                if row.get("asic_temp_c") is not None:
                    s.asic_temp_c = _num(row.get("asic_temp_c"))
                if row.get("memory_pct") is not None:
                    s.memory_pct = _num(row.get("memory_pct"))
                if row.get("load_raw") is not None:
                    s.load_raw = _num(row.get("load_raw"))
                if row.get("load_per_core") is not None:
                    s.load_per_core = _num(row.get("load_per_core"))
                if row.get("cores") is not None:
                    s.cores = _int(row.get("cores"))
                if row.get("psu_efficiency") is not None:
                    s.psu_efficiency = _num(row.get("psu_efficiency"))
                if row.get("psu_in_w") is not None:
                    s.psu_in_w = _num(row.get("psu_in_w"))
                if row.get("psu_out_w") is not None:
                    s.psu_out_w = _num(row.get("psu_out_w"))
                psu_status = _norm_grade(row.get("psu_status"))
                if psu_status:
                    s.psu_status = psu_status
                    if psu_status == "critical":
                        s.psu_failed_count = max(s.psu_failed_count, 1)
                        s.psu_redundancy_ok = False
                psus_str = str(row.get("psus") or "")
                if psus_str:
                    bad_psus = sum(
                        1
                        for part in psus_str.split(";")
                        if "=" in part
                        and part.split("=", 1)[1].strip().lower() in {"bad", "failed", "fault", "critical"}
                    )
                    if bad_psus > 0:
                        s.psu_failed_count = max(s.psu_failed_count, bad_psus)
                        s.psu_redundancy_ok = False
                psu_detail = str(row.get("psu_status_detail") or "").lower()
                if "ps_r_policy_check: bad" in psu_detail:
                    s.psu_redundancy_ok = False
                fan_status = _norm_grade(row.get("fan_status"))
                if fan_status:
                    s.fan_status = fan_status
                    if fan_status == "critical":
                        s.fan_failed_count = max(s.fan_failed_count, 1)
                # Parse fan_states ("FAN1/1=ok; FAN2/1=bad") or fallback space-separated fans ("FAN1/1=EXCELLENT FAN1/2=CRITICAL")
                fan_states = str(row.get("fan_states") or "")
                if fan_states:
                    bad = sum(
                        1 for part in fan_states.split(";")
                        if "=" in part and part.split("=", 1)[1].strip().lower() in {"bad", "failed", "fault", "absent", "critical"}
                    )
                    s.fan_failed_count = max(s.fan_failed_count, bad)
                else:
                    fans_str = str(row.get("fans") or "")
                    if fans_str:
                        bad = sum(
                            1 for part in fans_str.split()
                            if "=" in part and part.split("=", 1)[1].strip().lower() in {"bad", "failed", "fault", "absent", "critical"}
                        )
                        s.fan_failed_count = max(s.fan_failed_count, bad)
            snapshot.domain_coverage["hardware"] = "loaded"

    def _load_sensors(
        self, root: Path, snapshot: NFASnapshot, devices: set[str], ref_now: float
    ) -> None:
        """Load per-sensor thermal/power/fan series (BMC Redfish / DGX SXM / switch sensors)."""
        sensor_files: list[Path] = []
        for name in ("hardware_sensors.json", "bmc_sensors.json"):
            p = root / name
            if p.is_file():
                sensor_files.append(p)
        bmc_dir = root / "bmc-sensors"
        if bmc_dir.is_dir():
            sensor_files.extend(sorted(bmc_dir.glob("*.json")))

        loaded_any = False
        for path in sensor_files:
            payload = _load_json(path)
            if not isinstance(payload, dict):
                continue
            readings = payload.get("sensors") or payload.get("readings") or []
            if isinstance(readings, list):
                for rec in readings:
                    if not isinstance(rec, dict):
                        continue
                    dev = str(rec.get("device") or rec.get("host") or payload.get("host") or "").strip()
                    sid = str(rec.get("sensor_id") or rec.get("sensor") or rec.get("name") or "").strip()
                    if not dev or not sid:
                        continue
                    devices.add(dev)
                    ts = _epoch(rec.get("timestamp"), ref_now) or ref_now
                    reading = HardwareSensorReading(
                        device=dev,
                        sensor_id=sid,
                        timestamp=ts,
                        sensor_type=str(rec.get("sensor_type") or "generic"),
                        peer_group=str(rec.get("peer_group") or ""),
                        temp_c=_num(rec.get("temp_c")),
                        tlimit_c=_num(rec.get("tlimit_c")),
                        thermal_margin_c=_num(rec.get("thermal_margin_c")),
                        ambient_temp_c=_num(rec.get("ambient_temp_c")),
                        power_w=_num(rec.get("power_w")),
                        fan_rpm=_num(rec.get("fan_rpm")),
                        fan_baseline_rpm=_num(rec.get("fan_baseline_rpm")),
                        fan_max_rpm=_num(rec.get("fan_max_rpm")),
                        status=_norm_grade(rec.get("status") or "ok"),
                    )
                    snapshot.sensors.setdefault(reading.entity_key, []).append(reading)
                    loaded_any = True
        if loaded_any:
            snapshot.domain_coverage["bmc_sensors"] = "loaded"

    def _load_system_watchdog(
        self, root: Path, snapshot: NFASnapshot, devices: set[str], ref_now: float
    ) -> None:
        loaded = False
        doc = _load_json(root / "system-watchdog-state.json")
        if isinstance(doc, dict) and isinstance(doc.get("hosts"), dict):
            loaded = True
            for dev, host_state in doc["hosts"].items():
                if not isinstance(host_state, dict):
                    continue
                events = host_state.get("events")
                if not isinstance(events, list):
                    continue
                devices.add(str(dev))
                reboots = restarts = crit_restarts = 0
                latest_ts = ref_now
                for ev in events:
                    if not isinstance(ev, dict):
                        continue
                    ts = _num(ev.get("ts"))
                    if ts is None or ref_now - ts > 86400:
                        continue
                    latest_ts = max(latest_ts, ts)
                    kind = str(ev.get("kind") or "")
                    if kind == "reboot":
                        reboots += 1
                    elif kind == "service-restart":
                        cnt = _int(ev.get("count")) or 1
                        restarts += cnt
                        if str(ev.get("unit") or "") in {"frr.service", "switchd.service"}:
                            crit_restarts += cnt
                if reboots or restarts:
                    s = self._upsert_hw(snapshot, str(dev), latest_ts)
                    s.reboots_24h = max(s.reboots_24h, reboots)
                    s.service_restarts_24h = max(s.service_restarts_24h, restarts)
                    s.critical_service_restarts_24h = max(s.critical_service_restarts_24h, crit_restarts)

        ev_doc = _load_json(root / "events" / "system.json")
        if isinstance(ev_doc, dict) and isinstance(ev_doc.get("events"), list):
            loaded = True
            ev_ref = _epoch(ev_doc.get("updated_at"), ref_now) or ref_now
            per_dev: dict[str, list[int]] = {}
            for ev in ev_doc["events"]:
                if not isinstance(ev, dict):
                    continue
                dev = str(ev.get("device") or ev.get("host") or "").strip()
                ts = _epoch(ev.get("ts") or ev.get("timestamp"), ev_ref)
                if not dev or ts is None or ev_ref - ts > 86400:
                    continue
                devices.add(dev)
                bucket = per_dev.setdefault(dev, [0, 0, 0])
                kind = str(ev.get("kind") or "").lower()
                obj = str(ev.get("object") or ev.get("unit") or "").lower()
                if "reboot" in kind:
                    bucket[0] += 1
                elif "restart" in kind:
                    bucket[1] += 1
                    if obj in {"frr.service", "switchd.service"}:
                        bucket[2] += 1
            for dev, (reb, res, cres) in per_dev.items():
                s = self._upsert_hw(snapshot, dev, ev_ref)
                s.reboots_24h = max(s.reboots_24h, reb)
                s.service_restarts_24h = max(s.service_restarts_24h, res)
                s.critical_service_restarts_24h = max(s.critical_service_restarts_24h, cres)

        if loaded:
            snapshot.domain_coverage["system"] = "loaded"

    def _load_bmc(
        self, root: Path, snapshot: NFASnapshot, devices: set[str], ref_now: float
    ) -> None:
        for fname in ("bmc_results.json", "bmc-results.json"):
            doc = _load_json(root / fname)
            if not isinstance(doc, dict) or not isinstance(doc.get("rows"), list):
                continue
            ts = _epoch(doc.get("generated_at"), ref_now) or ref_now
            per_switch: dict[str, dict[str, int]] = {}
            for row in doc["rows"]:
                if not isinstance(row, dict):
                    continue
                sw = str(row.get("switch") or "").strip()
                status = str(row.get("status") or "").upper()
                if not sw:
                    continue
                devices.add(sw)
                bucket = per_switch.setdefault(
                    sw, {"MISMATCH": 0, "WRONG_PORT": 0, "PORT_DOWN": 0, "NOT_SEEN": 0, "STALE": 0}
                )
                if status in bucket:
                    bucket[status] += 1
            for sw, counts in per_switch.items():
                s = self._upsert_hw(snapshot, sw, ts)
                s.bmc_mismatch_count += counts["MISMATCH"]
                s.bmc_wrong_port_count += counts["WRONG_PORT"]
                s.bmc_port_down_count += counts["PORT_DOWN"]
                s.bmc_not_seen_count += counts["NOT_SEEN"]
                s.bmc_stale_count += counts["STALE"]
            snapshot.domain_coverage["bmc"] = "loaded"

    def _load_bgp(
        self, root: Path, snapshot: NFASnapshot, devices: set[str], ref_now: float
    ) -> None:
        loaded = False
        populated_from_history: set[str] = set()
        # When each device was collected, to tell how long a collection's
        # flap count had been gathering.
        collected: dict[str, list[float]] = {}
        doc = _load_json(root / "bgp_history.json")
        if isinstance(doc, dict):
            loaded = True
            hist = doc.get("bgp_history") if isinstance(doc.get("bgp_history"), dict) else {}
            for dev, entries in hist.items():
                if not isinstance(entries, list):
                    continue
                devices.add(str(dev))
                stamped = _measured(entries, ref_now)
                times = collected.setdefault(str(dev), [])
                times.extend(ts for ts, _ in stamped)
                for ts, entry in stamped:
                    s = self._upsert_hw(snapshot, str(dev), ts)
                    s.bgp_total_neighbors = _int(entry.get("total_neighbors")) or s.bgp_total_neighbors
                    s.bgp_established_neighbors = _int(entry.get("established_count")) or s.bgp_established_neighbors
                    s.bgp_down_neighbors = _int(entry.get("down_count")) or s.bgp_down_neighbors
                    found = (_int(entry.get("flap_count")) or 0) * _share_of_last_hour(_gap_before(times, ts))
                    s.bgp_flaps_1h = max(s.bgp_flaps_1h, int(round(found)))

            current = doc.get("current_bgp_stats") if isinstance(doc.get("current_bgp_stats"), dict) else {}
            flap_events = doc.get("flap_events") if isinstance(doc.get("flap_events"), dict) else {}
            storms = doc.get("update_storms") if isinstance(doc.get("update_storms"), dict) else {}

            for dev, stats in current.items():
                if not isinstance(stats, dict):
                    continue
                dev_s = str(dev)
                devices.add(dev_s)
                populated_from_history.add(dev_s)
                ts = _epoch(stats.get("last_update"), ref_now) or ref_now
                s = self._upsert_hw(snapshot, dev_s, ts)
                neighbors = stats.get("neighbors") if isinstance(stats.get("neighbors"), list) else []
                s.bgp_total_neighbors = _int(stats.get("total_neighbors")) or len(neighbors)
                s.bgp_established_neighbors = _int(stats.get("established_neighbors")) or sum(
                    1 for n in neighbors if isinstance(n, dict) and _norm_grade(n.get("state")) == "established"
                )
                s.bgp_down_neighbors = _int(stats.get("down_neighbors")) or max(
                    0, s.bgp_total_neighbors - s.bgp_established_neighbors
                )
                msg_rates = [
                    _num(n.get("msg_rcvd_per_min")) or 0.0
                    for n in neighbors
                    if isinstance(n, dict)
                ]
                if msg_rates:
                    s.bgp_msg_rcvd_per_min = max(s.bgp_msg_rcvd_per_min, max(msg_rates))

                f1h = 0.0
                f24h = 0
                for ev in flap_events.get(dev) or []:
                    if not isinstance(ev, dict):
                        continue
                    ev_ts = _num(ev.get("ts"))
                    cnt = _int(ev.get("count")) or 0
                    if ev_ts is None or cnt <= 0:
                        continue
                    age = ref_now - ev_ts
                    if age <= 3600:
                        f1h += cnt * _share_of_last_hour(_gap_before(collected.get(dev_s, ()), ev_ts))
                    if age <= 86400:
                        f24h += cnt
                s.bgp_flaps_1h = max(s.bgp_flaps_1h, int(round(f1h)))
                s.bgp_flaps_24h = max(s.bgp_flaps_24h, f24h)
                s.bgp_update_storms = max(
                    s.bgp_update_storms,
                    sum(
                        1
                        for ev in (storms.get(dev) or [])
                        if isinstance(ev, dict) and ref_now - (_num(ev.get("ts")) or 0.0) <= 86400
                        and _storm_above_keepalives(ev.get("above_quiet"), ev.get("rate"), ev.get("quiet"))
                    ),
                )

        # Fallback / enrichment from export/bgp.json (essential when bgp_history.json is absent or oversize)
        exp = _load_json(root / "export" / "bgp.json")
        if isinstance(exp, dict) and isinstance(exp.get("rows"), list):
            loaded = True
            ts = _epoch(exp.get("generated_at"), ref_now) or ref_now
            per_dev_counts: dict[str, list[int]] = {}
            for row in exp["rows"]:
                if not isinstance(row, dict):
                    continue
                dev = str(row.get("device") or "").strip()
                if not dev or dev in populated_from_history:
                    continue
                devices.add(dev)
                state = _norm_grade(row.get("state"))
                health = _norm_grade(row.get("health"))
                is_est = state == "established" or (not state and health == "healthy")
                bucket = per_dev_counts.setdefault(dev, [0, 0, 0])
                bucket[0] += 1
                if is_est:
                    bucket[1] += 1
                else:
                    bucket[2] += 1
            for dev, (tot, est, down) in per_dev_counts.items():
                s = self._upsert_hw(snapshot, dev, ts)
                if s.bgp_total_neighbors == 0:
                    s.bgp_total_neighbors = tot
                    s.bgp_established_neighbors = est
                    s.bgp_down_neighbors = down

        # Enrich BGP update storms / flap counts from events/bgp.json ringbuffer
        ev_doc = _load_json(root / "events" / "bgp.json")
        if isinstance(ev_doc, dict) and isinstance(ev_doc.get("events"), list):
            loaded = True
            ev_ref = _epoch(ev_doc.get("updated_at"), ref_now) or ref_now
            storms_by_dev: dict[str, int] = {}
            flaps_1h_by_dev: dict[str, float] = {}
            flaps_24h_by_dev: dict[str, int] = {}
            for ev in ev_doc["events"]:
                if not isinstance(ev, dict):
                    continue
                dev = str(ev.get("device") or "").strip()
                ts = _epoch(ev.get("ts") or ev.get("timestamp"), ev_ref)
                if not dev or ts is None:
                    continue
                age = ev_ref - ts
                if age < -300 or age > 86400:
                    continue
                devices.add(dev)
                kind = str(ev.get("kind") or "").lower()
                if "storm" in kind:
                    detail = str(ev.get("detail") or "")
                    rate = re.search(r"\(([0-9.]+) msgs/min received", detail)
                    above = re.search(r"([0-9.]+) above its quiet rate(?: of ([0-9.]+))?", detail)
                    if _storm_above_keepalives(
                        above.group(1) if above else None,
                        rate.group(1) if rate else None,
                        above.group(2) if above else None,
                    ):
                        storms_by_dev[dev] = storms_by_dev.get(dev, 0) + 1
                elif "flap" in kind:
                    flaps_24h_by_dev[dev] = flaps_24h_by_dev.get(dev, 0) + 1
                    if age <= 3600:
                        flaps_1h_by_dev[dev] = flaps_1h_by_dev.get(dev, 0.0) + _share_of_last_hour(
                            _gap_before(collected.get(dev, ()), ts)
                        )
            for dev in set(storms_by_dev) | set(flaps_24h_by_dev):
                s = self._upsert_hw(snapshot, dev, ev_ref)
                s.bgp_update_storms = max(s.bgp_update_storms, storms_by_dev.get(dev, 0))
                s.bgp_flaps_1h = max(s.bgp_flaps_1h, int(round(flaps_1h_by_dev.get(dev, 0.0))))
                s.bgp_flaps_24h = max(s.bgp_flaps_24h, flaps_24h_by_dev.get(dev, 0))

        if loaded:
            snapshot.domain_coverage["bgp"] = "loaded"

    def _load_evpn_mh(
        self, root: Path, snapshot: NFASnapshot, devices: set[str], ref_now: float
    ) -> None:
        exp = _load_json(root / "export" / "evpn-mh.json")
        if not isinstance(exp, dict) or not isinstance(exp.get("rows"), list):
            return
        ts = _epoch(exp.get("generated_at"), ref_now) or ref_now
        for row in exp["rows"]:
            if not isinstance(row, dict):
                continue
            status = _norm_grade(row.get("status"))
            inconsistent = bool(row.get("inconsistent"))
            bypass = bool(row.get("bypass_active"))
            orphan = bool(row.get("orphan"))
            for dev_col, lacp_col in (("device_a", "lacp_a"), ("device_b", "lacp_b")):
                dev = str(row.get(dev_col) or "").strip()
                if not dev:
                    continue
                devices.add(dev)
                s = self._upsert_hw(snapshot, dev, ts)
                s.evpn_mh_total_es += 1
                if status == "critical":
                    s.evpn_mh_critical_es += 1
                elif status == "warning":
                    s.evpn_mh_warning_es += 1
                if inconsistent:
                    s.evpn_mh_inconsistent_es += 1
                if bypass:
                    s.evpn_mh_bypass_es += 1
                if orphan:
                    s.evpn_mh_orphan_es += 1
                lacp = str(row.get(lacp_col) or "").strip().lower()
                if lacp in {"degraded", "down", "bypass", "no members"}:
                    s.lacp_desync_count += 1
        snapshot.domain_coverage["evpn-mh"] = "loaded"

    def _load_routes(
        self, root: Path, snapshot: NFASnapshot, devices: set[str], ref_now: float
    ) -> None:
        shard_dir = root / "routes-history"
        loaded = False
        if shard_dir.is_dir():
            for path in sorted(shard_dir.glob("*.json")):
                payload = _load_json(path)
                if not isinstance(payload, dict) or not isinstance(payload.get("history"), list):
                    continue
                dev = str(payload.get("host") or path.stem).strip()
                if not dev:
                    continue
                devices.add(dev)
                prev_total: int | None = None
                prev_vrfs: set[str] = set()
                for rec in payload["history"]:
                    if not isinstance(rec, dict):
                        continue
                    ts = _epoch(rec.get("timestamp"), ref_now)
                    vrfs = rec.get("vrfs")
                    if ts is None or not isinstance(vrfs, dict):
                        continue
                    total = sum(
                        _int(v.get("total")) or 0 for v in vrfs.values() if isinstance(v, dict)
                    )
                    s = self._upsert_hw(snapshot, dev, ts)
                    s.routes_total = total
                    if prev_total is not None:
                        s.routes_delta = total - prev_total
                        if prev_total >= ROUTE_DROP_MIN_ROUTES and total < prev_total:
                            s.routes_drop_fraction = max(
                                s.routes_drop_fraction, (prev_total - total) / float(prev_total)
                            )
                        lost_vrfs = prev_vrfs - set(vrfs.keys())
                        s.vrf_disappeared_count = max(s.vrf_disappeared_count, len(lost_vrfs))
                    prev_total = total
                    prev_vrfs = set(vrfs.keys())
                    loaded = True

        for ev_path in (root / "routes_events.json", root / "events" / "routes.json"):
            events_doc = _load_json(ev_path)
            if isinstance(events_doc, dict) and isinstance(events_doc.get("events"), list):
                ev_ref = _epoch(events_doc.get("updated_at"), ref_now) or ref_now
                for ev in events_doc["events"]:
                    if not isinstance(ev, dict):
                        continue
                    ts = _epoch(ev.get("ts") or ev.get("timestamp"), ev_ref)
                    dev = str(ev.get("host") or ev.get("device") or "").strip()
                    if not dev or ts is None or ev_ref - ts > 86400:
                        continue
                    devices.add(dev)
                    s = self._upsert_hw(snapshot, dev, ts)
                    kind = str(ev.get("kind") or "")
                    prev = _num(ev.get("prev")) or 0.0
                    curr = _num(ev.get("current")) or 0.0
                    if kind == "route-drop" and prev >= ROUTE_DROP_MIN_ROUTES:
                        s.routes_drop_fraction = max(s.routes_drop_fraction, max(0.0, (prev - curr) / prev))
                    elif kind == "vrf-disappeared":
                        s.vrf_disappeared_count += 1
                loaded = True

        if loaded:
            snapshot.domain_coverage["routes"] = "loaded"

    def _load_duplicate(
        self, root: Path, snapshot: NFASnapshot, devices: set[str], ref_now: float
    ) -> None:
        exp = _load_json(root / "export" / "duplicate.json")
        if not isinstance(exp, dict) or not isinstance(exp.get("rows"), list):
            return
        ts = _epoch(exp.get("generated_at"), ref_now) or ref_now
        for row in exp["rows"]:
            if not isinstance(row, dict) or row.get("stale"):
                continue
            ftype = str(row.get("finding_type") or "").strip().lower()
            sev = _norm_grade(row.get("severity"))
            raw_hosts = row.get("hosts")
            host_list = (
                [str(h).strip() for h in raw_hosts if str(h).strip()]
                if isinstance(raw_hosts, list)
                else [h.strip() for h in str(raw_hosts or "").split(",") if h.strip()]
            )
            delta = _int(row.get("delta")) or 0
            ev_count = _int(row.get("events")) or 0
            for dev in host_list:
                devices.add(dev)
                s = self._upsert_hw(snapshot, dev, ts)
                if ftype in {"ip", "duplicate-ip", "dup-ip"} and sev in {"warning", "critical"}:
                    s.dup_ip_active += 1
                elif ftype in {"mac", "duplicate-mac", "dup-mac"}:
                    if sev in {"warning", "critical"}:
                        s.dup_mac_confirmed += 1
                    s.mac_mobility_events += max(ev_count, 1 if delta > 0 else 0)
                    s.max_evpn_seq_delta = max(s.max_evpn_seq_delta, delta)
                    s.mac_move_rate += float(max(delta, ev_count))
        snapshot.domain_coverage["duplicate"] = "loaded"

    def _load_logs(
        self, root: Path, snapshot: NFASnapshot, devices: set[str], ref_now: float
    ) -> None:
        doc = _load_json(root / "log_summary.json")
        if isinstance(doc, dict) and isinstance(doc.get("device_counts"), dict):
            ts = _epoch(doc.get("generated_at") or doc.get("timestamp"), ref_now) or ref_now
            # A line of the sample can stand for more like it, which the
            # sample leaves out and "device_repeats" counts. They are lines
            # the device wrote: a switch whose BGP session fails to come up
            # once a second is in the sample with a dozen lines, and is not
            # quieter for it than one that wrote thirty different ones.
            repeats = doc.get("device_repeats") if isinstance(doc.get("device_repeats"), dict) else {}
            for dev, counts in doc["device_counts"].items():
                if not isinstance(counts, dict):
                    continue
                devices.add(str(dev))
                s = self._upsert_hw(snapshot, str(dev), ts)
                more = repeats.get(dev) if isinstance(repeats.get(dev), dict) else {}
                s.log_critical_count = (_int(counts.get("critical")) or 0) + (_int(more.get("critical")) or 0)
                s.log_error_count = (_int(counts.get("error")) or 0) + (_int(more.get("error")) or 0)
                s.log_warning_count = (_int(counts.get("warning")) or 0) + (_int(more.get("warning")) or 0)
                s.log_error_velocity = float(s.log_error_count + 2 * s.log_critical_count)
            snapshot.domain_coverage["logs"] = "loaded"
            return

        exp = _load_json(root / "export" / "log.json")
        if isinstance(exp, dict) and isinstance(exp.get("rows"), list):
            ts = _epoch(exp.get("generated_at"), ref_now) or ref_now
            for row in exp["rows"]:
                if not isinstance(row, dict):
                    continue
                dev = str(row.get("device") or "").strip()
                if not dev:
                    continue
                devices.add(dev)
                s = self._upsert_hw(snapshot, dev, ts)
                s.log_critical_count = _int(row.get("critical")) or 0
                s.log_error_count = _int(row.get("error")) or 0
                s.log_warning_count = _int(row.get("warning")) or 0
                s.log_error_velocity = float(s.log_error_count + 2 * s.log_critical_count)
            snapshot.domain_coverage["logs"] = "loaded"

    def _load_config_drift(
        self, root: Path, snapshot: NFASnapshot, devices: set[str], ref_now: float
    ) -> None:
        doc = _load_json(root / "config_drift_history.json")
        events = doc.get("events") if isinstance(doc, dict) and isinstance(doc.get("events"), list) else []
        if not events:
            exp = _load_json(root / "export" / "config-drift.json")
            if isinstance(exp, dict) and isinstance(exp.get("rows"), list):
                events = exp["rows"]
        if not events:
            ev_doc = _load_json(root / "events" / "config-drift.json")
            if isinstance(ev_doc, dict) and isinstance(ev_doc.get("events"), list):
                events = ev_doc["events"]
        if not events:
            return
        for ev in events:
            if not isinstance(ev, dict):
                continue
            dev = str(ev.get("device") or "").strip()
            if not dev:
                continue
            ts = _epoch(ev.get("detected_at") or ev.get("ts"), ref_now) or ref_now
            if ref_now - ts > 86400:
                continue
            devices.add(dev)
            s = self._upsert_hw(snapshot, dev, ts)
            s.config_drift_events_24h += 1
            s.config_lines_changed_24h += (_int(ev.get("lines_added")) or 0) + (_int(ev.get("lines_removed")) or 0)
        snapshot.domain_coverage["config-drift"] = "loaded"


# ---------------------------------------------------------------------------
# FeatureVector Record + Multi-Domain FeatureExtractor
# ---------------------------------------------------------------------------


@dataclass
class ExtractedEntityFeatures:
    """Computed feature vector plus diagnostic context for one entity/family."""

    entity_key: str
    device: str
    port: str | None
    family: str
    domains: list[str]
    feature_names: tuple[str, ...]
    values: list[float]
    peer_zscore: float
    peer_group_size: int
    sample_count: int
    slope_metrics: dict[str, float]
    context: dict[str, Any] = field(default_factory=dict)
    timestamp: float = field(default_factory=time.time)

    def as_dict(self) -> dict[str, float]:
        return dict(zip(self.feature_names, self.values))


@dataclass
class PortReadings:
    """The ports of some switches, measured but not yet held against the rest of the fabric."""

    physical: list[ExtractedEntityFeatures]
    rx_levels: dict[str, float]
    congestion: list[ExtractedEntityFeatures]
    loads: dict[str, float]
    devices: list[str]
    domain_coverage: dict[str, str]


def _against_peers(
    features: Sequence[ExtractedEntityFeatures],
    levels: Mapping[str, float],
    name: str,
    mad_floor: float,
) -> dict[str, float]:
    """Hold the level of every port against the ports of its switch, or of
    the whole fabric where the switch has fewer than three; how far each is
    from the median of those."""
    groups: dict[str, dict[str, float]] = {}
    for ef in features:
        if ef.entity_key in levels:
            groups.setdefault(ef.device, {})[ef.entity_key] = levels[ef.entity_key]
    everyone = None
    peers: dict[str, tuple[float, float, int]] = {}
    for group in groups.values():
        if len(group) >= 3:
            stats, size = peer_group_z_and_mad(group, mad_floor=mad_floor), len(group)
        else:
            if everyone is None:
                everyone = peer_group_z_and_mad(levels, mad_floor=mad_floor)
            stats, size = everyone, len(levels)
        for key in group:
            _, mad, delta = stats.get(key, (0.0, 0.0, 0.0))
            peers[key] = (float(mad), delta, size)
    for ef in features:
        mad, _, ef.peer_group_size = peers.get(ef.entity_key, (0.0, 0.0, 1))
        ef.values[ef.feature_names.index(name)] = ef.peer_zscore = mad
    return {key: delta for key, (_, delta, _) in peers.items()}


def _from_the_only_source(features: Sequence[ExtractedEntityFeatures], sources: set[str]) -> None:
    """A reading that does not tell its producer is of the only one that was loaded."""
    if len(sources) == 1:
        for ef in features:
            if not ef.domains:
                ef.domains.extend(sources)


class FeatureExtractor:
    """Computes temporal, peer-group, and cross-domain features from an ``NFASnapshot``."""

    def extract_all(self, snapshot: NFASnapshot) -> list[ExtractedEntityFeatures]:
        out: list[ExtractedEntityFeatures] = []
        out.extend(self.extract_physical(snapshot))
        out.extend(self.extract_congestion(snapshot))
        out.extend(self.extract_hardware_control(snapshot))
        return out

    # ---- The ports of a fabric that is read in several processes ----

    def port_readings(self, snapshot: NFASnapshot) -> PortReadings:
        """What a process that loaded the ports of some switches has to tell."""
        return PortReadings(
            *self._physical_readings(snapshot),
            *self._congestion_readings(snapshot),
            snapshot.devices,
            snapshot.domain_coverage,
        )

    def extract_shares(self, snapshot: NFASnapshot, shares: Sequence[PortReadings]) -> list[ExtractedEntityFeatures]:
        """``extract_all`` for a snapshot without ports and the readings of all of them."""
        physical = sorted((ef for share in shares for ef in share.physical), key=lambda ef: ef.entity_key)
        congestion = sorted((ef for share in shares for ef in share.congestion), key=lambda ef: ef.entity_key)
        devices, coverage = set(snapshot.devices), dict(snapshot.domain_coverage)
        for share in shares:
            devices.update(share.devices)
            coverage.update(share.domain_coverage)
        links = snapshot.links or links_heard(snapshot.heard, devices)
        self._finish_physical(
            physical,
            {key: level for share in shares for key, level in share.rx_levels.items()},
            switch_link_ports(links, snapshot.heard, {ef.entity_key for ef in physical}),
            coverage,
        )
        self._finish_congestion(
            congestion, {key: load for share in shares for key, load in share.loads.items()}, coverage
        )
        neighbors = neighbors_by_port(links)
        for ef in congestion:
            ef.context["neighbor_device"], ef.context["neighbor_port"] = neighbors.get(
                (ef.device, ef.port), (None, None)
            )
        return physical + congestion + self.extract_hardware_control(snapshot)

    # ---- Family A: Physical / Optical / BER / Flap ----

    @staticmethod
    def _latest_with(series: Sequence[Any], predicate: Any) -> Any:
        for item in reversed(series):
            if predicate(item):
                return item
        return series[-1]

    @staticmethod
    def _latest_recent_with(
        series: Sequence[Any],
        latest_ts: float,
        window_sec: float,
        predicate: Any,
    ) -> Any | None:
        """Return newest sample within ``window_sec`` of ``latest_ts`` matching ``predicate``, else ``None``."""
        for item in reversed(series):
            if (latest_ts - item.timestamp) > window_sec:
                break
            if predicate(item):
                return item
        return None

    def extract_physical(self, snapshot: NFASnapshot) -> list[ExtractedEntityFeatures]:
        extracted, rx_levels = self._physical_readings(snapshot)
        self._finish_physical(extracted, rx_levels, snapshot.switch_link_ports, snapshot.domain_coverage)
        return extracted

    @staticmethod
    def _finish_physical(
        extracted: Sequence[ExtractedEntityFeatures],
        rx_levels: Mapping[str, float],
        link_ports: set[str],
        coverage: Mapping[str, str],
    ) -> None:
        """What a port's own readings do not tell: its place among its peers, the link, the source."""
        delta = _against_peers(extracted, rx_levels, "peer_rx_mad_zscore", mad_floor=0.5)
        for ef in extracted:
            ef.context["peer_rx_delta_db"] = round(delta.get(ef.entity_key, 0.0), 3)
            ef.context["switch_link"] = ef.entity_key in link_ports
        _from_the_only_source(
            extracted, {"optical", "ber", "flap", "fabric-check", "prometheus_otel"}.intersection(coverage)
        )

    def _physical_readings(
        self, snapshot: NFASnapshot
    ) -> tuple[list[ExtractedEntityFeatures], dict[str, float]]:
        # The latest RX power of every port, and the laser currents of a switch
        by_device_bias: dict[str, list[float]] = {}
        all_rx: dict[str, float] = {}
        opt_latest_map: dict[str, PhysicalPortSample] = {}
        for key, series in snapshot.physical.items():
            if not series:
                continue
            opt_lat = self._latest_with(
                series,
                lambda s: (s.rx_power_dbm is not None or s.bias_current_ma is not None
                           or s.temperature_c is not None or s.optical_unavailable
                           or s.health_status == "unplugged" or link_was_down(s)),
            )
            opt_latest_map[key] = opt_lat
            # Keep scoring the port's own flaps and temperature, but its
            # dark receiver and idle laser are no baseline for live links.
            if link_was_down(opt_lat):
                continue
            if opt_lat.rx_power_dbm is not None:
                all_rx[key] = opt_lat.rx_power_dbm
            if opt_lat.bias_current_ma is not None and opt_lat.bias_current_ma > 0.0:
                by_device_bias.setdefault(opt_lat.device, []).append(opt_lat.bias_current_ma)

        peer_bias_median: dict[str, float] = {
            dev: statistics.median(vals) for dev, vals in by_device_bias.items() if vals
        }

        extracted: list[ExtractedEntityFeatures] = []
        for key in sorted(snapshot.physical):
            series = snapshot.physical[key]
            if not series:
                continue
            latest = series[-1]
            opt_lat = opt_latest_map[key]
            ber_lat = self._latest_with(
                series,
                lambda s: (
                    s.raw_ber is not None
                    or s.effective_ber is not None
                    or s.symbol_error_delta > 0
                    or s.fec_uncorrectable_delta > 0
                    or s.crc_errors_rate > 0
                    or s.fcs_errors_rate > 0
                    or s.delta_rx_errors > 0
                    or s.delta_tx_errors > 0
                    or s.ber_grade != "unknown"
                ),
            )
            empty_phys = PhysicalPortSample(
                device=latest.device, port=latest.port, timestamp=latest.timestamp
            )
            flap_lat = (
                self._latest_recent_with(
                    series,
                    latest.timestamp,
                    3600.0,
                    lambda s: s.flaps_24h > 0 or s.flaps_1h > 0 or s.flaps_5m > 0,
                )
                or empty_phys
            )
            mm_lat = (
                self._latest_recent_with(
                    series,
                    latest.timestamp,
                    3600.0,
                    lambda s: (
                        s.mtu_mismatch
                        or s.speed_mismatch
                        or s.fec_mismatch
                        or s.autoneg_mismatch
                        or s.config_mtu_mismatch
                    ),
                )
                or empty_phys
            )

            # The RX, bias and BER trends are read from the samples of a
            # working link only; the module temperature is real either way.
            lit = [s for s in series if not link_was_down(s)]
            # Missing DOM invalidates optical trends only. BER, CRC and flap
            # measurements remain useful even if the module cannot be read.
            absent = opt_lat.optical_unavailable or opt_lat.health_status == "unplugged"
            rx_pts = [] if absent else [(s.timestamp, s.rx_power_dbm) for s in lit if s.rx_power_dbm is not None]
            bias_pts = [] if absent else [(s.timestamp, s.bias_current_ma) for s in lit if s.bias_current_ma is not None]
            temp_pts = [] if absent else [(s.timestamp, s.temperature_c) for s in series if s.temperature_c is not None]
            last_rx_age = None
            if absent:
                last_rx_age = next((max(0, round(snapshot.timestamp - s.timestamp))
                                    for s in reversed(series) if s.rx_power_dbm is not None), None)
            # The BER trend is that of the link as it now is: a link that
            # came up again starts another.
            #
            # Its history has the last dozen scans only. Ten minutes apart
            # they span less than a slope per day needs, and no BER climbed
            # ever; the newest sample brings one reading an hour of the day.
            last_flap = snapshot.last_flap.get(key)
            readings = [
                (s.timestamp, reading) for s in since_the_last_flap(lit, last_flap)
                for reading in (s.raw_ber if s.raw_ber is not None else s.effective_ber,) if reading is not None
            ]
            before = (readings[0][0] if readings else latest.timestamp) - SAME_COLLECTION_SECONDS
            ber_pts = [
                (at, safe_log10_ber(reading))
                for at, reading in [
                    *((at, reading) for at, reading in next(
                        (s.ber_hours for s in itertools.islice(reversed(series), 4) if s.ber_hours), ())
                      if at < before and (last_flap is None or at >= last_flap - SAME_COLLECTION_SECONDS)),
                    *readings]
                if ber_was_measured(reading, floor=BER_TREND_FLOOR)
            ]

            rx_short, rx_med, rx_long, rx_accel = windowed_slopes(
                [p[0] for p in rx_pts],
                [p[1] for p in rx_pts],
                unit_seconds=86400.0,
                min_standard_errors=RX_SLOPE_MIN_STANDARD_ERRORS,
                min_scatter=RX_READING_MIN_SCATTER_DB,
                hold_one_out=True,
                one_move_is_no_slope=True,
            )
            rx_slope_24h = rx_med if abs(rx_med) >= abs(rx_short) * 0.5 else rx_short

            bias_short, bias_med, _, _ = windowed_slopes(
                [p[0] for p in bias_pts],
                [p[1] for p in bias_pts],
                unit_seconds=86400.0,
                min_standard_errors=BIAS_SLOPE_MIN_STANDARD_ERRORS,
                scatter_fraction=BIAS_READING_SCATTER_FRACTION,
            )
            bias_slope_24h = max(bias_med, bias_short) if (bias_med > 0 or bias_short > 0) else bias_med

            _, temp_slope_24h, _, _ = windowed_slopes(
                [p[0] for p in temp_pts], [p[1] for p in temp_pts], unit_seconds=86400.0
            )
            # A BER climb has to stand without any one of its readings, as a
            # fall of the RX power has to. A port read 4e-12 once and its
            # usual 1e-11 two hours later: the two readings of the last six
            # hours were "+4.73 decades a day" and the most points a climb
            # gives.
            #
            # And one move is no climb, as it is no fall of the RX power. A
            # port to a server read 5e-12 three times and, the link having
            # come up again once, 1e-10 the three times after: "+2.45 decades
            # a day" for a level that had moved and held.
            ber_short, ber_med, _, _ = windowed_slopes(
                [p[0] for p in ber_pts],
                [p[1] for p in ber_pts],
                unit_seconds=86400.0,
                reading_step=ber_reading_step,
                hold_one_out=True,
                one_move_is_no_slope=True,
            )
            ber_slope_24h = max(ber_med, ber_short) if (ber_med > 0 or ber_short > 0) else ber_med

            rx_power = opt_lat.rx_power_dbm if opt_lat.rx_power_dbm is not None else -3.0
            tx_power = opt_lat.tx_power_dbm if opt_lat.tx_power_dbm is not None else -2.0
            if opt_lat.link_margin_db is not None:
                link_margin = opt_lat.link_margin_db
            elif opt_lat.rx_power_dbm is not None:
                ref = opt_lat.rx_low_alarm_dbm if opt_lat.rx_low_alarm_dbm is not None else -14.0
                link_margin = opt_lat.rx_power_dbm - ref
            else:
                link_margin = 10.0

            bias_ma = opt_lat.bias_current_ma if opt_lat.bias_current_ma is not None else 35.0
            mod_temp = opt_lat.temperature_c if opt_lat.temperature_c is not None else 40.0
            volt_dev = abs(opt_lat.voltage_v - 3.3) if opt_lat.voltage_v is not None else 0.0

            log_raw_ber = safe_log10_ber(ber_lat.raw_ber)
            log_eff_ber = safe_log10_ber(ber_lat.effective_ber)

            recent_ber_samples = [
                s for s in series if (latest.timestamp - s.timestamp) <= 3600.0
            ] or [ber_lat]
            sym_delta_recent = max(
                ber_lat.symbol_error_delta if (latest.timestamp - ber_lat.timestamp) <= 3600.0 else 0,
                max((s.symbol_error_delta for s in recent_ber_samples), default=0),
            )
            fec_uncorr_recent = max(
                ber_lat.fec_uncorrectable_delta if (latest.timestamp - ber_lat.timestamp) <= 3600.0 else 0,
                max((s.fec_uncorrectable_delta for s in recent_ber_samples), default=0),
            )
            sym_rate = math.log1p(max(0, sym_delta_recent) + 5 * max(0, fec_uncorr_recent))
            crc_rate = math.log1p(
                max(0.0, ber_lat.crc_errors_rate)
                + max(0.0, ber_lat.fcs_errors_rate)
                + max(0, ber_lat.delta_rx_errors)
                + max(0, ber_lat.delta_tx_errors)
            )
            mismatch_flags = float(
                int(mm_lat.mtu_mismatch)
                + int(mm_lat.speed_mismatch)
                + int(mm_lat.fec_mismatch)
                + int(mm_lat.autoneg_mismatch)
                + int(mm_lat.config_mtu_mismatch)
            )
            # Cross-domain interaction: simultaneous optical degradation + BER climb or bias climb
            cross_rx_ber = (
                max(0.0, -rx_slope_24h) * max(0.0, ber_slope_24h)
                + max(0.0, -rx_slope_24h) * max(0.0, bias_slope_24h / 4.0)
                + max(0.0, bias_slope_24h / 5.0) * max(0.0, ber_slope_24h)
            )

            has_optical = opt_lat.rx_power_dbm is not None or opt_lat.bias_current_ma is not None
            has_ber = ber_lat.raw_ber is not None or ber_lat.effective_ber is not None
            domains: list[str] = []
            if (has_optical or opt_lat.temperature_c is not None or opt_lat.tx_power_dbm is not None
                    or opt_lat.voltage_v is not None or opt_lat.link_margin_db is not None
                    or opt_lat.health_status != "unknown"):
                domains.append("optical")
            if (has_ber or sym_delta_recent > 0 or fec_uncorr_recent > 0 or ber_lat.ber_grade != "unknown"
                    or ber_lat.frame_error_density is not None or ber_lat.symbol_errors is not None
                    or ber_lat.delta_rx_errors or ber_lat.delta_tx_errors):
                domains.append("ber")
            if ber_lat.crc_errors_rate > 0 or ber_lat.fcs_errors_rate > 0:
                domains.append("prometheus_otel")
            if flap_lat.flaps_24h > 0 or flap_lat.flaps_1h > 0 or latest.carrier_transitions:
                domains.append("flap")
            if mismatch_flags > 0:
                domains.append("fabric-check")

            values = [
                float(rx_power),
                float(tx_power),
                float(link_margin),
                float(bias_ma),
                float(mod_temp),
                float(volt_dev),
                float(rx_slope_24h),
                float(rx_accel),
                float(bias_slope_24h),
                float(temp_slope_24h),
                float(log_raw_ber),
                float(log_eff_ber),
                float(ber_slope_24h),
                float(sym_rate),
                float(crc_rate),
                float(flap_lat.flaps_1h),
                float(flap_lat.flaps_24h),
                float(mismatch_flags),
                0.0,  # peer_rx_mad_zscore
                float(cross_rx_ber),
            ]
            extracted.append(
                ExtractedEntityFeatures(
                    entity_key=key,
                    device=latest.device,
                    port=latest.port,
                    family=FAMILY_PHYSICAL,
                    domains=domains,
                    feature_names=PHYSICAL_FEATURE_NAMES,
                    values=values,
                    peer_zscore=0.0,
                    peer_group_size=1,
                    sample_count=len(series),
                    slope_metrics={
                        "rx_power_slope_db_per_24h": round(rx_slope_24h, 4),
                        "rx_power_long_slope_db_per_24h": round(rx_long, 4),
                        "bias_current_slope_ma_per_24h": round(bias_slope_24h, 4),
                        "log10_ber_slope_per_24h": round(ber_slope_24h, 4),
                        "temp_slope_c_per_24h": round(temp_slope_24h, 4),
                    },
                    context={
                        "health_status": opt_lat.health_status,
                        "optical_unavailable": absent,
                        "last_rx_age_seconds": last_rx_age,
                        "link_down": link_was_down(opt_lat),
                        "ber_grade": ber_lat.ber_grade,
                        "peer_bias_median_ma": round(peer_bias_median.get(latest.device, 0.0), 3),
                        "bias_high_warning_ma": opt_lat.bias_high_warning_ma,
                        "has_optical": has_optical,
                        "has_ber": has_ber,
                        "flaps_5m": flap_lat.flaps_5m,
                        "mismatch_details": [
                            name
                            for name, flag in (
                                ("mtu", mm_lat.mtu_mismatch),
                                ("speed", mm_lat.speed_mismatch),
                                ("fec", mm_lat.fec_mismatch),
                                ("autoneg", mm_lat.autoneg_mismatch),
                                ("config-mtu", mm_lat.config_mtu_mismatch),
                            )
                            if flag
                        ],
                    },
                    timestamp=latest.timestamp,
                )
            )
        return extracted, all_rx

    # ---- Family B: RoCEv2 Congestion (PFC/ECN + Prometheus/OTEL) ----

    def extract_congestion(self, snapshot: NFASnapshot) -> list[ExtractedEntityFeatures]:
        extracted, loads = self._congestion_readings(snapshot)
        self._finish_congestion(extracted, loads, snapshot.domain_coverage)
        return extracted

    @staticmethod
    def _finish_congestion(
        extracted: Sequence[ExtractedEntityFeatures], loads: Mapping[str, float], coverage: Mapping[str, str]
    ) -> None:
        _against_peers(extracted, loads, "peer_congestion_mad_zscore", mad_floor=0.75)
        # A completely quiet sample has no nonzero counters to identify
        # its producer. A single loaded source still identifies it.
        _from_the_only_source(extracted, {"pfc-ecn", "prometheus_otel"}.intersection(coverage))

    def _congestion_readings(
        self, snapshot: NFASnapshot
    ) -> tuple[list[ExtractedEntityFeatures], dict[str, float]]:
        # Congestion intensity of every port (excluding collection_error / first_sample ports)
        all_intensity: dict[str, float] = {}
        for key, series in snapshot.congestion.items():
            if not series:
                continue
            latest = series[-1]
            if not _usable_congestion(latest):
                continue
            intensity = (
                _pauses(latest.tx_pause_rate)
                + _pauses(latest.rx_pause_rate)
                + 0.25 * max(0.0, latest.ecn_share_percent)
                + 2.0 * math.log1p(max(0.0, latest.egress_hoq_rate + latest.egress_hoq_stall_rate))
                + 2.0 * math.log1p(max(0, latest.loss_delta))
            )
            all_intensity[key] = intensity

        extracted: list[ExtractedEntityFeatures] = []
        for key in sorted(snapshot.congestion):
            series = snapshot.congestion[key]
            if not series:
                continue
            latest = series[-1]
            if not _usable_congestion(latest):
                values = [0.0] * len(CONGESTION_FEATURE_NAMES)
                extracted.append(
                    ExtractedEntityFeatures(
                        entity_key=key,
                        device=latest.device,
                        port=latest.port,
                        family=FAMILY_CONGESTION,
                        domains=["pfc-ecn"],
                        feature_names=CONGESTION_FEATURE_NAMES,
                        values=values,
                        peer_zscore=0.0,
                        peer_group_size=1,
                        sample_count=len(series),
                        slope_metrics={
                            "tx_pause_log_slope_per_1h": 0.0,
                            "rx_pause_log_slope_per_1h": 0.0,
                            "pfc_pause_accel": 0.0,
                            "ecn_share_slope_per_1h": 0.0,
                        },
                        context={
                            "sample_status": latest.sample_status,
                            "signal": latest.signal,
                            "sample_span_seconds": latest.sample_duration_seconds,
                            "rx_pause_rate": 0.0,
                            "tx_pause_rate": 0.0,
                            "ecn_share_percent": 0.0,
                            "loss_delta": 0,
                            "egress_hoq_rate": 0.0,
                            "egress_hoq_stall_rate": 0.0,
                            "rx_buffer_full_rate": 0.0,
                            "neighbor_device": latest.neighbor_device,
                            "neighbor_port": latest.neighbor_port,
                            "culprit_asymmetry": 0.0,
                        },
                        timestamp=latest.timestamp,
                    )
                )
                continue

            # The oldest samples of a port may be put away unbuilt: plain
            # quiet readings, every one of which counts. When none of the
            # others has pauses that count or a marked packet either, every
            # series a trend is fitted to is zeros and every trend is none.
            plain = getattr(series, "plain", 0)
            flat = False
            if plain:
                others = [s for s in series.rest() if _usable_congestion(s)]
                flat = all(
                    _pauses(s.rx_pause_rate, s.tx_pause_rate) == 0.0
                    and max(0.0, s.ecn_share_percent) == 0.0
                    for s in others
                )
            if flat:
                valid_count = plain + len(others)
                rx_p_slope_1h = tx_p_slope_1h = pfc_accel = ecn_slope_1h = 0.0
            else:
                valid_series = [s for s in series if _usable_congestion(s)] or [latest]
                valid_count = len(valid_series)
                ts_all = [s.timestamp for s in valid_series]
                rx_p_series = [_pauses(s.rx_pause_rate) for s in valid_series]
                tx_p_series = [_pauses(s.tx_pause_rate) for s in valid_series]
                tot_p_series = [_pauses(s.rx_pause_rate, s.tx_pause_rate) for s in valid_series]
                ecn_series = [max(0.0, s.ecn_share_percent) for s in valid_series]

                rx_p_slope_1h = linear_slope(ts_all, rx_p_series, unit_seconds=3600.0)
                tx_p_slope_1h = linear_slope(ts_all, tx_p_series, unit_seconds=3600.0)
                _, _, _, pfc_accel = windowed_slopes(ts_all, tot_p_series, unit_seconds=3600.0)
                ecn_slope_1h = linear_slope(ts_all, ecn_series, unit_seconds=3600.0)

            rx_p_log = _pauses(latest.rx_pause_rate)
            tx_p_log = _pauses(latest.tx_pause_rate)
            ecn_rate_log = math.log1p(max(0.0, latest.ecn_marked_rate))
            ecn_share = max(0.0, latest.ecn_share_percent)
            loss_log = math.log1p(max(0, latest.loss_delta))
            rx_buf_full_log = math.log1p(max(0.0, latest.rx_buffer_full_rate))
            rx_buf_almost_log = math.log1p(max(0.0, latest.rx_buffer_almost_full_rate))
            hoq_log = math.log1p(max(0.0, latest.egress_hoq_rate + latest.egress_hoq_stall_rate))
            hoq_stall_log = math.log1p(max(0.0, latest.egress_hoq_stall_rate))
            discards_log = math.log1p(
                max(0.0, latest.if_in_discards_rate)
                + max(0.0, latest.if_out_discards_rate)
                + max(0.0, latest.drop_events_rate)
            )
            tx_wait_log = math.log1p(max(0.0, latest.tx_wait_rate))

            # Culprit vs Victim asymmetry:
            # - Culprit / local congestion origin: sends TX pause upstream, exhibits local ECN/HOQ/rx_buffer_full/discards
            # - Victim: receives RX pause from downstream while local HOQ/TX-pause remain quiet
            culprit_drive = tx_p_log + 1.8 * hoq_log + 1.4 * rx_buf_full_log + 0.12 * ecn_share + 1.5 * loss_log
            victim_drive = rx_p_log
            culprit_asym = (culprit_drive - victim_drive) / (culprit_drive + victim_drive + 1.0)

            pfc_growth = max(0.0, pfc_accel) + max(0.0, tx_p_slope_1h) + 0.5 * max(0.0, rx_p_slope_1h)
            cross_pfc_hoq = pfc_growth * (1.0 + hoq_log + rx_buf_full_log + loss_log)

            domains = []
            if (latest.signal != "quiet" or latest.rx_pause_delta or latest.tx_pause_delta
                    or latest.ecn_marked_delta or rx_p_log or tx_p_log or ecn_rate_log or loss_log
                    or ecn_share or rx_p_slope_1h or tx_p_slope_1h or ecn_slope_1h or pfc_accel):
                domains.append("pfc-ecn")
            if rx_buf_full_log or rx_buf_almost_log or hoq_log or discards_log or tx_wait_log:
                domains.append("prometheus_otel")

            values = [
                float(rx_p_log),
                float(tx_p_log),
                float(rx_p_slope_1h),
                float(tx_p_slope_1h),
                float(pfc_accel),
                float(ecn_rate_log),
                float(ecn_share),
                float(ecn_slope_1h),
                float(loss_log),
                float(rx_buf_full_log),
                float(rx_buf_almost_log),
                float(hoq_log),
                float(hoq_stall_log),
                float(discards_log),
                float(tx_wait_log),
                float(culprit_asym),
                0.0,  # peer_congestion_mad_zscore
                float(cross_pfc_hoq),
            ]
            extracted.append(
                ExtractedEntityFeatures(
                    entity_key=key,
                    device=latest.device,
                    port=latest.port,
                    family=FAMILY_CONGESTION,
                    domains=domains,
                    feature_names=CONGESTION_FEATURE_NAMES,
                    values=values,
                    peer_zscore=0.0,
                    peer_group_size=1,
                    sample_count=valid_count,
                    slope_metrics={
                        "tx_pause_log_slope_per_1h": round(tx_p_slope_1h, 4),
                        "rx_pause_log_slope_per_1h": round(rx_p_slope_1h, 4),
                        "pfc_pause_accel": round(pfc_accel, 4),
                        "ecn_share_slope_per_1h": round(ecn_slope_1h, 4),
                    },
                    context={
                        "sample_status": latest.sample_status,
                        "signal": latest.signal,
                        "sample_span_seconds": latest.sample_duration_seconds,
                        "rx_pause_rate": latest.rx_pause_rate,
                        "tx_pause_rate": latest.tx_pause_rate,
                        "ecn_share_percent": ecn_share,
                        "loss_delta": latest.loss_delta,
                        "egress_hoq_rate": latest.egress_hoq_rate,
                        "egress_hoq_stall_rate": latest.egress_hoq_stall_rate,
                        "rx_buffer_full_rate": latest.rx_buffer_full_rate,
                        "neighbor_device": latest.neighbor_device,
                        "neighbor_port": latest.neighbor_port,
                        "culprit_asymmetry": round(culprit_asym, 4),
                    },
                    timestamp=latest.timestamp,
                )
            )
        return extracted, all_intensity

    # ---- Family C: Hardware / BMC / Control Plane ----

    def extract_hardware_control(self, snapshot: NFASnapshot) -> list[ExtractedEntityFeatures]:
        extracted: list[ExtractedEntityFeatures] = []

        # 1) Per-sensor peer-group extraction (catches localized cooling defects e.g. SXM3/SXM4)
        all_sensors: dict[str, list[HardwareSensorReading]] = {
            k: list(v) for k, v in snapshot.sensors.items() if v
        }
        # Also collect sensors embedded inside HardwareControlSample
        for dev, series in snapshot.hardware_control.items():
            for sample in series:
                for sr in sample.sensors:
                    all_sensors.setdefault(sr.entity_key, []).append(sr)
        for series in all_sensors.values():
            series.sort(key=lambda r: r.timestamp)

        if all_sensors:
            extracted.extend(self._extract_sensor_entities(all_sensors))

        # 2) Device-level hardware + BMC + control-plane extraction
        # Peer group for switch temperatures by hardware model (or device_role when model absent)
        temps_by_group: dict[str, dict[str, float]] = {}
        all_dev_temps: dict[str, float] = {}
        hw_latest_map: dict[str, HardwareControlSample] = {}
        for dev, series in snapshot.hardware_control.items():
            if not series:
                continue
            hw_lat = self._latest_with(
                series,
                lambda s: (
                    s.asic_temp_c is not None
                    or s.cpu_temp_c is not None
                    or s.psu_efficiency is not None
                    or s.psu_status != "unknown"
                    or s.fan_status != "unknown"
                    or bool(s.fan_rpms)
                    or bool(s.device_model)
                ),
            )
            hw_latest_map[dev] = hw_lat
            temps = [t for t in (hw_lat.asic_temp_c, hw_lat.cpu_temp_c) if t is not None]
            if temps:
                mx = max(temps)
                grp_key = hw_lat.device_model or hw_lat.device_role
                temps_by_group.setdefault(grp_key, {})[dev] = mx
                all_dev_temps[dev] = mx

        dev_temp_peer: dict[str, tuple[float, float, float]] = {}
        dev_peer_sizes: dict[str, int] = {}
        for grp_key, grp in temps_by_group.items():
            eff = grp if len(grp) >= 3 else all_dev_temps
            stats = peer_group_z_and_mad(eff, mad_floor=2.0)
            company = peers_as_hot(eff)
            for dev in grp:
                dev_stats = stats.get(dev, (0.0, 0.0, 0.0))
                if dev_stats[2] > 0.0 and company.get(dev, 0) > THERMAL_OUTLIER_MAX_AS_HOT:
                    # As hot as a class of its peers: the level of those is
                    # its own, and it is no outlier above them.
                    dev_stats = (0.0, 0.0, 0.0)
                dev_temp_peer[dev] = dev_stats
                dev_peer_sizes[dev] = len(eff)

        active_win = 3600.0
        route_win = 6 * 3600.0
        for dev in sorted(snapshot.hardware_control):
            series = snapshot.hardware_control[dev]
            if not series:
                continue
            latest = series[-1]
            hw_lat = hw_latest_map[dev]
            empty_hw = HardwareControlSample(device=dev, timestamp=latest.timestamp)
            grade_lat = self._latest_with(series, lambda s: s.overall_grade != "unknown")
            # Scope control-plane / log / BMC / event indicators to the active
            # collection window so faults resolved hours earlier do not stay
            # permanently pinned at CRITICAL after recovery.
            bgp_lat = (
                self._latest_recent_with(
                    series,
                    latest.timestamp,
                    active_win,
                    lambda s: (
                        s.bgp_total_neighbors > 0
                        or s.bgp_down_neighbors > 0
                        or s.bgp_flaps_1h > 0
                        or s.bgp_flaps_24h > 0
                        or s.bgp_update_storms > 0
                    ),
                )
                or empty_hw
            )
            routes_lat = (
                self._latest_recent_with(
                    series,
                    latest.timestamp,
                    active_win,
                    lambda s: s.routes_total > 0 or s.routes_drop_fraction > 0 or s.vrf_disappeared_count > 0,
                )
                or empty_hw
            )
            evpn_lat = (
                self._latest_recent_with(
                    series,
                    latest.timestamp,
                    active_win,
                    lambda s: (
                        s.evpn_mh_total_es > 0
                        or s.evpn_mh_critical_es > 0
                        or s.evpn_mh_warning_es > 0
                        or s.evpn_mh_inconsistent_es > 0
                        or s.evpn_mh_bypass_es > 0
                        or s.lacp_desync_count > 0
                    ),
                )
                or empty_hw
            )
            dup_lat = (
                self._latest_recent_with(
                    series,
                    latest.timestamp,
                    active_win,
                    lambda s: s.dup_ip_active > 0 or s.dup_mac_confirmed > 0 or s.mac_move_rate > 0,
                )
                or empty_hw
            )
            bmc_lat = (
                self._latest_recent_with(
                    series,
                    latest.timestamp,
                    active_win,
                    lambda s: (
                        s.bmc_mismatch_count > 0
                        or s.bmc_wrong_port_count > 0
                        or s.bmc_port_down_count > 0
                        or s.bmc_sensor_faults > 0
                        or s.bmc_stale_count > 0
                    ),
                )
                or empty_hw
            )
            log_lat = (
                self._latest_recent_with(
                    series,
                    latest.timestamp,
                    active_win,
                    lambda s: s.log_critical_count > 0 or s.log_error_count > 0 or s.log_error_velocity > 0,
                )
                or empty_hw
            )
            sys_lat = (
                self._latest_recent_with(
                    series,
                    latest.timestamp,
                    active_win,
                    lambda s: s.reboots_24h > 0 or s.service_restarts_24h > 0 or s.critical_service_restarts_24h > 0,
                )
                or empty_hw
            )
            drift_lat = (
                self._latest_recent_with(
                    series,
                    latest.timestamp,
                    active_win,
                    lambda s: s.config_drift_events_24h > 0,
                )
                or empty_hw
            )

            temp_pts = [
                (s.timestamp, max(t for t in (s.asic_temp_c, s.cpu_temp_c) if t is not None))
                for s in series
                if s.asic_temp_c is not None or s.cpu_temp_c is not None
            ]
            _, temp_slope_24h, _, _ = windowed_slopes(
                [p[0] for p in temp_pts], [p[1] for p in temp_pts], unit_seconds=86400.0
            )
            max_temp = temp_pts[-1][1] if temp_pts else 40.0
            ambient = hw_lat.ambient_temp_c if hw_lat.ambient_temp_c is not None else 24.0
            temp_delta_amb = max(0.0, max_temp - ambient)
            model_upper = hw_lat.device_model.upper()
            default_tlimit = 105.0 if model_upper.startswith(("SN", "MSN", "QM", "MQM")) else 85.0
            if hw_lat.tlimit_margin_c is not None:
                tlimit_margin = hw_lat.tlimit_margin_c
            elif hw_lat.tlimit_c is not None:
                tlimit_margin = hw_lat.tlimit_c - max_temp
            else:
                tlimit_margin = max(0.0, default_tlimit - max_temp)

            power_w = hw_lat.psu_out_w or hw_lat.psu_in_w
            rth = (temp_delta_amb / max(power_w, 25.0)) if (power_w and power_w > 0) else 0.0

            _, peer_temp_mad, peer_temp_delta = dev_temp_peer.get(dev, (0.0, 0.0, 0.0))

            # Fan cohort ratios
            fan_vals = [float(v) for v in hw_lat.fan_rpms.values() if v is not None and math.isfinite(v)]
            fan_min_cohort = hw_lat.fan_min_cohort_ratio if hw_lat.fan_min_cohort_ratio is not None else 1.0
            fan_rpm_ratio = 1.0
            if fan_vals:
                pos_fans = [v for v in fan_vals if v > 0]
                if pos_fans:
                    med_rpm = statistics.median(pos_fans)
                    if hw_lat.fan_min_cohort_ratio is None:
                        fan_min_cohort = min(fan_vals) / max(med_rpm, 1.0)
                    if hw_lat.fan_baseline_rpm and hw_lat.fan_baseline_rpm > 0:
                        fan_rpm_ratio = med_rpm / hw_lat.fan_baseline_rpm
                else:
                    fan_min_cohort = 0.0

            # Cross-feature: fans ramping up while temperature still elevated or climbing
            cross_fan_temp = max(0.0, fan_rpm_ratio - 1.0) * (
                max(0.0, peer_temp_delta) + max(0.0, temp_slope_24h) + max(0.0, max_temp - 55.0) * 0.5
            )

            psu_eff_def = max(0.0, 88.0 - hw_lat.psu_efficiency) if hw_lat.psu_efficiency is not None else 0.0
            psu_fault = 1.0 if (hw_lat.psu_failed_count > 0 or not hw_lat.psu_redundancy_ok) else 0.0
            load_pc = hw_lat.load_per_core if hw_lat.load_per_core is not None else (
                (hw_lat.load_raw / hw_lat.cores) if (hw_lat.load_raw is not None and hw_lat.cores) else 0.2
            )
            mem_pct = hw_lat.memory_pct if hw_lat.memory_pct is not None else 30.0
            bmc_anom = float(
                bmc_lat.bmc_mismatch_count
                + bmc_lat.bmc_wrong_port_count
                + bmc_lat.bmc_port_down_count
                + bmc_lat.bmc_sensor_faults
                + 0.5 * bmc_lat.bmc_stale_count
            )
            bgp_down_ratio = (
                bgp_lat.bgp_down_neighbors / float(max(bgp_lat.bgp_total_neighbors, 1))
                if bgp_lat.bgp_total_neighbors > 0
                else (1.0 if bgp_lat.bgp_down_neighbors > 0 else 0.0)
            )
            bgp_flap_vel = float(
                bgp_lat.bgp_flaps_1h + 0.25 * bgp_lat.bgp_flaps_24h + 3.0 * bgp_lat.bgp_update_storms
            )
            evpn_desync = float(
                evpn_lat.evpn_mh_critical_es
                + evpn_lat.evpn_mh_inconsistent_es
                + evpn_lat.evpn_mh_bypass_es
                + evpn_lat.lacp_desync_count
                + 0.5 * evpn_lat.evpn_mh_warning_es
                + 0.5 * evpn_lat.evpn_mh_orphan_es
            )
            routes_recovered = (
                routes_lat.routes_total > 0
                and routes_lat.routes_drop_fraction < 0.05
                and routes_lat.vrf_disappeared_count == 0
                and routes_lat.ecmp_width_drop == 0
            )
            if routes_recovered:
                route_drop_max = routes_lat.routes_drop_fraction
                vrf_lost_max = routes_lat.vrf_disappeared_count
                ecmp_drop_max = routes_lat.ecmp_width_drop
            else:
                recent_route_samples = [
                    s for s in series if (latest.timestamp - s.timestamp) <= route_win
                ]
                route_drop_max = max(
                    (s.routes_drop_fraction for s in recent_route_samples),
                    default=routes_lat.routes_drop_fraction,
                )
                vrf_lost_max = max(
                    (s.vrf_disappeared_count for s in recent_route_samples),
                    default=routes_lat.vrf_disappeared_count,
                )
                ecmp_drop_max = max(
                    (s.ecmp_width_drop for s in recent_route_samples),
                    default=routes_lat.ecmp_width_drop,
                )
            route_churn = float(
                route_drop_max * 10.0
                + 5.0 * vrf_lost_max
                + float(ecmp_drop_max)
            )
            dup_rate = float(
                3.0 * dup_lat.dup_ip_active
                + 3.0 * dup_lat.dup_mac_confirmed
                + math.log1p(max(0.0, dup_lat.mac_move_rate))
            )
            syslog_vel = float(
                4.0 * log_lat.log_critical_count
                + math.log1p(max(0.0, log_lat.log_error_velocity))
                + 5.0 * sys_lat.critical_service_restarts_24h
                + 3.0 * sys_lat.reboots_24h
                + 1.5 * max(0, sys_lat.service_restarts_24h - sys_lat.critical_service_restarts_24h)
            )

            domains: list[str] = ["hardware"]
            if bmc_anom > 0:
                domains.append("bmc")
            if bgp_down_ratio > 0 or bgp_flap_vel > 0:
                domains.append("bgp")
            if evpn_desync > 0:
                domains.append("evpn-mh")
            if route_churn > 0:
                domains.append("routes")
            if dup_rate > 0:
                domains.append("duplicate")
            if syslog_vel > 0:
                domains.append("logs")
            if (
                sys_lat.reboots_24h > 0
                or sys_lat.service_restarts_24h > 0
                or sys_lat.critical_service_restarts_24h > 0
            ):
                domains.append("system")
            if drift_lat.config_drift_events_24h > 0:
                domains.append("config-drift")

            values = [
                float(max_temp),
                float(tlimit_margin),
                float(temp_delta_amb),
                float(temp_slope_24h),
                float(rth),
                float(peer_temp_mad),
                0.0,  # peer_rth_mad_zscore (primarily populated on sensor peer groups)
                float(fan_rpm_ratio),
                float(fan_min_cohort),
                float(hw_lat.fan_failed_count),
                float(cross_fan_temp),
                float(psu_eff_def),
                float(psu_fault),
                float(load_pc),
                float(mem_pct),
                float(bmc_anom),
                float(bgp_down_ratio),
                float(bgp_flap_vel),
                float(evpn_desync),
                float(route_churn),
                float(dup_rate),
                float(syslog_vel),
            ]
            extracted.append(
                ExtractedEntityFeatures(
                    entity_key=dev,
                    device=dev,
                    port=None,
                    family=FAMILY_HARDWARE_CONTROL,
                    domains=domains,
                    feature_names=HARDWARE_CONTROL_FEATURE_NAMES,
                    values=values,
                    peer_zscore=float(peer_temp_mad),
                    peer_group_size=dev_peer_sizes.get(dev, 1),
                    sample_count=len(series),
                    slope_metrics={"temp_slope_c_per_24h": round(temp_slope_24h, 4)},
                    context={
                        "entity_kind": "device",
                        "device_model": hw_lat.device_model,
                        "overall_grade": grade_lat.overall_grade,
                        "peer_temp_delta_c": round(peer_temp_delta, 2),
                        "bgp_down_neighbors": bgp_lat.bgp_down_neighbors,
                        "bgp_flaps_1h": bgp_lat.bgp_flaps_1h,
                        "bgp_update_storms": bgp_lat.bgp_update_storms,
                        "vrf_disappeared_count": vrf_lost_max,
                        "routes_total": routes_lat.routes_total,
                        "routes_drop_fraction": round(route_drop_max, 3),
                        "dup_ip_active": dup_lat.dup_ip_active,
                        "dup_mac_confirmed": dup_lat.dup_mac_confirmed,
                        "evpn_mh_critical_es": evpn_lat.evpn_mh_critical_es,
                        "lacp_desync_count": evpn_lat.lacp_desync_count,
                        "log_critical_count": log_lat.log_critical_count,
                        "critical_service_restarts_24h": sys_lat.critical_service_restarts_24h,
                    },
                    timestamp=latest.timestamp,
                )
            )
        return extracted

    def _extract_sensor_entities(
        self, sensors_by_key: Mapping[str, list[HardwareSensorReading]]
    ) -> list[ExtractedEntityFeatures]:
        """Extract peer-group thermal/power/fan features per sensor (e.g., SXM0..SXM7)."""
        temp_groups: dict[str, dict[str, float]] = {}
        rth_groups: dict[str, dict[str, float]] = {}

        for key, series in sensors_by_key.items():
            latest = series[-1]
            pg = latest.resolved_peer_group
            if latest.temp_c is not None:
                temp_groups.setdefault(pg, {})[key] = latest.temp_c
                amb = latest.ambient_temp_c if latest.ambient_temp_c is not None else 22.0
                if latest.power_w is not None and latest.power_w > 5.0:
                    rth_groups.setdefault(pg, {})[key] = max(0.0, latest.temp_c - amb) / latest.power_w

        temp_peer_stats: dict[str, tuple[float, float, float]] = {}
        rth_peer_stats: dict[str, tuple[float, float, float]] = {}
        peer_sizes: dict[str, int] = {}

        for pg, grp in temp_groups.items():
            stats = peer_group_z_and_mad(grp, mad_floor=1.5)
            for k in grp:
                temp_peer_stats[k] = stats.get(k, (0.0, 0.0, 0.0))
                peer_sizes[k] = len(grp)

        for pg, grp in rth_groups.items():
            stats = peer_group_z_and_mad(grp, mad_floor=0.025)
            for k in grp:
                rth_peer_stats[k] = stats.get(k, (0.0, 0.0, 0.0))

        extracted: list[ExtractedEntityFeatures] = []
        for key in sorted(sensors_by_key):
            series = sensors_by_key[key]
            latest = series[-1]
            t_pts = [(r.timestamp, r.temp_c) for r in series if r.temp_c is not None]
            _, temp_slope_24h, _, _ = windowed_slopes(
                [p[0] for p in t_pts], [p[1] for p in t_pts], unit_seconds=86400.0
            )
            temp_c = latest.temp_c if latest.temp_c is not None else 35.0
            ambient = latest.ambient_temp_c if latest.ambient_temp_c is not None else 22.0
            temp_delta_amb = max(0.0, temp_c - ambient)
            if latest.thermal_margin_c is not None:
                tlimit_margin = latest.thermal_margin_c
            elif latest.tlimit_c is not None:
                tlimit_margin = latest.tlimit_c - temp_c
            else:
                tlimit_margin = max(0.0, 85.0 - temp_c)

            rth = (
                temp_delta_amb / max(latest.power_w, 10.0)
                if (latest.power_w is not None and latest.power_w > 5.0)
                else 0.0
            )
            _, peer_temp_mad, peer_temp_delta = temp_peer_stats.get(key, (0.0, 0.0, 0.0))
            _, peer_rth_mad, peer_rth_delta = rth_peer_stats.get(key, (0.0, 0.0, 0.0))

            fan_rpm_ratio = 1.0
            if latest.fan_rpm is not None and latest.fan_baseline_rpm and latest.fan_baseline_rpm > 0:
                fan_rpm_ratio = latest.fan_rpm / latest.fan_baseline_rpm
            elif latest.fan_rpm is not None and latest.fan_max_rpm and latest.fan_max_rpm > 0:
                fan_rpm_ratio = latest.fan_rpm / (0.65 * latest.fan_max_rpm)

            # Cooling ineffectiveness: fans running well above baseline while THIS sensor stays hotter than peers or climbs
            cross_fan_temp = max(0.0, fan_rpm_ratio - 1.0) * (
                max(0.0, peer_temp_delta) + max(0.0, temp_slope_24h)
            )
            bmc_fault = 1.0 if latest.status in {"critical", "failed", "fault", "warning"} else 0.0

            values = [
                float(temp_c),
                float(tlimit_margin),
                float(temp_delta_amb),
                float(temp_slope_24h),
                float(rth),
                float(peer_temp_mad),
                float(peer_rth_mad),
                float(fan_rpm_ratio),
                1.0,  # fan_min_cohort_ratio
                0.0,  # fan_failed_count
                float(cross_fan_temp),
                0.0,  # psu_efficiency_deficit
                0.0,  # psu_fault_flag
                0.0,  # load_per_core
                0.0,  # memory_pct
                float(bmc_fault),
                0.0,  # bgp_down_ratio
                0.0,  # bgp_flap_velocity
                0.0,  # evpn_mh_desync_count
                0.0,  # route_churn_score
                0.0,  # dup_mac_ip_rate
                0.0,  # syslog_error_velocity
            ]
            extracted.append(
                ExtractedEntityFeatures(
                    entity_key=key,
                    device=latest.device,
                    port=latest.sensor_id,
                    family=FAMILY_HARDWARE_CONTROL,
                    domains=["hardware", "bmc"],
                    feature_names=HARDWARE_CONTROL_FEATURE_NAMES,
                    values=values,
                    peer_zscore=float(max(peer_temp_mad, peer_rth_mad, key=abs)),
                    peer_group_size=peer_sizes.get(key, 1),
                    sample_count=len(series),
                    slope_metrics={
                        "temp_slope_c_per_24h": round(temp_slope_24h, 4),
                        "thermal_resistance_c_per_w": round(rth, 4),
                    },
                    context={
                        "entity_kind": "sensor",
                        "sensor_type": latest.sensor_type,
                        "peer_group": latest.resolved_peer_group,
                        "peer_temp_delta_c": round(peer_temp_delta, 2),
                        "peer_rth_delta": round(peer_rth_delta, 4),
                        "power_w": latest.power_w,
                        "fan_rpm": latest.fan_rpm,
                        "fan_baseline_rpm": latest.fan_baseline_rpm,
                    },
                    timestamp=latest.timestamp,
                )
            )
        return extracted
