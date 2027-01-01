#!/usr/bin/env bash
# NFA Send Commands - Execute commands on network devices
# Copyright (c) 2024 LLDPq Project - Licensed under MIT License

export LC_ALL=C.UTF-8 LANGUAGE=  # not the language of the server: in Turkish, [a-z] has no "i"

SCRIPT_DIR=$(dirname "$(readlink -f "$BASH_SOURCE")")
if [[ -x /usr/local/bin/nfa-config ]]; then
    eval "$(/usr/local/bin/nfa-config 2>/dev/null)" || true
fi

show_help() {
    cat << EOF
NFA Send Commands - Execute commands on network devices

Usage: send-cmd [options]

Options:
  -c <cmd>   Execute command (can use multiple times)
  -r <role>  Filter devices by role (e.g., spine, leaf, border)
  -f <file>  Use custom devices.yaml file (overrides default)
  -h         Show this help message
  -l         List available commands (from commands file)
  -e         Edit commands file
  --roles    List available roles from devices.yaml

Description:
  Reads commands from '$SCRIPT_DIR/commands' file.
  Lines starting with # are ignored (commented out).
  Executes uncommented commands on all (or filtered) devices.
  Ends with status 1 when a device was not reached.

Roles:
  Add @role to devices.yaml:  10.10.100.10: Spine1 @spine
  Then filter:                send-cmd -r spine -c "uptime"

Examples:
  send-cmd                             # Run commands from file on all devices
  send-cmd -c "nv show system"         # Run command on all devices
  send-cmd -r spine -c "uptime"        # Run command only on @spine devices
  send-cmd -r leaf -c "nv show mlag"   # Run command only on @leaf devices
  send-cmd --roles                     # Show available roles
  send-cmd -l                          # List commands in file
  send-cmd -e                          # Edit commands file

EOF
    exit 0
}

# Parse arguments
cli_commands=()
role_filter=""
devices_file=""

# Check for --roles first
[[ "$1" == "--help" ]] && show_help
if [[ "$1" == "--roles" ]]; then
    source "$SCRIPT_DIR/load_devices.sh"     # the right python3
    python3 "$SCRIPT_DIR/parse_devices.py" --list-roles
    exit 0
fi

while getopts "hlec:r:f:" opt; do
    case $opt in
        h) show_help ;;
        c) cli_commands+=("$OPTARG") ;;
        r) role_filter="$OPTARG" ;;
        f) devices_file="$OPTARG" ;;
        l) 
            echo "Commands file: $SCRIPT_DIR/commands"
            echo ""
            cat "$SCRIPT_DIR/commands"
            exit 0
            ;;
        e)
            ${EDITOR:-nano} "$SCRIPT_DIR/commands"
            exit 0
            ;;
        *) echo "Use send-cmd -h for help." >&2; exit 1 ;;
    esac
