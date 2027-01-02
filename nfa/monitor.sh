#!/usr/bin/env bash
# Monitor Script - full and page-scoped analysis
# Single SSH session per device + Parallel limits + scoped/full analysis
#
# Copyright (c) 2024 LLDPq Project
# Licensed under MIT License - see LICENSE file for details

export LC_ALL=C.UTF-8 LANGUAGE=  # not the language of the server: in Turkish, [a-z] has no "i"
set -o pipefail

show_usage() {
    cat <<'EOF'
Usage: monitor.sh [OPTIONS]

Collect switch telemetry and regenerate analysis reports. With no --only
option, monitor.sh runs every collection and analyzer.

Options:
  --only SCOPE          Refresh exactly one analysis scope:
                          bgp        BGP neighbors and EVPN summary
                          evpn-mh    EVPN multihoming and LACP health
                          duplicate  Duplicate IP/MAC analysis
                          flap       Link flap analysis
                          optical    Optical diagnostics
                          ber        BER/interface error analysis
                          pfc-ecn    PFC/ECN QoS analysis
                          hardware   Hardware health analysis
                          logs       System log analysis
                          config-drift  Config drift analysis
                          routes     Routes table analysis
                          fabric-check  Fabric MTU/speed/FEC consistency check
                          predictive    Multi-domain predictive health scoring (local-only)
                          all        Full collection (same as no --only)
  -s, --skip-optical   Skip optical collection during a full run
  -h, --help           Show this help and exit

Examples:
  ./monitor.sh
  ./monitor.sh --only bgp
  ./monitor.sh --only evpn-mh
  ./monitor.sh --only pfc-ecn
  ./monitor.sh -s

Scoped runs use the same global monitor lock as full runs, update only the
selected analyzer output/state, and leave the full-pipeline manifest unchanged.
They require a current inventory-matched assets.ini and a real web baseline
from a recent successful full run.
EOF
}

MONITOR_SCOPE="all"
CLI_SKIP_OPTICAL=false
only_seen=false

while [[ $# -gt 0 ]]; do
    case "$1" in
        -h|--help)
            show_usage
            exit 0
            ;;
        -s|--skip-optical)
            CLI_SKIP_OPTICAL=true
            ;;
        --only)
            if [[ "$only_seen" == "true" ]]; then
                echo "Error: --only may be specified only once" >&2
                show_usage >&2
                exit 2
            fi
            shift
            if [[ $# -eq 0 ]]; then
                echo "Error: --only requires a scope" >&2
                show_usage >&2
                exit 2
            fi
            MONITOR_SCOPE=$1
            only_seen=true
            ;;
        --only=*)
            if [[ "$only_seen" == "true" ]]; then
                echo "Error: --only may be specified only once" >&2
                show_usage >&2
                exit 2
            fi
            MONITOR_SCOPE=${1#--only=}
            only_seen=true
            ;;
        --)
            shift
            if [[ $# -gt 0 ]]; then
                echo "Error: unexpected positional arguments: $*" >&2
                show_usage >&2
                exit 2
            fi
            break
            ;;
        *)
            echo "Error: unknown option: $1" >&2
            show_usage >&2
            exit 2
            ;;
    esac
    shift
done

case "$MONITOR_SCOPE" in
    all|bgp|evpn-mh|duplicate|flap|optical|ber|pfc-ecn|hardware|logs|config-drift|routes|fabric-check) ;;
    predictive) ;;
    "")
        echo "Error: --only requires a non-empty scope" >&2
        show_usage >&2
        exit 2
        ;;
    *)
        echo "Error: unsupported analysis scope: $MONITOR_SCOPE" >&2
        show_usage >&2
        exit 2
        ;;
esac

if [[ "$MONITOR_SCOPE" == "optical" && "$CLI_SKIP_OPTICAL" == "true" ]]; then
    echo "Error: --only optical cannot be combined with --skip-optical" >&2
    exit 2
fi

scope_selected() {
    [[ "$MONITOR_SCOPE" == "all" || "$MONITOR_SCOPE" == "$1" ]]
}

# What these three analyses read is not collected by this script: the
# configuration files come from get-configs.sh, the route tables from the
# fabric scan, the wiring from the LLDP stage. A scoped run of one of them
# therefore connects to no device. It used to open a session to every device,
# collect nothing and then fail on each one, since no device bundle is defined
# for these scopes: on a fabric of 572 switches "Run analysis" on the Config
# Drift page was 572 SSH sessions and "collection jobs failed" every time.
scope_collects_from_devices() {
    case "$MONITOR_SCOPE" in
        config-drift|routes|fabric-check) return 1 ;;
    esac
    return 0
}

scoped_run=false
[[ "$MONITOR_SCOPE" != "all" ]] && scoped_run=true

# The wrapper holds this lock for the full collection pipeline. Direct callers
# of monitor.sh acquire the same lock here. Trust the inherited marker only
# when its lock descriptor is actually open.
lock_is_inherited=false
if [[ "${NFA_MONITOR_LOCK_HELD:-0}" == "1" ]] && { : >&9; } 2>/dev/null; then
    lock_is_inherited=true
fi
if [[ "$lock_is_inherited" != "true" ]]; then
    LOCK_FILE="${NFA_MONITOR_LOCK_FILE:-/tmp/nfa-monitor.lock}"
    if ! command -v flock >/dev/null 2>&1; then
        echo "Error: flock is required for safe monitoring" >&2
        exit 1
    fi
    exec 9>"$LOCK_FILE" || exit 1
    if ! flock -n 9; then
        echo "Monitoring is already running; this invocation was skipped." >&2
        exit 75
    fi
    export NFA_MONITOR_LOCK_HELD=1
fi

# bin/nfa and nfa-trigger export the pipeline identity before invoking
# this script. Direct invocations generate the same-format fallback so
# collection outcome manifests stay bound to this run; the current-run
# manifest still records pipeline_complete=false for a fallback identity
# because this run did not refresh the assets/LLDP sources.
pipeline_id_is_fallback=false
if [[ -z "${NFA_PIPELINE_ID:-}" ]]; then
    export NFA_PIPELINE_ID="$(date -u '+%Y%m%dT%H%M%SZ')-$$-$RANDOM"
    pipeline_id_is_fallback=true
fi

# Start timing
START_TIME=$(date +%s)
if [[ "$scoped_run" == "true" ]]; then
    echo "Starting monitoring scope '$MONITOR_SCOPE' at $(date)"
else
    echo "Starting monitoring at $(date)"
fi

DATE=$(date '+%Y-%m-%d %H-%M-%S')
SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
source "$SCRIPT_DIR/load_devices.sh"

cd "$SCRIPT_DIR" || exit 1

normalize_bool() {
    case "$(printf '%s' "$1" | tr '[:upper:]' '[:lower:]')" in
        true|1|yes|y|on) printf 'true' ;;
        *) printf 'false' ;;
    esac
}

# Runtime flags
SKIP_OPTICAL="${SKIP_OPTICAL:-false}"
SKIP_L1="${SKIP_L1:-false}"
SKIP_DUPLICATE="${SKIP_DUPLICATE:-false}"
SKIP_EVPN_MH="${SKIP_EVPN_MH:-false}"
SKIP_PFC_ECN="${SKIP_PFC_ECN:-false}"
READ_OPTICS_ON_5_11="${READ_OPTICS_ON_5_11:-false}"
# Local-only analyzers (no remote collection of their own).
SKIP_CONFIG_DRIFT="${SKIP_CONFIG_DRIFT:-false}"
SKIP_ROUTES="${SKIP_ROUTES:-false}"
SKIP_FABRIC_CHECK="${SKIP_FABRIC_CHECK:-false}"
SKIP_PREDICTIVE="${SKIP_PREDICTIVE:-false}"

# Use copy-on-write clones when GNU cp and the backing filesystem support
# them.  --reflink=auto transparently falls back to an ordinary copy on ext4;
# an actual copy error is still fatal and is never hidden by a retry.
declare -a CP_REFLINK_ARGS=()
if cp --help 2>&1 | grep -- '--reflink' >/dev/null; then
    CP_REFLINK_ARGS=(--reflink=auto)
fi

# The histories of the ports are most of the results of a large fabric, 4 GB of
# 5 with 570 switches, and a run copies the results twice: to have them back if
# it fails, and to publish them. In these folders a file is only ever replaced
# (a temporary file and a rename, its .sha256 too), so a hard link keeps what a
# copy would. Other results are rewritten in place and must not be linked.
HISTORY_FOLDERS=(optical-history ber-history pfc-ecn-history)

is_history_folder() {
    [[ " ${HISTORY_FOLDERS[*]} " == *" $1 "* ]]
}

# link_or_copy_folder SOURCE DESTINATION [COMMAND PREFIX...]
link_or_copy_folder() {
    local source=$1 destination=$2 foreign
    shift 2
    # A file of another account, left by a run as root, can be linked but not
    # be given the owner and the mode that the web folder asks for.
    if "$@" cp -al -- "$source" "$destination" 2>/dev/null &&
       foreign=$("$@" find "$destination" ! -user "${NFA_USER:-$(id -un)}" -print -quit) &&
       [[ -z "$foreign" ]]; then
        return 0
    fi
    # Another filesystem, or one without hard links
    "$@" rm -rf -- "$destination" || return 1
    "$@" cp -a "${CP_REFLINK_ARGS[@]}" -- "$source" "$destination"
}

# Prefix for every local publication command. The single decision that can put
# an escalation in here is taken once, after $WEB_ROOT is known and before any
# publication runs; unprivileged is the default that a healthy install uses.
declare -a NFA_PRIV=()

# === TUNING PARAMETERS ===
SSH_TIMEOUT=60   # SSH connection timeout in seconds
apply_monitor_tuning() {
    SKIP_OPTICAL="$(normalize_bool "${SKIP_OPTICAL:-false}")"
    if [[ "$CLI_SKIP_OPTICAL" == "true" ]]; then
        SKIP_OPTICAL=true
    fi
    SKIP_L1="$(normalize_bool "${SKIP_L1:-false}")"
    SKIP_DUPLICATE="$(normalize_bool "${SKIP_DUPLICATE:-false}")"
    SKIP_EVPN_MH="$(normalize_bool "${SKIP_EVPN_MH:-false}")"
    SKIP_PFC_ECN="$(normalize_bool "${SKIP_PFC_ECN:-false}")"
    READ_OPTICS_ON_5_11="$(normalize_bool "${READ_OPTICS_ON_5_11:-false}")"
    SKIP_CONFIG_DRIFT="$(normalize_bool "${SKIP_CONFIG_DRIFT:-false}")"
    SKIP_ROUTES="$(normalize_bool "${SKIP_ROUTES:-false}")"
    SKIP_FABRIC_CHECK="$(normalize_bool "${SKIP_FABRIC_CHECK:-false}")"
    SKIP_PREDICTIVE="$(normalize_bool "${SKIP_PREDICTIVE:-false}")"
    # Predictive reads retained private histories. Pass the effective switches
    # so a skipped domain cannot contribute yesterday's data to this run.
    export SKIP_OPTICAL SKIP_PFC_ECN SKIP_DUPLICATE SKIP_EVPN_MH
    export SKIP_CONFIG_DRIFT SKIP_ROUTES SKIP_FABRIC_CHECK
    MONITOR_TIMING="$(normalize_bool "${MONITOR_TIMING:-false}")"

    MAX_PARALLEL="${MONITOR_MAX_PARALLEL:-${MAX_PARALLEL:-100}}"
    case "$MAX_PARALLEL" in
        ''|*[!0-9]*|0) MAX_PARALLEL=100 ;;
    esac

    # Hosts that fail the ICMP probe still get an authoritative SSH attempt,
    # but with a tighter connect bound: a silent host holding a dispatch slot
    # for the full SSH_TIMEOUT dominated collection wall time on fabrics with
    # many unreachable members.
    MONITOR_UNREACHABLE_CONNECT_TIMEOUT_SECONDS="${MONITOR_UNREACHABLE_CONNECT_TIMEOUT_SECONDS:-10}"
    case "$MONITOR_UNREACHABLE_CONNECT_TIMEOUT_SECONDS" in
        ''|*[!0-9]*|0) MONITOR_UNREACHABLE_CONNECT_TIMEOUT_SECONDS=10 ;;
    esac
    if (( MONITOR_UNREACHABLE_CONNECT_TIMEOUT_SECONDS > SSH_TIMEOUT )); then
        MONITOR_UNREACHABLE_CONNECT_TIMEOUT_SECONDS=$SSH_TIMEOUT
    fi

    PFC_ECN_COLLECTION_BUDGET_SECONDS="${PFC_ECN_COLLECTION_BUDGET_SECONDS:-60}"
    PFC_ECN_PORT_TIMEOUT_SECONDS="${PFC_ECN_PORT_TIMEOUT_SECONDS:-5}"
    PFC_ECN_MAX_PARALLEL="${PFC_ECN_MAX_PARALLEL:-4}"
    OPTICAL_COLLECTION_BUDGET_SECONDS="${OPTICAL_COLLECTION_BUDGET_SECONDS:-120}"
    # 5s is ~15-50x a healthy DOM read; reads that run longer are hung
    # EEPROM/firmware states. A tighter ceiling stops one sick module from
    # holding a port slot (and one sick device from setting the collection
    # wall) while costing nothing on healthy optics. Matches the PFC/ECN
    # per-port ceiling.
    OPTICAL_PORT_TIMEOUT_SECONDS="${OPTICAL_PORT_TIMEOUT_SECONDS:-5}"
    MONITOR_COMMAND_TIMEOUT_SECONDS="${MONITOR_COMMAND_TIMEOUT_SECONDS:-20}"
    case "$PFC_ECN_COLLECTION_BUDGET_SECONDS" in
        ''|*[!0-9]*|0) PFC_ECN_COLLECTION_BUDGET_SECONDS=60 ;;
    esac
    case "$PFC_ECN_PORT_TIMEOUT_SECONDS" in
        ''|*[!0-9]*|0) PFC_ECN_PORT_TIMEOUT_SECONDS=5 ;;
    esac
    case "$PFC_ECN_MAX_PARALLEL" in
        ''|*[!0-9]*|0|0*) PFC_ECN_MAX_PARALLEL=4 ;;
        1|2|3|4|5|6|7|8) ;;
        *) PFC_ECN_MAX_PARALLEL=8 ;;
    esac
    # The lossless class is not universally priority 3. Exported because the
    # analyzer, not the collector, selects which priority's counters to read.
    PFC_ECN_PRIORITY="${PFC_ECN_PRIORITY:-3}"
    case "$PFC_ECN_PRIORITY" in
        0|1|2|3|4|5|6|7) ;;
        *) PFC_ECN_PRIORITY=3 ;;
    esac
    export PFC_ECN_PRIORITY
    # The routes analysis judges the age of the fabric tables by the schedule
    # of the scan that writes them.
    if [[ -n "${FABRIC_SCAN_MIN_INTERVAL_SECONDS:-}" ]]; then
        export FABRIC_SCAN_MIN_INTERVAL_SECONDS
    fi
    case "$OPTICAL_COLLECTION_BUDGET_SECONDS" in
        ''|*[!0-9]*|0) OPTICAL_COLLECTION_BUDGET_SECONDS=120 ;;
    esac
    case "$OPTICAL_PORT_TIMEOUT_SECONDS" in
        ''|*[!0-9]*|0) OPTICAL_PORT_TIMEOUT_SECONDS=5 ;;
    esac
    case "$MONITOR_COMMAND_TIMEOUT_SECONDS" in
        ''|*[!0-9]*|????*) MONITOR_COMMAND_TIMEOUT_SECONDS=20 ;;
        *)
            MONITOR_COMMAND_TIMEOUT_SECONDS=$((10#$MONITOR_COMMAND_TIMEOUT_SECONDS))
            if (( MONITOR_COMMAND_TIMEOUT_SECONDS == 0 )); then
                MONITOR_COMMAND_TIMEOUT_SECONDS=20
            elif (( MONITOR_COMMAND_TIMEOUT_SECONDS > 120 )); then
                MONITOR_COMMAND_TIMEOUT_SECONDS=120
            fi
            ;;
    esac

    # Systemic-failure abort threshold: isolated 'failed' devices are
    # contained (their not-current outcome gates the analyzers), and the run
    # aborts only when failed devices exceed this percentage of the
    # dispatched inventory with at least 2 devices failed.
    NFA_COLLECTION_FAILURE_ABORT_PCT="${NFA_COLLECTION_FAILURE_ABORT_PCT:-10}"
    case "$NFA_COLLECTION_FAILURE_ABORT_PCT" in
        ''|*[!0-9]*|????*) NFA_COLLECTION_FAILURE_ABORT_PCT=10 ;;
        *)
            # Force decimal so leading zeros cannot trip octal arithmetic.
            NFA_COLLECTION_FAILURE_ABORT_PCT=$((10#$NFA_COLLECTION_FAILURE_ABORT_PCT))
            ;;
    esac
}
apply_monitor_tuning
if [[ "$MONITOR_SCOPE" == "optical" && "$SKIP_OPTICAL" == "true" ]]; then
    echo "Error: optical collection is disabled by SKIP_OPTICAL" >&2
    exit 2
fi
if [[ "$MONITOR_SCOPE" == "duplicate" && "$SKIP_DUPLICATE" == "true" ]]; then
    echo "Error: duplicate collection is disabled by SKIP_DUPLICATE" >&2
    exit 2
fi
if [[ "$MONITOR_SCOPE" == "evpn-mh" && "$SKIP_EVPN_MH" == "true" ]]; then
    echo "Error: EVPN-MH collection is disabled by SKIP_EVPN_MH" >&2
    exit 2
fi
if [[ "$MONITOR_SCOPE" == "pfc-ecn" && "$SKIP_PFC_ECN" == "true" ]]; then
    echo "Error: PFC/ECN collection is disabled by SKIP_PFC_ECN" >&2
    exit 2
fi
if [[ "$MONITOR_SCOPE" == "config-drift" && "$SKIP_CONFIG_DRIFT" == "true" ]]; then
    echo "Error: config-drift analysis is disabled by SKIP_CONFIG_DRIFT" >&2
    exit 2
fi
if [[ "$MONITOR_SCOPE" == "routes" && "$SKIP_ROUTES" == "true" ]]; then
    echo "Error: routes analysis is disabled by SKIP_ROUTES" >&2
    exit 2
fi
if [[ "$MONITOR_SCOPE" == "fabric-check" && "$SKIP_FABRIC_CHECK" == "true" ]]; then
    echo "Error: fabric-check analysis is disabled by SKIP_FABRIC_CHECK" >&2
    exit 2
fi

mkdir -p \
    "$SCRIPT_DIR/monitor-results/flap-data" \
    "$SCRIPT_DIR/monitor-results/bgp-data" \
    "$SCRIPT_DIR/monitor-results/evpn-data" \
    "$SCRIPT_DIR/monitor-results/evpn-mh-data" \
    "$SCRIPT_DIR/monitor-results/dup-data" \
    "$SCRIPT_DIR/monitor-results/optical-data" \
    "$SCRIPT_DIR/monitor-results/ber-data" \
    "$SCRIPT_DIR/monitor-results/pfc-ecn-data" \
    "$SCRIPT_DIR/monitor-results/hardware-data" \
    "$SCRIPT_DIR/monitor-results/log-data" \
    "$SCRIPT_DIR/monitor-results/export" || exit 1

unreachable_hosts_file=$(mktemp) || exit 1
active_jobs_file=$(mktemp) || {
    rm -f "$unreachable_hosts_file"
    exit 1
}
scope_expected_hosts_file=""
collection_status_file=""
collection_status_manifest=""
analysis_log_dir=""
bundle_parent="$SCRIPT_DIR/.monitor-bundles"
bundle_root=""
monitor_run_started=false
analysis_backup_dir=""
analysis_transaction_active=false
recovery_bundle_must_be_preserved=false

# Entries with a trailing slash are whole directories (per-device PFC/ECN,
# BER, and optical history shards, optical detail sidecars);
# snapshot/rollback treat them as one atomic tree.  pfc_ecn_history.json,
# ber_history.json, and optical_history.json stay listed so the one-time
# migrations that split them into shards remain covered by the same
# transaction.
analysis_artifacts=(
    .nfa-current.json
    .pipeline-inputs/assets.ini .pipeline-inputs/lldp_results.ini
    .pipeline-inputs/collection_status.json
    bgp-analysis.html bgp_history.json
    evpn-mh-analysis.html
    link-flap-analysis.html flap_history.json
    optical-analysis.html optical_history.json optical-details/
    optical-history/
    ber-analysis.html ber_history.json ber_baseline.json ber-history/
    pfc-ecn-analysis.html pfc_ecn_baseline.json pfc_ecn_history.json
    pfc-ecn-history/
    hardware-analysis.html
    log-analysis.html log_summary.json
    duplicate-analysis.html dup-data/dup_seq_state.json dup-data/dup_ip_state.json
    config-drift-analysis.html config_drift_history.json config-drift-data/
    routes-analysis.html routes_events.json routes-history/
    fabric-check-analysis.html
    summary/bgp-summary.json summary/evpn-summary.json
    summary/evpn-mh-summary.json summary/flap-summary.json
    summary/optical-summary.json summary/ber-summary.json
    summary/pfc-ecn-summary.json summary/hardware-summary.json
    summary/duplicate-summary.json
    summary/config-drift-summary.json summary/routes-summary.json
    summary/fabric-check-summary.json
    export/bgp.json export/bgp.csv
    export/evpn-mh.json export/evpn-mh.csv
    export/duplicate.json export/duplicate.csv
    export/flap.json export/flap.csv
    export/optical.json export/optical.csv
    export/ber.json export/ber.csv
    export/pfc-ecn.json export/pfc-ecn.csv
    export/hardware.json export/hardware.csv
    export/log.json export/log.csv
    export/config-drift.json export/config-drift.csv
    export/routes.json export/routes.csv
    export/fabric-check.json export/fabric-check.csv
)

# A retained analyzer rollback snapshot can predate the PFC/ECN feature.  Keep
# that exact schema recoverable, while still rejecting arbitrary or partial
# manifests.  New snapshots always use analysis_artifacts above.
analysis_artifacts_legacy_v1=(
    .nfa-current.json
    .pipeline-inputs/assets.ini .pipeline-inputs/lldp_results.ini
    bgp-analysis.html bgp_history.json
    link-flap-analysis.html flap_history.json
    optical-analysis.html optical_history.json
    ber-analysis.html ber_history.json ber_baseline.json
    hardware-analysis.html
    log-analysis.html log_summary.json
    duplicate-analysis.html dup-data/dup_seq_state.json dup-data/dup_ip_state.json
)

# Snapshot schema used after PFC/ECN was introduced but before EVPN-MH.
analysis_artifacts_legacy_v2=(
    .nfa-current.json
    .pipeline-inputs/assets.ini .pipeline-inputs/lldp_results.ini
    bgp-analysis.html bgp_history.json
    link-flap-analysis.html flap_history.json
    optical-analysis.html optical_history.json
    ber-analysis.html ber_history.json ber_baseline.json
    pfc-ecn-analysis.html pfc_ecn_baseline.json pfc_ecn_history.json
    hardware-analysis.html
    log-analysis.html log_summary.json
    duplicate-analysis.html dup-data/dup_seq_state.json dup-data/dup_ip_state.json
)

# Snapshot schema used before the per-domain dashboard summary JSON files.
analysis_artifacts_legacy_v3=(
    .nfa-current.json
    .pipeline-inputs/assets.ini .pipeline-inputs/lldp_results.ini
    .pipeline-inputs/collection_status.json
    bgp-analysis.html bgp_history.json
    evpn-mh-analysis.html
    link-flap-analysis.html flap_history.json
    optical-analysis.html optical_history.json
    ber-analysis.html ber_history.json ber_baseline.json
    pfc-ecn-analysis.html pfc_ecn_baseline.json pfc_ecn_history.json
    hardware-analysis.html
    log-analysis.html log_summary.json
    duplicate-analysis.html dup-data/dup_seq_state.json dup-data/dup_ip_state.json
)

# Snapshot schema used before the PFC/ECN history was sharded per device.
analysis_artifacts_legacy_v4=(
    .nfa-current.json
    .pipeline-inputs/assets.ini .pipeline-inputs/lldp_results.ini
    .pipeline-inputs/collection_status.json
    bgp-analysis.html bgp_history.json
    evpn-mh-analysis.html
    link-flap-analysis.html flap_history.json
    optical-analysis.html optical_history.json
    ber-analysis.html ber_history.json ber_baseline.json
    pfc-ecn-analysis.html pfc_ecn_baseline.json pfc_ecn_history.json
    hardware-analysis.html
    log-analysis.html log_summary.json
    duplicate-analysis.html dup-data/dup_seq_state.json dup-data/dup_ip_state.json
    summary/bgp-summary.json summary/evpn-summary.json
    summary/evpn-mh-summary.json summary/flap-summary.json
    summary/optical-summary.json summary/ber-summary.json
    summary/pfc-ecn-summary.json summary/hardware-summary.json
    summary/duplicate-summary.json
)

# Snapshot schema used before the public machine-readable exports
# (monitor-results/export/<domain>.{json,csv}) were added.
analysis_artifacts_legacy_v5=(
    .nfa-current.json
    .pipeline-inputs/assets.ini .pipeline-inputs/lldp_results.ini
    .pipeline-inputs/collection_status.json
    bgp-analysis.html bgp_history.json
    evpn-mh-analysis.html
    link-flap-analysis.html flap_history.json
    optical-analysis.html optical_history.json
    ber-analysis.html ber_history.json ber_baseline.json
    pfc-ecn-analysis.html pfc_ecn_baseline.json pfc_ecn_history.json
    pfc-ecn-history/
    hardware-analysis.html
    log-analysis.html log_summary.json
    duplicate-analysis.html dup-data/dup_seq_state.json dup-data/dup_ip_state.json
    summary/bgp-summary.json summary/evpn-summary.json
    summary/evpn-mh-summary.json summary/flap-summary.json
    summary/optical-summary.json summary/ber-summary.json
    summary/pfc-ecn-summary.json summary/hardware-summary.json
    summary/duplicate-summary.json
)

# Snapshot schema before the config-drift/routes/fabric-check analyzers.
analysis_artifacts_legacy_v6=(
    .nfa-current.json
    .pipeline-inputs/assets.ini .pipeline-inputs/lldp_results.ini
    .pipeline-inputs/collection_status.json
    bgp-analysis.html bgp_history.json
    evpn-mh-analysis.html
    link-flap-analysis.html flap_history.json
    optical-analysis.html optical_history.json
    ber-analysis.html ber_history.json ber_baseline.json
    pfc-ecn-analysis.html pfc_ecn_baseline.json pfc_ecn_history.json
    pfc-ecn-history/
    hardware-analysis.html
    log-analysis.html log_summary.json
    duplicate-analysis.html dup-data/dup_seq_state.json dup-data/dup_ip_state.json
    summary/bgp-summary.json summary/evpn-summary.json
    summary/evpn-mh-summary.json summary/flap-summary.json
    summary/optical-summary.json summary/ber-summary.json
    summary/pfc-ecn-summary.json summary/hardware-summary.json
    summary/duplicate-summary.json
    export/bgp.json export/bgp.csv
    export/evpn-mh.json export/evpn-mh.csv
    export/duplicate.json export/duplicate.csv
    export/flap.json export/flap.csv
    export/optical.json export/optical.csv
    export/ber.json export/ber.csv
    export/pfc-ecn.json export/pfc-ecn.csv
    export/hardware.json export/hardware.csv
    export/log.json export/log.csv
)

# Snapshot schema before the BER history was sharded per device and the
# optical detail sidecars were split out of the report page.
analysis_artifacts_legacy_v7=(
    .nfa-current.json
    .pipeline-inputs/assets.ini .pipeline-inputs/lldp_results.ini
    .pipeline-inputs/collection_status.json
    bgp-analysis.html bgp_history.json
    evpn-mh-analysis.html
    link-flap-analysis.html flap_history.json
    optical-analysis.html optical_history.json
    ber-analysis.html ber_history.json ber_baseline.json
    pfc-ecn-analysis.html pfc_ecn_baseline.json pfc_ecn_history.json
    pfc-ecn-history/
    hardware-analysis.html
    log-analysis.html log_summary.json
    duplicate-analysis.html dup-data/dup_seq_state.json dup-data/dup_ip_state.json
    config-drift-analysis.html config_drift_history.json config-drift-data/
    routes-analysis.html routes_events.json routes-history/
    fabric-check-analysis.html
    summary/bgp-summary.json summary/evpn-summary.json
    summary/evpn-mh-summary.json summary/flap-summary.json
    summary/optical-summary.json summary/ber-summary.json
    summary/pfc-ecn-summary.json summary/hardware-summary.json
    summary/duplicate-summary.json
    summary/config-drift-summary.json summary/routes-summary.json
    summary/fabric-check-summary.json
    export/bgp.json export/bgp.csv
    export/evpn-mh.json export/evpn-mh.csv
    export/duplicate.json export/duplicate.csv
    export/flap.json export/flap.csv
    export/optical.json export/optical.csv
    export/ber.json export/ber.csv
    export/pfc-ecn.json export/pfc-ecn.csv
    export/hardware.json export/hardware.csv
    export/log.json export/log.csv
    export/config-drift.json export/config-drift.csv
    export/routes.json export/routes.csv
    export/fabric-check.json export/fabric-check.csv
)

# Snapshot schema before the optical history was sharded per device.
analysis_artifacts_legacy_v8=(
    .nfa-current.json
    .pipeline-inputs/assets.ini .pipeline-inputs/lldp_results.ini
    .pipeline-inputs/collection_status.json
    bgp-analysis.html bgp_history.json
    evpn-mh-analysis.html
    link-flap-analysis.html flap_history.json
    optical-analysis.html optical_history.json optical-details/
    ber-analysis.html ber_history.json ber_baseline.json ber-history/
    pfc-ecn-analysis.html pfc_ecn_baseline.json pfc_ecn_history.json
    pfc-ecn-history/
    hardware-analysis.html
    log-analysis.html log_summary.json
    duplicate-analysis.html dup-data/dup_seq_state.json dup-data/dup_ip_state.json
    config-drift-analysis.html config_drift_history.json config-drift-data/
    routes-analysis.html routes_events.json routes-history/
    fabric-check-analysis.html
    summary/bgp-summary.json summary/evpn-summary.json
    summary/evpn-mh-summary.json summary/flap-summary.json
    summary/optical-summary.json summary/ber-summary.json
    summary/pfc-ecn-summary.json summary/hardware-summary.json
    summary/duplicate-summary.json
    summary/config-drift-summary.json summary/routes-summary.json
    summary/fabric-check-summary.json
    export/bgp.json export/bgp.csv
    export/evpn-mh.json export/evpn-mh.csv
    export/duplicate.json export/duplicate.csv
    export/flap.json export/flap.csv
    export/optical.json export/optical.csv
    export/ber.json export/ber.csv
    export/pfc-ecn.json export/pfc-ecn.csv
    export/hardware.json export/hardware.csv
    export/log.json export/log.csv
    export/config-drift.json export/config-drift.csv
    export/routes.json export/routes.csv
    export/fabric-check.json export/fabric-check.csv
)

snapshot_analysis_state() {
    local relative source backup status
    analysis_backup_dir="$bundle_root/analysis-backup"
    mkdir -p "$analysis_backup_dir/files" || return 1
    : > "$analysis_backup_dir/manifest" || return 1
    for relative in "${analysis_artifacts[@]}"; do
        source="$SCRIPT_DIR/monitor-results/${relative%/}"
        backup="$analysis_backup_dir/files/${relative%/}"
        status=missing
        if [[ "$relative" == */ ]]; then
            # Directory artifact: snapshot the whole tree as one unit.
            if [[ -e "$source" || -L "$source" ]]; then
                [[ -d "$source" && ! -L "$source" ]] || {
                    echo "Refusing non-directory analysis artifact: $source" >&2
                    return 1
                }
                mkdir -p "$(dirname "$backup")" || return 1
                if is_history_folder "${relative%/}"; then
                    link_or_copy_folder "$source" "$backup" || return 1
                else
                    cp -a "${CP_REFLINK_ARGS[@]}" -- "$source" "$backup" || return 1
                fi
                [[ -d "$backup" && ! -L "$backup" ]] || {
                    echo "Analyzer backup is not a directory: $backup" >&2
                    return 1
                }
                status=present
            fi
        elif [[ -e "$source" || -L "$source" ]]; then
            [[ -f "$source" && ! -L "$source" ]] || {
                echo "Refusing non-file analysis artifact: $source" >&2
                return 1
            }
            mkdir -p "$(dirname "$backup")" || return 1
            cp -a "${CP_REFLINK_ARGS[@]}" -- "$source" "$backup" || return 1
            [[ -f "$backup" && ! -L "$backup" ]] || {
                echo "Analyzer backup is not a regular file: $backup" >&2
                return 1
            }
            status=present
        fi
        printf '%s\t%s\n' "$status" "$relative" \
            >> "$analysis_backup_dir/manifest" || return 1
    done
    # Flush the complete snapshot, then create and flush its authority marker
    # before any analyzer can mutate state. Recovery therefore fails closed
    # across SIGKILL and power loss, not merely normal shell exits.
    python3 - "$analysis_backup_dir" \
        "$bundle_root/.retain-analysis-recovery" <<'PYTHON' || return 1
import os
import sys

backup_root, marker = sys.argv[1:]
directories = []
for root, _subdirs, files in os.walk(backup_root):
    directories.append(root)
    for name in files:
        path = os.path.join(root, name)
        if os.path.isfile(path) and not os.path.islink(path):
            with open(path, "rb") as handle:
                os.fsync(handle.fileno())
for directory in reversed(directories):
    descriptor = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
with open(marker, "w", encoding="utf-8") as handle:
    handle.write("status=rollback-required\n")
    handle.flush()
    os.fsync(handle.fileno())
descriptor = os.open(os.path.dirname(marker), os.O_RDONLY)
try:
    os.fsync(descriptor)
finally:
    os.close(descriptor)
PYTHON
    analysis_transaction_active=true
}

validate_analysis_recovery_authority() {
    local marker="$bundle_root/.retain-analysis-recovery"
    local authority_line line_count
    [[ ( -e "$marker" || -L "$marker" ) && -f "$marker" && ! -L "$marker" ]] || {
        echo "Analyzer recovery authority is missing or unsafe: $marker" >&2
        return 1
    }
    IFS= read -r authority_line < "$marker" || return 1
    line_count=$(awk 'END { print NR }' "$marker") || return 1
    if [[ "$authority_line" != "status=rollback-required" || "$line_count" != "1" ]]; then
        echo "Analyzer recovery authority is malformed: $marker" >&2
        return 1
    fi
    return 0
}

rollback_analysis_state() {
    local status relative destination backup restore_temp failed=false
    [[ "$analysis_transaction_active" == "true" ]] || return 0
    validate_analysis_recovery_authority || return 1
    if ! validate_analysis_backup_manifest; then
        echo "Analyzer recovery manifest is missing or invalid: $analysis_backup_dir" >&2
        return 1
    fi
    while IFS=$'\t' read -r status relative; do
        [[ -n "$relative" ]] || continue
        destination="$SCRIPT_DIR/monitor-results/${relative%/}"
        backup="$analysis_backup_dir/files/${relative%/}"
        if [[ "$relative" == */ ]]; then
            # Directory artifact: restore the complete backup tree beside the
            # destination first; the live tree is only removed once its full
            # replacement is ready, so a copy failure cannot destroy either.
            if [[ "$status" == "present" ]]; then
                mkdir -p "$(dirname "$destination")" || { failed=true; continue; }
                restore_temp=$(mktemp -d \
                    "$(dirname "$destination")/.$(basename "$destination").rollback.XXXXXXXXXX") || {
                    failed=true
                    continue
                }
                if ! cp -a "${CP_REFLINK_ARGS[@]}" -- "$backup/." "$restore_temp/" ||
                   ! rm -rf -- "$destination" ||
                   ! mv -f -- "$restore_temp" "$destination"; then
                    rm -rf -- "$restore_temp" 2>/dev/null || true
                    failed=true
                fi
            else
                rm -rf -- "$destination" || failed=true
            fi
            continue
        fi
        if [[ -d "$destination" && ! -L "$destination" ]]; then
            echo "Could not restore analysis artifact over directory: $destination" >&2
            failed=true
            continue
        fi
        if [[ "$status" == "present" ]]; then
            mkdir -p "$(dirname "$destination")" || { failed=true; continue; }
            # Prepare the recovery copy beside its destination and replace only
            # after the copy is complete. A disk/permission failure therefore
            # cannot destroy either the previous artifact or the sole backup.
            restore_temp=$(mktemp \
                "$(dirname "$destination")/.$(basename "$destination").rollback.XXXXXXXXXX") || {
                failed=true
                continue
            }
            if ! cp -a "${CP_REFLINK_ARGS[@]}" -- "$backup" "$restore_temp" ||
               ! mv -f -- "$restore_temp" "$destination"; then
                rm -f -- "$restore_temp" 2>/dev/null || true
                failed=true
            fi
        else
            rm -f -- "$destination" || failed=true
        fi
    done < "$analysis_backup_dir/manifest"
    # Do not permit the caller to clear authority or discard the only backup
    # until every restored file and every affected destination directory is
    # durable. Missing-state removals are verified with lexists in Python.
    if [[ "$failed" == "false" ]] && ! python3 - \
            "$SCRIPT_DIR/monitor-results" "$analysis_backup_dir/manifest" <<'PYTHON'
import os
import stat
import sys

results_root = os.path.abspath(sys.argv[1])
manifest = sys.argv[2]
directories = set()

def lexists(path):
    return os.path.lexists(path)

for line in open(manifest, "r", encoding="utf-8"):
    status, relative = line.rstrip("\n").split("\t", 1)
    is_directory = relative.endswith("/")
    destination = os.path.join(results_root, relative.rstrip("/"))
    directory = os.path.dirname(destination)
    while not os.path.isdir(directory):
        if lexists(directory) or directory == results_root:
            raise SystemExit(f"unsafe analyzer destination directory: {directory}")
        parent = os.path.dirname(directory)
        if os.path.commonpath((results_root, parent)) != results_root:
            raise SystemExit("analyzer destination escaped its result root")
        directory = parent
    if os.path.islink(directory):
        raise SystemExit(f"analyzer destination directory is a symlink: {directory}")
    directories.add(directory)
    if status == "present" and is_directory:
        if not os.path.isdir(destination) or os.path.islink(destination):
            raise SystemExit(f"restored analyzer artifact is unsafe: {destination}")
        for walk_root, _walk_dirs, walk_files in os.walk(destination):
            directories.add(walk_root)
            for name in walk_files:
                walk_path = os.path.join(walk_root, name)
                if stat.S_ISREG(os.lstat(walk_path).st_mode):
                    with open(walk_path, "rb") as handle:
                        os.fsync(handle.fileno())
    elif status == "present":
        mode = os.lstat(destination).st_mode
        if not stat.S_ISREG(mode) or os.path.islink(destination):
            raise SystemExit(f"restored analyzer artifact is unsafe: {destination}")
        with open(destination, "rb") as handle:
            os.fsync(handle.fileno())
    elif status == "missing":
        if lexists(destination):
            raise SystemExit(f"removed analyzer artifact still exists: {destination}")
    else:
        raise SystemExit("invalid analyzer recovery manifest state")

for directory in directories:
    descriptor = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
PYTHON
    then
        failed=true
    fi
    if [[ "$failed" == "false" ]]; then
        analysis_transaction_active=false
        return 0
    fi
    return 1
}

validate_analysis_backup_manifest() {
    local manifest="$analysis_backup_dir/manifest"
    local status relative extra expected expected_artifact backup count=0 valid=true
    local current_schema=true legacy_schema_v1=true legacy_schema_v2=true
    local legacy_schema_v3=true legacy_schema_v4=true legacy_schema_v5=true
    local legacy_schema_v6=true legacy_schema_v7=true legacy_schema_v8=true
    local -A seen=()
    [[ -f "$manifest" && ! -L "$manifest" ]] || return 1

    while IFS=$'\t' read -r status relative extra; do
        [[ -z "${extra:-}" && ( "$status" == "present" || "$status" == "missing" ) ]] || {
            valid=false
            continue
        }
        expected=false
        for expected_artifact in "${analysis_artifacts[@]}"; do
            if [[ "$relative" == "$expected_artifact" ]]; then
                expected=true
                break
            fi
        done
        if [[ "$expected" != "true" || -n "${seen[$relative]+x}" ]]; then
            valid=false
            continue
        fi
        seen["$relative"]=1
        ((count++))
        backup="$analysis_backup_dir/files/${relative%/}"
        if [[ "$relative" == */ ]]; then
            if [[ "$status" == "present" && ( ! -d "$backup" || -L "$backup" ) ]]; then
                valid=false
            elif [[ "$status" == "missing" && ( -e "$backup" || -L "$backup" ) ]]; then
                valid=false
            fi
        elif [[ "$status" == "present" && ( ! -f "$backup" || -L "$backup" ) ]]; then
            valid=false
        elif [[ "$status" == "missing" && ( -e "$backup" || -L "$backup" ) ]]; then
            valid=false
        fi
    done < "$manifest" || return 1

    [[ "$valid" == "true" ]] || return 1
    [[ "$count" -eq "${#analysis_artifacts[@]}" ]] || current_schema=false
    for expected_artifact in "${analysis_artifacts[@]}"; do
        [[ -n "${seen[$expected_artifact]+x}" ]] || current_schema=false
    done
    [[ "$count" -eq "${#analysis_artifacts_legacy_v1[@]}" ]] || legacy_schema_v1=false
    for expected_artifact in "${analysis_artifacts_legacy_v1[@]}"; do
        [[ -n "${seen[$expected_artifact]+x}" ]] || legacy_schema_v1=false
    done
    [[ "$count" -eq "${#analysis_artifacts_legacy_v2[@]}" ]] || legacy_schema_v2=false
    for expected_artifact in "${analysis_artifacts_legacy_v2[@]}"; do
        [[ -n "${seen[$expected_artifact]+x}" ]] || legacy_schema_v2=false
    done
    [[ "$count" -eq "${#analysis_artifacts_legacy_v3[@]}" ]] || legacy_schema_v3=false
    for expected_artifact in "${analysis_artifacts_legacy_v3[@]}"; do
        [[ -n "${seen[$expected_artifact]+x}" ]] || legacy_schema_v3=false
    done
    [[ "$count" -eq "${#analysis_artifacts_legacy_v4[@]}" ]] || legacy_schema_v4=false
    for expected_artifact in "${analysis_artifacts_legacy_v4[@]}"; do
        [[ -n "${seen[$expected_artifact]+x}" ]] || legacy_schema_v4=false
    done
    [[ "$count" -eq "${#analysis_artifacts_legacy_v5[@]}" ]] || legacy_schema_v5=false
    for expected_artifact in "${analysis_artifacts_legacy_v5[@]}"; do
        [[ -n "${seen[$expected_artifact]+x}" ]] || legacy_schema_v5=false
    done
    [[ "$count" -eq "${#analysis_artifacts_legacy_v6[@]}" ]] || legacy_schema_v6=false
    for expected_artifact in "${analysis_artifacts_legacy_v6[@]}"; do
        [[ -n "${seen[$expected_artifact]+x}" ]] || legacy_schema_v6=false
    done
    [[ "$count" -eq "${#analysis_artifacts_legacy_v7[@]}" ]] || legacy_schema_v7=false
    for expected_artifact in "${analysis_artifacts_legacy_v7[@]}"; do
        [[ -n "${seen[$expected_artifact]+x}" ]] || legacy_schema_v7=false
    done
    [[ "$count" -eq "${#analysis_artifacts_legacy_v8[@]}" ]] || legacy_schema_v8=false
    for expected_artifact in "${analysis_artifacts_legacy_v8[@]}"; do
        [[ -n "${seen[$expected_artifact]+x}" ]] || legacy_schema_v8=false
    done
    [[ "$current_schema" == "true" || "$legacy_schema_v1" == "true" ||
       "$legacy_schema_v2" == "true" || "$legacy_schema_v3" == "true" ||
       "$legacy_schema_v4" == "true" || "$legacy_schema_v5" == "true" ||
       "$legacy_schema_v6" == "true" || "$legacy_schema_v7" == "true" ||
       "$legacy_schema_v8" == "true" ]]
}

commit_analysis_state() {
    # Publication succeeded: remove the recovery authority first. If the
    # process is killed afterwards, a leftover backup is ordinary garbage and
    # must never be mistaken for an incomplete rollback on the next run.
    rm -f -- "$bundle_root/.retain-analysis-recovery" || return 1
    # Make authority removal durable before deleting its rollback payload. If
    # this sync fails, retain the backup rather than risk a resurrected marker
    # after power loss with no data behind it.
    if ! python3 - "$bundle_root" <<'PYTHON'
import os
import sys
descriptor = os.open(sys.argv[1], os.O_RDONLY)
try:
    os.fsync(descriptor)
finally:
    os.close(descriptor)
PYTHON
    then
        echo "Warning: analyzer authority removal could not be synced; retaining rollback payload" >&2
        analysis_transaction_active=false
        recovery_bundle_must_be_preserved=true
        return 0
    fi
    analysis_transaction_active=false
    if [[ -n "$analysis_backup_dir" ]]; then
        rm -rf -- "$analysis_backup_dir" || return 1
        analysis_backup_dir=""
    fi
}

cleanup_monitor_temp() {
    local status=$? preserve_bundle="$recovery_bundle_must_be_preserved"
    if [[ "$analysis_transaction_active" == "true" ]]; then
        if ! rollback_analysis_state; then
            preserve_bundle=true
            echo "CRITICAL: analyzer state rollback was incomplete; recovery snapshot retained at $bundle_root" >&2
        fi
    fi
    if [[ $status -ne 0 && "$monitor_run_started" == "true" && \
          -f "${stale_marker:-}" ]] && \
       grep -q '^status=collecting$' "$stale_marker" 2>/dev/null; then
        mark_reports_stale "monitor exited unexpectedly with status $status" || true
    fi
    [[ -n "$unreachable_hosts_file" ]] && rm -f "$unreachable_hosts_file"
    [[ -n "$active_jobs_file" ]] && rm -f "$active_jobs_file"
    [[ -n "$scope_expected_hosts_file" ]] && rm -f "$scope_expected_hosts_file"
    [[ -n "$collection_status_file" ]] && rm -f "$collection_status_file"
    [[ -n "$analysis_log_dir" ]] && rm -rf "$analysis_log_dir"
    if [[ -n "$bundle_root" ]] && \
       find "$bundle_root" -name '.retain-device-recovery' -print -quit \
           2>/dev/null | grep -q .; then
        preserve_bundle=true
        echo "CRITICAL: device bundle recovery data retained at $bundle_root" >&2
    fi
    if [[ -n "$bundle_root" && "$preserve_bundle" != "true" ]]; then
        rm -rf "$bundle_root"
    fi
    [[ -d "$bundle_parent" ]] && rmdir "$bundle_parent" 2>/dev/null || true
}

terminate_monitor() {
    local status=$1 pid
    trap - HUP INT TERM
    # Stop direct background workers. Their per-device EXIT traps discard
    # uncommitted bundles; workers close the global lock descriptor so a slow
    # descendant can never hold the next scheduled run behind this process.
    while IFS= read -r pid; do
        [[ -n "$pid" ]] && kill -TERM "$pid" 2>/dev/null || true
    done < <(jobs -pr)
    wait 2>/dev/null || true
    if [[ "$monitor_run_started" == "true" ]]; then
        mark_reports_stale "monitor interrupted with status $status" || true
    fi
    exit "$status"
}
trap cleanup_monitor_temp EXIT
trap 'terminate_monitor 129' HUP
trap 'terminate_monitor 130' INT
trap 'terminate_monitor 143' TERM

if [[ "$scoped_run" == "true" ]]; then
    mkdir -p "$SCRIPT_DIR/monitor-results/.analysis-state" || exit 1
    status_marker_relative=".analysis-state/${MONITOR_SCOPE}.status"
else
    status_marker_relative=".nfa-stale"
fi
stale_marker="$SCRIPT_DIR/monitor-results/$status_marker_relative"

publish_web_report_marker() {
    local source_marker=$1
    local web_dir="$WEB_ROOT/monitor-results"
    local web_marker="$web_dir/$status_marker_relative"
    local web_parent web_temporary=""

    [[ -d "$web_dir" ]] || return 0
    web_parent=$(dirname "$web_marker") || return 1
    "${NFA_PRIV[@]}" mkdir -p "$web_parent" 2>/dev/null || return 1

    if [[ -e "$web_marker" || -L "$web_marker" ]] &&
       [[ "$source_marker" -ef "$web_marker" ]]; then
        "${NFA_PRIV[@]}" chown "${NFA_USER:-$(id -un)}:www-data" "$source_marker" \
            2>/dev/null && "${NFA_PRIV[@]}" chmod 0640 "$source_marker" 2>/dev/null
        return $?
    fi

    web_temporary=$("${NFA_PRIV[@]}" mktemp \
        "$web_parent/$(basename "$web_marker").tmp.XXXXXXXX" 2>/dev/null) || \
        return 1
    if ! "${NFA_PRIV[@]}" cp -- "$source_marker" "$web_temporary" 2>/dev/null ||
       ! "${NFA_PRIV[@]}" chown "${NFA_USER:-$(id -un)}:www-data" "$web_temporary" \
            2>/dev/null ||
       ! "${NFA_PRIV[@]}" chmod 0640 "$web_temporary" 2>/dev/null ||
       ! "${NFA_PRIV[@]}" mv -fT -- "$web_temporary" "$web_marker" 2>/dev/null; then
        "${NFA_PRIV[@]}" rm -f -- "$web_temporary" 2>/dev/null || true
        return 1
    fi
    return 0
}

write_report_state_marker() {
    local marker_status=$1 marker_time=$2 marker_reason=$3
    local marker_parent temporary
    marker_parent=$(dirname "$stale_marker") || return 1
    temporary=$(mktemp \
        "$marker_parent/$(basename "$stale_marker").tmp.XXXXXXXX") || return 1
    if ! {
        printf 'status=%s\n' "$marker_status"
        printf 'timestamp=%s\n' "$marker_time"
        printf 'reason=%s\n' "$marker_reason"
        if [[ "$scoped_run" == "true" ]]; then
            printf 'scope=%s\n' "$MONITOR_SCOPE"
        fi
        printf 'pipeline_id=%s\n' "${NFA_PIPELINE_ID:-}"
    } > "$temporary" || ! chmod 0644 "$temporary" ||
       ! mv -f "$temporary" "$stale_marker"; then
        rm -f -- "$temporary"
        return 1
    fi
    return 0
}

mark_reports_stale() {
    local reason=$1
    local failure_time failure_log_lines
    failure_time=$(date -Is) || return 1
    write_report_state_marker stale "$failure_time" "$reason" || return 1
    printf '%s %s\n' "$failure_time" "$reason" >> "$SCRIPT_DIR/monitor-failures.log"
    # Bound the failure history; this log only ever grows otherwise.
    failure_log_lines=$(wc -l < "$SCRIPT_DIR/monitor-failures.log" 2>/dev/null) || \
        failure_log_lines=0
    if (( failure_log_lines > 1000 )); then
        tail -n 1000 "$SCRIPT_DIR/monitor-failures.log" \
                > "$SCRIPT_DIR/monitor-failures.log.tmp.$$" &&
            mv -f "$SCRIPT_DIR/monitor-failures.log.tmp.$$" \
                "$SCRIPT_DIR/monitor-failures.log" ||
            rm -f -- "$SCRIPT_DIR/monitor-failures.log.tmp.$$"
    fi
    if [[ "$scoped_run" == "true" ]]; then
        echo "Monitoring scope '$MONITOR_SCOPE' failed; last-known-good web reports were preserved: $reason" >&2
    else
        echo "Monitoring failed; last-known-good web reports were preserved: $reason" >&2
    fi
    publish_web_report_marker "$stale_marker" || true
    return 0
}

mark_reports_in_progress() {
    local started_at
    started_at=$(date -Is) || return 1
    write_report_state_marker collecting "$started_at" monitoring_in_progress || \
        return 1
    publish_web_report_marker "$stale_marker"
}

estimate_publish_requirement_kb() {
    # A full publish stages a complete sibling copy of monitor-results inside
    # WEB_ROOT before the atomic swap, so the filesystem transiently needs the
    # whole tree again, but for the histories, which are linked where both are
    # on one filesystem. 10% headroom covers growth during this run.
    local tree_kb folder
    local -a linked=()
    if [[ "$(stat -c %d -- "$SCRIPT_DIR/monitor-results/." 2>/dev/null)" == "$(stat -c %d -- "$WEB_ROOT/." 2>/dev/null)" ]]; then
        for folder in "${HISTORY_FOLDERS[@]}"; do
            linked+=(--exclude="$folder")
        done
    fi
    tree_kb=$(du -sk "${linked[@]}" "$SCRIPT_DIR/monitor-results" 2>/dev/null | awk '{print $1}')
    [[ "$tree_kb" =~ ^[0-9]+$ ]] || return 1
    echo $(( tree_kb + tree_kb / 10 ))
}

available_kb_for_path() {
    local avail
    avail=$(df -Pk -- "$1" 2>/dev/null | awk 'NR==2 {print $4}')
    [[ "$avail" =~ ^[0-9]+$ ]] || return 1
    echo "$avail"
}

preflight_publish_disk_space() {
    # An undersized filesystem otherwise wastes the entire collection: the run
    # would only fail minutes later, at the publish staging copy. Refuse up
    # front with an explicit machine-readable reason for the dashboard. A
    # failed estimate never blocks monitoring (fail-open): the publish path
    # still fails closed on real ENOSPC.
    local required_kb available_kb
    required_kb=$(estimate_publish_requirement_kb) || return 0
    available_kb=$(available_kb_for_path "$WEB_ROOT") || return 0
    if (( available_kb < required_kb )); then
        mark_reports_stale "disk_full: publish staging needs ~$(( required_kb / 1024 ))MB on $WEB_ROOT, $(( available_kb / 1024 ))MB available"
        return 1
    fi
    return 0
}

prune_orphaned_publish_stages() {
    # SIGKILL/OOM/power loss between publish staging and activation leaves
    # $WEB_ROOT/.monitor-results.new.* trees (and their .previous rollback
    # copies) behind until they trip the disk_full preflight. The same class
    # of event leaks fabric-scan's stage dirs inside the source tree, which
    # then inflate the publish estimate and get copied into every publish.
    # The global monitor lock is held, so no concurrent publisher owns any
    # stage tree; only trees older than 2 hours are removed, and never while
    # the published tree itself is missing (a retained .previous may then be
    # the only copy of the last-known-good web reports).
    local stale_stage
    [[ -d "$WEB_ROOT/monitor-results" ]] || return 0
    while IFS= read -r -d '' stale_stage; do
        if "${NFA_PRIV[@]}" rm -rf -- "$stale_stage"; then
            echo "Removed orphaned publish stage: $stale_stage"
        else
            echo "Warning: could not remove orphaned publish stage: $stale_stage" >&2
        fi
    done < <("${NFA_PRIV[@]}" find "$WEB_ROOT" "$SCRIPT_DIR/monitor-results" \
        -mindepth 1 -maxdepth 1 \
        \( -name '.monitor-results.new.*' -o -name '.fabric-tables.publish.*' \
           -o -name '.fabric-rollback.*' \) -mmin +120 -print0 2>/dev/null)
    return 0
}

prune_old_downloads() {
    # A bundle or a capture that Details fetched from a switch is a large file with
    # its configuration and logs. The next download removed it, however late that was.
    [[ -d "$WEB_ROOT/downloads" ]] || return 0
    "${NFA_PRIV[@]}" find "$WEB_ROOT/downloads" -maxdepth 1 -type f \
        \( -name 'nfa-*' -o -name '.download-*' \) -mmin +60 -delete 2>/dev/null
    return 0
}

complete_report_state() {
    local completed_at
    if [[ "$scoped_run" == "true" ]]; then
        # Keep a durable completion token. A scoped run can begin and finish
        # between two browser polls, and it intentionally does not rewrite the
        # full-pipeline manifest. The requesting analysis page matches this
        # marker's scope + pipeline_id before reloading its newly published HTML.
        completed_at=$(date -Is) || return 1
        write_report_state_marker current "$completed_at" analysis_complete || \
            return 1
        publish_web_report_marker "$stale_marker"
        return $?
    fi

    if [[ -d "$WEB_ROOT/monitor-results" ]]; then
        "${NFA_PRIV[@]}" rm -f "$WEB_ROOT/monitor-results/$status_marker_relative" \
            2>/dev/null || return 1
    fi
    # Source is the alert authority; clear it last so alerts remain fail-closed
    # until both the web activation and marker cleanup have succeeded.
    rm -f "$stale_marker" || return 1
    return 0
}

write_current_manifest() {
    local manifest="$SCRIPT_DIR/monitor-results/.nfa-current.json"
    local completed_at
    local pipeline_id="${NFA_PIPELINE_ID:-}"
    local pipeline_started_at="${NFA_PIPELINE_STARTED_AT:-}"
    if [[ "$pipeline_id_is_fallback" == "true" ]]; then
        # A fallback identity has no wrapper-refreshed sources; keep the
        # manifest on the pipeline_complete=false contract.
        pipeline_id=""
        pipeline_started_at=""
    fi
    completed_at=$(date -Is) || return 1
    # Comma-joined list of skipped analyzers; argv[4] keeps its position so
    # every manifest consumer sees the same JSON shape as before.
    local skipped_list=""
    [[ "$SKIP_OPTICAL" == "true" ]] && skipped_list+="optical,"
    [[ "$SKIP_DUPLICATE" == "true" ]] && skipped_list+="duplicate,"
    [[ "$SKIP_EVPN_MH" == "true" ]] && skipped_list+="evpn-mh,"
    [[ "$SKIP_PFC_ECN" == "true" ]] && skipped_list+="pfc-ecn,"
    [[ "$SKIP_CONFIG_DRIFT" == "true" ]] && skipped_list+="config-drift,"
    [[ "$SKIP_ROUTES" == "true" ]] && skipped_list+="routes,"
    [[ "$SKIP_FABRIC_CHECK" == "true" ]] && skipped_list+="fabric-check,"
    [[ "$SKIP_PREDICTIVE" == "true" ]] && skipped_list+="predictive,"
    python3 - "$manifest" "$completed_at" "$device_count" \
        "$skipped_list" "$pipeline_id" \
        "$pipeline_started_at" \
        "${NFA_ASSETS_FILE:-$SCRIPT_DIR/assets.ini}" \
        "$SCRIPT_DIR/lldp-results/lldp_results.ini" \
        "${MONITOR_DATA_MAX_AGE_MINUTES:-30}" \
        "${analysis_labels[@]}" <<'PYTHON'
import hashlib
import json
import math
import os
import re
import sys
import tempfile
from pathlib import Path

destination = Path(sys.argv[1])
pipeline_id = sys.argv[5].strip()
pipeline_started = sys.argv[6].strip()
source_paths = {
    "assets": Path(sys.argv[7]),
    "lldp": Path(sys.argv[8]),
}

try:
    max_age_minutes = float(sys.argv[9])
except ValueError:
    raise SystemExit("invalid monitor data maximum age")
if not math.isfinite(max_age_minutes) or max_age_minutes < 0:
    raise SystemExit("invalid monitor data maximum age")
max_age_seconds = max_age_minutes * 60

if bool(pipeline_id) != bool(pipeline_started):
    raise SystemExit("incomplete pipeline identity")
if pipeline_id and not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", pipeline_id):
    raise SystemExit("invalid pipeline identity")

started_epoch = None
if pipeline_started:
    try:
        started_epoch = int(pipeline_started)
    except ValueError:
        raise SystemExit("invalid pipeline start time")
    if started_epoch <= 0:
        raise SystemExit("invalid pipeline start time")

def read_stable(path):
    if not path.is_file():
        return None, None
    before = path.stat()
    content = path.read_bytes()
    after = path.stat()
    if ((before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) !=
            (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)):
        raise RuntimeError(f"source changed while fingerprinting: {path}")
    try:
        first_line = content.decode("utf-8").splitlines()[0]
    except (UnicodeError, IndexError) as exc:
        raise RuntimeError(f"source cannot be read: {path}: {exc}") from exc
    return content, {
        "sha256": hashlib.sha256(content).hexdigest(),
        "size": before.st_size,
        "mtime_ns": before.st_mtime_ns,
        "created_header": first_line,
    }

def atomic_snapshot(path, content, mtime_ns):
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(
        prefix=f".{path.name}.", dir=path.parent
    )
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, 0o664)
        os.utime(temporary, ns=(mtime_ns, mtime_ns))
        os.replace(temporary, path)
        directory_fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    except Exception:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        raise

pipeline_complete = bool(pipeline_id)
sources = {}
if pipeline_complete:
    source_content = {}
    source_identities = {}
    for name, path in source_paths.items():
        content, identity = read_stable(path)
        if content is None:
            raise SystemExit(f"pipeline source missing: {name}")
        if identity["mtime_ns"] / 1_000_000_000 + 2 < started_epoch:
            raise SystemExit(f"{name} source predates this pipeline")
        source_content[name] = content
        source_identities[name] = identity

    snapshot_paths = {
        "assets": destination.parent / ".pipeline-inputs" / "assets.ini",
        "lldp": destination.parent / ".pipeline-inputs" / "lldp_results.ini",
    }
    for name, snapshot_path in snapshot_paths.items():
        atomic_snapshot(
            snapshot_path, source_content[name],
            source_identities[name]["mtime_ns"],
        )
        _content, identity = read_stable(snapshot_path)
        identity["path"] = str(snapshot_path.relative_to(destination.parent))
        sources[name] = identity

payload = {
    "status": "current",
    "completed_at": sys.argv[2],
    "device_count": int(sys.argv[3]),
    "analyses": sys.argv[10:],
    "skipped": [item for item in sys.argv[4].split(",") if item],
    "pipeline_complete": pipeline_complete,
    "pipeline_id": pipeline_id or None,
    "pipeline_started_at": started_epoch,
    "max_age_seconds": max_age_seconds,
    "sources": sources,
}
temporary = destination.with_name(
    f".{destination.name}.tmp.{os.getpid()}"
)
try:
    with temporary.open("w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=2, sort_keys=True)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    # cp -a into WEB_ROOT preserves this mode; keep the web-served floor.
    os.chmod(temporary, 0o664)
    os.replace(temporary, destination)
except Exception:
    temporary.unlink(missing_ok=True)
    raise
PYTHON
}

atomic_exchange_paths() {
    local first=$1 second=$2
    "${NFA_PRIV[@]}" python3 - "$first" "$second" <<'PYTHON'
import ctypes
import os
import sys

AT_FDCWD = -100
RENAME_EXCHANGE = 2
libc = ctypes.CDLL(None, use_errno=True)
renameat2 = getattr(libc, "renameat2", None)
if renameat2 is None:
    raise SystemExit(2)
renameat2.argtypes = [ctypes.c_int, ctypes.c_char_p,
                      ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
renameat2.restype = ctypes.c_int
result = renameat2(
    AT_FDCWD, os.fsencode(sys.argv[1]),
    AT_FDCWD, os.fsencode(sys.argv[2]),
    RENAME_EXCHANGE,
)
if result != 0:
    error = ctypes.get_errno()
    # Exit 2 tells the shell to use its rollback-capable compatibility path.
    # 18 (EXDEV): overlayfs refuses to rename a directory of a lower layer.
    if error in {18, 22, 38, 95}:
        raise SystemExit(2)
    raise OSError(error, os.strerror(error))
PYTHON
}

activate_monitor_results_stage() {
    local stage_dir=$1 destination_dir=$2
    local backup_dir="" old_hup="" old_int="" old_term="" exchange_status

    restore_publish_traps() {
        if [[ -n "$old_hup" ]]; then eval "$old_hup"; else trap - HUP; fi
        if [[ -n "$old_int" ]]; then eval "$old_int"; else trap - INT; fi
        if [[ -n "$old_term" ]]; then eval "$old_term"; else trap - TERM; fi
    }

    if [[ -e "$destination_dir" || -L "$destination_dir" ]]; then
        # Linux renameat2(RENAME_EXCHANGE) swaps complete trees without a
        # moment where /monitor-results is absent. Older kernels use the
        # rollback-capable compatibility path below.
        atomic_exchange_paths "$stage_dir" "$destination_dir" 2>/dev/null
        exchange_status=$?
        if [[ "$exchange_status" -eq 0 ]]; then
            if ! "${NFA_PRIV[@]}" rm -rf "$stage_dir"; then
                echo "Warning: previous monitor web tree remains at $stage_dir" >&2
            fi
            return 0
        fi
        if [[ "$exchange_status" -ne 2 ]]; then
            echo "Atomic monitor web activation failed (status $exchange_status)" >&2
            "${NFA_PRIV[@]}" rm -rf "$stage_dir" 2>/dev/null || true
            return 1
        fi

        old_hup=$(trap -p HUP)
        old_int=$(trap -p INT)
        old_term=$(trap -p TERM)
        trap '' HUP INT TERM
        backup_dir="${stage_dir}.previous"
        if ! "${NFA_PRIV[@]}" mv -T "$destination_dir" "$backup_dir"; then
            restore_publish_traps
            "${NFA_PRIV[@]}" rm -rf "$stage_dir" 2>/dev/null || true
            return 1
        fi
    fi

    if ! "${NFA_PRIV[@]}" mv -T "$stage_dir" "$destination_dir"; then
        if [[ -n "$backup_dir" ]]; then
            if ! "${NFA_PRIV[@]}" mv -T "$backup_dir" "$destination_dir" 2>/dev/null; then
                echo "CRITICAL: monitor web rollback is retained at $backup_dir" >&2
            fi
            restore_publish_traps
        fi
        "${NFA_PRIV[@]}" rm -rf "$stage_dir" 2>/dev/null || true
        return 1
    fi

    if [[ -n "$backup_dir" ]]; then
        if ! "${NFA_PRIV[@]}" rm -rf "$backup_dir"; then
            echo "Warning: previous monitor web tree remains at $backup_dir" >&2
        fi
        restore_publish_traps
    fi
    return 0
}

# Inventory CGI writers flock the same stable directory. Finalize designs after
# the reports are staged and keep that lock until the new web tree is active.
publish_monitor_results_stage() (
    local stage_dir=$1 destination_dir=$2
    if ! flock -x 7 || ! python3 "$SCRIPT_DIR/stage_inventory_designs.py" \
            "${AI_STATE_DIR:-/var/lib/nfa/ai}/inventory" "$stage_dir"; then
        echo "Could not stage active inventory designs; keeping the published reports." >&2
        "${NFA_PRIV[@]}" rm -rf -- "$stage_dir"
        return 1
    fi
    activate_monitor_results_stage "$stage_dir" "$destination_dir"
) 7<"$WEB_ROOT"

normalize_web_stage_permissions() {
    local stage_dir=$1
    if ! "${NFA_PRIV[@]}" chown -R "${NFA_USER:-$(whoami)}:www-data" "$stage_dir" ||
       ! "${NFA_PRIV[@]}" find "$stage_dir" -mindepth 1 -type d -exec chmod 775 {} + ||
       ! "${NFA_PRIV[@]}" chmod 770 "$stage_dir" ||
       ! "${NFA_PRIV[@]}" find "$stage_dir" -type f -exec chmod 664 {} +; then
        return 1
    fi
    if [[ -f "$stage_dir/.nfa-stale" ]] &&
       ! "${NFA_PRIV[@]}" chmod 0640 "$stage_dir/.nfa-stale"; then
        return 1
    fi
    if [[ -d "$stage_dir/.analysis-state" ]] &&
       ! "${NFA_PRIV[@]}" find "$stage_dir/.analysis-state" -type f -exec chmod 640 {} +; then
        return 1
    fi
    return 0
}

publish_full_monitor_results() {
    local source_dir="$SCRIPT_DIR/monitor-results"
    local destination_dir="$WEB_ROOT/monitor-results"
    local stage_dir folder
    local -a others=()

    # Copy into a complete sibling tree first. A failed/partial copy never
    # touches the currently served directory. This also self-heals the legacy
    # Docker layout where destination_dir is a symlink to source_dir.
    stage_dir=$("${NFA_PRIV[@]}" mktemp -d "$WEB_ROOT/.monitor-results.new.XXXXXXXXXX") || return 1
    for folder in "${HISTORY_FOLDERS[@]}"; do
        [[ -d "$source_dir/$folder" && ! -L "$source_dir/$folder" ]] || continue
        others+=(! -name "$folder")
        if ! link_or_copy_folder "$source_dir/$folder" "$stage_dir/$folder" "${NFA_PRIV[@]}"; then
            "${NFA_PRIV[@]}" rm -rf "$stage_dir" 2>/dev/null || true
            return 1
        fi
    done
    # With the slash also where monitor-results is a link to another disk
    if ! "${NFA_PRIV[@]}" find "$source_dir/" -mindepth 1 -maxdepth 1 "${others[@]}" \
            -exec cp -a "${CP_REFLINK_ARGS[@]}" -t "$stage_dir" -- {} +; then
        "${NFA_PRIV[@]}" rm -rf "$stage_dir" 2>/dev/null || true
        return 1
    fi

    if [[ "$SKIP_OPTICAL" == "true" ]]; then
        # Keep the private history for a future enabled run, but never republish
        # an old aggregate/history as though it belonged to this skipped run.
        if ! "${NFA_PRIV[@]}" rm -rf "$stage_dir/optical_history.json" \
                "$stage_dir/optical-history" \
                "$stage_dir/optical-analysis.html" \
                "$stage_dir/optical-details" \
                "$stage_dir/summary/optical-summary.json" \
                "$stage_dir/export/optical.json" \
                "$stage_dir/export/optical.json.sha256" \
                "$stage_dir/export/optical.csv" \
                "$stage_dir/export/optical.csv.sha256" ||
           ! "${NFA_PRIV[@]}" tee "$stage_dir/optical-analysis.html" >/dev/null <<'EOF'
<!DOCTYPE html>
<html><head><meta charset="UTF-8"><script src="/css/theme.js"></script><title>Optical Analysis - Skipped</title>
<link rel="stylesheet" type="text/css" href="/css/styles2.css"></head>
<body data-analysis-status="skipped"><h1>Optical Diagnostics</h1>
<p style="color:#ff9800;font-weight:bold">Optical collection was skipped for this monitoring run.</p>
</body></html>
EOF
        then
            "${NFA_PRIV[@]}" rm -rf "$stage_dir" 2>/dev/null || true
            return 1
        fi
    fi

    if [[ "$SKIP_DUPLICATE" == "true" ]]; then
        # Analyzer state (dup-data/) stays private for a future enabled run;
        # never republish an old aggregate as though it belonged to this run.
        if ! "${NFA_PRIV[@]}" rm -f "$stage_dir/duplicate-analysis.html" \
                "$stage_dir/dup-data/dup_seq_state.json" \
                "$stage_dir/dup-data/dup_ip_state.json" \
                "$stage_dir/summary/duplicate-summary.json" \
                "$stage_dir/export/duplicate.json" \
                "$stage_dir/export/duplicate.json.sha256" \
                "$stage_dir/export/duplicate.csv" \
                "$stage_dir/export/duplicate.csv.sha256" ||
           ! "${NFA_PRIV[@]}" tee "$stage_dir/duplicate-analysis.html" >/dev/null <<'EOF'
<!DOCTYPE html>
<html><head><meta charset="UTF-8"><script src="/css/theme.js"></script><title>Duplicate IP/MAC Analysis - Skipped</title>
<link rel="stylesheet" type="text/css" href="/css/styles2.css"></head>
<body data-analysis-status="skipped"><h1>Duplicate IP/MAC Detection</h1>
<p style="color:#ff9800;font-weight:bold">Duplicate detection was skipped for this monitoring run.</p>
</body></html>
EOF
        then
            "${NFA_PRIV[@]}" rm -rf "$stage_dir" 2>/dev/null || true
            return 1
        fi
    fi

    if [[ "$SKIP_EVPN_MH" == "true" ]]; then
        if ! "${NFA_PRIV[@]}" rm -f "$stage_dir/evpn-mh-analysis.html" \
                "$stage_dir/summary/evpn-mh-summary.json" \
                "$stage_dir/export/evpn-mh.json" \
                "$stage_dir/export/evpn-mh.json.sha256" \
                "$stage_dir/export/evpn-mh.csv" \
                "$stage_dir/export/evpn-mh.csv.sha256" ||
           ! "${NFA_PRIV[@]}" tee "$stage_dir/evpn-mh-analysis.html" >/dev/null <<'EOF'
<!DOCTYPE html>
<html><head><meta charset="UTF-8"><script src="/css/theme.js"></script><title>EVPN Multihoming Analysis - Skipped</title>
<link rel="stylesheet" type="text/css" href="/css/styles2.css"></head>
<body data-analysis-status="skipped"><h1>EVPN Multihoming</h1>
<p style="color:#ff9800;font-weight:bold">EVPN-MH collection was skipped for this monitoring run.</p>
</body></html>
EOF
        then
            "${NFA_PRIV[@]}" rm -rf "$stage_dir" 2>/dev/null || true
            return 1
        fi
    fi

    if [[ "$SKIP_PFC_ECN" == "true" ]]; then
        # pfc_ecn_baseline.json and pfc-ecn-history/ stay private so a future
        # enabled run resumes its deltas; the web stage must not carry them.
        if ! "${NFA_PRIV[@]}" rm -rf "$stage_dir/pfc-ecn-analysis.html" \
                "$stage_dir/pfc_ecn_baseline.json" \
                "$stage_dir/pfc-ecn-history" \
                "$stage_dir/summary/pfc-ecn-summary.json" \
                "$stage_dir/export/pfc-ecn.json" \
                "$stage_dir/export/pfc-ecn.json.sha256" \
                "$stage_dir/export/pfc-ecn.csv" \
                "$stage_dir/export/pfc-ecn.csv.sha256" ||
           ! "${NFA_PRIV[@]}" tee "$stage_dir/pfc-ecn-analysis.html" >/dev/null <<'EOF'
<!DOCTYPE html>
<html><head><meta charset="UTF-8"><script src="/css/theme.js"></script><title>PFC/ECN Analysis - Skipped</title>
<link rel="stylesheet" type="text/css" href="/css/styles2.css"></head>
<body data-analysis-status="skipped"><h1>PFC/ECN Analysis</h1>
<p style="color:#ff9800;font-weight:bold">PFC/ECN collection was skipped for this monitoring run.</p>
</body></html>
EOF
        then
            "${NFA_PRIV[@]}" rm -rf "$stage_dir" 2>/dev/null || true
            return 1
        fi
    fi

    if [[ "$SKIP_CONFIG_DRIFT" == "true" ]]; then
        # Baselines/state (config-drift-data/, config_drift_history.json)
        # stay private so a future enabled run resumes its diffs; the web
        # stage must not carry them or republish an old report.
        if ! "${NFA_PRIV[@]}" rm -rf "$stage_dir/config-drift-analysis.html" \
                "$stage_dir/config_drift_history.json" \
                "$stage_dir/config-drift-data" \
                "$stage_dir/summary/config-drift-summary.json" \
                "$stage_dir/export/config-drift.json" \
                "$stage_dir/export/config-drift.json.sha256" \
                "$stage_dir/export/config-drift.csv" \
                "$stage_dir/export/config-drift.csv.sha256" ||
           ! "${NFA_PRIV[@]}" tee "$stage_dir/config-drift-analysis.html" >/dev/null <<'EOF'
<!DOCTYPE html>
<html><head><meta charset="UTF-8"><script src="/css/theme.js"></script><title>Config Drift Analysis - Skipped</title>
<link rel="stylesheet" type="text/css" href="/css/styles2.css"></head>
<body data-analysis-status="skipped"><h1>Config Drift</h1>
<p style="color:#ff9800;font-weight:bold">Config-drift analysis was skipped for this monitoring run.</p>
</body></html>
EOF
        then
            "${NFA_PRIV[@]}" rm -rf "$stage_dir" 2>/dev/null || true
            return 1
        fi
    fi

    if [[ "$SKIP_ROUTES" == "true" ]]; then
        # Route history shards / event state stay private for a future
        # enabled run; never republish an old aggregate as current.
        if ! "${NFA_PRIV[@]}" rm -rf "$stage_dir/routes-analysis.html" \
                "$stage_dir/routes_events.json" \
                "$stage_dir/routes-history" \
                "$stage_dir/summary/routes-summary.json" \
                "$stage_dir/export/routes.json" \
                "$stage_dir/export/routes.json.sha256" \
                "$stage_dir/export/routes.csv" \
                "$stage_dir/export/routes.csv.sha256" ||
           ! "${NFA_PRIV[@]}" tee "$stage_dir/routes-analysis.html" >/dev/null <<'EOF'
<!DOCTYPE html>
<html><head><meta charset="UTF-8"><script src="/css/theme.js"></script><title>Routes Analysis - Skipped</title>
<link rel="stylesheet" type="text/css" href="/css/styles2.css"></head>
<body data-analysis-status="skipped"><h1>Routes Analysis</h1>
<p style="color:#ff9800;font-weight:bold">Routes analysis was skipped for this monitoring run.</p>
</body></html>
EOF
        then
            "${NFA_PRIV[@]}" rm -rf "$stage_dir" 2>/dev/null || true
            return 1
        fi
    fi

    if [[ "$SKIP_FABRIC_CHECK" == "true" ]]; then
        if ! "${NFA_PRIV[@]}" rm -f "$stage_dir/fabric-check-analysis.html" \
                "$stage_dir/summary/fabric-check-summary.json" \
                "$stage_dir/export/fabric-check.json" \
                "$stage_dir/export/fabric-check.json.sha256" \
                "$stage_dir/export/fabric-check.csv" \
                "$stage_dir/export/fabric-check.csv.sha256" ||
           ! "${NFA_PRIV[@]}" tee "$stage_dir/fabric-check-analysis.html" >/dev/null <<'EOF'
<!DOCTYPE html>
<html><head><meta charset="UTF-8"><script src="/css/theme.js"></script><title>Fabric Check Analysis - Skipped</title>
<link rel="stylesheet" type="text/css" href="/css/styles2.css"></head>
<body data-analysis-status="skipped"><h1>Fabric Check</h1>
<p style="color:#ff9800;font-weight:bold">Fabric-check analysis was skipped for this monitoring run.</p>
</body></html>
EOF
        then
            "${NFA_PRIV[@]}" rm -rf "$stage_dir" 2>/dev/null || true
            return 1
        fi
    fi

    if [[ "$SKIP_PREDICTIVE" == "true" ]]; then
        if ! "${NFA_PRIV[@]}" rm -f "$stage_dir/export/predictive.json" \
                "$stage_dir/summary/predictive-summary.json"; then
            "${NFA_PRIV[@]}" rm -rf "$stage_dir" 2>/dev/null || true
            return 1
        fi
    fi

    if ! normalize_web_stage_permissions "$stage_dir"; then
        "${NFA_PRIV[@]}" rm -rf "$stage_dir" 2>/dev/null || true
        return 1
    fi
    publish_monitor_results_stage "$stage_dir" "$destination_dir"
}

select_scope_web_overlays() {
    # The export/<domain>.{json,csv} pairs ride each scope so the public
    # export can never lag its own HTML report after a scoped re-run.  Their
    # .sha256 sidecars deliberately stay out: overlay entries hard-fail when
    # missing, while sidecars are best-effort by contract — a stale web-side
    # sidecar only costs the validator its fast path until the next full run.
    SCOPE_WEB_OVERLAYS=()
    case "$MONITOR_SCOPE" in
        bgp)
            SCOPE_WEB_OVERLAYS=(
                bgp-analysis.html bgp_history.json bgp-data evpn-data
                summary/bgp-summary.json summary/evpn-summary.json
                export/bgp.json export/bgp.csv
            )
            ;;
        evpn-mh)
            SCOPE_WEB_OVERLAYS=(
                evpn-mh-analysis.html evpn-mh-data
                summary/evpn-mh-summary.json
                export/evpn-mh.json export/evpn-mh.csv
            )
            ;;
        duplicate)
            SCOPE_WEB_OVERLAYS=(
                duplicate-analysis.html dup-data
                summary/duplicate-summary.json
                export/duplicate.json export/duplicate.csv
            )
            ;;
        flap)
            SCOPE_WEB_OVERLAYS=(
                link-flap-analysis.html flap_history.json flap-data
                summary/flap-summary.json
                export/flap.json export/flap.csv
            )
            ;;
        optical)
            # History lives in per-device shards; the legacy monolith is
            # deleted by the one-time migration, and a missing artifact fails
            # the scoped publish outright.
            SCOPE_WEB_OVERLAYS=(
                optical-analysis.html optical-history optical-data
                optical-details
                summary/optical-summary.json
                export/optical.json export/optical.csv
            )
            ;;
        ber)
            # History lives in per-device shards; the legacy monolith is
            # deleted by the one-time migration, and a missing artifact fails
            # the scoped publish outright.
            SCOPE_WEB_OVERLAYS=(
                ber-analysis.html ber_baseline.json ber-data ber-history
                summary/ber-summary.json
                export/ber.json export/ber.csv
            )
            ;;
        pfc-ecn)
            # History lives in per-device shards; the legacy monolith is
            # deleted by the one-time migration, and a missing artifact fails
            # the scoped publish outright.
            SCOPE_WEB_OVERLAYS=(
                pfc-ecn-analysis.html pfc_ecn_baseline.json
                pfc-ecn-history pfc-ecn-data
                summary/pfc-ecn-summary.json
                export/pfc-ecn.json export/pfc-ecn.csv
            )
            ;;
        hardware)
            SCOPE_WEB_OVERLAYS=(
                hardware-analysis.html hardware-data
                summary/hardware-summary.json
                export/hardware.json export/hardware.csv
            )
            ;;
        logs)
            SCOPE_WEB_OVERLAYS=(
                log-analysis.html log_summary.json log-data
                export/log.json export/log.csv
            )
            ;;
        config-drift)
            SCOPE_WEB_OVERLAYS=(
                config-drift-analysis.html config_drift_history.json
                config-drift-data
                summary/config-drift-summary.json
                export/config-drift.json export/config-drift.csv
            )
            ;;
        routes)
            SCOPE_WEB_OVERLAYS=(
                routes-analysis.html routes_events.json routes-history
                summary/routes-summary.json
                export/routes.json export/routes.csv
            )
            ;;
        fabric-check)
            SCOPE_WEB_OVERLAYS=(
                fabric-check-analysis.html
                summary/fabric-check-summary.json
                export/fabric-check.json export/fabric-check.csv
            )
            ;;
        *)
            echo "No web overlay definition for scope: $MONITOR_SCOPE" >&2
            return 2
            ;;
    esac
}