done
shift $((OPTIND - 1))
if (( $# )); then
    # "send-cmd uptime" ran whatever stands in the commands file, on every switch.
    printf 'ERROR: Unexpected argument. A command goes behind -c: send-cmd -c "%s"\n' "$*" >&2
    exit 1
fi

# Parse devices.yaml without evaluating YAML-derived shell code.
source "$SCRIPT_DIR/load_devices.sh"
device_args=()
[[ -n "$devices_file" ]] && device_args+=("-f" "$devices_file")

if [[ -n "$role_filter" ]]; then
    echo -e "\e[0;35mFiltering by role: @$role_filter\e[0m"
    device_args+=("-r" "$role_filter")
fi
load_devices "$SCRIPT_DIR/parse_devices.py" "${device_args[@]}" || exit 1

# Check if devices array is populated
if [[ ${#devices[@]} -eq 0 ]]; then
    echo "ERROR: No devices found. Check devices.yaml configuration."
    exit 1
fi

# Use CLI commands if provided, otherwise read from file
commands=()
if [[ ${#cli_commands[@]} -gt 0 ]]; then
    commands=("${cli_commands[@]}")
    echo -e "\e[0;36mUsing command-line arguments\e[0m"
else
    # Read commands from file (skip comments and empty lines)
    COMMANDS_FILE="$SCRIPT_DIR/commands"
    if [[ ! -f "$COMMANDS_FILE" ]]; then
        echo "ERROR: Commands file not found: $COMMANDS_FILE"
        exit 1
    fi

    while IFS= read -r line; do
        # Skip comments and empty lines
        [[ "$line" =~ ^[[:space:]]*# ]] && continue
        [[ -z "${line// }" ]] && continue
        commands+=("$line")
    done < "$COMMANDS_FILE"

    if [[ ${#commands[@]} -eq 0 ]]; then
        echo "No commands to execute. Edit $COMMANDS_FILE and uncomment commands."
        echo "Or use: send-cmd -c \"your command\""
        exit 0
    fi
fi

if [[ "${NFA_ALLOW_DANGEROUS_COMMANDS:-false}" != "true" ]]; then
    # Where a command stands: "reboot; hostname", "(reboot)", "/sbin/reboot" and bash -c "reboot" as
    # well. The file /var/log/ztp.log is none, nor is what grep looks for: grep -E "panic|reboot", nor
    # what a command that only reads is asked about: last reboot, systemctl status ztp.
    before=$'(^|[[:space:];|&({`]|bin/|sh[[:space:]]+(-[[:alnum:]]+[[:space:]]+)*-[[:alnum:]]*c[[:space:]]*["\'])' after=$'([[:space:];|&)}`"\'<>]|$)'
    for command in "${commands[@]}"; do
        # "$(reboot)" is one in there as well
        words=$(sed -E $'s/\\b([pzef]?grep( +-[^ ]+)*) +("[^"$`]*"|\'[^\']*\'|[[:alnum:]_.-]+)/\\1/g; s/\\b(last|which|nv +show|systemctl +(status|is-active|is-enabled|cat))( +[[:alnum:]_.@\\/-]+)+/\\1/g' <<< "$command")
        if [[ "$words" =~ $before(mlxlink|onie-install|reboot|shutdown|poweroff|halt|ztp)$after ]] || \
           [[ "$words" =~ ${before}init[[:space:]]+[06]$after ]] || \
           [[ "$words" =~ ${before}nv[[:space:]]+config[[:space:]]+(apply|replace|save)$after ]]; then
            echo "ERROR: Refusing high-impact command by default: $command"
            echo "Set NFA_ALLOW_DANGEROUS_COMMANDS=true only for an explicit maintenance window."
            exit 1
        fi
    done
fi

echo ""
echo -e "\e[1;34mExecuting ${#commands[@]} command(s) on ${#devices[@]} device(s)...\e[0m"
echo ""

# Ping command - on Cumulus switches with Docker --privileged, the entrypoint
# runs every service inside the mgmt VRF, so plain ping works. No ip vrf exec needed.
PING="ping"

TMPDIR=$(mktemp -d)
cleanup(){ rm -rf "$TMPDIR"; }
trap cleanup EXIT

execute_commands() {
    local device=$1
    local user=$2
    local hostname=$3
    local out="$TMPDIR/${hostname}.out" command ssh_output status reason lost=false connect_timeout=10

    # Only a hint: a switch may drop echo requests and still take commands.
    $PING -c 1 -W 1 "$device" >/dev/null 2>&1 || connect_timeout=3
    local -a options=(-T -o StrictHostKeyChecking=no -o ConnectTimeout=$connect_timeout
        -o ServerAliveInterval=10 -o ServerAliveCountMax=2)

    for command in "${commands[@]}"; do
        # -q: what the command wrote, without the warnings of ssh, as that of
        # the new host key of a switch that was installed again
        ssh_output=$(ssh -q "${options[@]}" "$user@$device" "$command" 2>&1)
        status=$?
        # 255 is ssh itself, or a command that ends with it. A second look
        # tells, and says why; it never asks for a password.
        if [ "$status" -eq 255 ] && ! reason=$(ssh -o LogLevel=ERROR -o BatchMode=yes "${options[@]}" "$user@$device" true 2>&1); then
            printf '%s %s\t%s\n' "$device" "$hostname" "$(tail -n 1 <<< "$reason" | tr -d '\r\t')" >> "$TMPDIR/.not-reached"
            [ -n "$ssh_output" ] || return      # no command ran
            lost=true
        fi
        {
            echo ""
            echo -e "\e[0;31m----------------------------------------------------------\e[0m"
            echo ""
            printf "\e[1;34m[ %-1s ] \e[1;33m%-1s\e[0m\n" "$hostname" "ssh $user@${device}"
            printf '\e[0;36mCommand: %s\e[0m\n' "$command"
            echo ""
            printf '\e[0;32m%s\e[0m\n' "${ssh_output:-(no output)}"
            [ "$status" -eq 0 ] || printf '\e[0;31mexit status %s\e[0m\n' "$status"
            echo ""
            echo -e "\e[0;31m----------------------------------------------------------\e[0m"
        } >>"$out"
        [ "$lost" = false ] || return
    done
}

MAX_PARALLEL="${SEND_CMD_MAX_PARALLEL:-25}"
case "$MAX_PARALLEL" in
    ''|*[!0-9]*|0) MAX_PARALLEL=25 ;;
esac
job_count=0

for device in "${!devices[@]}"; do
    IFS=' ' read -r user hostname <<< "${devices[$device]}"
    execute_commands "$device" "$user" "$hostname" &
    ((job_count++))

    # Limit parallel jobs
    if [ $job_count -ge $MAX_PARALLEL ]; then
        wait -n 2>/dev/null || true
        ((job_count--))
    fi
done

wait

if compgen -G "$TMPDIR"/* >/dev/null; then
    while IFS= read -r f; do cat "$f"; done < <(printf "%s\n" "$TMPDIR"/* | sort)
fi

echo ""
echo -e "\e[1;34mAll commands have been executed.\e[0m"
echo ""

if [ -s "$TMPDIR/.not-reached" ]; then
    echo -e "\e[0;36mUnreachable hosts:\e[0m"
    echo ""
    sort -k2,2 "$TMPDIR/.not-reached" | while IFS=$' \t' read -r ip hostname reason; do
        printf "\e[31m[%-14s]\t\e[0;31m[%-1s]\e[0m\t%s\n" "$ip" "$hostname" "$reason"
    done
    echo ""
else
    echo -e "\e[0;32mAll hosts are reachable.\e[0m"
    echo ""
fi

[ ! -s "$TMPDIR/.not-reached" ]     # the exit status, for a script: 1 when a switch was not reached