publish_scoped_monitor_results() {
    local source_dir="$SCRIPT_DIR/monitor-results"
    local destination_dir="$WEB_ROOT/monitor-results"
    local stage_dir relative source_path stage_path protected
    local -a protected_files=(
        .nfa-current.json
        .pipeline-inputs/assets.ini
        .pipeline-inputs/lldp_results.ini
    )

    # A scoped publication overlays a prior, independent full web generation.
    # It never bases the stage on the local tree, where a failed full run may
    # have left unrelated partial artifacts.
    if [[ ! -d "$destination_dir" || -L "$destination_dir" ]]; then
        echo "Scoped publication requires a real web baseline; run a full monitor first." >&2
        return 1
    fi
    if [[ "$source_dir" -ef "$destination_dir" ]]; then
        echo "Scoped publication refuses a web tree shared with local source." >&2
        return 1
    fi
    if [[ ! -d "$destination_dir/.pipeline-inputs" ||
          -L "$destination_dir/.pipeline-inputs" ]]; then
        echo "Scoped publication baseline has unsafe pipeline inputs." >&2
        return 1
    fi
    for protected in "${protected_files[@]}"; do
        if [[ ! -f "$destination_dir/$protected" ||
              -L "$destination_dir/$protected" ]]; then
            echo "Scoped publication baseline is incomplete: $protected" >&2
            return 1
        fi
    done
    if ! python3 - "$destination_dir/.nfa-current.json" <<'PYTHON'
import json
import math
import sys
from datetime import datetime, timezone
with open(sys.argv[1], "r", encoding="utf-8") as handle:
    manifest = json.load(handle)
if manifest.get("status") != "current" or manifest.get("pipeline_complete") is not True:
    raise SystemExit("scoped publication baseline manifest is not a completed full run")
try:
    completed_at = datetime.fromisoformat(
        str(manifest["completed_at"]).replace("Z", "+00:00")
    )
    if completed_at.tzinfo is None:
        raise ValueError("completion timestamp has no timezone")
    max_age = float(manifest["max_age_seconds"])
except (KeyError, TypeError, ValueError) as exc:
    raise SystemExit(f"scoped publication baseline manifest is invalid: {exc}")
if not math.isfinite(max_age) or max_age < 0:
    raise SystemExit("scoped publication baseline maximum age is invalid")
age = (datetime.now(timezone.utc) - completed_at.astimezone(timezone.utc)).total_seconds()
if age < -120 or age > max_age:
    raise SystemExit("scoped publication baseline is stale; run a full monitor first")
PYTHON
    then
        return 1
    fi

    select_scope_web_overlays || return 1
    stage_dir=$("${NFA_PRIV[@]}" mktemp -d "$WEB_ROOT/.monitor-results.new.XXXXXXXXXX") || return 1
    # The web baseline is immutable: collectors only write the separate local
    # tree. Share unchanged report inodes across the two directory generations,
    # omit overlays, and copy mutable markers independently. Overlay copies
    # below never write into a linked baseline file.
    if ! "${NFA_PRIV[@]}" python3 "$SCRIPT_DIR/stage_scoped_reports.py" \
            "$destination_dir" "$stage_dir" "${NFA_USER:-$(whoami)}" \
            www-data "${SCOPE_WEB_OVERLAYS[@]}"; then
        "${NFA_PRIV[@]}" rm -rf "$stage_dir" 2>/dev/null || true
        return 1
    fi

    for relative in "${SCOPE_WEB_OVERLAYS[@]}"; do
        source_path="$source_dir/$relative"
        stage_path="$stage_dir/$relative"
        if [[ -f "$source_path" && ! -L "$source_path" ]]; then
            if [[ ! -s "$source_path" ]]; then
                echo "Empty scoped artifact: $relative" >&2
                "${NFA_PRIV[@]}" rm -rf "$stage_dir" 2>/dev/null || true
                return 1
            fi
        elif [[ -d "$source_path" && ! -L "$source_path" ]]; then
            if find "$source_path" -type l -print -quit | grep -q .; then
                echo "Scoped artifact contains a symlink: $relative" >&2
                "${NFA_PRIV[@]}" rm -rf "$stage_dir" 2>/dev/null || true
                return 1
            fi
        else
            echo "Missing or unsafe scoped artifact: $relative" >&2
            "${NFA_PRIV[@]}" rm -rf "$stage_dir" 2>/dev/null || true
            return 1
        fi
        if ! "${NFA_PRIV[@]}" rm -rf -- "$stage_path" ||
           ! "${NFA_PRIV[@]}" mkdir -p -- "$(dirname "$stage_path")"; then
            "${NFA_PRIV[@]}" rm -rf "$stage_dir" 2>/dev/null || true
            return 1
        fi
        if is_history_folder "$relative"; then
            link_or_copy_folder "$source_path" "$stage_path" "${NFA_PRIV[@]}"
        else
            "${NFA_PRIV[@]}" cp -a "${CP_REFLINK_ARGS[@]}" -- "$source_path" "$stage_path"
        fi || {
            "${NFA_PRIV[@]}" rm -rf "$stage_dir" 2>/dev/null || true
            return 1
        }
    done

    # The full-run authority remains byte-for-byte unchanged in a scoped run.
    for protected in "${protected_files[@]}"; do
        if ! "${NFA_PRIV[@]}" cmp -s -- \
                "$destination_dir/$protected" "$stage_dir/$protected"; then
            echo "Scoped publication changed protected authority: $protected" >&2
            "${NFA_PRIV[@]}" rm -rf "$stage_dir" 2>/dev/null || true
            return 1
        fi
    done

    if ! normalize_web_stage_permissions "$stage_dir"; then
        "${NFA_PRIV[@]}" rm -rf "$stage_dir" 2>/dev/null || true
        return 1
    fi
    publish_monitor_results_stage "$stage_dir" "$destination_dir"
}

publish_monitor_results() {
    if [[ "$scoped_run" == "true" ]]; then
        publish_scoped_monitor_results
    else
        publish_full_monitor_results
    fi
}

# SSH options with multiplexing, except for an account with a long home folder:
# ssh does not connect at all when the path of its socket has more than 107
# characters, and it adds 17 while it makes the socket.
SSH_CONTROL="-o ControlMaster=auto -o ControlPath=~/.ssh/cm-%C -o ControlPersist=60"
SSH_HOME=$(getent passwd "$(id -u)" | cut -d: -f6)
(( ${#SSH_HOME} <= 41 )) || SSH_CONTROL="-o ControlPath=none"
SSH_OPTS="-o StrictHostKeyChecking=no $SSH_CONTROL -o BatchMode=yes -o ConnectTimeout=$SSH_TIMEOUT"

# Ping command - on Cumulus switches with Docker --privileged, the entrypoint
# runs every service inside the mgmt VRF, so plain ping works. No ip vrf exec needed.
PING="ping"

ping_test() {
    local device=$1
    local -a family=()
    [[ "$device" == *:* ]] && family=(-6)
    "$PING" "${family[@]}" -c 1 -W 0.5 "$device" > /dev/null 2>&1
}

record_collection_status() {
    local hostname=$1 status=$2 code=${3:-0} reason=${4:-unknown}
    [[ -n "$collection_status_file" ]] || return 1
    [[ "$hostname" != *$'\t'* && "$hostname" != *$'\n'* ]] || return 1
    [[ "$status" =~ ^(current|unavailable|failed)$ ]] || return 1
    [[ "$code" =~ ^[0-9]+$ ]] || return 1
    [[ "$reason" =~ ^[A-Za-z0-9_.-]+$ ]] || return 1
    (
        flock -x 8 || exit 1
        printf '%s\t%s\t%s\t%s\n' \
            "$hostname" "$status" "$code" "$reason" >&8
    ) 8>>"$collection_status_file"
}

build_collection_status_manifest() {
    python3 - "$collection_status_file" "$collection_status_manifest" \
        "${NFA_PIPELINE_ID:-}" "${collection_labels[@]}" <<'PYTHON'
import json
import os
from pathlib import Path
import sys
import tempfile
from datetime import datetime, timezone

events_path = Path(sys.argv[1])
destination = Path(sys.argv[2])
pipeline_id = sys.argv[3]
expected = sys.argv[4:]
if not pipeline_id or len(expected) != len(set(expected)):
    raise SystemExit("invalid collection status identity")

devices = {}
for raw in events_path.read_text(encoding="utf-8").splitlines():
    fields = raw.split("\t")
    if len(fields) != 4:
        raise SystemExit("invalid collection status record")
    hostname, status, code_text, reason = fields
    if hostname in devices or hostname not in expected:
        raise SystemExit("duplicate or unexpected collection status host")
    if status not in {"current", "unavailable", "failed"}:
        raise SystemExit("invalid collection status value")
    try:
        code = int(code_text)
    except ValueError as exc:
        raise SystemExit("invalid collection status code") from exc
    devices[hostname] = {"status": status, "code": code, "reason": reason}

missing = sorted(set(expected) - set(devices))
if missing:
    raise SystemExit("missing collection status for: " + ", ".join(missing))
counts = {
    status: sum(item["status"] == status for item in devices.values())
    for status in ("current", "unavailable", "failed")
}
payload = {
    "version": 1,
    "pipeline_id": pipeline_id,
    "created_at": datetime.now(timezone.utc).isoformat(),
    "expected_devices": len(expected),
    "counts": counts,
    "devices": devices,
}
descriptor, temporary = tempfile.mkstemp(
    prefix=f".{destination.name}.", suffix=".tmp", dir=destination.parent
)
try:
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, separators=(",", ":"), sort_keys=True)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.chmod(temporary, 0o600)
    os.replace(temporary, destination)
except BaseException:
    try:
        os.unlink(temporary)
    except FileNotFoundError:
        pass
    raise
print(
    "Collection results: "
    f"current={counts['current']} "
    f"unavailable={counts['unavailable']} failed={counts['failed']}"
)
PYTHON
}

install_collection_status_manifest() {
    local destination="$SCRIPT_DIR/monitor-results/.pipeline-inputs/collection_status.json"
    python3 - "$collection_status_manifest" "$destination" <<'PYTHON'
import os
from pathlib import Path
import sys
import tempfile

source = Path(sys.argv[1])
destination = Path(sys.argv[2])
content = source.read_bytes()
destination.parent.mkdir(parents=True, exist_ok=True)
descriptor, temporary = tempfile.mkstemp(
    prefix=f".{destination.name}.", suffix=".tmp", dir=destination.parent
)
try:
    with os.fdopen(descriptor, "wb") as handle:
        handle.write(content)
        handle.flush()
        os.fsync(handle.fileno())
    os.chmod(temporary, 0o664)
    os.replace(temporary, destination)
    directory_fd = os.open(destination.parent, os.O_RDONLY)
    try:
        os.fsync(directory_fd)
    finally:
        os.close(directory_fd)
except BaseException:
    try:
        os.unlink(temporary)
    except FileNotFoundError:
        pass
    raise
PYTHON
}

clear_current_device_artifacts() {
    local hostname=$1
    rm -f -- \
        "$SCRIPT_DIR/monitor-results/${hostname}.html" \
        "$SCRIPT_DIR/monitor-results/bgp-data/${hostname}_bgp.txt" \
        "$SCRIPT_DIR/monitor-results/evpn-data/${hostname}_evpn.txt" \
        "$SCRIPT_DIR/monitor-results/evpn-mh-data/${hostname}_evpn_mh.txt" \
        "$SCRIPT_DIR/monitor-results/dup-data/${hostname}_dup.txt" \
        "$SCRIPT_DIR/monitor-results/dup-data/${hostname}_fdb.txt" \
        "$SCRIPT_DIR/monitor-results/dup-data/${hostname}_neigh.txt" \
        "$SCRIPT_DIR/monitor-results/flap-data/${hostname}_carrier_transitions.txt" \
        "$SCRIPT_DIR/monitor-results/optical-data/${hostname}_optical.txt" \
        "$SCRIPT_DIR/monitor-results/ber-data/${hostname}_interface_errors.txt" \
        "$SCRIPT_DIR/monitor-results/ber-data/${hostname}_detailed_counters.txt" \
        "$SCRIPT_DIR/monitor-results/ber-data/${hostname}_l1_show.txt" \
        "$SCRIPT_DIR/monitor-results/pfc-ecn-data/${hostname}_pfc_ecn.txt" \
        "$SCRIPT_DIR/monitor-results/hardware-data/${hostname}_hardware.txt" \
        "$SCRIPT_DIR/monitor-results/log-data/${hostname}_logs.txt"
}

# Remove per-device raw artifacts and device pages whose host is no longer in
# the parsed inventory (full runs only, after load_devices validated it as
# non-empty). Only exact per-domain filenames are matched, never loose globs:
# hostnames may contain underscores. The device-page removal additionally
# requires the page's own hostname banner so analysis pages are never touched.
prune_retired_host_artifacts() {
    local -A inventory_hosts=()
    local entry inventory_user inventory_host
    local spec dir suffix file base host pruned=0
    for entry in "${devices[@]}"; do
        IFS=' ' read -r inventory_user inventory_host <<< "$entry"
        [[ -n "$inventory_host" ]] && inventory_hosts["$inventory_host"]=1
    done
    [[ "${#inventory_hosts[@]}" -gt 0 ]] || return 0
    for spec in \
        "log-data _logs.txt" \
        "hardware-data _hardware.txt" \
        "optical-data _optical.txt" \
        "dup-data _dup.txt" \
        "dup-data _fdb.txt" \
        "dup-data _neigh.txt" \
        "evpn-mh-data _evpn_mh.txt"; do
        read -r dir suffix <<< "$spec"
        for file in "$SCRIPT_DIR/monitor-results/$dir/"*"$suffix"; do
            [[ -f "$file" ]] || continue
            base=${file##*/}
            host=${base%"$suffix"}
            [[ -n "$host" && -z "${inventory_hosts[$host]+x}" ]] || continue
            rm -f -- "$file" && pruned=$((pruned + 1))
        done
    done
    for file in "$SCRIPT_DIR/monitor-results/"*.html; do
        [[ -f "$file" ]] || continue
        base=${file##*/}
        host=${base%.html}
        [[ -n "$host" && -z "${inventory_hosts[$host]+x}" ]] || continue
        grep -qF "Monitor Results - ${host}<" "$file" || continue
        rm -f -- "$file" && pruned=$((pruned + 1))
    done
    if (( pruned > 0 )); then
        echo "Pruned ${pruned} artifacts from retired hosts"
    fi
    return 0
}

write_unreachable_device_report() {
    local device=$1 hostname=$2
    local html_file="$SCRIPT_DIR/monitor-results/${hostname}.html"
    local html_temp="${html_file}.tmp.${BASHPID:-$$}"
    cat > "$html_temp" <<EOF
<!DOCTYPE html>
<html><head><meta charset="UTF-8"><script src="/css/theme.js"></script><title>Monitor Results - ${hostname}</title>
<link rel="stylesheet" type="text/css" href="/css/styles2.css"></head>
<body><h1>Monitor Results - ${hostname}</h1>
<p style="color:#ff9800;font-weight:bold">Current collection unavailable</p>
<p>Device ${hostname} (${device}) did not respond during the collection at ${DATE}.</p>
<p>Previous measurements were intentionally not presented as current.</p>
</body></html>
EOF
    [[ -s "$html_temp" ]] || { rm -f "$html_temp"; return 1; }
    mv -f "$html_temp" "$html_file"
}

# The overview of a switch comes from the switch, ready with its tags, and it
# has names in it that others chose: a BGP neighbor sends its own host name.
# Only the tags that the collection below writes stay tags, the rest is text.
keep_own_tags() {
    LC_ALL=C sed -E '
        s/</\x01/g; s/>/\x02/g
        s@\x01(/?(h1|h3|font|pre|span))\x02@<\1>@g
        s@\x01(font color="#[0-9a-f]{6}"|pre style="font-family:monospace;"|span style="color:[a-z]+;")\x02@<\1>@g
        s/\x01/\&lt;/g; s/\x02/\&gt;/g
    ' -- "$1"
}

split_collection_bundle() {
    local raw_file=$1 stage_dir=$2 carrier_output=$3 optical_output=$4
    python3 "$SCRIPT_DIR/collection_bundle.py" "$raw_file" \
        --output HTML_OUTPUT "$stage_dir/html.body" \
        --output BGP_DATA "$stage_dir/bgp.txt" \
        --output EVPN_DATA "$stage_dir/evpn.txt" \
        --output EVPN_MH_DATA "$stage_dir/evpn-mh.txt" \
        --output DUP_DATA "$stage_dir/dup.txt" \
        --output FDB_DATA "$stage_dir/fdb.txt" \
        --output NEIGH_DATA "$stage_dir/neigh.txt" \
        --output CARRIER_DATA "$carrier_output" \
        --output OPTICAL_DATA "$optical_output" \
        --output BER_DATA "$stage_dir/ber.txt" \
        --output L1_DATA "$stage_dir/l1.txt" \
        --output PFC_ECN_DATA "$stage_dir/pfc-ecn.txt" \
        --output HARDWARE_DATA "$stage_dir/hardware.txt" \
        --output LOG_DATA "$stage_dir/logs.txt"
}

restore_bundle_commit_traps() {
    if [[ -n "${commit_hup_trap:-}" ]]; then eval "$commit_hup_trap"; else trap - HUP; fi
    if [[ -n "${commit_int_trap:-}" ]]; then eval "$commit_int_trap"; else trap - INT; fi
    if [[ -n "${commit_term_trap:-}" ]]; then eval "$commit_term_trap"; else trap - TERM; fi
}

# Restore one interrupted per-device publication from its durable journal.
# The marker is intentionally data, not shell syntax: startup validates every
# recorded path and checksum against the hostname-derived destination set
# before it changes anything.  The operation is idempotent, so SIGKILL during
# recovery merely leaves the same authority for the next invocation.
recover_device_bundle() {
    local stage_dir=$1
    local marker="$stage_dir/.retain-device-recovery"
    python3 - "$marker" "$stage_dir" "$SCRIPT_DIR" <<'PYTHON'
import hashlib
import json
import os
import re
import stat
import sys

marker, stage_dir, script_dir = map(os.path.abspath, sys.argv[1:])

def lexists(path):
    # Unlike exists(), this also detects a dangling symlink.  A symlink in a
    # recovery slot is ambiguity, never evidence that the backup is absent.
    return os.path.lexists(path)

def is_regular(path):
    try:
        return stat.S_ISREG(os.lstat(path).st_mode)
    except FileNotFoundError:
        return False

def digest(path):
    value = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            value.update(chunk)
    return value.hexdigest()

def fsync_file(path):
    with open(path, "rb") as handle:
        os.fsync(handle.fileno())

def fsync_directory(path):
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)

def fail(message):
    raise RuntimeError(message)

try:
    if marker != os.path.join(stage_dir, ".retain-device-recovery"):
        fail("device recovery marker is outside its stage")
    if not is_regular(marker) or os.path.islink(marker):
        fail("device recovery marker is missing or not a regular file")
    if not os.path.isdir(stage_dir) or os.path.islink(stage_dir):
        fail("device recovery stage is not a real directory")
    backup_dir = os.path.join(stage_dir, ".previous")
    if not os.path.isdir(backup_dir) or os.path.islink(backup_dir):
        fail("device recovery backup directory is missing or unsafe")

    marker_stat = os.lstat(marker)
    with open(marker, "rb") as handle:
        marker_bytes = handle.read(2 * 1024 * 1024 + 1)
    if len(marker_bytes) != marker_stat.st_size:
        fail("device recovery marker changed while it was read")
    payload = json.loads(marker_bytes.decode("utf-8"))
    base_keys = {"version", "status", "hostname", "records"}
    version = payload.get("version")
    if version in {1, 2, 4}:
        if set(payload) != base_keys:
            fail("device recovery marker has an unexpected schema")
    elif version == 3:
        if set(payload) != base_keys | {"scope"}:
            fail("scoped device recovery marker has an unexpected schema")
    else:
        fail("device recovery marker has an unexpected schema")
    if payload["status"] != "rollback-required":
        fail("device recovery marker has an unsupported state")
    hostname = payload["hostname"]
    if not isinstance(hostname, str) or not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9_.()-]{0,252}", hostname
    ) or ".." in hostname:
        fail("device recovery hostname is invalid")

    legacy_source_names = [
        "device.html", "bgp.txt", "evpn.txt", "dup.txt", "fdb.txt",
        "neigh.txt", "carrier.txt", "optical.txt", "ber.txt", "l1.txt",
        "hardware.txt", "logs.txt",
    ]
    legacy_destinations = [
        f"monitor-results/{hostname}.html",
        f"monitor-results/bgp-data/{hostname}_bgp.txt",
        f"monitor-results/evpn-data/{hostname}_evpn.txt",
        f"monitor-results/dup-data/{hostname}_dup.txt",
        f"monitor-results/dup-data/{hostname}_fdb.txt",
        f"monitor-results/dup-data/{hostname}_neigh.txt",
        f"monitor-results/flap-data/{hostname}_carrier_transitions.txt",
        f"monitor-results/optical-data/{hostname}_optical.txt",
        f"monitor-results/ber-data/{hostname}_interface_errors.txt",
        f"monitor-results/ber-data/{hostname}_l1_show.txt",
        f"monitor-results/hardware-data/{hostname}_hardware.txt",
        f"monitor-results/log-data/{hostname}_logs.txt",
        f"monitor-results/ber-data/{hostname}_detailed_counters.txt",
    ]
    if version == 1:
        source_names = legacy_source_names
        destinations = legacy_destinations
        expected_sources = [
            os.path.join(stage_dir, name) for name in source_names
        ] + [None]
    elif version == 2:
        source_names = legacy_source_names[:10] + ["pfc-ecn.txt"] + legacy_source_names[10:]
        destinations = (
            legacy_destinations[:10]
            + [f"monitor-results/pfc-ecn-data/{hostname}_pfc_ecn.txt"]
            + legacy_destinations[10:]
        )
        expected_sources = [
            os.path.join(stage_dir, name) for name in source_names
        ] + [None]
    elif version == 4:
        version_two_sources = (
            legacy_source_names[:10] + ["pfc-ecn.txt"] + legacy_source_names[10:]
        )
        version_two_destinations = (
            legacy_destinations[:10]
            + [f"monitor-results/pfc-ecn-data/{hostname}_pfc_ecn.txt"]
            + legacy_destinations[10:]
        )
        source_names = version_two_sources[:3] + ["evpn-mh.txt"] + version_two_sources[3:]
        destinations = (
            version_two_destinations[:3]
            + [f"monitor-results/evpn-mh-data/{hostname}_evpn_mh.txt"]
            + version_two_destinations[3:]
        )
        expected_sources = [
            os.path.join(stage_dir, name) for name in source_names
        ] + [None]
    else:
        scoped_layouts = {
            "bgp": [
                ("bgp.txt", f"monitor-results/bgp-data/{hostname}_bgp.txt"),
                ("evpn.txt", f"monitor-results/evpn-data/{hostname}_evpn.txt"),
            ],
            "evpn-mh": [
                ("evpn-mh.txt", f"monitor-results/evpn-mh-data/{hostname}_evpn_mh.txt"),
            ],
            "duplicate": [
                ("dup.txt", f"monitor-results/dup-data/{hostname}_dup.txt"),
                ("fdb.txt", f"monitor-results/dup-data/{hostname}_fdb.txt"),
                ("neigh.txt", f"monitor-results/dup-data/{hostname}_neigh.txt"),
            ],
            "flap": [
                ("carrier.txt", f"monitor-results/flap-data/{hostname}_carrier_transitions.txt"),
            ],
            "optical": [
                ("optical.txt", f"monitor-results/optical-data/{hostname}_optical.txt"),
            ],
            "ber": [
                ("ber.txt", f"monitor-results/ber-data/{hostname}_interface_errors.txt"),
                ("l1.txt", f"monitor-results/ber-data/{hostname}_l1_show.txt"),
                (None, f"monitor-results/ber-data/{hostname}_detailed_counters.txt"),
            ],
            "pfc-ecn": [
                ("pfc-ecn.txt", f"monitor-results/pfc-ecn-data/{hostname}_pfc_ecn.txt"),
            ],
            "hardware": [
                ("hardware.txt", f"monitor-results/hardware-data/{hostname}_hardware.txt"),
            ],
            "logs": [
                ("logs.txt", f"monitor-results/log-data/{hostname}_logs.txt"),
            ],
        }
        scope = payload.get("scope")
        if scope not in scoped_layouts:
            fail("device recovery scope is invalid")
        layout = scoped_layouts[scope]
        expected_sources = [
            os.path.join(stage_dir, name) if name is not None else None
            for name, _destination in layout
        ]
        destinations = [destination for _source, destination in layout]
    destinations = [os.path.join(script_dir, value) for value in destinations]
    records = payload["records"]
    if not isinstance(records, list) or len(records) != len(destinations):
        fail("device recovery journal is incomplete")

    prepared = []
    hash_pattern = re.compile(r"[0-9a-f]{64}")
    required_keys = {
        "index", "destination", "backup", "source", "original",
        "original_sha256", "staged_sha256",
    }
    for index, (record, expected_destination) in enumerate(
            zip(records, destinations)
    ):
        if not isinstance(record, dict) or set(record) != required_keys:
            fail(f"invalid device recovery record {index}")
        expected_backup = os.path.join(backup_dir, str(index))
        expected_source = expected_sources[index]
        if (record["index"] != index
                or record["destination"] != expected_destination
                or record["backup"] != expected_backup
                or record["source"] != expected_source):
            fail(f"device recovery path mismatch in record {index}")
        original = record["original"]
        original_hash = record["original_sha256"]
        staged_hash = record["staged_sha256"]
        if original not in {"present", "missing"}:
            fail(f"invalid original state in record {index}")
        if original == "present":
            if not isinstance(original_hash, str) or not hash_pattern.fullmatch(original_hash):
                fail(f"invalid original checksum in record {index}")
        elif original_hash is not None:
            fail(f"unexpected original checksum in record {index}")
        if expected_source is None:
            if staged_hash is not None:
                fail(f"unexpected staged checksum in record {index}")
        elif not isinstance(staged_hash, str) or not hash_pattern.fullmatch(staged_hash):
            fail(f"invalid staged checksum in record {index}")

        backup_exists = lexists(expected_backup)
        destination_exists = lexists(expected_destination)
        source_exists = expected_source is not None and lexists(expected_source)

        # Validate the complete transaction before beginning a rollback.  In
        # particular, lexists() makes a dangling backup symlink a hard error.
        if backup_exists:
            if original != "present" or not is_regular(expected_backup) \
                    or os.path.islink(expected_backup) \
                    or digest(expected_backup) != original_hash:
                fail(f"invalid device backup in record {index}")
            if destination_exists and (
                    not is_regular(expected_destination)
                    or os.path.islink(expected_destination)
            ):
                fail(f"unsafe current destination in record {index}")
        elif original == "present":
            if (not destination_exists or not is_regular(expected_destination)
                    or os.path.islink(expected_destination)
                    or digest(expected_destination) != original_hash):
                fail(f"original device artifact cannot be proven in record {index}")
        elif destination_exists:
            if (expected_source is None or not is_regular(expected_destination)
                    or os.path.islink(expected_destination)
                    or digest(expected_destination) != staged_hash):
                fail(f"unexpected artifact at originally-missing destination {index}")

        if source_exists and (
                not is_regular(expected_source) or os.path.islink(expected_source)
                or digest(expected_source) != staged_hash
        ):
            fail(f"invalid staged device artifact in record {index}")
        prepared.append((
            original, expected_destination, expected_backup, backup_exists,
            expected_source, source_exists,
        ))

    # Every input was proven above. Each rename/unlink is independently
    # repeatable, and the marker remains authoritative until all old files and
    # their parent directories have been flushed.
    for original, destination, backup, backup_exists, _source, _source_exists in prepared:
        if original == "present" and backup_exists:
            os.replace(backup, destination)
        elif original == "missing" and lexists(destination):
            os.unlink(destination)
    for _original, _destination, _backup, _backup_exists, source, source_exists in prepared:
        if source is not None and source_exists and lexists(source):
            os.unlink(source)

    destination_directories = set()
    for original, destination, _backup, _backup_exists, _source, _source_exists in prepared:
        destination_directories.add(os.path.dirname(destination))
        if original == "present":
            if not is_regular(destination) or os.path.islink(destination):
                fail(f"restored device artifact disappeared: {destination}")
            fsync_file(destination)
        elif lexists(destination):
            fail(f"originally-missing device artifact remains: {destination}")
    for directory in destination_directories:
        fsync_directory(directory)
    fsync_directory(backup_dir)
    fsync_directory(stage_dir)

    current_marker_stat = os.lstat(marker)
    if ((marker_stat.st_dev, marker_stat.st_ino) !=
            (current_marker_stat.st_dev, current_marker_stat.st_ino)):
        fail("device recovery marker was swapped before removal")
    os.unlink(marker)
    try:
        fsync_directory(stage_dir)
    except OSError as sync_error:
        try:
            descriptor = os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(marker_bytes)
                handle.flush()
                os.fsync(handle.fileno())
        except BaseException as restore_error:
            fail(
                f"device marker unlink was not durable and recreation failed: "
                f"{sync_error}; {restore_error}"
            )
        fail(f"device marker unlink was not durable; authority retained: {sync_error}")
except BaseException as exc:
    print(f"CRITICAL: device bundle recovery failed: {exc}", file=sys.stderr)
    raise SystemExit(1)
PYTHON
}

commit_device_bundle() {
    local stage_dir=$1 hostname=$2
    local backup_dir="$stage_dir/.previous"
    local index destination source restore_temp restore_failed
    local commit_hup_trap commit_int_trap commit_term_trap
    commit_hup_trap=$(trap -p HUP)
    commit_int_trap=$(trap -p INT)
    commit_term_trap=$(trap -p TERM)
    # Do not allow an external signal to split the short activation/rollback
    # sequence. The caller's traps are restored before this function returns.
    trap '' HUP INT TERM
    local -a sources=()
    local -a destinations=()
    case "$MONITOR_SCOPE" in
        all)
            sources=(
                "$stage_dir/device.html"
                "$stage_dir/bgp.txt"
                "$stage_dir/evpn.txt"
                "$stage_dir/evpn-mh.txt"
                "$stage_dir/dup.txt"
                "$stage_dir/fdb.txt"
                "$stage_dir/neigh.txt"
                "$stage_dir/carrier.txt"
                "$stage_dir/optical.txt"
                "$stage_dir/ber.txt"
                "$stage_dir/l1.txt"
                "$stage_dir/pfc-ecn.txt"
                "$stage_dir/hardware.txt"
                "$stage_dir/logs.txt"
            )
            destinations=(
                "$SCRIPT_DIR/monitor-results/${hostname}.html"
                "$SCRIPT_DIR/monitor-results/bgp-data/${hostname}_bgp.txt"
                "$SCRIPT_DIR/monitor-results/evpn-data/${hostname}_evpn.txt"
                "$SCRIPT_DIR/monitor-results/evpn-mh-data/${hostname}_evpn_mh.txt"
                "$SCRIPT_DIR/monitor-results/dup-data/${hostname}_dup.txt"
                "$SCRIPT_DIR/monitor-results/dup-data/${hostname}_fdb.txt"
                "$SCRIPT_DIR/monitor-results/dup-data/${hostname}_neigh.txt"
                "$SCRIPT_DIR/monitor-results/flap-data/${hostname}_carrier_transitions.txt"
                "$SCRIPT_DIR/monitor-results/optical-data/${hostname}_optical.txt"
                "$SCRIPT_DIR/monitor-results/ber-data/${hostname}_interface_errors.txt"
                "$SCRIPT_DIR/monitor-results/ber-data/${hostname}_l1_show.txt"
                "$SCRIPT_DIR/monitor-results/pfc-ecn-data/${hostname}_pfc_ecn.txt"
                "$SCRIPT_DIR/monitor-results/hardware-data/${hostname}_hardware.txt"
                "$SCRIPT_DIR/monitor-results/log-data/${hostname}_logs.txt"
                # Retired legacy extract: back it up for rollback, but do not replace it.
                "$SCRIPT_DIR/monitor-results/ber-data/${hostname}_detailed_counters.txt"
            )
            ;;
        bgp)
            sources=("$stage_dir/bgp.txt" "$stage_dir/evpn.txt")
            destinations=(
                "$SCRIPT_DIR/monitor-results/bgp-data/${hostname}_bgp.txt"
                "$SCRIPT_DIR/monitor-results/evpn-data/${hostname}_evpn.txt"
            )
            ;;
        evpn-mh)
            sources=("$stage_dir/evpn-mh.txt")
            destinations=("$SCRIPT_DIR/monitor-results/evpn-mh-data/${hostname}_evpn_mh.txt")
            ;;
        duplicate)
            sources=("$stage_dir/dup.txt" "$stage_dir/fdb.txt" "$stage_dir/neigh.txt")
            destinations=(
                "$SCRIPT_DIR/monitor-results/dup-data/${hostname}_dup.txt"
                "$SCRIPT_DIR/monitor-results/dup-data/${hostname}_fdb.txt"
                "$SCRIPT_DIR/monitor-results/dup-data/${hostname}_neigh.txt"
            )
            ;;
        flap)
            sources=("$stage_dir/carrier.txt")
            destinations=("$SCRIPT_DIR/monitor-results/flap-data/${hostname}_carrier_transitions.txt")
            ;;
        optical)
            sources=("$stage_dir/optical.txt")
            destinations=("$SCRIPT_DIR/monitor-results/optical-data/${hostname}_optical.txt")
            ;;
        ber)
            sources=("$stage_dir/ber.txt" "$stage_dir/l1.txt")
            destinations=(
                "$SCRIPT_DIR/monitor-results/ber-data/${hostname}_interface_errors.txt"
                "$SCRIPT_DIR/monitor-results/ber-data/${hostname}_l1_show.txt"
                "$SCRIPT_DIR/monitor-results/ber-data/${hostname}_detailed_counters.txt"
            )
            ;;
        pfc-ecn)
            sources=("$stage_dir/pfc-ecn.txt")
            destinations=("$SCRIPT_DIR/monitor-results/pfc-ecn-data/${hostname}_pfc_ecn.txt")
            ;;
        hardware)
            sources=("$stage_dir/hardware.txt")
            destinations=("$SCRIPT_DIR/monitor-results/hardware-data/${hostname}_hardware.txt")
            ;;
        logs)
            sources=("$stage_dir/logs.txt")
            destinations=("$SCRIPT_DIR/monitor-results/log-data/${hostname}_logs.txt")
            ;;
        *)
            restore_bundle_commit_traps
            return 2
            ;;
    esac

    mark_device_recovery() {
        local marker="$stage_dir/.retain-device-recovery"
        python3 - "$marker" "$stage_dir" "$backup_dir" "$hostname" \
            "$MONITOR_SCOPE" "${#sources[@]}" \
            "${sources[@]}" "${destinations[@]}" <<'PYTHON'
import hashlib
import json
import os
import stat
import sys
import tempfile

marker, stage_dir, backup_dir = map(os.path.abspath, sys.argv[1:4])
hostname = sys.argv[4]
scope = sys.argv[5]
source_count = int(sys.argv[6])
sources = [os.path.abspath(value) for value in sys.argv[7:7 + source_count]]
destinations = [os.path.abspath(value) for value in sys.argv[7 + source_count:]]
valid_scopes = {
    "all", "bgp", "evpn-mh", "duplicate", "flap", "optical", "ber",
    "pfc-ecn", "hardware", "logs",
}
if scope not in valid_scopes:
    raise SystemExit("invalid device publication scope")
retired_count = 1 if scope in {"all", "ber"} else 0
if len(destinations) != source_count + retired_count:
    raise SystemExit("invalid device publication layout")

def lexists(path):
    return os.path.lexists(path)

def regular(path):
    try:
        return stat.S_ISREG(os.lstat(path).st_mode) and not os.path.islink(path)
    except FileNotFoundError:
        return False

def digest(path):
    value = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            value.update(chunk)
    return value.hexdigest()

def sync_directory(path):
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)

if lexists(marker):
    raise SystemExit("device recovery authority already exists")
records = []
for index, destination in enumerate(destinations):
    source = sources[index] if index < source_count else None
    if source is not None:
        if not regular(source):
            raise SystemExit(f"invalid staged device artifact: {source}")
        staged_hash = digest(source)
        with open(source, "rb") as handle:
            os.fsync(handle.fileno())
    else:
        staged_hash = None
    backup = os.path.join(backup_dir, str(index))
    if lexists(backup):
        raise SystemExit(f"unexpected pre-existing device backup: {backup}")
    if lexists(destination):
        if not regular(destination):
            raise SystemExit(f"unsafe device destination: {destination}")
        original = "present"
        original_hash = digest(destination)
    else:
        original = "missing"
        original_hash = None
    sidecar = os.path.join(backup_dir, f"{index}.{original}")
    with open(sidecar, "x", encoding="ascii") as handle:
        handle.write(f"{original}\n")
        handle.flush()
        os.fsync(handle.fileno())
    records.append({
        "index": index,
        "destination": destination,
        "backup": backup,
        "source": source,
        "original": original,
        "original_sha256": original_hash,
        "staged_sha256": staged_hash,
    })

sync_directory(backup_dir)
descriptor, temporary = tempfile.mkstemp(
    prefix=".retain-device-recovery.", dir=stage_dir
)
try:
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        payload = {
            "version": 4,
            "status": "rollback-required",
            "hostname": hostname,
            "records": records,
        }
        if scope != "all":
            payload["version"] = 3
            payload["scope"] = scope
        json.dump(payload, handle, indent=2, sort_keys=True)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, marker)
    sync_directory(stage_dir)
except BaseException:
    try:
        os.unlink(temporary)
    except FileNotFoundError:
        pass
    raise
PYTHON
    }

    clear_device_recovery() {
        local marker="$stage_dir/.retain-device-recovery"
        python3 - "$marker" "$MONITOR_SCOPE" "${destinations[@]}" <<'PYTHON'
import hashlib
import json
import os
import re
import stat
import sys

marker = os.path.abspath(sys.argv[1])
scope = sys.argv[2]
destinations = [os.path.abspath(path) for path in sys.argv[3:]]

def lexists(path):
    return os.path.lexists(path)

def regular(path):
    try:
        return stat.S_ISREG(os.lstat(path).st_mode) and not os.path.islink(path)
    except FileNotFoundError:
        return False

def digest(path):
    value = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            value.update(chunk)
    return value.hexdigest()

marker_stat = os.lstat(marker)
with open(marker, "rb") as handle:
    marker_bytes = handle.read(2 * 1024 * 1024 + 1)
if len(marker_bytes) != marker_stat.st_size:
    raise SystemExit("device recovery authority changed while being read")
payload = json.loads(marker_bytes.decode("utf-8"))
records = payload.get("records")
base_keys = {"version", "status", "hostname", "records"}
valid_v4 = (
    scope == "all" and set(payload) == base_keys
    and payload.get("version") == 4
)
valid_v3 = (
    scope != "all" and set(payload) == base_keys | {"scope"}
    and payload.get("version") == 3 and payload.get("scope") == scope
)
if (not (valid_v4 or valid_v3)
        or payload.get("status") != "rollback-required"
        or not isinstance(records, list) or len(records) != len(destinations)):
    raise SystemExit("invalid device recovery authority")
for index, (record, destination) in enumerate(zip(records, destinations)):
    if record.get("index") != index or record.get("destination") != destination:
        raise SystemExit(f"device recovery destination mismatch: {index}")
    stage = record.get("source")
    staged_hash = record.get("staged_sha256")
    if stage is not None:
        if (not isinstance(stage, str) or lexists(stage)
                or not isinstance(staged_hash, str)
                or not re.fullmatch(r"[0-9a-f]{64}", staged_hash)
                or not regular(destination) or digest(destination) != staged_hash):
            raise SystemExit(f"device generation is incomplete: {index}")
    elif staged_hash is not None or lexists(destination):
        raise SystemExit("retired device artifact was not removed")
    backup = record.get("backup")
    if record.get("original") == "present":
        original_hash = record.get("original_sha256")
        # The rollback copy must still be real and complete until authority is
        # removed; lexists catches a dangling symlink instead of treating it as
        # a missing file.
        if (not isinstance(backup, str) or not lexists(backup)
                or not regular(backup) or digest(backup) != original_hash):
            raise SystemExit(f"device rollback copy is invalid: {index}")
    elif record.get("original") != "missing" or lexists(backup):
        raise SystemExit(f"device rollback presence journal is invalid: {index}")
    if stage is not None:
        with open(destination, "rb") as handle:
            os.fsync(handle.fileno())
directories = {os.path.dirname(path) for path in destinations}
for directory in directories:
    descriptor = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
current_marker_stat = os.lstat(marker)
if ((marker_stat.st_dev, marker_stat.st_ino) !=
        (current_marker_stat.st_dev, current_marker_stat.st_ino)):
    raise SystemExit("device recovery authority was swapped before removal")
os.unlink(marker)
try:
    descriptor = os.open(os.path.dirname(marker), os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
except OSError as sync_error:
    try:
        descriptor = os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(marker_bytes)
            handle.flush()
            os.fsync(handle.fileno())
    except BaseException as restore_error:
        raise SystemExit(
            f"device marker unlink was not durable and recreation failed: "
            f"{sync_error}; {restore_error}"
        )
    raise SystemExit(
        f"device marker unlink was not durable; recovery payload retained: {sync_error}"
    )
PYTHON
    }

    sync_device_backup_phase() {
        local marker="$stage_dir/.retain-device-recovery"
        python3 - "$marker" "$backup_dir" "$MONITOR_SCOPE" \
            "${destinations[@]}" <<'PYTHON'
import hashlib
import json
import os
import stat
import sys

marker = os.path.abspath(sys.argv[1])
backup_dir = os.path.abspath(sys.argv[2])
scope = sys.argv[3]
destinations = [os.path.abspath(value) for value in sys.argv[4:]]

def lexists(path):
    return os.path.lexists(path)

def regular(path):
    try:
        return stat.S_ISREG(os.lstat(path).st_mode) and not os.path.islink(path)
    except FileNotFoundError:
        return False

def digest(path):
    value = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            value.update(chunk)
    return value.hexdigest()

def fsync_directory(path):
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)

if not regular(marker):
    raise SystemExit("device recovery authority is missing before backup sync")
with open(marker, "r", encoding="utf-8") as handle:
    payload = json.load(handle)
records = payload.get("records")
base_keys = {"version", "status", "hostname", "records"}
valid_v4 = (
    scope == "all" and set(payload) == base_keys
    and payload.get("version") == 4
)
valid_v3 = (
    scope != "all" and set(payload) == base_keys | {"scope"}
    and payload.get("version") == 3 and payload.get("scope") == scope
)
if (not (valid_v4 or valid_v3)
        or payload.get("status") != "rollback-required"
        or not isinstance(records, list) or len(records) != len(destinations)):
    raise SystemExit("invalid device recovery authority before backup sync")

directories = set()
for index, (record, destination) in enumerate(zip(records, destinations)):
    backup = os.path.join(backup_dir, str(index))
    if (record.get("index") != index or record.get("destination") != destination
            or record.get("backup") != backup):
        raise SystemExit(f"device backup phase path mismatch: {index}")
    if lexists(destination):
        raise SystemExit(f"device old destination still exists: {destination}")
    directories.add(os.path.dirname(destination))
    if record.get("original") == "present":
        if (not lexists(backup) or not regular(backup)
                or digest(backup) != record.get("original_sha256")):
            raise SystemExit(f"device backup phase is incomplete: {index}")
        with open(backup, "rb") as handle:
            os.fsync(handle.fileno())
    elif record.get("original") != "missing" or lexists(backup):
        raise SystemExit(f"device presence journal is inconsistent: {index}")

fsync_directory(backup_dir)
for directory in directories:
    fsync_directory(directory)
PYTHON
    }

    for source in "${sources[@]}"; do
        if [[ ! -f "$source" || -L "$source" ]]; then
            restore_bundle_commit_traps
            return 1
        fi
    done

    if ! mkdir -p "$backup_dir"; then
        restore_bundle_commit_traps
        return 1
    fi
    # Recovery authority must be durable before the first LKG destination move;
    # SIGKILL at any later point therefore leaves a blocker plus the journal.
    if ! mark_device_recovery; then
        rm -f -- "$stage_dir/.retain-device-recovery" 2>/dev/null || true
        restore_bundle_commit_traps
        return 1
    fi

    for index in "${!destinations[@]}"; do
        destination=${destinations[$index]}
        if [[ -f "$backup_dir/$index.present" ]]; then
            mv -f "$destination" "$backup_dir/$index" || {
                if ! recover_device_bundle "$stage_dir"; then
                    echo "CRITICAL: previous device bundle retained at $stage_dir" >&2
                fi
                restore_bundle_commit_traps
                return 1
            }
        fi
    done

    # The rollback generation must be on stable storage before any new file is
    # activated. Otherwise a power loss can persist the new rename while losing
    # the preceding old->backup rename on another destination directory.
    if ! sync_device_backup_phase; then
        if ! recover_device_bundle "$stage_dir"; then
            echo "CRITICAL: previous device bundle retained at $stage_dir" >&2
        fi
        restore_bundle_commit_traps
        return 1
    fi

    for index in "${!sources[@]}"; do
        source=${sources[$index]}
        destination=${destinations[$index]}
        if ! mv -f "$source" "$destination"; then
            # Keep an authority marker before rollback.  If any remove/copy/move
            # fails, the complete backup journal survives cleanup for recovery.
            if ! recover_device_bundle "$stage_dir"; then
                echo "CRITICAL: previous device bundle retained at $stage_dir" >&2
            fi
            restore_bundle_commit_traps
            return 1
        fi
    done
    if ! clear_device_recovery; then
        if [[ ! -e "$stage_dir/.retain-device-recovery" &&
              ! -L "$stage_dir/.retain-device-recovery" ]]; then
            printf 'status=authority-clear-failed\n' \
                > "$stage_dir/.retain-device-recovery" 2>/dev/null || true
        fi
        echo "Could not durably clear device commit recovery authority; recovery payload retained at $stage_dir" >&2
        restore_bundle_commit_traps
        return 1
    fi
    if ! rm -rf "$backup_dir"; then
        # Activation is complete. Failure to discard the obsolete copy is
        # cleanup-only and must not turn a fully committed bundle into a false
        # failed run; the caller/parent cleanup retries it.
        echo "Warning: obsolete device backup remains at $backup_dir" >&2
    fi
    restore_bundle_commit_traps
    return 0
}

# ============================================================================
# OPTIMIZED: Single SSH session collects the selected data set
# ============================================================================
execute_commands_optimized() {
    local device=$1
    local user=$2
    local hostname=$3
    local ping_reachable=${4:-true}
    local connect_timeout=$SSH_TIMEOUT
    local bundle_stage html_temp raw_file carrier_body optical_body ssh_error_file
    if [[ "$ping_reachable" == "false" ]]; then
        connect_timeout=$MONITOR_UNREACHABLE_CONNECT_TIMEOUT_SECONDS
    fi
    # process_device runs in its own subshell, so this result classification is
    # private to one device.  process_device owns the dynamically-scoped local;
    # assigning it here lets the caller distinguish an actual SSH failure from
    # a reachable device returning malformed data after this function returns.
    COLLECTION_FAILURE_KIND=""

    bundle_stage=$(mktemp -d \
        "$bundle_root/device-${hostname}.XXXXXXXX") || return 1
    # This function runs inside a per-device background subshell. Clean any
    # pre-commit stage on normal return or signal; the commit function masks
    # signals only for its short rollback-capable activation window.
    trap 'if [[ -n "${bundle_stage:-}" && ! -f "$bundle_stage/.retain-device-recovery" ]]; then rm -rf -- "$bundle_stage"; fi' EXIT
    trap 'exit 129' HUP
    trap 'exit 130' INT
    trap 'exit 143' TERM
    html_temp="$bundle_stage/device.html"
    raw_file="$bundle_stage/raw.txt"
    ssh_error_file="$bundle_stage/ssh.stderr"
    carrier_body="$bundle_stage/carrier.body"
    optical_body="$bundle_stage/optical.body"

    # Arrays to store timing data for summary
    declare -a section_names
    declare -a section_times

    # Progress output removed for performance

    # Create HTML header
    cat > "$html_temp" << EOF
<!DOCTYPE html>
<html>
<head>
    <script src="/css/theme.js"></script>
    <title>Monitor Results - ${hostname}</title>
    <link rel="stylesheet" type="text/css" href="/css/styles2.css">
    <style>
        .config-content {
            background: #1a1a1a;
            border: 1px solid #43453B;
            border-radius: 12px;
            margin: 30px 0;
            padding: 25px;
            min-height: 400px;
            font-family: 'Fira Code', 'Courier New', Courier, monospace;
            font-size: 14px;
            line-height: 1.6;
            white-space: pre-wrap;
            word-wrap: break-word;
            box-shadow: 0 4px 12px rgba(0,0,0,0.3);
            overflow-x: auto;
        }
        .comment { color: #6a9955; font-style: italic; }
        .keyword { color: #569cd6; font-weight: bold; }
        .string { color: #ce9178; }
        .number { color: #d7ba7d; }
        .ip-number { color: #ffffff; }
        .variable { color: #9cdcfe; }
        .operator { color: #d4d4d4; }
        .section { color: #dcdcaa; font-weight: bold; }
        .interface { color: #4ec9b0; }
        .ip-address { color: #ffffff; }
        .default { color: #569cd6; }
    </style>
</head>
<body>
    <h1><font color="#b57614">Monitor Results - ${hostname}</font></h1>
    <h3 class='interface-info'>
    <pre>
    <span style="color:tomato;">Created on $DATE</span>

EOF

    if [[ ! -s "$html_temp" ]]; then
        echo "Could not create staged HTML report for ${hostname}" >&2
        rm -rf "$bundle_stage"
        return 1
    fi

    # =========================================================================
    # SINGLE SSH SESSION - Collect the selected data set at once
    # =========================================================================
    # Verbose output removed for performance
    local ssh_start=$(date +%s)

    # One switch of a BGP update storm is asked which route comes and goes (BGPAnalyzer.ask_one_of_a_storm)
    local storm_asked=""
    [[ "$(cat "$SCRIPT_DIR/monitor-results/bgp-storm-asked" 2>/dev/null)" == "$hostname" ]] && storm_asked=true

    # BOUNDED_CMD_COUNT must track the number of _nfa_run_bounded calls in
    # the remote collector below; each one can hold a wedged device for up to
    # MONITOR_COMMAND_TIMEOUT_SECONDS before its own timeout fires. Call
    # sites inside loops count at their worst-case iteration count: the
    # hw-management thermal reads add 8 (ASIC) + 4 (CPU) bounds, and the
    # deadline-shared thermal fallback sweeps add 3 more (a 2-bound deadline
    # plus one in-flight read).
    local BOUNDED_CMD_COUNT=79
    # Umbrella must cover every per-section budget it forwards plus the sum
    # of the per-command bounds and fixed slack, so a wedged-but-reachable
    # device finishes as a bounded slow collection instead of being killed
    # mid-session.
    local ssh_umbrella_timeout=$((PFC_ECN_COLLECTION_BUDGET_SECONDS + OPTICAL_COLLECTION_BUDGET_SECONDS + BOUNDED_CMD_COUNT * MONITOR_COMMAND_TIMEOUT_SECONDS + 60))

    # The leading -o wins over the ConnectTimeout inside SSH_OPTS (OpenSSH
    # uses the first obtained value), so ping-failed hosts get the short bound.
    timeout "$ssh_umbrella_timeout" ssh -o ConnectTimeout="$connect_timeout" $SSH_OPTS "$user@$device" '
        # Emit an immediate transport handshake before snapshots or analysis
        # commands run.  ICMP is only a hint; this marker is the authoritative
        # distinction between "SSH never established a remote shell" and
        # "collection started remotely, then failed".
        printf "__NFA_REMOTE_CONNECTED__\n"
        # How far the clock of the switch is ahead of the one of this server, with the seconds that the login took
        _clock_ahead="'"$(date +%s)"'"
        _clock_ahead=$(($(date +%s) - _clock_ahead))
        HOSTNAME_VAR="'"$hostname"'"
        SKIP_OPTICAL="'"$SKIP_OPTICAL"'"
        SKIP_L1="'"$SKIP_L1"'"
        SKIP_DUPLICATE="'"$SKIP_DUPLICATE"'"
        SKIP_EVPN_MH="'"$SKIP_EVPN_MH"'"
        SKIP_PFC_ECN="'"$SKIP_PFC_ECN"'"
        READ_OPTICS_ON_5_11="'"$READ_OPTICS_ON_5_11"'"
        PFC_ECN_COLLECTION_BUDGET_SECONDS="'"$PFC_ECN_COLLECTION_BUDGET_SECONDS"'"
        PFC_ECN_PORT_TIMEOUT_SECONDS="'"$PFC_ECN_PORT_TIMEOUT_SECONDS"'"
        PFC_ECN_MAX_PARALLEL="'"$PFC_ECN_MAX_PARALLEL"'"
        OPTICAL_COLLECTION_BUDGET_SECONDS="'"$OPTICAL_COLLECTION_BUDGET_SECONDS"'"
        OPTICAL_PORT_TIMEOUT_SECONDS="'"$OPTICAL_PORT_TIMEOUT_SECONDS"'"
        MONITOR_COMMAND_TIMEOUT_SECONDS="'"$MONITOR_COMMAND_TIMEOUT_SECONDS"'"
        MONITOR_TIMING="'"$MONITOR_TIMING"'"
        MONITOR_SCOPE="'"$MONITOR_SCOPE"'"
        STORM_ASKED="'"$storm_asked"'"

        # Where sudo wants a password, a call without -n is a failed login, and the fifth one
        # locks the account from Cumulus Linux 5.15 on: a scan had fifty of them.
        sudo() {
            [ "$1" != -n ] || shift
            command sudo -n "$@"
        }
        if command -v timeout >/dev/null 2>&1; then
            # The sudo of Cumulus Linux 5.0 to 5.8 outlives a limit in front of it, and one
            # command that hung held the scan for 27 minutes: there root ends it.
            _nfa_root_ends=""
            case "$(command sudo -V 2>/dev/null | head -n 1)" in
                "Sudo version 1."[0-8].*) ! sudo timeout 2s true 2>/dev/null || _nfa_root_ends=1 ;;
            esac
            timeout() {     # -k GRACE LIMIT COMMAND...
                if [ "$4" != sudo ]; then
                    command timeout "$@"
                    return
                fi
                _nfa_grace=$2 _nfa_limit=$3
                shift 4
                [ "$1" != -n ] || shift
                if [ -n "$_nfa_root_ends" ]; then
                    sudo timeout -k "$_nfa_grace" "$_nfa_limit" "$@"
                else
                    command timeout -k "$_nfa_grace" "$_nfa_limit" sudo -n "$@"
                fi
            }
        fi
        _nfa_scope_selected() {
            [ "$MONITOR_SCOPE" = "all" ] || [ "$MONITOR_SCOPE" = "$1" ]
        }
        _nfa_run_bounded() {
            # Never fall back to an unbounded command: older switch images
            # without coreutils timeout report source-local unavailability.
            command -v timeout >/dev/null 2>&1 || return 125
            timeout -k 2s "${MONITOR_COMMAND_TIMEOUT_SECONDS}s" "$@"
        }
        _nfa_net_class_root=/sys/class/net

        # To read a module can crash switchd on Cumulus Linux 5.11.0 to 5.11.4
        # (NVIDIA issue 4683602, fixed in 5.11.5). NVUE reads it as well when it
        # is asked for the PFC/ECN counters of a port.
        _nfa_release=$(sed -n "s/^DISTRIB_RELEASE=//p" /etc/lsb-release 2>/dev/null | tr -d "\"" | head -n 1)
        _nfa_no_optics=$_nfa_release
        case "$READ_OPTICS_ON_5_11 $_nfa_no_optics" in
            "false 5.11."[0-4]|"false 5.11."[0-4].*) ;;
            *) _nfa_no_optics="" ;;
        esac

        # Take shared snapshots once.  Several reports consume the same
        # underlying state; re-running these commands was both slower and
        # could make one collection generation internally inconsistent.
        # In memory when the disk of the switch is as good as full: a switch
        # that could not write any more was not read at all, and nothing said why.
        _nfa_tmp=/tmp
        _nfa_free=$(df -Pk /tmp 2>/dev/null | awk "NR == 2 {print \$4}")
        if [ "${_nfa_free:-65536}" -lt 65536 ] 2>/dev/null && [ -w /dev/shm ]; then _nfa_tmp=/dev/shm; fi
        _nfa_snapshot_dir=$(mktemp -d "$_nfa_tmp/nfa-monitor.XXXXXXXX" 2>/dev/null) || exit 70
        _nfa_cleanup_snapshots() {
            _nfa_cleanup_status=$?
            trap - EXIT HUP INT TERM
            rm -rf -- "$_nfa_snapshot_dir"
            exit "$_nfa_cleanup_status"
        }
        trap _nfa_cleanup_snapshots EXIT
        trap '\''exit 129'\'' HUP
        trap '\''exit 130'\'' INT
        trap '\''exit 143'\'' TERM
        _nfa_now_ms() {
            _nfa_now_value=$(date +%s%3N 2>/dev/null) || _nfa_now_value="$(date +%s)000"
            printf "%s" "$_nfa_now_value"
        }
        _nfa_timing_start=0
        if [ "$MONITOR_TIMING" = "true" ]; then
            _nfa_timing_start=$(_nfa_now_ms)
        fi
        _nfa_timing_end() {
            [ "$MONITOR_TIMING" = "true" ] || return 0
            _nfa_timing_now=$(_nfa_now_ms)
            printf "__NFA_SECTION_TIMING__:%s:%s:%s\n" \
                "$HOSTNAME_VAR" "$1" "$((_nfa_timing_now - _nfa_timing_start))"
            _nfa_timing_start=$_nfa_timing_now
        }

        : > "$_nfa_snapshot_dir/link"
        : > "$_nfa_snapshot_dir/addr"
        : > "$_nfa_snapshot_dir/neigh"
        : > "$_nfa_snapshot_dir/fdb"
        : > "$_nfa_snapshot_dir/bgp-summary"
        : > "$_nfa_snapshot_dir/bgp-summary-json"
        : > "$_nfa_snapshot_dir/bgp-neighbors"
        : > "$_nfa_snapshot_dir/evpn-vni"
        : > "$_nfa_snapshot_dir/vlan"
        _nfa_link_status=1
        _nfa_addr_status=1
        _nfa_neigh_status=1
        _nfa_fdb_status=1
        _nfa_bgp_status=1
        _nfa_bgp_json_status=1
        _nfa_bgp_neighbors_status=1
        _nfa_evpn_vni_status=1
        _nfa_vlan_status=1

        if _nfa_scope_selected flap || _nfa_scope_selected optical ||
           _nfa_scope_selected pfc-ecn || _nfa_scope_selected duplicate; then
            _nfa_run_bounded ip link show > "$_nfa_snapshot_dir/link" 2>/dev/null
            _nfa_link_status=$?
        fi
        if _nfa_scope_selected all; then
            _nfa_run_bounded ip addr show > "$_nfa_snapshot_dir/addr" 2>/dev/null
            _nfa_addr_status=$?
            _nfa_run_bounded sudo /usr/sbin/bridge vlan \
                > "$_nfa_snapshot_dir/vlan" 2>/dev/null
            _nfa_vlan_status=$?
        fi
        if _nfa_scope_selected duplicate; then
            _nfa_run_bounded ip neighbour show > "$_nfa_snapshot_dir/neigh" 2>/dev/null
            _nfa_neigh_status=$?
            _nfa_run_bounded sudo /usr/sbin/bridge fdb show \
                > "$_nfa_snapshot_dir/fdb" 2>/dev/null
            _nfa_fdb_status=$?
        fi
        # A switch without BGP has its daemon switched off, and vtysh fails
        # there. That is an answer, too: no neighbors. A daemon that should run
        # and does not is still an error.
        _nfa_bgp_off=false
        # Nor does any other part of FRR run on a switch for layer 2 that is kept without NVUE: no VNI
        # either, and nothing that EVPN could see twice.
        _nfa_frr_off=false
        if { _nfa_scope_selected bgp || _nfa_scope_selected duplicate; } && ! pgrep -x zebra >/dev/null 2>&1; then
            case "$(_nfa_run_bounded systemctl is-enabled frr 2>/dev/null)" in
                disabled|masked) _nfa_frr_off=true ;;
            esac
        fi
        if _nfa_scope_selected bgp && ! pgrep -x bgpd >/dev/null 2>&1 && { [ "$_nfa_frr_off" = true ] ||
           _nfa_run_bounded sudo grep -q "^bgpd=no" /etc/frr/daemons 2>/dev/null; }; then
            _nfa_bgp_off=true
        fi
        _nfa_ask_bgp() {
            if [ "$_nfa_bgp_off" = true ]; then
                echo "$1"
                return
            fi
            shift
            "$@"
        }
        if _nfa_scope_selected bgp; then
            _nfa_ask_bgp "% BGP process not configured: bgpd is switched off" \
                _nfa_run_bounded sudo vtysh -c "show bgp vrf all sum" \
                > "$_nfa_snapshot_dir/bgp-summary" 2>/dev/null
            _nfa_bgp_status=$?
            # Session-flap detection source: monotonic connectionsDropped
            # counters and per-peer uptime, sampled in the same generation
            # as the text summary above.
            _nfa_ask_bgp "{}" \
                _nfa_run_bounded sudo vtysh -c "show bgp vrf all summary json" \
                > "$_nfa_snapshot_dir/bgp-summary-json" 2>/dev/null
            _nfa_bgp_json_status=$?
            # The timers a session runs with, the configured ones and the
            # reason of the last reset are only in the neighbor detail.
            _nfa_ask_bgp "{}" \
                _nfa_run_bounded sudo vtysh -c "show bgp vrf all neighbors json" \
                > "$_nfa_snapshot_dir/bgp-neighbors" 2>/dev/null
            _nfa_bgp_neighbors_status=$?
        fi
        if [ "$_nfa_frr_off" = true ]; then
            _nfa_evpn_vni_status=0
        elif _nfa_scope_selected bgp || _nfa_scope_selected duplicate; then
            _nfa_run_bounded sudo vtysh -c "show evpn vni" \
                > "$_nfa_snapshot_dir/evpn-vni" 2>/dev/null
            _nfa_evpn_vni_status=$?
        fi

        : > "$_nfa_snapshot_dir/interfaces"
        : > "$_nfa_snapshot_dir/port-status-interfaces"
        if [ "$_nfa_link_status" -eq 0 ]; then
            # The inventory is physical ports only, exactly what the sysfs
            # fallback and the PFC filter below accept: swp<N> and swp<N>s<M>.
            # A VLAN sub-interface (swp6.100) has no cage and copies the
            # carrier of its parent, so in the carrier and optical loops it
            # billed one physical flap once more per sub-interface and cost a
            # failing DOM read. The Port Status table does list
            # sub-interfaces with their description; it keeps its own, wider
            # list.
            awk -v port_status="$_nfa_snapshot_dir/port-status-interfaces" '\''
                function emit() {
                    if (name ~ /^swp[0-9]+(s[0-9]+)?$/) {
                        print name
                    }
                    if (name ~ /^swp[0-9]+[s0-9]*/) {
                        print name > port_status
                    }
                }
                /^[0-9]+: / {
                    emit()
                    name=$2
                    sub(/:$/, "", name)
                    sub(/@.*/, "", name)
                }
                END { emit() }
            '\'' "$_nfa_snapshot_dir/link" > "$_nfa_snapshot_dir/interfaces"
        else
            # A timeout-less image cannot safely run `ip`, but sysfs itself is
            # a bounded kernel snapshot.  Recover the physical-port inventory
            # without launching any potentially blocking command so optical,
            # flap and PFC can publish typed per-port unavailability.
            for _nfa_interface_path in "$_nfa_net_class_root"/swp*; do
                [ -e "$_nfa_interface_path" ] || continue
                _nfa_interface_name=${_nfa_interface_path##*/}
                _nfa_interface_suffix=${_nfa_interface_name#swp}
                case "$_nfa_interface_name" in
                    swp[0-9]*) ;;
                    *) continue ;;
                esac
                case "$_nfa_interface_suffix" in
                    ""|*[!0-9s]*|*s*s*|s*|*s) continue ;;
                esac
                printf "%s\n" "$_nfa_interface_name" \
                    >> "$_nfa_snapshot_dir/interfaces"
                # The fallback recovers physical ports only; the Port Status
                # table lists the same names here, as it always did.
                printf "%s\n" "$_nfa_interface_name" \
                    >> "$_nfa_snapshot_dir/port-status-interfaces"
            done
            if [ -s "$_nfa_snapshot_dir/interfaces" ]; then
                _nfa_link_status=0
            fi
        fi
        sort -V "$_nfa_snapshot_dir/interfaces" > "$_nfa_snapshot_dir/interfaces-sorted"
        awk '\''/^swp[0-9]+(s[0-9]+)?$/ { print }'\'' \
            "$_nfa_snapshot_dir/interfaces-sorted" \
            > "$_nfa_snapshot_dir/pfc-interfaces"
        : > "$_nfa_snapshot_dir/ifalias"
        : > "$_nfa_snapshot_dir/swp-ifalias"
        : > "$_nfa_snapshot_dir/swp-ifalias-html"
        # The DUP IFALIAS section consumes the ifalias snapshot and stamps
        # coverage OK, so a scoped duplicate run must populate it too.
        if _nfa_scope_selected all || _nfa_scope_selected duplicate; then
        for _nfa_alias_path in "$_nfa_net_class_root"/*/ifalias; do
            [ -r "$_nfa_alias_path" ] || continue
            IFS= read -r _nfa_alias < "$_nfa_alias_path" 2>/dev/null || _nfa_alias=""
            [ -n "$_nfa_alias" ] || continue
            _nfa_alias_name=${_nfa_alias_path%/ifalias}
            _nfa_alias_name=${_nfa_alias_name##*/}
            printf "%s|%s\n" "$_nfa_alias_name" "$_nfa_alias" \
                >> "$_nfa_snapshot_dir/ifalias"
        done
        sort -V "$_nfa_snapshot_dir/port-status-interfaces" \
            > "$_nfa_snapshot_dir/port-status-interfaces-sorted"
        while IFS= read -r _nfa_alias_name; do
            [ -n "$_nfa_alias_name" ] || continue
            _nfa_alias=""
            IFS= read -r _nfa_alias \
                < "$_nfa_net_class_root/${_nfa_alias_name}/ifalias" 2>/dev/null || _nfa_alias=""
            printf "%s|%s\n" "$_nfa_alias_name" "$_nfa_alias" \
                >> "$_nfa_snapshot_dir/swp-ifalias"
        done < "$_nfa_snapshot_dir/port-status-interfaces-sorted"
        awk -F"|" '\''
            {
                name=$1
                sub(/^[^|]*[|]/, "", $0)
                gsub(/&/, "\\&amp;", $0)
                gsub(/</, "\\&lt;", $0)
                gsub(/>/, "\\&gt;", $0)
                print name "|" $0
            }
        '\'' "$_nfa_snapshot_dir/swp-ifalias" > "$_nfa_snapshot_dir/swp-ifalias-html"
        fi
        _nfa_timing_end SNAPSHOTS

        # =====================================================================
        # SECTION 1: Interface Overview (for HTML)
        # =====================================================================
        echo "===HTML_OUTPUT_START==="
        if _nfa_scope_selected all; then

        echo "<h1></h1><h1><font color=\"#b57614\">Port Status '"$hostname"'</font></h1><h3></h3>"
        printf "<span style=\"color:green;\">%-14s %-12s %-12s %s</span>\n" "Interface" "State" "Link" "Description"

        while IFS="|" read -r interface description; do
            [ -n "$interface" ] || continue
            if [ -e "$_nfa_net_class_root/$interface" ]; then
                IFS= read -r state < "$_nfa_net_class_root/$interface/operstate" 2>/dev/null || state="unknown"
                if [ "$state" = "up" ]; then
                    link_status="up"
                    color="lime"
                else
                    link_status="down"
                    color="red"
                fi
                [ -z "$description" ] && description="No description"
                printf "<span style=\"color:steelblue;\">%-14s</span> <span style=\"color:%s;\">%-12s</span> <span style=\"color:%s;\">%-12s</span> %s\n" "$interface" "$color" "$state" "$color" "$link_status" "$description"
            fi
        done < "$_nfa_snapshot_dir/swp-ifalias-html"

        echo "<h1></h1><h1><font color=\"#b57614\">Interface IP Addresses '"$hostname"'</font></h1><h3></h3>"
        printf "<span style=\"color:green;\">%-20s %-18s %s</span>\n" "Interface" "IPv4" "IPv6 Global"

        if [ "$_nfa_addr_status" -eq 0 ]; then
            awk '\''
                function emit() {
                    if (interface != "" && (ipv4 != "" || ipv6 != "")) {
                        if (ipv4 == "") ipv4="-"
                        if (ipv6 == "") ipv6="-"
                        printf "<span style=\"color:steelblue;\">%-20s</span> <span style=\"color:orange;\">%-18s</span> <span style=\"color:cyan;\">%s</span>\n", interface, ipv4, ipv6
                    }
                }
                /^[0-9]+: / {
                    emit()
                    interface=$2
                    sub(/:$/, "", interface)
                    sub(/@.*/, "", interface)
                    ipv4=""
                    ipv6=""
                    next
                }
                $1 == "inet" && $2 !~ /^127[.]0[.]0[.]1\// && ipv4 == "" { ipv4=$2 }
                $1 == "inet6" && $0 ~ /scope global/ && ipv6 == "" { ipv6=$2 }
                END { emit() }
            '\'' "$_nfa_snapshot_dir/addr"
        fi

        echo "<h1></h1><h1><font color=\"#b57614\">VLAN Configuration Table '"$hostname"'</font></h1><h3></h3>"
        echo "<pre style=\"font-family:monospace;\">"
        printf "<span style=\"color:green;\">%-20s %-12s %s</span>\n" "PORT" "PVID" "VLANs"
        if [ "$_nfa_vlan_status" -eq 0 ]; then
        cat "$_nfa_snapshot_dir/vlan" | \
          awk '\''BEGIN{cp=""}
               NR==1||NF==0{next}
               /^[^ \t]/{
                 if(cp!="") print cp "|" p "|" v
                 cp=$1; p=""; v=$2
                 if($3=="PVID") p=$2
                 next
               }
               { v=(v=="" ? $1 : v"," $1); if($2=="PVID") p=$1 }
               END{ if(cp!="") print cp "|" p "|" v }'\'' | \
          awk -F"|" '\''{
                if($1~/^vxlan/) { n="9999" } else { n="5000" }
                printf "%s|%s|%s|%s\n", n, $1, $2, $3
           }'\'' | sort -t"|" -k1,1n -k2,2V | \
          awk -F"|" '\''{
               port_colored = "<span style=\"color:steelblue;\">" $2 "</span>"
               if($3 != "") { pvid_colored = "PVID=<span style=\"color:lime;\">" $3 "</span>" }
               else { pvid_colored = "PVID=<span style=\"color:gray;\">N/A</span>" }
               vlan_colored = $4
               gsub(/([0-9]+)/, "<span style=\"color:tomato;\">&</span>", vlan_colored)
               port_pad = 20 - length($2)
               if($3 != "") { pvid_text_len = length("PVID=" $3) } else { pvid_text_len = length("PVID=N/A") }
               pvid_pad = 12 - pvid_text_len
               printf "%s%*s %s%*s VLANs=%s\n", port_colored, port_pad, "", pvid_colored, pvid_pad, "", vlan_colored
          }'\''
        else
            echo "<span style=\"color:orange;\">VLAN collection unavailable</span>"
        fi
        echo "</pre>"

        echo "<h1></h1><h1><font color=\"#b57614\">ARP Table '"$hostname"'</font></h1><h3></h3>"
        if [ "$_nfa_neigh_status" -eq 0 ]; then
            grep -E -v "fe80" "$_nfa_snapshot_dir/neigh" | sort -t "." -k1,1n -k2,2n -k3,3n -k4,4n | sed -E "s/^([0-9]+\.[0-9]+\.[0-9]+\.[0-9]+)/<span style=\"color:tomato;\">\1<\/span>/; s/dev ([^ ]+)/dev <span style=\"color:steelblue;\">\1<\/span>/; s/lladdr ([0-9a-f:]+)/lladdr <span style=\"color:tomato;\">\1<\/span>/"
        fi

        echo "<h1></h1><h1><font color=\"#b57614\">MAC Table '"$hostname"'</font></h1><h3></h3>"
        if [ "$_nfa_fdb_status" -eq 0 ]; then
            grep -E -v "00:00:00:00:00:00" "$_nfa_snapshot_dir/fdb" | sort | sed -E "s/^([0-9a-f:]+)/<span style=\"color:tomato;\">\1<\/span>/; s/dev ([^ ]+)/dev <span style=\"color:steelblue;\">\1<\/span>/; s/vlan ([0-9]+)/vlan <span style=\"color:red;\">\1<\/span>/; s/dst ([0-9]+\.[0-9]+\.[0-9]+\.[0-9]+)/dst <span style=\"color:lime;\">\1<\/span>/"
        fi

        echo "<h1></h1><h1><font color=\"#b57614\">BGP Status '"$hostname"'</font></h1><h3></h3>"
        if [ "$_nfa_bgp_status" -eq 0 ]; then
            sed -E "s/(VRF\s+)([a-zA-Z0-9_-]+)/\1<span style=\"color:tomato;\">\2<\/span>/g; s/Total number of neighbors ([0-9]+)/Total number of neighbors <span style=\"color:steelblue;\">\1<\/span>/g; s/(\S+)\s+(\S+)\s+Summary/<span style=\"color:lime;\">\1 \2<\/span> Summary/g; s/\b(Active|Idle)\b/<span style=\"color:red;\">\1<\/span>/g" "$_nfa_snapshot_dir/bgp-summary"
        fi

        fi
        echo "===HTML_OUTPUT_END==="
        _nfa_timing_end HTML_OUTPUT

        # =====================================================================
        # SECTION 2: BGP Data (for analysis)
        # =====================================================================
        echo "===BGP_DATA_START==="
        if _nfa_scope_selected bgp; then
        if [ "$_nfa_bgp_status" -eq 0 ]; then
            cat "$_nfa_snapshot_dir/bgp-summary"
        else
            echo "__NFA_COLLECTION_ERROR__:BGP_SUMMARY"
        fi
        # Flap-detection JSON sub-section.  It lives INSIDE the BGP_DATA
        # markers because collection_bundle.py validates a fixed top-level
        # section layout; process_bgp_data splits it back out.  The failure
        # marker is deliberately NOT a __NFA_COLLECTION_ERROR__ line: that
        # prefix outside the per-section allowlist would fail the whole
        # bundle, while a JSON-only failure must stay a flap-feature gap.
        echo "===BGP_JSON_START==="
        if [ "$_nfa_bgp_json_status" -eq 0 ]; then
            cat "$_nfa_snapshot_dir/bgp-summary-json"
        else
            echo "__NFA_BGP_JSON_ERROR__"
        fi
        echo "===BGP_JSON_END==="
        # Neighbor detail sub-section, inside BGP_DATA for the same reason.
        # The detail is some KB per neighbor: only the lines that open or
        # close an object and the fields the analyzer reads are sent, which
        # leaves JSON with a comma in front of some closing braces
        # (bgp_analyzer.parse_bgp_neighbor_details reads it).
        echo "===BGP_NEIGHBORS_START==="
        if [ "$_nfa_bgp_neighbors_status" -eq 0 ]; then
            grep -E "^[[:space:]]*([][{}],?|,|\"[^\"]*\":[[:space:]]*[[{]|\"(vrfName|hostname|nbrDesc|peerGroup|remoteAs|localAs|bgpState|bgpTimerUpMsec|bgpTimerHoldTimeMsecs|bgpTimerKeepAliveIntervalMsecs|bgpTimerConfiguredHoldTimeMsecs|bgpTimerConfiguredKeepAliveIntervalMsecs|lastResetTimerMsecs|lastResetDueTo|lastNotificationReason|lastErrorCodeSubcode|connectionsEstablished|connectionsDropped|status|bfdLastUpdateEpoch)\":.*)[[:space:]]*\$" \
                "$_nfa_snapshot_dir/bgp-neighbors"
        else
            echo "__NFA_BGP_NEIGHBORS_ERROR__"
        fi
        echo "===BGP_NEIGHBORS_END==="
        # Which route comes and goes: the table four times, three seconds apart, and
        # of it what was not there each time, with its version, behind the numbers of
        # the looks that had it. A look that failed is none, or every route would be
        # one that was away.
        if [ -n "$STORM_ASKED" ]; then
            for _look in 1 2 3 4; do
                [ "$_look" = 1 ] || sleep 3
                for _family in ipv4 ipv6; do
                    _nfa_run_bounded sudo vtysh -c "show bgp vrf all $_family unicast json" 2>/dev/null
                done | grep -oE "\"network\":\"[^}]*" | cut -c1-400 | sort -u | sed "s/\$/ @$_look/" > "$_nfa_snapshot_dir/bgp-look-$_look"
                [ -s "$_nfa_snapshot_dir/bgp-look-$_look" ] || rm -f "$_nfa_snapshot_dir/bgp-look-$_look"
            done
            _looks=$(ls "$_nfa_snapshot_dir" | sed -n "s/^bgp-look-//p" | tr -d "\n")
            echo "===BGP_CHANGES_START==="
            if [ "${#_looks}" -ge 2 ]; then
                echo "LOOKS $_looks"
                sort "$_nfa_snapshot_dir"/bgp-look-* | awk -v looks="$_looks" "
                    function tell() { if (before != \"\" && length(had) < length(looks)) print had, before }
                    { look = substr(\$NF, 2); sub(/ @[0-9]+\$/, \"\")
                      if (\$0 != before) { tell(); before = \$0; had = \"\" }
                      had = had look }
                    END { tell() }" | head -n 400
            fi
            echo "===BGP_CHANGES_END==="
        fi
        fi
        echo "===BGP_DATA_END==="
        _nfa_timing_end BGP_DATA

        # =====================================================================
        # SECTION 2b: EVPN Data (for EVPN route counts)
        # =====================================================================
        echo "===EVPN_DATA_START==="
        if _nfa_scope_selected bgp; then
        # VNI summary - full output
        echo "=== EVPN VNI SUMMARY ==="
        if [ "$_nfa_evpn_vni_status" -eq 0 ]; then
            cat "$_nfa_snapshot_dir/evpn-vni"
        else
            echo "__NFA_COLLECTION_ERROR__:EVPN_VNI"
        fi
        # Exact Type-2 and Type-5 route counts.  Do not truncate a combined
        # sample: the analysis needs counts, not thousands of route rows.
        echo "=== EVPN TYPE COUNTS ==="
        _evpn_tmp=$(mktemp "$_nfa_snapshot_dir/evpn.XXXXXXXX") || {
            echo "__NFA_COLLECTION_ERROR__:EVPN_TEMPFILE"
            _evpn_tmp=""
        }
        if [ -n "$_evpn_tmp" ]; then
            if _nfa_ask_bgp "" \
                    _nfa_run_bounded sudo vtysh -c "show bgp l2vpn evpn" \
                    > "$_evpn_tmp" 2>/dev/null; then
                # The header legend ("EVPN type-2 prefix: [2]:[EthTag]:...")
                # carries the same markers as a route line.
                awk '\''
                    /^EVPN type-/ { next }
                    index($0, "[2]:") { type2++ }
                    /^[^[]*\[3\]:/ { type3++ }
                    index($0, "[5]:") { type5++ }
                    END {
                        printf "__NFA_EVPN_ROUTE_COUNT__:2:%d\n", type2 + 0
                        printf "__NFA_EVPN_ROUTE_COUNT__:3:%d\n", type3 + 0
                        printf "__NFA_EVPN_ROUTE_COUNT__:5:%d\n", type5 + 0
                    }
                '\'' "$_evpn_tmp"
            else
                echo "__NFA_COLLECTION_ERROR__:EVPN_ROUTES"
            fi
            rm -f "$_evpn_tmp"
        fi
        fi
        echo "===EVPN_DATA_END==="
        _nfa_timing_end EVPN_DATA

        # =====================================================================
        # SECTION 2c: EVPN Multi-Homing (ESI, BGP EAD, bond and LACP state)
        # =====================================================================
        echo "===EVPN_MH_DATA_START==="
        if _nfa_scope_selected evpn-mh; then
        if [ "$SKIP_EVPN_MH" != "true" ]; then
        _evpn_mh_collection_utc=$(date -u "+%Y-%m-%dT%H:%M:%SZ" 2>/dev/null || true)
        echo "__NFA_EVPN_MH_COLLECTION_UTC__:${_evpn_mh_collection_utc:-UNKNOWN}"
        echo "__NFA_EVPN_MH_FORMAT__:1"

        echo "=== EVPN MH GLOBAL JSON ==="
        if _nfa_run_bounded nv show evpn multihoming -o json \
                > "$_nfa_snapshot_dir/evpn-mh-global" 2>/dev/null; then
            cat "$_nfa_snapshot_dir/evpn-mh-global"
            echo "__NFA_EVPN_MH_COVERAGE__:GLOBAL:OK"
        else
            echo "__NFA_COLLECTION_ERROR__:EVPN_MH_GLOBAL"
            echo "__NFA_EVPN_MH_COVERAGE__:GLOBAL:ERROR"
        fi

        echo "=== EVPN MH ESI JSON ==="
        _evpn_mh_local_count=0
        if _nfa_run_bounded nv show evpn multihoming esi -o json \
                > "$_nfa_snapshot_dir/evpn-mh-esi" 2>/dev/null; then
            cat "$_nfa_snapshot_dir/evpn-mh-esi"
            _evpn_mh_local_count=$(
                grep -c "\"local-interface\"" "$_nfa_snapshot_dir/evpn-mh-esi" 2>/dev/null
            ) || _evpn_mh_local_count=0
            case "$_evpn_mh_local_count" in
                ""|*[!0-9]*) _evpn_mh_local_count=0 ;;
            esac
            echo "__NFA_EVPN_MH_COVERAGE__:ESI:OK"
        else
            echo "__NFA_COLLECTION_ERROR__:EVPN_MH_ESI"
            echo "__NFA_EVPN_MH_COVERAGE__:ESI:ERROR"
        fi
        echo "__NFA_EVPN_MH_LOCAL_ESI__:${_evpn_mh_local_count}"

        if [ "$_evpn_mh_local_count" -gt 0 ]; then
            echo "__NFA_EVPN_MH_COVERAGE__:DETAIL:ACTIVE"

            echo "=== EVPN MH BGP ESI JSON ==="
            if _nfa_run_bounded nv show evpn multihoming bgp-info esi -o json \
                    > "$_nfa_snapshot_dir/evpn-mh-bgp-esi" 2>/dev/null; then
                cat "$_nfa_snapshot_dir/evpn-mh-bgp-esi"
                echo "__NFA_EVPN_MH_COVERAGE__:BGP_ESI:OK"
            else
                echo "__NFA_COLLECTION_ERROR__:EVPN_MH_BGP_ESI"
                echo "__NFA_EVPN_MH_COVERAGE__:BGP_ESI:ERROR"
            fi

            echo "=== EVPN MH ES EVI TEXT ==="
            if _nfa_run_bounded sudo vtysh -c "show evpn es-evi"; then
                echo "__NFA_EVPN_MH_COVERAGE__:ES_EVI:OK"
            else
                echo "__NFA_COLLECTION_ERROR__:EVPN_MH_ES_EVI"
                echo "__NFA_EVPN_MH_COVERAGE__:ES_EVI:ERROR"
            fi

            echo "=== EVPN MH BGP ES EVI TEXT ==="
            if _nfa_run_bounded sudo vtysh -c "show bgp l2vpn evpn es-evi"; then
                echo "__NFA_EVPN_MH_COVERAGE__:BGP_ES_EVI:OK"
            else
                echo "__NFA_COLLECTION_ERROR__:EVPN_MH_BGP_ES_EVI"
                echo "__NFA_EVPN_MH_COVERAGE__:BGP_ES_EVI:ERROR"
            fi

            echo "=== EVPN MH INTERFACES APPLIED JSON ==="
            if _nfa_run_bounded nv show interface --applied -o json; then
                echo "__NFA_EVPN_MH_COVERAGE__:INTERFACES:OK"
            else
                echo "__NFA_COLLECTION_ERROR__:EVPN_MH_INTERFACES"
                echo "__NFA_EVPN_MH_COVERAGE__:INTERFACES:ERROR"
            fi

            echo "=== EVPN MH LINK DETAIL JSON ==="
            if _nfa_run_bounded ip -d -j link show; then
                echo "__NFA_EVPN_MH_COVERAGE__:LINKS:OK"
            else
                echo "__NFA_COLLECTION_ERROR__:EVPN_MH_LINKS"
                echo "__NFA_EVPN_MH_COVERAGE__:LINKS:ERROR"
            fi

            echo "=== EVPN MH BYPASS STATE ==="
            _evpn_mh_bypass_ok=true
            for _evpn_mh_bypass_path in /sys/class/net/*/bonding_slave/ad_rx_bypass; do
                [ -e "$_evpn_mh_bypass_path" ] || continue
                _evpn_mh_member=${_evpn_mh_bypass_path#/sys/class/net/}
                _evpn_mh_member=${_evpn_mh_member%%/bonding_slave/*}
                _evpn_mh_master=$(
                    basename "$(readlink -f "/sys/class/net/${_evpn_mh_member}/master" 2>/dev/null)" \
                        2>/dev/null
                ) || _evpn_mh_master=""
                if [ -z "$_evpn_mh_master" ] ||
                   ! _evpn_mh_bypass_value=$(cat "$_evpn_mh_bypass_path" 2>/dev/null); then
                    _evpn_mh_bypass_ok=false
                    continue
                fi
                printf "%s|%s|%s\n" \
                    "$_evpn_mh_master" "$_evpn_mh_member" "$_evpn_mh_bypass_value"
            done
            if [ "$_evpn_mh_bypass_ok" = "true" ]; then
                echo "__NFA_EVPN_MH_COVERAGE__:BYPASS:OK"
            else
                echo "__NFA_COLLECTION_ERROR__:EVPN_MH_BYPASS"
                echo "__NFA_EVPN_MH_COVERAGE__:BYPASS:ERROR"
            fi
        else
            echo "__NFA_EVPN_MH_COVERAGE__:DETAIL:SKIPPED_NO_LOCAL_ESI"
        fi

        # MLAG: the pair state of clagd and the bonds as the kernel sees
        # them (LACP rate, member state, link failures). A device without
        # MLAG answers that clagd is not running; its bonds are still sent,
        # the EVPN-MH report reads the LACP rate of its ES bonds from them.
        echo "=== MLAG CLAG JSON ==="
        _mlag_coverage=ABSENT
        if command -v clagctl >/dev/null 2>&1; then
            _nfa_run_bounded sudo clagctl -j \
                > "$_nfa_snapshot_dir/mlag-clag" 2>/dev/null
            if [ -s "$_nfa_snapshot_dir/mlag-clag" ]; then
                cat "$_nfa_snapshot_dir/mlag-clag"
                _mlag_coverage=OK
            else
                _mlag_coverage=ERROR
            fi
        fi
        echo "__NFA_EVPN_MH_COVERAGE__:MLAG:${_mlag_coverage}"
        echo "=== MLAG BONDS ==="
        for _mlag_bond_path in /proc/net/bonding/*; do
            [ -e "$_mlag_bond_path" ] || continue
            _mlag_bond=${_mlag_bond_path##*/}
            _mlag_carrier=$(
                cat "/sys/class/net/${_mlag_bond}/carrier_changes" 2>/dev/null
            ) || _mlag_carrier=""
            echo "@@BOND ${_mlag_bond} ${_mlag_carrier}"
            # Read as root: the LACP port states are not shown otherwise
            _nfa_run_bounded sudo cat "$_mlag_bond_path" 2>/dev/null
        done
        fi
        fi
        echo "===EVPN_MH_DATA_END==="
        _nfa_timing_end EVPN_MH_DATA

        # =====================================================================
        # SECTION 2d: Duplicate IP/MAC Data (EVPN dup-detection + FDB + neighbours)
        # =====================================================================
        echo "===DUP_DATA_START==="
        if _nfa_scope_selected duplicate; then
        if [ "$SKIP_DUPLICATE" != "true" ]; then
        _dup_collection_utc=$(date -u "+%Y-%m-%dT%H:%M:%SZ" 2>/dev/null || true)
        if [ -n "$_dup_collection_utc" ]; then
            echo "__NFA_DUP_COLLECTION_UTC__:${_dup_collection_utc}"
            echo "__NFA_DUP_COVERAGE__:COLLECTION_TIMESTAMP:OK"
        else
            echo "__NFA_DUP_COLLECTION_UTC__:UNKNOWN"
            echo "__NFA_DUP_COVERAGE__:COLLECTION_TIMESTAMP:ERROR"
        fi
        _dup_run() {
            _dup_label="$1"
            shift
            case "$_nfa_frr_off $*" in "true "*vtysh*) set -- true ;; esac
            if "$@" 2>/dev/null; then
                echo "__NFA_DUP_COVERAGE__:${_dup_label}:OK"
            else
                echo "__NFA_DUP_COVERAGE__:${_dup_label}:ERROR"
            fi
        }
        _dup_filter() {
            _dup_label="$1"
            _dup_pattern="$2"
            _dup_cap=800
            shift 2
            case "$_nfa_frr_off $*" in "true "*vtysh*) set -- true ;; esac
            _dup_tmp=$(mktemp "$_nfa_snapshot_dir/dup.XXXXXXXX") || {
                echo "__NFA_DUP_SAMPLE_META__:${_dup_label}:MATCHES=UNKNOWN:EMITTED=0:CAP=${_dup_cap}:TRUNCATED=UNKNOWN"
                echo "__NFA_DUP_COVERAGE__:${_dup_label}:ERROR"
                return
            }
            _dup_match_tmp=$(mktemp "$_nfa_snapshot_dir/dup-match.XXXXXXXX") || {
                rm -f "$_dup_tmp"
                echo "__NFA_DUP_SAMPLE_META__:${_dup_label}:MATCHES=UNKNOWN:EMITTED=0:CAP=${_dup_cap}:TRUNCATED=UNKNOWN"
                echo "__NFA_DUP_COVERAGE__:${_dup_label}:ERROR"
                return
            }
            if "$@" > "$_dup_tmp" 2>/dev/null; then
                grep -Ei "$_dup_pattern" "$_dup_tmp" > "$_dup_match_tmp"
                _dup_grep_status=$?
                # Of what moved "SEQUENCE VNI ROW", the highest first: one that moves now is soon among
                # them. The first 800 lines were nothing but headings on a leaf with as many VNIs.
                case "$_dup_label" in *_MOBILITY)
                    awk "/^VNI /{ vni = \$2; next } { split(\$NF, seq, \"/\"); print (seq[1] + 0 > seq[2] + 0 ? seq[1] : seq[2]) + 0, vni, \$0 }" "$_dup_match_tmp" \
                        | sort -s -k1,1nr > "$_dup_tmp"
                    mv "$_dup_tmp" "$_dup_match_tmp" ;;
                esac
                if [ "$_dup_grep_status" -eq 0 ] || [ "$_dup_grep_status" -eq 1 ]; then
                    _dup_matches=$(awk "END { print NR }" "$_dup_match_tmp")
                    case "$_dup_matches" in
                        ""|*[!0-9]*)
                            echo "__NFA_DUP_SAMPLE_META__:${_dup_label}:MATCHES=UNKNOWN:EMITTED=0:CAP=${_dup_cap}:TRUNCATED=UNKNOWN"
                            echo "__NFA_DUP_COVERAGE__:${_dup_label}:ERROR"
                            ;;
                        *)
                            if [ "$_dup_matches" -gt "$_dup_cap" ]; then
                                _dup_emitted=$_dup_cap
                                _dup_truncated=YES
                                _dup_coverage=TRUNCATED
                            else
                                _dup_emitted=$_dup_matches
                                _dup_truncated=NO
                                _dup_coverage=OK
                            fi
                            sed -n "1,${_dup_cap}p" "$_dup_match_tmp" | case "$_dup_label" in
                                *_MOBILITY) awk "{ if (\$2 != vni) print \"VNI\", \$2; vni = \$2; sub(/^[0-9]+ [0-9]+ /, \"\"); print }" ;;
                                *) cat ;;
                            esac
                            echo "__NFA_DUP_SAMPLE_META__:${_dup_label}:MATCHES=${_dup_matches}:EMITTED=${_dup_emitted}:CAP=${_dup_cap}:TRUNCATED=${_dup_truncated}"
                            echo "__NFA_DUP_COVERAGE__:${_dup_label}:${_dup_coverage}"
                            ;;
                    esac
                else
                    echo "__NFA_DUP_SAMPLE_META__:${_dup_label}:MATCHES=UNKNOWN:EMITTED=0:CAP=${_dup_cap}:TRUNCATED=UNKNOWN"
                    echo "__NFA_DUP_COVERAGE__:${_dup_label}:ERROR"
                fi
            else
                echo "__NFA_DUP_SAMPLE_META__:${_dup_label}:MATCHES=UNKNOWN:EMITTED=0:CAP=${_dup_cap}:TRUNCATED=UNKNOWN"
                echo "__NFA_DUP_COVERAGE__:${_dup_label}:ERROR"
            fi
            rm -f "$_dup_tmp" "$_dup_match_tmp"
        }
        echo "=== DUP VNI MAP ==="
        if [ "$_nfa_evpn_vni_status" -eq 0 ]; then
            cat "$_nfa_snapshot_dir/evpn-vni"
            # Up to Cumulus 5.10 this table has no VLAN column. Without it one
            # conflict had two rows, one of the VNI and one of the VLAN, and no
            # port. The MAC table names the VLAN of every local MAC.
            case "$(head -n 1 "$_nfa_snapshot_dir/evpn-vni")" in
                ""|*" VLAN "*) ;;
                *) _nfa_run_bounded sudo vtysh -c "show evpn mac vni all" 2>/dev/null | awk '\''
                    $1 == "VNI" { vni = $2 }
                    $2 == "local" && $(NF - 1) ~ /^[1-9][0-9]*$/ && !seen[vni, $(NF - 1)]++ { print vni, "L2 - - - - -", $(NF - 1) }'\'' ;;
            esac
            echo "__NFA_DUP_COVERAGE__:VNI_MAP:OK"
        else
            echo "__NFA_DUP_COVERAGE__:VNI_MAP:ERROR"
        fi
        echo "=== DUP CONFIG ==="
        _dup_filter CONFIG "duplicate|max-moves[[:space:]]+[0-9]+|time[[:space:]]+[0-9]+|freeze|warning-only" _nfa_run_bounded sudo vtysh -c "show evpn"
        echo "=== DUP SELF ==="
        _dup_filter SELF "Local Vtep Ip" _nfa_run_bounded sudo vtysh -c "show evpn vni detail"
        # Its own addresses in the VLANs, for a host that has one of them as well
        echo "=== DUP ADDR ==="
        _nfa_run_bounded ip addr show 2>/dev/null | awk "
            /^[0-9]+: / { split(\$2, name, /[:@]/); mac = \"\"; up = \$3 ~ /[<,]UP[,>]/ }
            \$1 == \"link/ether\" { mac = \$2; macs[mac] = 1 }
            \$1 == \"inet\" && up && name[1] ~ /^vlan[0-9]+(-v[0-9]+)?\$/ { print name[1], mac, \$2 }
            END { for (mac in macs) print \"MAC\", mac }"
        echo "=== DUP ARP ==="
        _dup_run ARP_DUPLICATES _nfa_run_bounded sudo vtysh -c "show evpn arp-cache vni all duplicate"
        echo "=== DUP MAC ==="
        _dup_run MAC_DUPLICATES _nfa_run_bounded sudo vtysh -c "show evpn mac vni all duplicate"
        echo "=== DUP LOG ==="
        if _nfa_run_bounded sudo test -r /var/log/frr/frr.log 2>/dev/null; then
            _dup_log_cap=300
            _dup_log_tmp=$(mktemp "$_nfa_snapshot_dir/dup-log.XXXXXXXX") || {
                echo "__NFA_DUP_SAMPLE_META__:FRR_LOG:MATCHES=UNKNOWN:EMITTED=0:CAP=${_dup_log_cap}:TRUNCATED=UNKNOWN"
                echo "__NFA_DUP_COVERAGE__:FRR_LOG:ERROR"
                _dup_log_tmp=""
            }
            if [ -n "$_dup_log_tmp" ]; then
                _nfa_run_bounded sudo grep -i "detected as duplicate" /var/log/frr/frr.log \
                    > "$_dup_log_tmp" 2>/dev/null
                _dup_log_status=$?
                if [ "$_dup_log_status" -eq 0 ] || [ "$_dup_log_status" -eq 1 ]; then
                    _dup_log_matches=$(awk "END { print NR }" "$_dup_log_tmp")
                    case "$_dup_log_matches" in
                        ""|*[!0-9]*)
                            echo "__NFA_DUP_SAMPLE_META__:FRR_LOG:MATCHES=UNKNOWN:EMITTED=0:CAP=${_dup_log_cap}:TRUNCATED=UNKNOWN"
                            echo "__NFA_DUP_COVERAGE__:FRR_LOG:ERROR"
                            ;;
                        *)
                            if [ "$_dup_log_matches" -gt "$_dup_log_cap" ]; then
                                tail -n "$_dup_log_cap" "$_dup_log_tmp"
                                _dup_log_emitted=$_dup_log_cap
                                _dup_log_truncated=YES
                                _dup_log_coverage=TRUNCATED
                            else
                                cat "$_dup_log_tmp"
                                _dup_log_emitted=$_dup_log_matches
                                _dup_log_truncated=NO
                                _dup_log_coverage=OK
                            fi
                            echo "__NFA_DUP_SAMPLE_META__:FRR_LOG:MATCHES=${_dup_log_matches}:EMITTED=${_dup_log_emitted}:CAP=${_dup_log_cap}:TRUNCATED=${_dup_log_truncated}"
                            echo "__NFA_DUP_COVERAGE__:FRR_LOG:${_dup_log_coverage}"
                            ;;
                    esac
                else
                    echo "__NFA_DUP_SAMPLE_META__:FRR_LOG:MATCHES=UNKNOWN:EMITTED=0:CAP=${_dup_log_cap}:TRUNCATED=UNKNOWN"
                    echo "__NFA_DUP_COVERAGE__:FRR_LOG:ERROR"
                fi
                rm -f "$_dup_log_tmp"
            fi
        else
            echo "__NFA_DUP_SAMPLE_META__:FRR_LOG:MATCHES=UNKNOWN:EMITTED=0:CAP=300:TRUNCATED=UNKNOWN"
            echo "__NFA_DUP_COVERAGE__:FRR_LOG:ERROR"
        fi
        # MAC / IP mobility: entries whose EVPN sequence number is >= 10 (a 2+ digit local or
        # remote seq). Works even where dup-address-detection is OFF (EVPN-MH), because the
        # mobility sequence is ALWAYS tracked. Stable MACs (0/0) and normal failovers (<10)
        # are filtered out on-device to keep this small.
        echo "=== DUP MACMOB ==="
        _dup_filter MAC_MOBILITY "^VNI |[0-9][0-9]+/[0-9]+$|/[0-9][0-9]+$" _nfa_run_bounded sudo vtysh -c "show evpn mac vni all"
        echo "=== DUP ARPMOB ==="
        _dup_filter ARP_MOBILITY "^VNI |[0-9][0-9]+/[0-9]+$|/[0-9][0-9]+$" _nfa_run_bounded sudo vtysh -c "show evpn arp-cache vni all"
        # Interface descriptions (nv set interface swpX description = kernel ifalias): names the
        # device attached to each switch:port so the analysis can show WHICH box is duplicating.
        echo "=== DUP IFALIAS ==="
        cat "$_nfa_snapshot_dir/ifalias"
        echo "__NFA_DUP_COVERAGE__:IFALIAS:OK"
        unset -f _dup_run _dup_filter 2>/dev/null || true
        fi
        fi
        echo "===DUP_DATA_END==="
        _nfa_timing_end DUP_DATA

        echo "===FDB_DATA_START==="
        if _nfa_scope_selected duplicate; then
        if [ "$SKIP_DUPLICATE" != "true" ]; then
        if [ "$_nfa_fdb_status" -ne 0 ]; then
            echo "__NFA_COLLECTION_ERROR__:FDB"
        else
            grep -E -v "00:00:00:00:00:00" "$_nfa_snapshot_dir/fdb" || true
        fi
        fi
        fi
        echo "===FDB_DATA_END==="
        _nfa_timing_end FDB_DATA

        echo "===NEIGH_DATA_START==="
        if _nfa_scope_selected duplicate; then
        if [ "$SKIP_DUPLICATE" != "true" ]; then
        if [ "$_nfa_neigh_status" -ne 0 ]; then
            echo "__NFA_COLLECTION_ERROR__:NEIGH"
        else
            awk '\''$1 ~ /^[0-9]+[.][0-9]+[.][0-9]+[.][0-9]+$/ { print }'\'' \
                "$_nfa_snapshot_dir/neigh"
        fi
        fi
        fi
        echo "===NEIGH_DATA_END==="
        _nfa_timing_end NEIGH_DATA

        # =====================================================================
        # SECTION 3: Carrier Transitions (for flap analysis)
        # =====================================================================
        echo "===CARRIER_DATA_START==="
        if _nfa_scope_selected flap; then
        if [ "$_nfa_link_status" -ne 0 ]; then
            echo "__NFA_COLLECTION_ERROR__:LINK_INVENTORY"
        fi
        while IFS= read -r interface; do
            [ -n "$interface" ] || continue
            if [ -e "$_nfa_net_class_root/$interface" ]; then
                # A failed read must never be reported as 0. The analyzer
                # compares against the previous cumulative value, so a phantom
                # 0 reads as a counter reset, re-baselines the port, and bills
                # the entire recovered count as new flaps on the next cycle.
                IFS= read -r carrier_count < "$_nfa_net_class_root/$interface/carrier_changes" 2>/dev/null || carrier_count="unavailable"
                case "$carrier_count" in
                    *[!0-9]*) carrier_count="unavailable" ;;
                esac
                [ -n "$carrier_count" ] || carrier_count="unavailable"
                echo "$interface:$carrier_count"
            fi
        done < "$_nfa_snapshot_dir/interfaces"
        # Bonds. A bond goes down on its own when LACP loses its partner
        # while every member keeps carrier: a peerlink can show hundreds of
        # transitions over two on each member port. The member rows above
        # cannot show that.
        for _nfa_bond_path in "$_nfa_net_class_root"/*/bonding; do
            [ -d "$_nfa_bond_path" ] || continue
            interface=${_nfa_bond_path%/bonding}
            interface=${interface##*/}
            IFS= read -r carrier_count < "$_nfa_net_class_root/$interface/carrier_changes" 2>/dev/null || carrier_count="unavailable"
            case "$carrier_count" in
                *[!0-9]*) carrier_count="unavailable" ;;
            esac
            [ -n "$carrier_count" ] || carrier_count="unavailable"
            echo "$interface:$carrier_count"
        done
        fi
        echo "===CARRIER_DATA_END==="
        _nfa_timing_end CARRIER_DATA

        # =====================================================================
        # SECTION 4: Optical Transceiver Data (skippable with -s flag)
        # =====================================================================
        echo "===OPTICAL_DATA_START==="
        if _nfa_scope_selected optical; then
        if [ "$SKIP_OPTICAL" != "true" ]; then
            if [ -n "$_nfa_no_optics" ]; then
                echo "__NFA_COLLECTION_ERROR__:OPTICAL_RELEASE:${_nfa_no_optics}"
            elif [ "$_nfa_link_status" -ne 0 ]; then
                echo "__NFA_COLLECTION_ERROR__:OPTICAL_LINK_INVENTORY"
            else
                _optical_deadline=$(($(date +%s) + OPTICAL_COLLECTION_BUDGET_SECONDS))
                _optical_has_timeout=true
                command -v timeout >/dev/null 2>&1 || _optical_has_timeout=false
                # Sick-DOM detection, two guards. (a) A streak of consecutive
                # full timeouts (the first of which was already retried)
                # means the EEPROM bus is hung from that region onward.
                # (b) The cumulative wall time of every UNSUCCESSFUL read
                # bounds all the other sick patterns: reads that crawl for
                # seconds and then fail with an ordinary ethtool error never
                # hit the timeout status at all, and hung ports interleaved
                # with healthy ones never form a streak. Instant benign
                # errors (DAC/copper ports) add only milliseconds, so healthy
                # devices never approach the limit. Observed in production:
                # one sick switch burned the whole optical budget every run
                # and set the fabric-wide collection wall, and the budget
                # always died inside the sick region, so the tail was never
                # visited anyway. Aborting the section early therefore costs
                # no coverage; unvisited ports keep the same explicit
                # partial-coverage marker a budget exhaustion produces.
                # Module EEPROM is readable whether or not the link is up, and
                # skipping down ports made an intact module in a down port
                # indistinguishable from an empty cage: the analyzer reported
                # it as unplugged and asked an operator to replace hardware
                # that was already seated. Link-up ports are still read first
                # so a budget exhaustion costs visibility on idle ports rather
                # than on ports carrying traffic.
                : > "$_nfa_snapshot_dir/optical_up"
                : > "$_nfa_snapshot_dir/optical_rest"
                while IFS= read -r interface; do
                    [ -n "$interface" ] || continue
                    _optical_state=""
                    if [ -e "$_nfa_net_class_root/$interface" ]; then
                        IFS= read -r _optical_state < "$_nfa_net_class_root/$interface/operstate" 2>/dev/null || _optical_state=""
                    fi
                    if [ "$_optical_state" = "up" ]; then
                        echo "$interface" >> "$_nfa_snapshot_dir/optical_up"
                    else
                        echo "$interface" >> "$_nfa_snapshot_dir/optical_rest"
                    fi
                done < "$_nfa_snapshot_dir/interfaces"
                cat "$_nfa_snapshot_dir/optical_up" \
                    "$_nfa_snapshot_dir/optical_rest" \
                    > "$_nfa_snapshot_dir/optical_ordered"
                # One sudo for all modules. One for each port was some 200 lines in the log of logins
                # of a switch with 64 ports, in every scan: after three days nobody could see any more
                # who had been there. An account that may use sudo for single commands has one for each.
                {
                    printf "%s=\"%s\"\n" _nfa_snapshot_dir "$_nfa_snapshot_dir" \
                        _nfa_net_class_root "$_nfa_net_class_root" _nfa_root_ends "$_nfa_root_ends" \
                        _optical_deadline "$_optical_deadline" _optical_has_timeout "$_optical_has_timeout" \
                        OPTICAL_PORT_TIMEOUT_SECONDS "$OPTICAL_PORT_TIMEOUT_SECONDS"
                    cat <<\NFA_OPTICAL
                : > "$_nfa_snapshot_dir/optical_begun"
                _optical_ethtool() {    # LIMIT PORT
                    if [ "$(id -u)" = 0 ]; then
                        timeout -k 1s "$1" ethtool -m "$2"
                    elif [ -n "$_nfa_root_ends" ]; then
                        sudo -n timeout -k 1s "$1" ethtool -m "$2"
                    else
                        timeout -k 1s "$1" sudo -n ethtool -m "$2"
                    fi 2>/dev/null
                }
                _optical_consecutive_timeouts=0
                _optical_bytes_twice=0
                _optical_failed_spent=0
                _optical_failed_spent_limit=40
                _optical_abort=false
                while IFS= read -r interface; do
                    [ -n "$interface" ] || continue
                    echo "--- Interface: $interface"
                    if [ ! -e "$_nfa_net_class_root/$interface" ]; then
                        echo "Interface state: unknown"
                        echo "No transceiver data"
                        continue
                    fi
                    IFS= read -r state < "$_nfa_net_class_root/$interface/operstate" 2>/dev/null || state="unknown"
                    echo "Interface state: ${state:-unknown}"
                    # A port that somebody has shut is no fault, and neither is one that has had no link
                    # since the switch started: nobody is at the other end yet
                    if [ "$state" != up ]; then
                        IFS= read -r _optical_flags 2>/dev/null < "$_nfa_net_class_root/$interface/flags" || _optical_flags=1
                        [ $((_optical_flags & 1)) != 0 ] || echo "Interface admin: down"
                        IFS= read -r _optical_ups 2>/dev/null < "$_nfa_net_class_root/$interface/carrier_up_count" || _optical_ups=""
                        [ "$_optical_ups" != 0 ] || echo "Link since boot: never"
                    fi
                    # The cage is the unit of a DOM read: every swp<N>s<M> of
                    # one cage answers from the same module EEPROM. The first
                    # sibling to be read files the outcome under the cage and
                    # the others replay it at their own turn, wherever they
                    # sit in the sweep (link-up ports are read first). Read
                    # per sibling, one hung module in a 4x or 8x cage was four
                    # consecutive timeouts on its own and aborted the section
                    # for the whole device.
                    _optical_cage_file=""
                    _optical_cage_result=""
                    case "$interface" in
                        swp[0-9]*s[0-9]*)
                            _optical_cage_file="$_nfa_snapshot_dir/optical-cage-${interface%s[0-9]*}"
                            if [ -e "$_optical_cage_file.status" ]; then
                                IFS= read -r _optical_cage_result < "$_optical_cage_file.status" 2>/dev/null || _optical_cage_result=""
                            fi
                            ;;
                    esac
                    # A link-down port is read only when it has a backing
                    # device. A filed cage outcome needs no read, so it also
                    # opens the gate: a link-down sibling without that device
                    # link must not print "No transceiver data" for a module
                    # its link-up sibling has just read or seen time out.
                    _optical_gate=closed
                    if [ "$state" = "up" ] || [ -e "$_nfa_net_class_root/$interface/device" ]; then
                        _optical_gate=open
                    elif [ -n "$_optical_cage_result" ]; then
                        _optical_gate=open
                    fi
                    if [ "$_optical_gate" = "open" ]; then
                        if [ "$_optical_has_timeout" = "true" ]; then
                            _optical_remaining=$((_optical_deadline - $(date +%s)))
                            if [ -n "$_optical_cage_result" ]; then
                                # No module access: a replay needs no budget
                                # and adds nothing to the timeout streak or
                                # to the failed-read time, so a cage counts
                                # once in both guards.
                                if [ "$_optical_cage_result" = "timeout" ]; then
                                    echo "__NFA_COLLECTION_ERROR__:OPTICAL_TIMEOUT:${interface}"
                                fi
                                ethtool_output=$(cat "$_optical_cage_file.output" 2>/dev/null)
                            elif [ "$_optical_abort" = "true" ] || [ "$_optical_remaining" -le 0 ]; then
                                # A current report must never silently omit
                                # the unvisited tail.  Keep every unvisited
                                # port as explicit partial optical coverage,
                                # whether the budget ran out or the section
                                # was abandoned as device-wide DOM hang.
                                echo "__NFA_COLLECTION_ERROR__:OPTICAL_BUDGET:${interface}"
                                ethtool_output=""
                            else
                                _optical_limit=$OPTICAL_PORT_TIMEOUT_SECONDS
                                if [ "$_optical_remaining" -lt "$_optical_limit" ]; then
                                    _optical_limit=$_optical_remaining
                                fi
                                _optical_read_started=$(date +%s)
                                _optical_bytes=""
                                for _optical_ask in first second; do
                                    ethtool_output=$(_optical_ethtool "${_optical_limit}s" "$interface")
                                    _optical_status=$?
                                    # Cumulus Linux 5.16 now and then prints the
                                    # bytes of a module instead of its fields
                                    # (known issue 4895525): ask once more. Where
                                    # four modules did it twice they always do,
                                    # and the budget is not for asking all again.
                                    case "$_optical_ask$_optical_bytes_twice $ethtool_output" in
                                        "first"[0-3]" Offset"*0x0000:*) _optical_bytes=$ethtool_output ;;
                                        *) if [ "$_optical_ask" = "second" ] ||
                                       [ -z "$_optical_cage_file" ] ||
                                       [ -n "$ethtool_output" ] ||
                                       [ "$_optical_status" -eq 0 ] ||
                                       [ "$_optical_status" -eq 124 ] ||
                                       [ "$_optical_status" -eq 137 ]; then
                                        break
                                    fi ;;
                                    esac
                                    # The answer of this one read is filed for
                                    # every sibling of the cage. An instant
                                    # error without data is what an empty cage
                                    # returns, but also what a transient EEPROM
                                    # access error looks like; while each
                                    # sibling read for itself, the next one
                                    # simply got the dump. Ask once more before
                                    # the whole cage is filed as holding no
                                    # transceiver: a link-down sibling without
                                    # data reads as an unplugged module. A read
                                    # that crawled before it failed is not
                                    # repeated, so a cage still counts once in
                                    # the failed-read time.
                                    _optical_now=$(date +%s)
                                    [ $((_optical_now - _optical_read_started)) -le 1 ] || break
                                    _optical_remaining=$((_optical_deadline - _optical_now))
                                    if [ "$_optical_remaining" -lt "$_optical_limit" ]; then
                                        _optical_limit=$_optical_remaining
                                    fi
                                    [ "$_optical_limit" -gt 0 ] || break
                                done
                                if [ "$_optical_status" -eq 124 ] || \
                                   [ "$_optical_status" -eq 137 ]; then
                                    # CMIS/EEPROM access can transiently collide
                                    # even while the link stays up. Retry once,
                                    # but never exceed the per-switch budget.
                                    # Only the first timeout of a streak is
                                    # retried: repeating the read against an
                                    # already-hanging DOM bus only burns budget.
                                    ethtool_output=""
                                    _optical_remaining=$((_optical_deadline - $(date +%s)))
                                    if [ "$_optical_remaining" -gt 1 ] &&
                                       [ "$_optical_consecutive_timeouts" -eq 0 ]; then
                                        sleep 1
                                        _optical_remaining=$((_optical_deadline - $(date +%s)))
                                        _optical_retry_limit=$OPTICAL_PORT_TIMEOUT_SECONDS
                                        if [ "$_optical_remaining" -lt "$_optical_retry_limit" ]; then
                                            _optical_retry_limit=$_optical_remaining
                                        fi
                                        if [ "$_optical_retry_limit" -gt 0 ]; then
                                            ethtool_output=$(_optical_ethtool "${_optical_retry_limit}s" "$interface")
                                            _optical_status=$?
                                        fi
                                    fi
                                    if [ "$_optical_status" -ne 0 ] && [ -z "$_optical_bytes" ]; then
                                        echo "__NFA_COLLECTION_ERROR__:OPTICAL_TIMEOUT:${interface}"
                                        _optical_cage_result=timeout
                                    fi
                                fi
                                # Bytes prove a module. When it gives no answer
                                # after them, they stand: a link-down port
                                # without data reads as an unplugged module.
                                [ -n "$ethtool_output" ] || ethtool_output=$_optical_bytes
                                case "$_optical_bytes" in
                                    "") ;;
                                    "$ethtool_output") _optical_bytes_twice=$((_optical_bytes_twice + 1)) ;;
                                esac
                                if [ "$_optical_status" -eq 0 ] && [ -n "$ethtool_output" ]; then
                                    _optical_consecutive_timeouts=0
                                else
                                    _optical_failed_spent=$((_optical_failed_spent + $(date +%s) - _optical_read_started))
                                    if [ "$_optical_status" -eq 124 ] || \
                                       [ "$_optical_status" -eq 137 ]; then
                                        _optical_consecutive_timeouts=$((_optical_consecutive_timeouts + 1))
                                    fi
                                    if [ "$_optical_consecutive_timeouts" -ge 4 ] ||
                                       [ "$_optical_failed_spent" -ge "$_optical_failed_spent_limit" ]; then
                                        _optical_abort=true
                                    fi
                                fi
                                if [ -n "$_optical_cage_file" ] &&
                                   [ "$_optical_cage_result" = "timeout" ] &&
                                   [ "$_optical_limit" -lt "$OPTICAL_PORT_TIMEOUT_SECONDS" ]; then
                                    # The remaining budget cut the read short:
                                    # the module never had its full per-port
                                    # time, so the timeout says nothing about
                                    # it. Nothing is filed; the budget is
                                    # spent, and the siblings are reported as
                                    # unvisited by the branch above.
                                    :
                                elif [ -n "$_optical_cage_file" ]; then
                                    # File what this sibling is about to
                                    # print: the dump (empty stands for no
                                    # transceiver data) and whether the read
                                    # timed out. The status is written last so
                                    # a failed write leaves the cage unread.
                                    printf "%s\n" "$ethtool_output" > "$_optical_cage_file.output" &&
                                        echo "${_optical_cage_result:-read}" > "$_optical_cage_file.status"
                                fi
                            fi
                        else
                            # Never run DOM reads without a deadline.  Keep the
                            # port visible as an optical-local coverage gap so
                            # unrelated sections from this SSH generation can
                            # still be published safely.
                            echo "__NFA_COLLECTION_ERROR__:OPTICAL_TOOL_UNAVAILABLE:${interface}"
                            ethtool_output=""
                        fi
                        if [ -n "$ethtool_output" ]; then
                            echo "$ethtool_output"
                        else
                            echo "No transceiver data"
                        fi
                    else
                        echo "No transceiver data"
                    fi
                done < "$_nfa_snapshot_dir/optical_ordered"
NFA_OPTICAL
                } > "$_nfa_snapshot_dir/optical.sh"
                if [ -s "$_nfa_snapshot_dir/optical.sh" ]; then
                    [ "$_optical_has_timeout" = false ] || sudo sh "$_nfa_snapshot_dir/optical.sh" 2>/dev/null
                    [ -e "$_nfa_snapshot_dir/optical_begun" ] || sh "$_nfa_snapshot_dir/optical.sh"
                else
                    echo "__NFA_COLLECTION_ERROR__:OPTICAL_LINK_INVENTORY"
                fi
            fi
        fi
        fi
        echo "===OPTICAL_DATA_END==="
        _nfa_timing_end OPTICAL_DATA

        # =====================================================================
        # SECTION 5: BER/Interface Statistics
        # =====================================================================
        echo "===BER_DATA_START==="
        if _nfa_scope_selected ber; then
        if ! cat /proc/net/dev 2>/dev/null; then
            echo "__NFA_COLLECTION_ERROR__:INTERFACE_COUNTERS"
        fi
        fi
        echo "===BER_DATA_END==="
        _nfa_timing_end BER_DATA

        # =====================================================================
        # SECTION 6: L1-Show (if available)
        # =====================================================================
        echo "===L1_DATA_START==="
        if _nfa_scope_selected ber; then
        if [ "$SKIP_L1" = "true" ]; then
            echo "l1-show skipped"
        elif command -v l1-show >/dev/null 2>&1; then
            _nfa_run_bounded sudo l1-show all -p 2>/dev/null || echo "l1-show failed"
        else
            echo "l1-show not available"
        fi
        fi
        echo "===L1_DATA_END==="
        _nfa_timing_end L1_DATA

        # =====================================================================
        # SECTION 7: PFC/ECN QoS Counters
        # =====================================================================
        echo "===PFC_ECN_DATA_START==="
        if _nfa_scope_selected pfc-ecn; then
        if [ "$SKIP_PFC_ECN" != "true" ] && [ -n "$_nfa_no_optics" ]; then
            echo "__NFA_PFC_ECN_NOT_READ__:${_nfa_no_optics}"
        elif [ "$SKIP_PFC_ECN" != "true" ]; then
        _pfc_ecn_collection_utc=$(date -u "+%Y-%m-%dT%H:%M:%SZ" 2>/dev/null || true)
        echo "__NFA_PFC_ECN_COLLECTION_UTC__:${_pfc_ecn_collection_utc:-UNKNOWN}"
        _pfc_ecn_inventory=$(cat "$_nfa_snapshot_dir/pfc-interfaces")
        _pfc_ecn_port_count=0
        for _pfc_ecn_port in $_pfc_ecn_inventory; do
            _pfc_ecn_port_count=$((_pfc_ecn_port_count + 1))
        done
        if [ "$_pfc_ecn_port_count" -gt 0 ]; then
            echo "__NFA_PFC_ECN_INVENTORY_STATUS__:OK:${_pfc_ecn_port_count}"
        else
            echo "__NFA_PFC_ECN_INVENTORY_STATUS__:EMPTY:0"
        fi
        # NVUE does not expose one portable bulk QoS-counter schema across the
        # supported releases.  Use a small bounded worker batch instead, then
        # emit the completed files in inventory order.  This keeps the parser
        # contract byte-compatible and avoids unbounded pressure on nvued.
        _pfc_ecn_deadline=$(($(date +%s) + PFC_ECN_COLLECTION_BUDGET_SECONDS))
        _pfc_ecn_has_nv=true
        _pfc_ecn_has_timeout=true
        command -v nv >/dev/null 2>&1 || _pfc_ecn_has_nv=false
        command -v timeout >/dev/null 2>&1 || _pfc_ecn_has_timeout=false
        _pfc_ecn_collect_port() {
            _pfc_worker_port=$1
            _pfc_worker_output="$_nfa_snapshot_dir/pfc-${_pfc_worker_port}.output"
            _pfc_worker_status_file="$_nfa_snapshot_dir/pfc-${_pfc_worker_port}.status"
            if [ "$_pfc_ecn_has_nv" != "true" ]; then
                _pfc_worker_text="nv command is not available"
                _pfc_worker_status=127
            elif [ "$_pfc_ecn_has_timeout" != "true" ]; then
                _pfc_worker_text="timeout command is not available; QoS read skipped"
                _pfc_worker_status=125
            else
                _pfc_worker_remaining=$((_pfc_ecn_deadline - $(date +%s)))
                if [ "$_pfc_worker_remaining" -le 0 ]; then
                    _pfc_worker_text="PFC/ECN collection budget exhausted"
                    _pfc_worker_status=124
                else
                    _pfc_worker_limit=$PFC_ECN_PORT_TIMEOUT_SECONDS
                    if [ "$_pfc_worker_remaining" -lt "$_pfc_worker_limit" ]; then
                        _pfc_worker_limit=$_pfc_worker_remaining
                    fi
                    _pfc_worker_text=$(timeout -k 1s "${_pfc_worker_limit}s" \
                        nv show interface "$_pfc_worker_port" counters qos -o json 2>&1)
                    _pfc_worker_status=$?
                fi
            fi
            printf "%s\n" "$_pfc_worker_text" > "$_pfc_worker_output"
            printf "%s\n" "$_pfc_worker_status" > "$_pfc_worker_status_file"
        }

        _pfc_ecn_batch_pids=""
        _pfc_ecn_batch_count=0
        for _pfc_ecn_port in $_pfc_ecn_inventory; do
            _pfc_ecn_collect_port "$_pfc_ecn_port" &
            _pfc_ecn_batch_pids="${_pfc_ecn_batch_pids} $!"
            _pfc_ecn_batch_count=$((_pfc_ecn_batch_count + 1))
            if [ "$_pfc_ecn_batch_count" -ge "$PFC_ECN_MAX_PARALLEL" ]; then
                for _pfc_ecn_pid in $_pfc_ecn_batch_pids; do
                    wait "$_pfc_ecn_pid"
                done
                _pfc_ecn_batch_pids=""
                _pfc_ecn_batch_count=0
            fi
        done
        for _pfc_ecn_pid in $_pfc_ecn_batch_pids; do
            wait "$_pfc_ecn_pid"
        done

        for _pfc_ecn_port in $_pfc_ecn_inventory; do
            echo "__NFA_PFC_ECN_PORT_START__:${_pfc_ecn_port}"
            IFS= read -r _pfc_ecn_status \
                < "$_nfa_snapshot_dir/pfc-${_pfc_ecn_port}.status" || _pfc_ecn_status=125
            if [ "$_pfc_ecn_status" -eq 0 ]; then
                echo "__NFA_PFC_ECN_PORT_STATUS__:${_pfc_ecn_port}:OK:0"
            else
                echo "__NFA_PFC_ECN_PORT_STATUS__:${_pfc_ecn_port}:ERROR:${_pfc_ecn_status}"
            fi
            cat "$_nfa_snapshot_dir/pfc-${_pfc_ecn_port}.output"
            echo "__NFA_PFC_ECN_PORT_END__:${_pfc_ecn_port}"
        done
        unset -f _pfc_ecn_collect_port 2>/dev/null || true
        unset _pfc_ecn_collection_utc _pfc_ecn_inventory \
            _pfc_ecn_port_count _pfc_ecn_port _pfc_ecn_status \
            _pfc_ecn_deadline _pfc_ecn_has_nv _pfc_ecn_has_timeout
        unset _pfc_ecn_batch_pids _pfc_ecn_batch_count _pfc_ecn_pid
        fi
        fi
        echo "===PFC_ECN_DATA_END==="
        _nfa_timing_end PFC_ECN_DATA

        # =====================================================================
        # SECTION 8: Hardware Health (with fallback)
        # =====================================================================
        echo "===HARDWARE_DATA_START==="
        if _nfa_scope_selected hardware; then
        # A virtualised switch has no ASIC die, no PSU rails and no CPU thermal
        # diode. Publish the platform class so the analyzer can tell "absent by
        # design" from "this sensor failed" instead of grading the whole sample
        # unknown. systemd-detect-virt prints "none" on physical hardware.
        _platform_virt=""
        if command -v systemd-detect-virt >/dev/null 2>&1; then
            _platform_virt=$(systemd-detect-virt 2>/dev/null || true)
        fi
        [ -n "$_platform_virt" ] || _platform_virt="unknown"
        echo "PLATFORM_VIRT: $_platform_virt"
        # Keep PSU presence/state and redundancy separate from power efficiency.
        # Bound NVUE like every other device command; failed/empty reads must
        # never be published as a healthy power subsystem.
        echo "__NFA_PLATFORM_ENVIRONMENT_START__"
        if command -v nv >/dev/null 2>&1; then
            _environment_output=$(_nfa_run_bounded nv show platform environment 2>/dev/null)
            _environment_status=$?
            if [ "$_environment_status" -eq 0 ] && [ -n "$_environment_output" ]; then
                echo "__NFA_HARDWARE_SOURCE_STATUS__:PLATFORM_ENVIRONMENT:OK"
            else
                echo "__NFA_HARDWARE_SOURCE_STATUS__:PLATFORM_ENVIRONMENT:ERROR"
            fi
            printf "%s\n" "$_environment_output"
        else
            echo "__NFA_HARDWARE_SOURCE_STATUS__:PLATFORM_ENVIRONMENT:UNAVAILABLE"
        fi
        echo "__NFA_PLATFORM_ENVIRONMENT_END__"
        echo "__NFA_PLATFORM_FANS_START__"
        if command -v nv >/dev/null 2>&1; then
            _fan_output=$(_nfa_run_bounded nv show platform environment fan 2>/dev/null)
            _fan_status=$?
            if [ "$_fan_status" -eq 0 ] && [ -n "$_fan_output" ]; then
                echo "__NFA_HARDWARE_SOURCE_STATUS__:PLATFORM_FANS:OK"
            else
                echo "__NFA_HARDWARE_SOURCE_STATUS__:PLATFORM_FANS:ERROR"
            fi
            printf "%s\n" "$_fan_output"
        else
            echo "__NFA_HARDWARE_SOURCE_STATUS__:PLATFORM_FANS:UNAVAILABLE"
        fi
        echo "__NFA_PLATFORM_FANS_END__"
        # What the switch says of its own health, and why: Cumulus Linux 5.10 and
        # later. Not when nvued gave no answer a moment ago.
        case "$_nfa_release" in
            5.1[0-9]*|5.[2-9][0-9]*|[6-9].*)
                if [ "${_environment_status:-1}" -eq 0 ]; then
                    echo "===SYSTEM_HEALTH_START==="
                    _nfa_run_bounded nv show system health -o json 2>/dev/null
                    echo "===SYSTEM_HEALTH_END==="
                fi ;;
        esac
        echo "HARDWARE_HEALTH:"
        if command -v sensors >/dev/null 2>&1; then
            _hardware_output=$(_nfa_run_bounded sensors 2>/dev/null)
            _hardware_status=$?
            if [ "$_hardware_status" -eq 0 ]; then
                echo "__NFA_HARDWARE_SOURCE_STATUS__:SENSORS:OK"
                printf "%s\n" "$_hardware_output"
            else
                echo "__NFA_HARDWARE_SOURCE_STATUS__:SENSORS:ERROR"
                echo "No sensors available"
            fi
        else
            echo "__NFA_HARDWARE_SOURCE_STATUS__:SENSORS:UNAVAILABLE"
            echo "No sensors available"
        fi
        echo "HW_MGMT_THERMAL:"
        asic_raw=""
        for asic_file in /var/run/hw-management/thermal/asic /run/hw-management/thermal/asic /var/run/hw-management/thermal/asic1 /run/hw-management/thermal/asic1; do
            if [ -e "$asic_file" ]; then
                asic_raw=$(_nfa_run_bounded sudo -n cat "$asic_file" 2>/dev/null || _nfa_run_bounded cat "$asic_file" 2>/dev/null || echo "")
                if [ -n "$asic_raw" ]; then
                    break
                fi
            fi
        done
        # A dead sensor reads 0 or returns something non-numeric. Publishing
        # that as "0.0" graded the hottest component in the box EXCELLENT; the
        # thermal-zone fallback below already rejects it, so accept only a
        # positive reading here too, and fall through when there is none.
        case "$asic_raw" in
            *[!0-9]*) asic_raw="" ;;
        esac
        if [ -n "$asic_raw" ] && [ "$asic_raw" -gt 0 ]; then
            awk "BEGIN{printf \"HW_MGMT_ASIC: %.1f\n\", $asic_raw/1000}"
        else
            # Fallback: Try alternative ASIC temperature sources
            echo "ASIC_FALLBACK_DEBUG:"
            # mlxsw registers one thermal zone per module, so on a wedged
            # sensor bus an unbounded sweep of bounded reads could still
            # outlast the SSH umbrella; both sweeps share a two-bound
            # deadline instead (generous for the healthy path).
            _thermal_sweep_deadline=$(( $(date +%s) + 2 * MONITOR_COMMAND_TIMEOUT_SECONDS ))
            # Check thermal zones
            for zone in /sys/class/thermal/thermal_zone*/type; do
                [ "$(date +%s)" -lt "$_thermal_sweep_deadline" ] || break
                if [ -r "$zone" ]; then
                    zone_type=$(_nfa_run_bounded cat "$zone" 2>/dev/null)
                    if echo "$zone_type" | grep -qi "asic\|switch\|mlxsw"; then
                        zone_dir=$(dirname "$zone")
                        temp_file="$zone_dir/temp"
                        if [ -r "$temp_file" ]; then
                            temp_raw=$(_nfa_run_bounded cat "$temp_file" 2>/dev/null)
                            if [ -n "$temp_raw" ] && [ "$temp_raw" -gt 0 ]; then
                                awk "BEGIN{printf \"THERMAL_ZONE_ASIC: %.1f\n\", $temp_raw/1000}"
                                break
                            fi
                        fi
                    fi
                fi
            done
            # Check hwmon for ASIC
            for hwmon in /sys/class/hwmon/hwmon*/temp*_label; do
                [ "$(date +%s)" -lt "$_thermal_sweep_deadline" ] || break
                if [ -r "$hwmon" ]; then
                    label=$(_nfa_run_bounded cat "$hwmon" 2>/dev/null)
                    if echo "$label" | grep -qi "asic\|switch"; then
                        temp_file=$(echo "$hwmon" | sed "s/_label$/_input/")
                        if [ -r "$temp_file" ]; then
                            temp_raw=$(_nfa_run_bounded cat "$temp_file" 2>/dev/null)
                            if [ -n "$temp_raw" ] && [ "$temp_raw" -gt 0 ]; then
                                awk "BEGIN{printf \"HWMON_ASIC: %.1f\n\", $temp_raw/1000}"
                                break
                            fi
                        fi
                    fi
                fi
            done
        fi
        cpu_raw=""
        for cpu_file in /var/run/hw-management/thermal/cpu_pack /run/hw-management/thermal/cpu_pack; do
            if [ -e "$cpu_file" ]; then
                cpu_raw=$(_nfa_run_bounded sudo -n cat "$cpu_file" 2>/dev/null || _nfa_run_bounded cat "$cpu_file" 2>/dev/null || echo "")
                if [ -n "$cpu_raw" ]; then
                    break
                fi
            fi
        done
        case "$cpu_raw" in
            *[!0-9]*) cpu_raw="" ;;
        esac
        if [ -n "$cpu_raw" ] && [ "$cpu_raw" -gt 0 ]; then
            awk "BEGIN{printf \"HW_MGMT_CPU: %.1f\n\", $cpu_raw/1000}"
        fi
        echo "MEMORY_INFO:"
        _hardware_output=$(free -h 2>/dev/null)
        _hardware_status=$?
        if [ "$_hardware_status" -eq 0 ]; then
            echo "__NFA_HARDWARE_SOURCE_STATUS__:MEMORY:OK"
            printf "%s\n" "$_hardware_output"
            # Exact figures for the usage percentage: free -h rounds to whole
            # GiB from 10 GiB up, a step of several points on a 16 GiB switch.
            awk "/^MemTotal:/ {t=\$2} /^MemAvailable:/ {a=\$2} END {if (t > 0 && a != \"\") printf \"MEM_KB: %d %d\n\", t, a}" /proc/meminfo 2>/dev/null
        else
            echo "__NFA_HARDWARE_SOURCE_STATUS__:MEMORY:ERROR"
            echo "No memory info"
        fi
        echo "CPU_INFO:"
        _hardware_output=$(cat /proc/loadavg 2>/dev/null)
        _hardware_status=$?
        if [ "$_hardware_status" -eq 0 ]; then
            echo "__NFA_HARDWARE_SOURCE_STATUS__:CPU_LOAD:OK"
            printf "%s\n" "$_hardware_output"
        else
            echo "__NFA_HARDWARE_SOURCE_STATUS__:CPU_LOAD:ERROR"
            echo "No CPU info"
        fi
        echo "CPU_CORES: $(nproc 2>/dev/null || grep -c ^processor /proc/cpuinfo 2>/dev/null || echo 0)"
        # The file systems a switch writes to (/run is memory, and no service starts
        # when it is full), and who sets its clock. The kernel
        # calls a clock synchronized for nine hours after the time service has
        # stopped, so the service is looked for as well, with its age in seconds.
        _nfa_run_bounded env LC_ALL=C df -Pk / /var /run 2>/dev/null |
            awk "NR > 1 && !seen[\$6]++ {print \"DISK_USE: \" \$6, \$5 + 0}"
        # Space is one limit of a disk, the number of its files another: when that is reached no log is
        # written and no configuration saved, and df says that there is room. btrfs has no such number.
        _nfa_run_bounded env LC_ALL=C df -Pi / /var /run 2>/dev/null |
            awk "NR > 1 && \$5 ~ /^[0-9]+%\$/ && !seen[\$6]++ {print \"DISK_FILES: \" \$6, \$5 + 0}"
        # The kernel makes a disk with errors read-only, and the switch goes on forwarding with what it has
        # in memory. One that /etc/fstab wants so has no errors.
        { cat /etc/fstab 2>/dev/null; echo "--- mounted"; _nfa_run_bounded findmnt -rn -t ext2,ext3,ext4,btrfs,xfs,f2fs,vfat -o TARGET,OPTIONS 2>/dev/null; } |
            awk "/^--- mounted/ {mounted = 1; next}
                !mounted {if (\$4 ~ /(^|,)ro(,|\$)/) meant[\$2] = 1; next}
                !meant[\$1] && !seen[\$1]++ {print \"DISK_MOUNT: \" \$1, ((\",\" \$2 \",\") ~ /,ro,/ ? \"ro\" : \"rw\")}"
        _clock_synced=$(_nfa_run_bounded timedatectl show -p NTPSynchronized --value 2>/dev/null)
        _clock_service=$(ps -eo comm=,etimes= 2>/dev/null | awk "
            \$1 ~ /^(ntpd|chronyd|systemd-timesyn|ptp4l|phc2sys)\$/ && !name {name = \$1; age = \$2}
            END {print name ? name \" \" age : NR ? \"none\" : \"unknown\"}")
        echo "CLOCK: ${_clock_synced:-unknown} $_clock_service"
        [ -z "$_clock_ahead" ] || echo "CLOCK_AHEAD: $_clock_ahead"
        # System watchdog sub-section (reboot + service-restart detection).
        # It lives INSIDE the HARDWARE_DATA markers because
        # collection_bundle.py validates a fixed top-level section layout;
        # generate_hardware_html.py splits it back out.  The failure markers
        # are deliberately NOT __NFA_COLLECTION_ERROR__ lines: that prefix
        # outside the per-section allowlist would fail the whole bundle,
        # while a watchdog-only failure must stay a watchdog-feature gap.
        echo "===SYS_WATCHDOG_START==="
        _watchdog_output=$(_nfa_run_bounded cat /proc/uptime 2>/dev/null)
        _watchdog_status=$?
        if [ "$_watchdog_status" -eq 0 ] && [ -n "$_watchdog_output" ]; then
            echo "UPTIME_SECONDS:${_watchdog_output%% *}"
        else
            echo "__NFA_SYS_WATCHDOG_ERROR__:UPTIME"
        fi
        # clagd starts with every switch of 5.0 to 5.7 and ends again without an
        # MLAG peer, and later releases start it without enabling it
        echo "CLAGD_PEERS: $(cat /etc/network/interfaces /etc/network/interfaces.d/* 2>/dev/null | grep -c "^[[:space:]]*clagd-peer-ip[[:space:]]")"
        # The DHCP relays by the links that start them: a unit that is not there would be a line in the log of the switch
        _relays=$(cd /etc/systemd/system/multi-user.target.wants 2>/dev/null && ls -d dhcrelay*.service 2>/dev/null)
        _watchdog_output=$(_nfa_run_bounded systemctl show frr switchd nvued clagd lldpd neighmgrd rsyslog $_relays -p Id,NRestarts,ActiveState,UnitFileState,ConditionResult,ExecMainStatus 2>/dev/null)
        _watchdog_status=$?
        if [ "$_watchdog_status" -eq 0 ] && [ -n "$_watchdog_output" ]; then
            echo "SERVICE_RESTARTS:"
            printf "%s\n" "$_watchdog_output"
        else
            echo "__NFA_SYS_WATCHDOG_ERROR__:SERVICES"
        fi
        # A daemon that hangs is "active" for systemd. For nvued both questions above have waited in vain
        case "${_environment_status:-0} ${_fan_status:-0}" in "124 124"|"124 137"|"137 124"|"137 137") echo "NO_ANSWER: nvued" ;; esac
        sudo -n timeout -k 2 5 lldpcli show chassis >/dev/null 2>&1
        case $? in 124|137) echo "NO_ANSWER: lldpd" ;; esac
        echo "===SYS_WATCHDOG_END==="
        fi
        echo "===HARDWARE_DATA_END==="
        _nfa_timing_end HARDWARE_DATA

        # =====================================================================
        # SECTION 9: System Logs (comprehensive)
        # =====================================================================
        echo "===LOG_DATA_START==="
        if _nfa_scope_selected logs; then
        echo "=== COMPREHENSIVE SYSTEM LOGS ==="
        # The device clock with its UTC offset: the journal lines below carry
        # neither a year nor a timezone, so their age is read against it.
        printf "__NFA_LOG_CLOCK__:%s\n" "$(date +%Y-%m-%dT%H:%M:%S%z)"
        _nfa_log_status() {
            printf "__NFA_LOG_SOURCE_STATUS__:%s:%s\n" "$1" "$2"
        }
        # Two readers of the port counters at once make the switch SDK write
        # two lines at error priority. l1-show above draws about 24 a switch,
        # a telemetry agent on the switch far more: on 572 switches they were
        # 42,580 of the 46,145 lines collected, and BGP sessions that had
        # dropped an hour before were no longer among the newest lines. A
        # wider read did not reach past them either: 364 switches had written
        # more than 2000 in three hours. So the journal is read newest first,
        # these lines are counted and passed over, and the first lines that
        # are not such lines are the ones kept, however many came between.
        _nfa_log_noise="BULK_COUNTER: .*(Parallel port counter sessions cannot have any port overlap|failed to select port session [(]Resource is in use[)])"
        _nfa_log_read=200000
        # All overlapping journal samples end at the same device time.
        # A burst between reads belongs to the next collection.
        _nfa_log_until="@$(date +%s)"
        # The other sections asked the journal for a window and a number of
        # lines. The systemd of these switches answers that with the first
        # lines of the window, not the last: on a switch that wrote a BGP
        # line a second, all 200 lines of the routing section were two hours
        # old. Every section is read newest first now, and what a section
        # leaves out is passed over before its lines are counted, so the
        # trail this collection leaves (sudo, nv show) cannot fill it. When two
        # logins reach a switch at the same moment, one of them warns that the
        # login record is locked, waits a second and goes on: on a healthy
        # fabric these lines were all the warnings there were.
        _nfa_log_trail="(journalctl|monitor[.]sh|-- No entries --| sudo([[][0-9]+[]])?: |pam_lastlog[(]sshd:session[)]: file /var/log/lastlog is locked)"
        # A virtual switch has no VPD to read, and nvued writes an error for
        # every "nv show platform environment" of this collection: 165 lines
        # on 55 such switches, which the AI report named as their main
        # warning. On real hardware the same line is a fault and stays. Nor has
        # it What Just Happened, and nvued looks for that whenever somebody
        # reads the state of the system.
        _nfa_log_own=""
        case "$(systemd-detect-virt 2>/dev/null)" in
            ""|none) ;;
            *) _nfa_log_own="nvued([[][0-9]+[]])?: .*(Failed to read VPD data|run_nv_wjh_cli[(]getchannels[)])" ;;
        esac
        # A line that comes again and again fills a section as well. On 60
        # switches a proxy that had run out of connections wrote two lines
        # every four seconds: the 60 lines of their warning section were the
        # last two minutes of it. A BGP session that failed to come up once a
        # second left 200 lines of one attempt after another, and every NVUE
        # apply about 35 lines. A section keeps the newest three of the lines
        # that are alike and counts the others.
        _nfa_log_alike=3
        # One line can be a page of its own. A daemon wrote the whole reply
        # of a failed request into the journal, up to 38,235 characters of
        # it: 423 such lines were three quarters of all that 572 switches
        # sent, and the report of that collection was 16 MB. A line is kept
        # up to this many characters and says how many more it had; lines
        # that are alike that far are alike.
        _nfa_log_long=1000
        # Before 5.9 Cumulus has the tools of Debian 10. Its journalctl knows no
        # --grep and exits 1, as it does when nothing matched, and its dmesg no
        # --since. What they cannot choose is chosen behind them. Without
        # --until, --reverse --lines=N gives what is older than the newest N.
        _nfa_journal_greps=true
        if journalctl --version 2>/dev/null | grep -q -- "-PCRE2"; then _nfa_journal_greps=false; fi
        # stdin: journal lines, newest first. Prints, oldest first, the newest
        # $1 lines that are not such lines, match $3 when it is given and do
        # not match $4 when it is given; with a second argument also the count
        # of the port-counter lines it passed over. Lines are alike when they
        # differ only in their numbers; an interface name and an address are
        # no numbers, the time of day is. After the newest line of those that
        # are alike comes how many more of them the window held. What a line
        # has beyond $_nfa_log_long characters is cut off after it was chosen.
        # The further lines of an entry (a traceback; they start with blanks),
        # the header that journalctl had before Cumulus 5.9 and the start of
        # the switch are no lines of their own: in the section of the errors,
        # which shows every line, each of them was an error.
        _nfa_log_newest() {
            awk -v keep="$1" -v count="$2" -v noise="$_nfa_log_noise" -v own="$_nfa_log_own" -v want="$3" -v skip="$4" -v long="$_nfa_log_long" -v alike="$_nfa_log_alike" '\''
                function kind(s,   out, part, token) {
                    out = ""
                    while (match(s, /(swp|eth|bond|vlan|vni|vxlan)[0-9]+(s[0-9]+)?([.][0-9]+)?|[0-9]+[.][0-9]+[.][0-9]+[.][0-9]+|[0-9A-Fa-f.]*:[0-9A-Fa-f.]*:[0-9A-Fa-f:.]*/)) {
                        part = substr(s, 1, RSTART - 1)
                        token = substr(s, RSTART, RLENGTH)
                        s = substr(s, RSTART + RLENGTH)
                        gsub(/[0-9]+/, "#", part)
                        if (token ~ /^[0-9]+:[0-9]+:[0-9.]+$/) token = "#"
                        out = out part token
                    }
                    gsub(/[0-9]+/, "#", s)
                    return out s
                }
                $0 ~ noise { left++; next }
                /^( |-- (Boot|Reboot|Logs begin|Journal begins) )/ { next }
                own != "" && $0 ~ own { next }
                want != "" && $0 !~ want { next }
                skip != "" && $0 ~ skip { next }
                {
                    text = $0
                    if (long + 0 > 0 && length(text) > long + 0) text = substr(text, 1, long + 0)
                    k = kind(text)
                    if (k in seen) {
                        seen[k]++
                        if (held[k] >= alike + 0 || kept >= keep + 0) next
                    } else {
                        if (kept >= keep + 0) next
                        seen[k] = 1
                        newest[k] = kept + 1
                    }
                    held[k]++
                    if (text != $0) text = text " ... [+" (length($0) - long) " more characters]"
                    line[++kept] = text
                    kindof[kept] = k
                }
                END {
                    for (i = kept; i >= 1; i--) {
                        print line[i]
                        k = kindof[i]
                        if (newest[k] == i && seen[k] > held[k]) print "__NFA_LOG_MORE__:" seen[k] - held[k]
                    }
                    if (count != "" && left) print "__NFA_LOG_LEFT_OUT__:PORT_COUNTER_SESSIONS:" left
                }'\''
        }
        # journalctl --grep where it has none: the message alone is matched,
        # not the host or the program, and a pattern without capitals in any case.
        _nfa_journal_find() {
            awk -v want="$1" '\''
                { text = $0; sub(/^[A-Z][a-z][a-z] +[0-9]+ [0-9:]+ [^ ]+ [^ ]+: /, "", text) }
                want !~ /[A-Z]/ { text = tolower(text) }
                text ~ want { print }'\''
        }
        # Runs the journal read given as arguments into _nfa_log_newest and
        # leaves the status of the read, not of the pipe, in _source_status.
        _nfa_log_read_newest() {
            _nfa_log_keep=$1 _nfa_log_count=$2 _nfa_log_want=$3 _nfa_log_skip=$4
            shift 4
            _nfa_log_find=""
            for _nfa_log_argument do
                shift
                case "$_nfa_journal_greps $_nfa_log_argument" in
                    "false --grep="*) _nfa_log_find=${_nfa_log_argument#--grep=} ;;
                    *) set -- "$@" "$_nfa_log_argument" ;;
                esac
            done
            _nfa_log_kept=$( { _nfa_run_bounded "$@" --until="$_nfa_log_until" 2>/dev/null; echo $? > "$_nfa_snapshot_dir/log.status"; } | if [ -n "$_nfa_log_find" ]; then _nfa_journal_find "$_nfa_log_find"; else cat; fi | _nfa_log_newest "$_nfa_log_keep" "$_nfa_log_count" "$_nfa_log_want" "$_nfa_log_skip")
            _source_status=$(cat "$_nfa_snapshot_dir/log.status" 2>/dev/null || echo 1)
        }
        # journalctl exits 1 when --grep matched nothing or the window is
        # empty. A read that ran out of time exits otherwise and stays failed.
        _nfa_log_none_is_ok() {
            if [ "$_source_status" -eq 1 ] && [ -z "$_nfa_log_kept" ]; then _source_status=0; fi
        }

        # The file of a service that is stopped is read, not the journal. rsyslog
        # starts its lines with "2026-12-29T05:00:00"; "Dec 29", which was looked
        # for alone, is the form of an image with another rsyslog.conf. Up to
        # three in the morning yesterday counts: it stopped before midnight.
        _nfa_log_today="$(date "+%b %d|%b %e|%Y-%m-%dT")|$(date -d "3 hours ago" "+%b %d|%b %e|%Y-%m-%dT")"

        # FRR Routing Logs
        echo "FRR_ROUTING_LOGS:"
        if _nfa_run_bounded systemctl is-active --quiet frr 2>/dev/null; then
            _nfa_log_read_newest 200 "" "(ERROR|WARN|CRIT|FAIL|DOWN|BGP|neighbor|peer)" "" sudo journalctl -u frr --since="3 hours ago" --no-pager --reverse --lines="$_nfa_log_read"
            if [ "$_source_status" -eq 0 ]; then
                _nfa_log_status FRR OK
                printf "%s\n" "$_nfa_log_kept" | grep . || echo "No recent FRR routing issues"
            else
                _nfa_log_status FRR ERROR
            fi
        elif [ -f "/var/log/frr/frr.log" ]; then
            _source_output=$(_nfa_run_bounded sudo cat /var/log/frr/frr.log 2>/dev/null)
            _source_status=$?
            if [ "$_source_status" -eq 0 ]; then
                _nfa_log_status FRR OK
                printf "%s\n" "$_source_output" | grep -E "$_nfa_log_today" | tail -30 | grep -Ei "(error|warn|crit|fail|down|bgp)" || echo "No recent FRR routing issues"
            else
                _nfa_log_status FRR ERROR
            fi
        else
            _nfa_log_status FRR UNAVAILABLE
            echo "FRR service/log not available"
        fi

        # Switch daemon logs
        echo "SWITCHD_LOGS:"
        if _nfa_run_bounded systemctl is-active --quiet switchd 2>/dev/null; then
            _nfa_log_read_newest 50 "" "(ERROR|WARN|CRIT|FAIL|EXCEPT|port|link|vlan|Switchd terminating)" "" sudo journalctl -u switchd --since="3 hours ago" --no-pager --reverse --lines="$_nfa_log_read"
            if [ "$_source_status" -eq 0 ]; then
                _nfa_log_status SWITCHD OK
                printf "%s\n" "$_nfa_log_kept" | grep . || echo "No recent switchd issues"
            else
                _nfa_log_status SWITCHD ERROR
            fi
        elif [ -f "/var/log/switchd.log" ]; then
            _source_output=$(_nfa_run_bounded sudo cat /var/log/switchd.log 2>/dev/null)
            _source_status=$?
            if [ "$_source_status" -eq 0 ]; then
                _nfa_log_status SWITCHD OK
                printf "%s\n" "$_source_output" | grep -E "$_nfa_log_today" | tail -30 | grep -Ei "(error|warn|crit|fail|except|switchd terminating)" || echo "No recent switchd issues"
            else
                _nfa_log_status SWITCHD ERROR
            fi
        else
            _nfa_log_status SWITCHD UNAVAILABLE
            echo "Switchd service/log not available"
        fi

        # NVUE configuration logs
        echo "NVUE_CONFIG_LOGS:"
        if _nfa_run_bounded systemctl is-active --quiet nvued 2>/dev/null; then
            _nfa_log_read_newest 50 "" "(ERROR|WARN|FAIL|EXCEPT|config|commit|rollback)" "" sudo journalctl -u nvued --since="3 hours ago" --no-pager --reverse --lines="$_nfa_log_read"
            if [ "$_source_status" -eq 0 ]; then
                _nfa_log_status NVUE OK
                printf "%s\n" "$_nfa_log_kept" | grep . || echo "No recent NVUE config issues"
            else
                _nfa_log_status NVUE ERROR
            fi
        elif [ -f "/var/log/nvued.log" ]; then
            _source_output=$(_nfa_run_bounded sudo cat /var/log/nvued.log 2>/dev/null)
            _source_status=$?
            if [ "$_source_status" -eq 0 ]; then
                _nfa_log_status NVUE OK
                printf "%s\n" "$_source_output" | grep -E "$_nfa_log_today" | grep -Ev "${_nfa_log_own:-^$}" | tail -30 | grep -E "(ERROR|WARN|FAIL|EXCEPT|config|commit|rollback)" || echo "No recent NVUE config issues"
            else
                _nfa_log_status NVUE ERROR
            fi
        else
            _nfa_log_status NVUE UNAVAILABLE
            echo "NVUE log not found"
        fi

        # Spanning Tree Protocol logs. mstpd starts an error with "error, " and
        # files it as information: "error, MSTP_IN_rx_bpdu: br_default:swp5
        # Recvd BPDU on BPDU Guard Port - Port Down".
        _nfa_mstpd_want="(error, |ERROR|WARN|TOPOLOGY|CHANGE|port|state|bridge|suspended)"
        echo "MSTPD_STP_LOGS:"
        if _nfa_run_bounded systemctl is-active --quiet mstpd 2>/dev/null; then
            _nfa_log_read_newest 50 "" "$_nfa_mstpd_want" "" sudo journalctl -u mstpd --since="3 hours ago" --no-pager --reverse --lines="$_nfa_log_read"
            if [ "$_source_status" -eq 0 ]; then
                _nfa_log_status MSTPD OK
                printf "%s\n" "$_nfa_log_kept" | grep . || echo "No recent STP issues"
            else
                _nfa_log_status MSTPD ERROR
            fi
        elif [ -f "/var/log/mstpd" ]; then
            _source_output=$(_nfa_run_bounded sudo cat /var/log/mstpd 2>/dev/null)
            _source_status=$?
            if [ "$_source_status" -eq 0 ]; then
                _nfa_log_status MSTPD OK
                printf "%s\n" "$_source_output" | grep -E "$_nfa_log_today" | tail -30 | grep -E "$_nfa_mstpd_want" || echo "No recent STP issues"
            else
                _nfa_log_status MSTPD ERROR
            fi
        else
            _nfa_log_status MSTPD UNAVAILABLE
            echo "MSTPD log not found"
        fi

        # MLAG coordination logs. clagd writes "The peer switch is no longer
        # active" and "Peer link is down" in small letters, and after them a
        # line for every bond.
        _nfa_clagd_want="(ERROR|WARN|FAIL|[Cc]onflict|[Pp]eer|[Rr]ole|dual connected|bond|backup|primary)"
        echo "CLAGD_MLAG_LOGS:"
        if _nfa_run_bounded systemctl is-active --quiet clagd 2>/dev/null; then
            _nfa_log_read_newest 200 "" "$_nfa_clagd_want" "" sudo journalctl -u clagd --since="3 hours ago" --no-pager --reverse --lines="$_nfa_log_read"
            if [ "$_source_status" -eq 0 ]; then
                _nfa_log_status CLAGD OK
                printf "%s\n" "$_nfa_log_kept" | grep . || echo "No recent MLAG issues"
            else
                _nfa_log_status CLAGD ERROR
            fi
        elif [ -f "/var/log/clagd.log" ]; then
            _source_output=$(_nfa_run_bounded sudo cat /var/log/clagd.log 2>/dev/null)
            _source_status=$?
            if [ "$_source_status" -eq 0 ]; then
                _nfa_log_status CLAGD OK
                printf "%s\n" "$_source_output" | grep -E "$_nfa_log_today" | tail -30 | grep -E "$_nfa_clagd_want" || echo "No recent MLAG issues"
            else
                _nfa_log_status CLAGD ERROR
            fi
        else
            _nfa_log_status CLAGD UNAVAILABLE
            echo "CLAG log not found"
        fi

        # Authentication and security logs
        echo "AUTH_SECURITY_LOGS:"
        if _nfa_run_bounded systemctl is-active --quiet systemd-journald 2>/dev/null; then
            # Only the programs that log logins. Across the whole journal the
            # newest matches were daemon errors and the trail of this
            # collection, and a pattern with upper-case letters is matched
            # case-sensitively, so "Failed password" and "Invalid user" never
            # matched at all. Newest first, so the limit that follows the
            # noise filter keeps the latest lines; tac restores the order.
            _nfa_auth_pattern="fail|invalid|denied|unauthorized|incorrect|not in sudoers|not allowed|illegal|maximum authentication"
            if [ "$_nfa_journal_greps" = true ]; then
                _source_output=$(_nfa_run_bounded sudo journalctl --since="3 hours ago" -t sshd -t sudo -t su -t login --grep="$_nfa_auth_pattern" --no-pager --quiet --reverse --lines=300 --until="$_nfa_log_until" 2>/dev/null)
                _source_status=$?
            else
                _source_output=$(_nfa_run_bounded sudo journalctl --since="3 hours ago" -t sshd -t sudo -t su -t login --no-pager --quiet --reverse --lines="$_nfa_log_read" --until="$_nfa_log_until" 2>/dev/null)
                _source_status=$?
                _source_output=$(printf "%s\n" "$_source_output" | _nfa_journal_find "$_nfa_auth_pattern" | head -n 300)
            fi
            # journalctl --grep exits 1 when nothing matched. --quiet keeps
            # the "-- Logs begin at ..." header of older systemd out of the
            # output, where it would be read as a log line.
            if [ -z "$_source_output" ] || [ "$_source_output" = "-- No entries --" ]; then _source_status=0; fi
            if [ "$_source_status" -eq 0 ]; then
                _nfa_log_status AUTH OK
                printf "%s\n" "$_source_output" | grep -v -E "(journalctl|monitor\.sh|-- No entries --|--since|--grep|swp|bond|vlan|carrier|link|vtysh|sudo.*authentication.*grantor=pam_permit|USER_AUTH.*res=success)" | head -n 50 | tac | grep . || echo "No recent auth issues"
            else
                _nfa_log_status AUTH ERROR
            fi
        elif [ -f "/var/log/auth.log" ]; then
            _source_output=$(_nfa_run_bounded sudo cat /var/log/auth.log 2>/dev/null)
            _source_status=$?
            if [ "$_source_status" -eq 0 ]; then
                _nfa_log_status AUTH OK
                printf "%s\n" "$_source_output" | grep -E "$_nfa_log_today" | tail -30 | grep -E "(FAIL|ERROR|INVALID|DENIED|ATTACK|authentication|unauthorized)" | grep -v -E "(journalctl|monitor\.sh|--since|swp|bond|vlan|carrier|link|vtysh|sudo.*authentication.*grantor=pam_permit|USER_AUTH.*res=success)" || echo "No recent auth issues"
            else
                _nfa_log_status AUTH ERROR
            fi
        else
            _nfa_log_status AUTH UNAVAILABLE
            echo "Auth log not found"
        fi

        # System critical logs
        echo "SYSTEM_CRITICAL_LOGS:"
        CRITICAL_LOGS=""
        if _nfa_run_bounded systemctl is-active --quiet systemd-journald 2>/dev/null; then
            _nfa_log_read_newest 50 "" "" "" sudo journalctl --since="3 hours ago" --priority=0..3 --grep="ERROR|CRIT|ALERT|EMERG|FAIL|kernel|oom|segfault" --no-pager --reverse --lines="$_nfa_log_read"
            # journalctl --grep says so and exits 1 when nothing matched: a
            # switch without an error in that time was a failed source.
            if [ "$_nfa_log_kept" = "-- No entries --" ]; then _nfa_log_kept="" _source_status=0; fi
            CRITICAL_LOGS=$_nfa_log_kept
        elif [ -f "/var/log/syslog" ]; then
            _source_output=$(_nfa_run_bounded sudo cat /var/log/syslog 2>/dev/null)
            _source_status=$?
            if [ "$_source_status" -eq 0 ]; then
                CRITICAL_LOGS=$(printf "%s\n" "$_source_output" | grep -E "$_nfa_log_today" | grep -v -E "$_nfa_log_noise" | tail -50 | grep -E "(ERROR|CRIT|ALERT|EMERG|FAIL|kernel|oom|segfault)" || true)
            fi
        else
            _source_status=2
        fi
        if [ "$_source_status" -eq 0 ]; then
            _nfa_log_status SYSTEM_CRITICAL OK
        elif [ "$_source_status" -eq 2 ]; then
            _nfa_log_status SYSTEM_CRITICAL UNAVAILABLE
        else
            _nfa_log_status SYSTEM_CRITICAL ERROR
        fi
        if [ -n "$CRITICAL_LOGS" ]; then
            echo "$CRITICAL_LOGS"
        elif [ "$_source_status" -eq 0 ]; then
            echo "No system critical logs"
        fi

        # High priority journalctl logs
        echo "JOURNALCTL_PRIORITY_LOGS:"
        _nfa_log_read_newest 75 count "" "" sudo journalctl --since="3 hours ago" --priority=0..3 --no-pager --reverse --lines="$_nfa_log_read"
        if [ "$_source_status" -eq 0 ]; then
            _nfa_log_status JOURNAL_PRIORITY OK
            printf "%s\n" "$_nfa_log_kept" | grep "^__NFA_LOG_LEFT_OUT__:"
            # Whatever words they use: a switch that is about to turn itself
            # off writes "System shutting down due to thermal event".
            printf "%s\n" "$_nfa_log_kept" | grep -v -e "^__NFA_LOG_LEFT_OUT__:" -e "^-- No entries --" | grep . || echo "No high priority journal logs"
        else
            _nfa_log_status JOURNAL_PRIORITY ERROR
        fi

        # Warnings (priority 4), in a section of their own so that they cannot
        # push an error out of the lines above. The trail of this collection
        # (sudo) is left out.
        echo "JOURNALCTL_WARNING_LOGS:"
        _nfa_log_read_newest 60 "" "" "$_nfa_log_trail" sudo journalctl --since="3 hours ago" --priority=4..4 --no-pager --quiet --reverse --lines="$_nfa_log_read"
        _nfa_log_none_is_ok
        if [ "$_source_status" -eq 0 ]; then
            _nfa_log_status JOURNAL_WARNING OK
            printf "%s\n" "$_nfa_log_kept" | grep . || echo "No warning journal logs"
        else
            _nfa_log_status JOURNAL_WARNING ERROR
        fi

        # Hardware and kernel critical messages
        echo "DMESG_HARDWARE_LOGS:"
        if dmesg --help 2>/dev/null | grep -q -- "--level" && ! dmesg --help 2>/dev/null | grep -q -- "--since"; then
            _source_output=$(_nfa_run_bounded sudo dmesg --level=crit,alert,emerg 2>/dev/null)
            _source_status=$?
            _source_output=$(printf "%s\n" "$_source_output" | awk -v now="$(cut -d" " -f1 /proc/uptime)" '\''
                match($0, /^\[ *[0-9]+[.][0-9]+\]/) && substr($0, 2, RLENGTH - 2) + 0 >= now - 10800'\'')
        else
            _source_output=$(_nfa_run_bounded sudo dmesg --since="3 hours ago" --level=crit,alert,emerg 2>/dev/null)
            _source_status=$?
        fi
        if [ "$_source_status" -eq 0 ]; then
            _nfa_log_status DMESG OK
            if [ -n "$_source_output" ]; then printf "%s\n" "$_source_output" | tail -40; else echo "No critical hardware logs"; fi
        else
            _nfa_log_status DMESG ERROR
        fi

        # Network interface state changes.  The kernel reports carrier and
        # bond changes; other daemons are read at notice and above, so the
        # debug trail of the nv show calls made by this collection cannot fill
        # the newest lines and push real link events out. The first read takes
        # what the kernel files below notice only: in both, one event was two.
        echo "NETWORK_INTERFACE_LOGS:"
        _nfa_interface_pattern="swp|bond|vlan|carrier|link.*up|link.*down|port.*up|port.*down"
        _nfa_log_read_newest 40 "" "" "$_nfa_log_trail" sudo journalctl -k --since="3 hours ago" --priority=6..7 --grep="$_nfa_interface_pattern" --no-pager --quiet --reverse --lines="$_nfa_log_read"
        _nfa_log_none_is_ok
        _source_output=$_nfa_log_kept _source_kernel_status=$_source_status
        _nfa_log_read_newest 40 "" "" "$_nfa_log_trail" sudo journalctl --since="3 hours ago" --priority=0..5 --grep="$_nfa_interface_pattern" --no-pager --quiet --reverse --lines="$_nfa_log_read"
        _nfa_log_none_is_ok
        if [ "$_source_kernel_status" -eq 0 ] && [ "$_source_status" -eq 0 ]; then
            _nfa_log_status NETWORK_INTERFACE OK
            printf "%s\n%s\n" "$_source_output" "$_nfa_log_kept" | grep . || echo "No interface state changes"
        else
            _nfa_log_status NETWORK_INTERFACE ERROR
        fi

        fi
        echo "===LOG_DATA_END==="
        _nfa_timing_end LOG_DATA


    ' > "$raw_file" 2>"$ssh_error_file"
    local ssh_status=$?

    if [[ $ssh_status -ne 0 ]]; then
        local last_marker="" ssh_detail="" remote_connected=false
        if [[ -f "$raw_file" ]] &&
           grep -Fqx '__NFA_REMOTE_CONNECTED__' "$raw_file" 2>/dev/null; then
            remote_connected=true
        fi
        if [[ -f "$raw_file" ]]; then
            last_marker=$(awk '
                /^===[A-Z0-9_]+_(START|END)===$/ { marker=$0 }
                END { print marker }
            ' "$raw_file" 2>/dev/null) || last_marker=""
        fi
        if [[ -s "$ssh_error_file" ]]; then
            ssh_detail=$(awk '
                NF { line=$0 }
                END {
                    gsub(/[^[:print:]\t]/, "?", line)
                    print substr(line, 1, 300)
                }
            ' "$ssh_error_file" 2>/dev/null) || ssh_detail=""
        fi
        if [[ "$remote_connected" == "true" ]]; then
            COLLECTION_FAILURE_KIND=ssh
            printf 'Data collection failed for %s (ssh status %s, last marker: %s)%s\n' \
                "$hostname" "$ssh_status" "${last_marker:-none}" \
                "${ssh_detail:+ — $ssh_detail}" >&2
        else
            COLLECTION_FAILURE_KIND=ssh-unavailable
            printf 'SSH session unavailable for %s (status %s)%s\n' \
                "$hostname" "$ssh_status" "${ssh_detail:+ — $ssh_detail}" >&2
        fi
        rm -rf "$bundle_stage"
        return "$ssh_status"
    fi
    if [[ "$MONITOR_TIMING" == "true" ]]; then
        awk -F: -v host="$hostname" '
            /^__NFA_SECTION_TIMING__:/ && $2 == host {
                timing = timing (timing ? " " : "") $3 "=" $4 "ms"
            }
            END {
                if (timing != "") print "Collection timing " host ": " timing > "/dev/stderr"
            }
        ' "$raw_file"
    fi

    local ssh_end=$(date +%s)
    local ssh_duration=$((ssh_end - ssh_start))
    section_names+=("SSH Data Collection")
    section_times+=("$ssh_duration")

    # =========================================================================
    # Parse raw data into separate files
    # =========================================================================
    local parse_start=$(date +%s)

    if ! split_collection_bundle "$raw_file" "$bundle_stage" \
            "$carrier_body" "$optical_body" ||
       ! keep_own_tags "$bundle_stage/html.body" >> "$html_temp"; then
        COLLECTION_FAILURE_KIND=invalid
        echo "Could not stage the complete collection bundle for ${hostname}" >&2
        rm -rf "$bundle_stage"
        return 1
    fi

    {
        echo "=== CARRIER TRANSITIONS ==="
        cat "$carrier_body"
    } > "$bundle_stage/carrier.txt" || {
        rm -rf "$bundle_stage"
        return 1
    }
    {
        echo "=== OPTICAL DIAGNOSTICS ==="
        cat "$optical_body"
    } > "$bundle_stage/optical.txt" || {
        rm -rf "$bundle_stage"
        return 1
    }
    rm -f "$raw_file" "$bundle_stage/html.body" "$carrier_body" "$optical_body"

    local parse_end=$(date +%s)
    local parse_duration=$((parse_end - parse_start))
    section_names+=("Data Processing")
    section_times+=("$parse_duration")

    # Add config section to HTML
    local config_start=$(date +%s)

    cat >> "$html_temp" << EOF

<h1></h1><h1><font color="#b57614">Device Configuration - ${hostname}</font></h1><h3></h3>
EOF

    if [ -f "$WEB_ROOT/configs/${hostname}.txt" ]; then
        echo "<h2><font color='steelblue'>NV Set Commands</font></h2>" >> "$html_temp"
        echo "<div class='config-content' id='config-content'>" >> "$html_temp"
        cat "$WEB_ROOT/configs/${hostname}.txt" | sed '
            s/</\&lt;/g; s/>/\&gt;/g;
            s/^#.*/<span class="comment">&<\/span>/;
            /description/ {
                s/\(.*\)\(description\s\+\)\(.*\)$/\1\2<span class="comment">\3<\/span>/;
            }
        ' >> "$html_temp"
        echo "</div>" >> "$html_temp"
    else
        echo "<p><span style='color: orange;'>⚠️  Configuration not available for ${hostname}</span></p>" >> "$html_temp"
    fi

    # Close HTML
    cat >> "$html_temp" << EOF
    </pre>
    </h3>
    <span style="color:tomato;">Created on $DATE</span>
</body>
</html>
EOF

    if ! grep -q '</html>' "$html_temp"; then
        echo "Staged HTML report is incomplete for ${hostname}" >&2
        rm -rf "$bundle_stage"
        return 1
    fi

    local config_end=$(date +%s)
    local config_duration=$((config_end - config_start))
    section_names+=("Configuration Section")
    section_times+=("$config_duration")

    if ! commit_device_bundle "$bundle_stage" "$hostname"; then
        echo "Could not activate the collection bundle for ${hostname}" >&2
        if [[ ! -f "$bundle_stage/.retain-device-recovery" ]]; then
            rm -rf "$bundle_stage"
        fi
        return 1
    fi
    rm -rf "$bundle_stage"

    if [[ "$MONITOR_TIMING" == "true" ]]; then
        printf 'Local timing %s: ssh=%ss parse=%ss config=%ss\n' \
            "$hostname" "$ssh_duration" "$parse_duration" "$config_duration" >&2
    fi

    # Silent completion - no per-device output for performance
    return 0
}

process_device() {
    local device=$1
    local user=$2
    local hostname=$3
    local ping_reachable=true collection_status availability_reason
    local COLLECTION_FAILURE_KIND=""

    # ICMP is only a fast hint.  A dropped/filtered echo must not suppress a
    # valid SSH collection; the existing SSH umbrella collection timeout
    # remains the authoritative reachability bound.
    ping_test "$device" || ping_reachable=false
    if execute_commands_optimized "$device" "$user" "$hostname" "$ping_reachable"; then
        record_collection_status "$hostname" current 0 ok || return 1
        return 0
    else
        collection_status=$?
    fi

    if [[ "${COLLECTION_FAILURE_KIND:-}" == "ssh-unavailable" ]]; then
        availability_reason=ssh-no-session
        [[ "$ping_reachable" == "false" ]] && \
            availability_reason=ssh-unreachable
        if [[ "$scoped_run" == "true" ]]; then
            echo "Scoped collection could not reach ${hostname}; preserving its previous artifacts" >&2
            record_collection_status \
                "$hostname" unavailable "$collection_status" "$availability_reason"
            return $?
        fi
        echo "$device $hostname" >> "$unreachable_hosts_file"
        # Do not let a previous raw snapshot or per-device page look current.
        # The remote SSH handshake never appeared, so no collection began.
        # ICMP only refines the diagnostic reason; it cannot turn an absent
        # SSH session into a fatal analyzer-generation failure.
        clear_current_device_artifacts "$hostname" || return 1
        if write_unreachable_device_report "$device" "$hostname"; then
            record_collection_status \
                "$hostname" unavailable "$collection_status" "$availability_reason"
            return $?
        fi
        record_collection_status \
            "$hostname" failed "$collection_status" unavailable-report-failed || true
        return 1
    fi

    # The SSH handshake was observed, or a local staging/commit operation
    # failed. Keep the fail-closed per-device 'failed' outcome instead of
    # disguising a partial bundle as an unavailable host; analyzers gate on
    # the outcome manifest, so like the unavailable path this device's
    # previous raw snapshot or per-device page must not look current. A
    # retained per-device rollback journal is the exception: startup recovery
    # proves the preserved originals against their recorded checksums, so the
    # destinations must stay untouched for that replay.
    if [[ "$scoped_run" != "true" ]] && \
       ! compgen -G "$bundle_root/device-${hostname}.*/.retain-device-recovery" \
            >/dev/null; then
        clear_current_device_artifacts "$hostname" || return 1
    fi
    record_collection_status \
        "$hostname" failed "$collection_status" \
        "${COLLECTION_FAILURE_KIND:-collection-failed}" || true
    return "$collection_status"
}

# ============================================================================
# PARALLEL EXECUTION WITH LIMIT
# ============================================================================
# Parallel monitoring started
mkdir -p "$bundle_parent" || exit 1
chmod 700 "$bundle_parent" || exit 1
# The process-wide flock is already held. Ordinary old staging trees are safe
# to remove, but a rollback-failure tree is the only recovery copy and must be
# retried before a new collection can advance analyzer state.
while IFS= read -r -d '' previous_bundle; do
    bundle_root="$previous_bundle"
    retained_recovery_failed=false
    recovery_bundle_must_be_preserved=false
    analysis_marker="$previous_bundle/.retain-analysis-recovery"
    if [[ -e "$analysis_marker" || -L "$analysis_marker" ]]; then
        if ! validate_analysis_recovery_authority; then
            echo "CRITICAL: retained analyzer authority is unsafe: $bundle_root" >&2
            retained_recovery_failed=true
            recovery_bundle_must_be_preserved=true
        else
            analysis_backup_dir="$bundle_root/analysis-backup"
            analysis_transaction_active=true
            if ! rollback_analysis_state; then
                echo "CRITICAL: retained analyzer recovery still cannot be restored: $bundle_root" >&2
                retained_recovery_failed=true
                recovery_bundle_must_be_preserved=true
            fi
        fi
    fi
    if [[ "$retained_recovery_failed" != "true" ]] &&
       find "$previous_bundle" -name '.retain-device-recovery' -print -quit \
            2>/dev/null | grep -q .; then
        device_recovery_failed=false
        while IFS= read -r -d '' device_marker; do
            device_stage=${device_marker%/.retain-device-recovery}
            if ! recover_device_bundle "$device_stage"; then
                device_recovery_failed=true
                break
            fi
        done < <(find "$previous_bundle" -mindepth 2 -maxdepth 2 -type f \
            -name '.retain-device-recovery' -print0)
        if [[ "$device_recovery_failed" == "true" ]] ||
           find "$previous_bundle" -name '.retain-device-recovery' -print -quit \
               2>/dev/null | grep -q .; then
            echo "CRITICAL: unresolved device bundle recovery is retained at $bundle_root" >&2
            echo "Refusing a new collection so the last-known-good raw bundle is not lost." >&2
            retained_recovery_failed=true
        fi
    fi
    if [[ "$retained_recovery_failed" == "true" ]]; then
        exit 1
    fi
    rm -rf -- "$bundle_root" || exit 1
    bundle_root=""
    analysis_backup_dir=""
done < <(find "$bundle_parent" -mindepth 1 -maxdepth 1 -type d \
    -name 'run-*' -print0)
# Recovery does not depend on the current inventory. Parse it only after every
# retained transaction has been settled, so a temporarily malformed inventory
# can never prevent restoration of the prior last-known-good generation.
# Runtime configuration is likewise delayed until recovery is complete; the
# local journals encode and validate their own fixed destinations.
NFA_CONFIG_HELPER="${NFA_CONFIG_HELPER:-/usr/local/bin/nfa-config}"
if [[ -z "${WEB_ROOT:-}" ]]; then
    if [[ ! -x "$NFA_CONFIG_HELPER" ]]; then
        echo "Error: runtime config helper is missing: $NFA_CONFIG_HELPER" >&2
        exit 1
    fi
    if ! NFA_CONFIG_ASSIGNMENTS=$("$NFA_CONFIG_HELPER" --require-config \
            --require-key WEB_ROOT --require-key NFA_USER 2>/dev/null); then
        echo "Error: required runtime configuration is missing or invalid" >&2
        exit 1
    fi
    # Both direct and wrapped runs may request a one-run skip.
    env_skip_predictive=$SKIP_PREDICTIVE
    eval "$NFA_CONFIG_ASSIGNMENTS" || exit 1
    if [[ "$env_skip_predictive" == "true" ]]; then
        SKIP_PREDICTIVE=true
    fi
    unset NFA_CONFIG_ASSIGNMENTS
fi
apply_monitor_tuning
if [[ "$MONITOR_SCOPE" == "optical" && "$SKIP_OPTICAL" == "true" ]]; then
    echo "Error: optical collection is disabled by SKIP_OPTICAL" >&2
    exit 2
fi
if [[ "$MONITOR_SCOPE" == "duplicate" && "$SKIP_DUPLICATE" == "true" ]]; then
    echo "Error: duplicate collection is disabled by SKIP_DUPLICATE" >&2
    exit 2
fi
if [[ "$MONITOR_SCOPE" == "evpn-mh" && "$SKIP_EVPN_MH" == "true" ]]; then
    echo "Error: EVPN-MH collection is disabled by SKIP_EVPN_MH" >&2
    exit 2
fi
if [[ "$MONITOR_SCOPE" == "pfc-ecn" && "$SKIP_PFC_ECN" == "true" ]]; then
    echo "Error: PFC/ECN collection is disabled by SKIP_PFC_ECN" >&2
    exit 2
fi
if [[ "$MONITOR_SCOPE" == "config-drift" && "$SKIP_CONFIG_DRIFT" == "true" ]]; then
    echo "Error: config-drift analysis is disabled by SKIP_CONFIG_DRIFT" >&2
    exit 2
fi
if [[ "$MONITOR_SCOPE" == "routes" && "$SKIP_ROUTES" == "true" ]]; then
    echo "Error: routes analysis is disabled by SKIP_ROUTES" >&2
    exit 2
fi
if [[ "$MONITOR_SCOPE" == "fabric-check" && "$SKIP_FABRIC_CHECK" == "true" ]]; then
    echo "Error: fabric-check analysis is disabled by SKIP_FABRIC_CHECK" >&2
    exit 2
fi
if [[ "$MONITOR_SCOPE" == "predictive" ]]; then
    if [[ "$SKIP_PREDICTIVE" == "true" ]]; then
        echo "Error: predictive analysis is disabled by SKIP_PREDICTIVE" >&2
        exit 2
    fi
    if [[ ! -f "$SCRIPT_DIR/predictive_analyzer.py" ]]; then
        echo "Error: predictive_analyzer.py not found in $SCRIPT_DIR" >&2
        exit 1
    fi
    echo "Running local-only predictive health analysis..."
    python3 "$SCRIPT_DIR/predictive_analyzer.py" --monitor-dir "$SCRIPT_DIR/monitor-results" || exit $?
    if [[ -n "${WEB_ROOT:-}" && -d "$WEB_ROOT/monitor-results" ]]; then
        if [[ -w "$WEB_ROOT" ]]; then
            NFA_PRIV=()
        elif sudo -n true 2>/dev/null; then
            NFA_PRIV=(sudo -n)
        else
            echo "Warning: $WEB_ROOT is not writable; kept predictive outputs under $SCRIPT_DIR/monitor-results" >&2
            exit 0
        fi
        NFA_USER="${NFA_USER:-$(whoami)}"
        "${NFA_PRIV[@]}" mkdir -p "$WEB_ROOT/monitor-results/export" "$WEB_ROOT/monitor-results/summary"
        "${NFA_PRIV[@]}" chown "${NFA_USER}:www-data" "$WEB_ROOT/monitor-results/export" "$WEB_ROOT/monitor-results/summary" 2>/dev/null || true
        "${NFA_PRIV[@]}" chmod 0775 "$WEB_ROOT/monitor-results/export" "$WEB_ROOT/monitor-results/summary" 2>/dev/null || true
        for rel in export/predictive.json summary/predictive-summary.json; do
            if [[ -f "$SCRIPT_DIR/monitor-results/$rel" ]]; then
                "${NFA_PRIV[@]}" install -m 0664 "$SCRIPT_DIR/monitor-results/$rel" "$WEB_ROOT/monitor-results/$rel"
                "${NFA_PRIV[@]}" chown "${NFA_USER}:www-data" "$WEB_ROOT/monitor-results/$rel" 2>/dev/null || true
            fi
        done
    fi
    exit 0
fi
[[ -n "${WEB_ROOT:-}" ]] || { echo "Error: WEB_ROOT is not configured" >&2; exit 1; }

# Publication stages a complete sibling tree inside $WEB_ROOT and swaps it in,
# so it only needs privilege when this account cannot write there. Decide once
# and substitute the decision at every publication site: retrying an individual
# command under sudo would leak the stage directory a failed mktemp -d already
# created and could re-apply a half-applied tree move, which is exactly the
# rollback the staged swap exists to guarantee. Escalation is never interactive,
# because the web trigger runs from cron where a bare sudo has no tty and fails
# immediately.
if [[ ! -w "$WEB_ROOT" ]]; then
    if sudo -n true 2>/dev/null; then
        NFA_PRIV=(sudo -n)
    else
        echo "Error: $WEB_ROOT is not writable by $(id -un) and passwordless sudo is unavailable" >&2
        exit 1
    fi
fi
NFA_USER="${NFA_USER:-$(whoami)}"
prune_orphaned_publish_stages
prune_old_downloads
load_devices "$SCRIPT_DIR/parse_devices.py" || exit 1
if [[ "$scoped_run" != "true" ]]; then
    prune_retired_host_artifacts
fi
bundle_root=$(mktemp -d "$bundle_parent/run-XXXXXXXX") || exit 1
chmod 700 "$bundle_root" || exit 1
collection_status_file="$bundle_root/collection-status.tsv"
collection_status_manifest="$bundle_root/collection-status.json"
: > "$collection_status_file" || exit 1
chmod 600 "$collection_status_file" || exit 1

monitor_run_started=true
# Scoped runs publish only small overlays; the full-tree staging requirement
# applies to complete pipeline runs alone.
if [[ "$scoped_run" != "true" ]] && ! preflight_publish_disk_space; then
    exit 1
fi
if ! mark_reports_in_progress; then
    echo "Could not mark monitoring reports as in-progress" >&2
    exit 1
fi

if [[ "$scoped_run" == "true" ]] && scope_collects_from_devices; then
    scope_expected_hosts_file=$(mktemp) || exit 1
    if ! python3 - "${NFA_ASSETS_FILE:-$SCRIPT_DIR/assets.ini}" \
            > "$scope_expected_hosts_file" <<'PY'
import os
import sys

from collection_freshness import asset_snapshot_is_valid, read_asset_snapshot

assets_path = sys.argv[1]
os.environ["NFA_ASSETS_FILE"] = assets_path
snapshot = read_asset_snapshot(assets_path)
if not asset_snapshot_is_valid(snapshot):
    print(
        "Scoped analysis requires a current, inventory-matched assets.ini; "
        "run the full pipeline first.",
        file=sys.stderr,
    )
    raise SystemExit(1)
statuses, _mtime, _available = snapshot
for hostname, status in sorted(statuses.items()):
    if status == "OK":
        print(hostname)
PY
    then
        # Say why, where the page and the failure log read it: left to the
        # exit trap this was "monitor exited unexpectedly with status 1".
        mark_reports_stale "a scoped analysis needs a current asset inventory; run the full analysis first" || true
        exit 1
    fi
fi

total_devices=${#devices[@]}
collection_phase_start=$(date +%s)
startup_recovery_duration=$((collection_phase_start - START_TIME))

# Simple parallel execution without animation (animation causes hangs)
# collection_labels stays authoritative for the fail-closed completeness check
# in build_collection_status_manifest: a worker killed before it could record
# any status (or append a failure) still fails the run.
declare -a collection_labels=()
active_collection_jobs=0
device_count=0

# Free a dispatch slot as soon as ANY collector exits instead of waiting for
# jobs in launch order: FIFO waits let a single slow or timing-out device
# block the launch pipeline behind it (head-of-line blocking), which made
# collection wall time track the stragglers rather than aggregate throughput.
# Failure details are recorded by the workers themselves under flock, so
# per-pid exit statuses are not needed for slot management.
collection_supports_wait_n=true
if ! ( : & wait -n ) 2>/dev/null; then
    collection_supports_wait_n=false
fi

collection_failures_file="$bundle_root/collection-failures.tsv"
: > "$collection_failures_file" || exit 1

run_collection_job() {
    local status=0
    process_device "$1" "$2" "$3" || status=$?
    if (( status != 0 )); then
        (
            flock -x 202
            printf '%s\t%s\n' "$3" "$status" >> "$collection_failures_file"
        ) 202>"$collection_failures_file.lock"
    fi
    return "$status"
}

for device in "${!devices[@]}"; do
    # Nothing of this scope is collected from a device.
    scope_collects_from_devices || break
    IFS=' ' read -r user hostname <<< "${devices[$device]}"
    if [[ "$scoped_run" == "true" ]] && \
       ! grep -Fqx -- "$hostname" "$scope_expected_hosts_file"; then
        continue
    fi

    run_collection_job "$device" "$user" "$hostname" 9>&- &
    collection_labels+=("$hostname")
    ((active_collection_jobs++))
    ((device_count++))

    # Wait if we hit the parallel limit
    if [ "$active_collection_jobs" -ge "$MAX_PARALLEL" ]; then
        if [[ "$collection_supports_wait_n" == "true" ]]; then
            wait -n 2>/dev/null || true
            ((active_collection_jobs--)) || true
        else
            # Bash without wait -n: drain the whole batch before refilling.
            wait || true
            active_collection_jobs=0
        fi
    fi
done

# Wait for all remaining jobs
wait || true
echo "Collected $device_count devices"
data_collection_end=$(date +%s)
data_collection_duration=$((data_collection_end - START_TIME))
collection_wall_duration=$((data_collection_end - collection_phase_start))

if ! build_collection_status_manifest; then
    mark_reports_stale "could not build collection outcome manifest"
    exit 1
fi
export NFA_COLLECTION_STATUS_FILE="$collection_status_manifest"

if [[ -s "$collection_failures_file" ]]; then
    failure_text="collection jobs failed: $(tr '\t' ':' < "$collection_failures_file" | paste -sd' ' -)"
    failed_device_count=$(grep -c '' "$collection_failures_file") || failed_device_count=0
    if (( failed_device_count >= 2 && \
          failed_device_count * 100 > device_count * NFA_COLLECTION_FAILURE_ABORT_PCT )); then
        mark_reports_stale "$failure_text (${failed_device_count}/${device_count} devices exceed ${NFA_COLLECTION_FAILURE_ABORT_PCT}% abort threshold)"
        exit 1
    fi
    # Contained: each failed device carries a not-current outcome in the
    # manifest, so analyzers skip it while the run continues.
    echo "Contained (${failed_device_count}/${device_count} devices within ${NFA_COLLECTION_FAILURE_ABORT_PCT}% abort threshold): $failure_text" >&2
fi
if ! python3 - "$collection_status_manifest" \
        "$NFA_COLLECTION_FAILURE_ABORT_PCT" <<'PYTHON'
import json
import sys
with open(sys.argv[1], "r", encoding="utf-8") as handle:
    payload = json.load(handle)
failed = payload.get("counts", {}).get("failed")
expected = payload.get("expected_devices")
if not isinstance(failed, int) or not isinstance(expected, int):
    raise SystemExit(1)
abort_pct = int(sys.argv[2])
raise SystemExit(1 if failed >= 2 and failed * 100 > expected * abort_pct else 0)
PYTHON
then
    mark_reports_stale "collection outcome manifest failures exceed the ${NFA_COLLECTION_FAILURE_ABORT_PCT}% abort threshold"
    exit 1
fi

# ============================================================================
# PARALLEL ANALYSIS PHASE
# ============================================================================
echo "Analyzing..."
analysis_start=$(date +%s)
snapshot_start=$analysis_start

if ! snapshot_analysis_state; then
    mark_reports_stale "could not snapshot analyzer state"
    exit 1
fi
snapshot_end=$(date +%s)
snapshot_duration=$((snapshot_end - snapshot_start))

# Run the selected analyses in parallel and retain each status/log independently.
analysis_log_dir=$(mktemp -d "${TMPDIR:-/tmp}/nfa-analysis.XXXXXX") || exit 1
declare -a analysis_pids=()
declare -a analysis_labels=()
declare -a analysis_logs=()
declare -a analysis_timing_files=()
declare -a analysis_failures=()

analysis_now_ms() {
    local value
    value=$(date +%s%3N 2>/dev/null) || value=""
    [[ "$value" =~ ^[0-9]+$ ]] || value="$(date +%s)000"
    printf '%s\n' "$value"
}

start_analysis() {
    local label=$1
    shift
    local log_file="$analysis_log_dir/${label}.log"
    local timing_file="$analysis_log_dir/${label}.timing"
    (
        local started finished status
        started=$(analysis_now_ms)
        NFA_ANALYZER_TIMING=1 "$@"
        status=$?
        finished=$(analysis_now_ms)
        printf '%s\n' "$((finished - started))" > "$timing_file"
        exit "$status"
    ) >"$log_file" 2>&1 9>&- &
    analysis_pids+=("$!")
    analysis_labels+=("$label")
    analysis_logs+=("$log_file")
    analysis_timing_files+=("$timing_file")
}

validate_analysis_outputs() {
    local marker="$1" relative path
    local -a required=()
    local -a json_files=()
    case "$MONITOR_SCOPE" in
        all)
            required=(
                bgp-analysis.html bgp_history.json
                link-flap-analysis.html flap_history.json
                ber-analysis.html ber_baseline.json ber-history/
                hardware-analysis.html
                log-analysis.html log_summary.json
                summary/bgp-summary.json summary/evpn-summary.json
                summary/flap-summary.json
                summary/ber-summary.json
                summary/hardware-summary.json
                export/bgp.json export/bgp.csv
                export/flap.json export/flap.csv
                export/ber.json export/ber.csv
                export/hardware.json export/hardware.csv
                export/log.json export/log.csv
            )
            json_files=(
                bgp_history.json flap_history.json ber_baseline.json
                ber-history/
                log_summary.json
                summary/bgp-summary.json summary/evpn-summary.json
                summary/flap-summary.json
                summary/ber-summary.json
                summary/hardware-summary.json
                export/bgp.json
                export/flap.json export/ber.json
                export/hardware.json export/log.json
            )
            if [[ "$SKIP_CONFIG_DRIFT" != "true" ]]; then
                required+=(
                    config-drift-analysis.html config_drift_history.json
                    config-drift-data/
                    summary/config-drift-summary.json
                    export/config-drift.json export/config-drift.csv
                )
                json_files+=(
                    config_drift_history.json
                    summary/config-drift-summary.json export/config-drift.json
                )
            fi
            if [[ "$SKIP_ROUTES" != "true" ]]; then
                required+=(
                    routes-analysis.html routes_events.json routes-history/
                    summary/routes-summary.json
                    export/routes.json export/routes.csv
                )
                json_files+=(
                    routes_events.json routes-history/
                    summary/routes-summary.json export/routes.json
                )
            fi
            if [[ "$SKIP_FABRIC_CHECK" != "true" ]]; then
                required+=(
                    fabric-check-analysis.html
                    summary/fabric-check-summary.json
                    export/fabric-check.json export/fabric-check.csv
                )
                json_files+=(
                    summary/fabric-check-summary.json export/fabric-check.json
                )
            fi
            if [[ "$SKIP_OPTICAL" != "true" ]]; then
                required+=(
                    optical-analysis.html optical-history/
                    optical-details/
                    summary/optical-summary.json
                    export/optical.json export/optical.csv
                )
                json_files+=(
                    optical-history/ optical-details/
                    summary/optical-summary.json
                    export/optical.json
                )
            fi
            if [[ "$SKIP_DUPLICATE" != "true" ]]; then
                required+=(
                    duplicate-analysis.html
                    dup-data/dup_seq_state.json dup-data/dup_ip_state.json
                    summary/duplicate-summary.json
                    export/duplicate.json export/duplicate.csv
                )
                json_files+=(
                    dup-data/dup_seq_state.json dup-data/dup_ip_state.json
                    summary/duplicate-summary.json export/duplicate.json
                )
            fi
            if [[ "$SKIP_EVPN_MH" != "true" ]]; then
                required+=(
                    evpn-mh-analysis.html summary/evpn-mh-summary.json
                    export/evpn-mh.json export/evpn-mh.csv
                )
                json_files+=(
                    summary/evpn-mh-summary.json export/evpn-mh.json
                )
            fi
            if [[ "$SKIP_PFC_ECN" != "true" ]]; then
                required+=(
                    pfc-ecn-analysis.html pfc_ecn_baseline.json pfc-ecn-history/
                    summary/pfc-ecn-summary.json
                    export/pfc-ecn.json export/pfc-ecn.csv
                )
                json_files+=(
                    pfc_ecn_baseline.json pfc-ecn-history/
                    summary/pfc-ecn-summary.json export/pfc-ecn.json
                )
            fi
            ;;
        bgp)
            required=(
                bgp-analysis.html bgp_history.json
                summary/bgp-summary.json summary/evpn-summary.json
                export/bgp.json export/bgp.csv
            )
            json_files=(
                bgp_history.json
                summary/bgp-summary.json summary/evpn-summary.json
                export/bgp.json
            )
            ;;
        evpn-mh)
            required=(
                evpn-mh-analysis.html summary/evpn-mh-summary.json
                export/evpn-mh.json export/evpn-mh.csv
            )
            json_files=(summary/evpn-mh-summary.json export/evpn-mh.json)
            ;;
        duplicate)
            required=(
                duplicate-analysis.html
                dup-data/dup_seq_state.json dup-data/dup_ip_state.json
                summary/duplicate-summary.json
                export/duplicate.json export/duplicate.csv
            )
            json_files=(
                dup-data/dup_seq_state.json dup-data/dup_ip_state.json
                summary/duplicate-summary.json
                export/duplicate.json
            )
            ;;
        flap)
            required=(
                link-flap-analysis.html flap_history.json
                summary/flap-summary.json
                export/flap.json export/flap.csv
            )
            json_files=(
                flap_history.json summary/flap-summary.json export/flap.json
            )
            ;;
        optical)
            required=(
                optical-analysis.html optical-history/ optical-details/
                summary/optical-summary.json
                export/optical.json export/optical.csv
            )
            json_files=(
                optical-history/ optical-details/
                summary/optical-summary.json
                export/optical.json
            )
            ;;
        ber)
            required=(
                ber-analysis.html ber_baseline.json ber-history/
                summary/ber-summary.json
                export/ber.json export/ber.csv
            )
            json_files=(
                ber_baseline.json ber-history/ summary/ber-summary.json
                export/ber.json
            )
            ;;
        pfc-ecn)
            required=(
                pfc-ecn-analysis.html pfc_ecn_baseline.json pfc-ecn-history/
                summary/pfc-ecn-summary.json
                export/pfc-ecn.json export/pfc-ecn.csv
            )
            json_files=(
                pfc_ecn_baseline.json pfc-ecn-history/
                summary/pfc-ecn-summary.json
                export/pfc-ecn.json
            )
            ;;
        hardware)
            required=(
                hardware-analysis.html summary/hardware-summary.json
                export/hardware.json export/hardware.csv
            )
            json_files=(summary/hardware-summary.json export/hardware.json)
            ;;
        logs)
            required=(
                log-analysis.html log_summary.json
                export/log.json export/log.csv
            )
            json_files=(log_summary.json export/log.json)
            ;;
        config-drift)
            required=(
                config-drift-analysis.html config_drift_history.json
                config-drift-data/
                summary/config-drift-summary.json
                export/config-drift.json export/config-drift.csv
            )
            json_files=(
                config_drift_history.json
                summary/config-drift-summary.json export/config-drift.json
            )
            ;;
        routes)
            required=(
                routes-analysis.html routes_events.json routes-history/
                summary/routes-summary.json
                export/routes.json export/routes.csv
            )
            json_files=(
                routes_events.json routes-history/
                summary/routes-summary.json export/routes.json
            )
            ;;
        fabric-check)
            required=(
                fabric-check-analysis.html
                summary/fabric-check-summary.json
                export/fabric-check.json export/fabric-check.csv
            )
            json_files=(
                summary/fabric-check-summary.json export/fabric-check.json
            )
            ;;
        *)
            echo "No validation contract for scope: $MONITOR_SCOPE" >&2
            return 2
            ;;
    esac

    for relative in "${required[@]}"; do
        path="$SCRIPT_DIR/monitor-results/${relative%/}"
        if [[ "$relative" == */ ]]; then
            # Directory artifact: shards of devices that were unavailable this
            # run legitimately keep their old mtimes, so only existence is
            # contractual here; per-shard integrity is checked below.
            if [[ ! -d "$path" || -L "$path" ]]; then
                echo "Analysis output directory missing: $relative" >&2
                return 1
            fi
            continue
        fi
        if [[ ! -f "$path" || ! -s "$path" || "$path" -ot "$marker" ]]; then
            echo "Analysis output missing, empty, or not refreshed: $relative" >&2
            return 1
        fi
    done

    if [[ "${#json_files[@]}" -gt 0 ]]; then
        python3 "$SCRIPT_DIR/validate_analysis_json.py" \
            "$SCRIPT_DIR/monitor-results" "${json_files[@]}"
    fi
}

analysis_output_marker="$analysis_log_dir/.analysis-start"
: > "$analysis_output_marker" || exit 1
analyzer_jobs_start=$(date +%s)
if scope_selected bgp; then
    start_analysis bgp python3 process_bgp_data.py
fi
if scope_selected evpn-mh && [[ "$SKIP_EVPN_MH" != "true" ]]; then
    start_analysis evpn-mh python3 process_evpn_mh_data.py
fi
if scope_selected flap; then
    start_analysis flap python3 process_flap_data.py
fi
if scope_selected optical && [[ "$SKIP_OPTICAL" != "true" ]]; then
    start_analysis optical python3 process_optical_data.py
fi
if scope_selected ber; then
    start_analysis ber python3 process_ber_data.py
fi
if scope_selected pfc-ecn && [[ "$SKIP_PFC_ECN" != "true" ]]; then
    start_analysis pfc-ecn python3 process_pfc_ecn_data.py
fi
if scope_selected hardware; then
    start_analysis hardware python3 process_hardware_data.py
fi
if scope_selected logs; then
    start_analysis log python3 process_log_data.py
fi
if scope_selected duplicate && [[ "$SKIP_DUPLICATE" != "true" ]]; then
    start_analysis duplicate python3 process_duplicate_data.py
fi
if scope_selected config-drift && [[ "$SKIP_CONFIG_DRIFT" != "true" ]]; then
    start_analysis config-drift python3 process_config_drift_data.py
fi
if scope_selected routes && [[ "$SKIP_ROUTES" != "true" ]]; then
    start_analysis routes python3 process_routes_data.py
fi
if scope_selected fabric-check && [[ "$SKIP_FABRIC_CHECK" != "true" ]]; then
    start_analysis fabric-check python3 process_fabric_check_data.py
fi

for index in "${!analysis_pids[@]}"; do
    if wait "${analysis_pids[$index]}"; then
        status=0
    else
        status=$?
        analysis_failures+=("${analysis_labels[$index]}:${status}")
        echo "Analysis '${analysis_labels[$index]}' failed with status ${status}:" >&2
        tail -20 "${analysis_logs[$index]}" >&2 || true
    fi
done
echo "Analyzer timings (parallel):"
for index in "${!analysis_labels[@]}"; do
    duration_ms=""
    if [[ -f "${analysis_timing_files[$index]}" ]]; then
        IFS= read -r duration_ms < "${analysis_timing_files[$index]}" || duration_ms=""
    fi
    if [[ "$duration_ms" =~ ^[0-9]+$ ]]; then
        printf '  %-12s %d.%03ds\n' \
            "${analysis_labels[$index]}" \
            "$((duration_ms / 1000))" "$((duration_ms % 1000))"
    else
        printf '  %-12s unavailable\n' "${analysis_labels[$index]}"
    fi
    subphase_summary=$(
        awk -F: -v label="${analysis_labels[$index]}" '
            $1 == "__NFA_ANALYZER_TIMING__" && $2 == label && $4 ~ /^[0-9]+$/ {
                value = sprintf("%s=%.3fs", $3, $4 / 1000)
                output = output (output ? " " : "") value
            }
            END { print output }
        ' "${analysis_logs[$index]}" 2>/dev/null
    ) || subphase_summary=""
    if [[ -n "$subphase_summary" ]]; then
        printf '    phases: %s\n' "$subphase_summary"
    fi
done
analyzer_jobs_end=$(date +%s)
analyzer_jobs_duration=$((analyzer_jobs_end - analyzer_jobs_start))

if [[ "$MONITOR_SCOPE" == "all" && "$SKIP_PREDICTIVE" == "true" ]]; then
    echo "  predictive   skipped (SKIP_PREDICTIVE=true)"
elif [[ "$MONITOR_SCOPE" == "all" && -f "$SCRIPT_DIR/predictive_analyzer.py" ]]; then
    predictive_start=$(date +%s)
    if ! python3 "$SCRIPT_DIR/predictive_analyzer.py" --current-collection --monitor-dir "$SCRIPT_DIR/monitor-results"; then
        echo "Warning: predictive_analyzer.py failed (non-fatal; existing reports unaffected)" >&2
    fi
    predictive_end=$(date +%s)
    echo "  predictive   $((predictive_end - predictive_start)).000s"
fi

analysis_end=$(date +%s)
analysis_duration=$((analysis_end - analysis_start))

if [ "${#analysis_failures[@]}" -gt 0 ]; then
    failure_text="analysis jobs failed: ${analysis_failures[*]}"
    rollback_analysis_state || failure_text="$failure_text; analyzer rollback incomplete"
    mark_reports_stale "$failure_text"
    exit 1
fi

validation_start=$(date +%s)
if ! validate_analysis_outputs "$analysis_output_marker"; then
    rollback_analysis_state || true
    mark_reports_stale "analysis outputs were incomplete"
    exit 1
fi
validation_end=$(date +%s)
validation_duration=$((validation_end - validation_start))

manifest_start=$(date +%s)
if [[ "$scoped_run" != "true" ]]; then
    if ! install_collection_status_manifest; then
        rollback_analysis_state || true
        mark_reports_stale "could not install collection outcome manifest"
        exit 1
    fi
    if ! write_current_manifest; then
        rollback_analysis_state || true
        mark_reports_stale "could not write current-run manifest"
        exit 1
    fi
fi
manifest_end=$(date +%s)
manifest_duration=$((manifest_end - manifest_start))

# When broken pairs, wrong cables, shut ports, weak optics and discards began and
# ended, for the Timeline: from the reports of this scan, which are good by now
if ! python3 "$SCRIPT_DIR/problem_events.py"; then
    echo "Warning: problem_events.py failed (non-fatal; the Timeline lacks some events of this scan)" >&2
fi

# ============================================================================
# COPY RESULTS
# ============================================================================
# Keep the local in-progress marker until the complete web tree is active.
# check_alerts reads the source tree and must never accept a manifest whose web
# publication can still fail.
publication_start=$(date +%s)
if ! publish_monitor_results; then
    rollback_analysis_state || true
    mark_reports_stale "report publication failed"
    exit 1
fi
publication_end=$(date +%s)
publication_duration=$((publication_end - publication_start))
commit_start=$(date +%s)
if ! commit_analysis_state; then
    mark_reports_stale "published reports but could not remove analyzer rollback snapshot"
    exit 1
fi
if ! complete_report_state; then
    mark_reports_stale "could not publish completed report state"
    exit 1
fi
commit_end=$(date +%s)
commit_duration=$((commit_end - commit_start))

# Calculate execution time
END_TIME=$(date +%s)
DURATION=$((END_TIME - START_TIME))
MINUTES=$((DURATION / 60))
SECONDS=$((DURATION % 60))

echo "Done: ${device_count} devices, ${MINUTES}m${SECONDS}s (collect:${data_collection_duration}s, analyze:${analysis_duration}s)"
echo "Phases: startup/recovery:${startup_recovery_duration}s collection:${collection_wall_duration}s snapshot:${snapshot_duration}s analyzers:${analyzer_jobs_duration}s validation:${validation_duration}s manifest:${manifest_duration}s publication:${publication_duration}s commit:${commit_duration}s"
exit 0
