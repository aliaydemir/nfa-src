#!/usr/bin/env bash
# send-key.sh - SSH Key Distribution + Sudo Setup
#
# Distributes SSH public keys and configures passwordless sudo
# on all devices defined in devices.yaml (in a single pass)
#
# Copyright (c) 2024-2026 LLDPq Project
# Licensed under MIT License - see LICENSE file for details
#
# USAGE:
#   ./send-key.sh                              # Interactive mode
#   ./send-key.sh -p "password"                # With password
#   ./send-key.sh -p "password" --no-sudo      # Key only, skip sudo setup
#   ./send-key.sh -p "password" --sudo-only    # Sudo only, skip key
#   ./send-key.sh -h                           # Help

export LC_ALL=C.UTF-8 LANGUAGE=  # not the language of the server: in Turkish, [a-z] has no "i"

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
source "$SCRIPT_DIR/load_devices.sh"
load_devices "$SCRIPT_DIR/parse_devices.py" || exit 1

# Prefer modern key types; first existing public key wins
DEFAULT_SSH_KEY="$HOME/.ssh/id_ed25519.pub"
for _key in id_ed25519 id_ecdsa id_rsa; do
    if [ -f "$HOME/.ssh/${_key}.pub" ]; then
        DEFAULT_SSH_KEY="$HOME/.ssh/${_key}.pub"
        break
    fi
done
SSH_KEY=""
PASSWORD=""
DO_KEY=true
DO_SUDO=true
MAX_PARALLEL="${SEND_KEY_MAX_PARALLEL:-50}"
case "$MAX_PARALLEL" in
    ''|*[!0-9]*|0) MAX_PARALLEL=50 ;;
esac

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m'

while [[ $# -gt 0 ]]; do
    case $1 in
        -p|--password) PASSWORD="$2"; shift 2 ;;
        -k|--key) SSH_KEY="$2"; shift 2 ;;
        --no-sudo) DO_SUDO=false; shift ;;
        --sudo-only) DO_KEY=false; shift ;;
        -h|--help)
            echo "Usage: $0 [-p password] [-k ssh_key_path] [--no-sudo] [--sudo-only]"
            echo ""
            echo "  -p, --password    SSH password for initial authentication"
            echo "  -k, --key         Path to SSH public key (default: auto-detect ~/.ssh/id_{ed25519,ecdsa,rsa}.pub)"
            echo "  --no-sudo         Skip passwordless sudo setup (key distribution only)"
            echo "  --sudo-only       Skip key distribution (sudo setup only)"
            echo "  -h, --help        Show this help"
            echo ""
            echo "Examples:"
            echo "  $0                          # Interactive: send key + sudo fix"
            echo "  $0 -p 'Nvidia@123'          # Non-interactive"
            echo "  $0 -p 'Nvidia@123' --no-sudo  # Key only"
            exit 0
            ;;
        *) echo "Unknown option: $1 (use -h for help)"; exit 1 ;;
    esac
done

check_dependencies() {
    if $DO_KEY; then
        if [ -z "$SSH_KEY" ]; then
            echo -e "${BLUE}SSH Key Selection${NC}"
            echo "=================================="
            if [ -f "$DEFAULT_SSH_KEY" ]; then
                echo -e "${GREEN}Default key found: ${DEFAULT_SSH_KEY}${NC}"
                USE_DEFAULT=Y           # with -p nobody is there to answer
                if [ -z "$PASSWORD" ]; then
                    echo -n -e "${YELLOW}Use this key? [Y/n]: ${NC}"
                    read -r USE_DEFAULT
                fi
                if [[ "$USE_DEFAULT" =~ ^[Nn]$ ]]; then
                    echo -e "${YELLOW}Enter path to your SSH public key:${NC}"
                    read -r CUSTOM_KEY_PATH
                    CUSTOM_KEY_PATH="${CUSTOM_KEY_PATH/#\~/$HOME}"
                    if [ -f "$CUSTOM_KEY_PATH" ]; then
                        SSH_KEY="$CUSTOM_KEY_PATH"
                    else
                        echo -e "${RED}Key file not found: ${CUSTOM_KEY_PATH}${NC}"; exit 1
                    fi
                else
                    SSH_KEY="$DEFAULT_SSH_KEY"
                fi
            else
                echo -e "${YELLOW}Default SSH key not found: ${DEFAULT_SSH_KEY}${NC}"
                GENERATE_KEY=Y
                if [ -z "$PASSWORD" ]; then
                    echo -n -e "${YELLOW}Generate new SSH key? [Y/n]: ${NC}"
                    read -r GENERATE_KEY
                fi
                if [[ "$GENERATE_KEY" =~ ^[Nn]$ ]]; then
                    echo -e "${YELLOW}Enter path to your SSH public key:${NC}"
                    read -r CUSTOM_KEY_PATH
                    CUSTOM_KEY_PATH="${CUSTOM_KEY_PATH/#\~/$HOME}"
                    if [ -f "$CUSTOM_KEY_PATH" ]; then
                        SSH_KEY="$CUSTOM_KEY_PATH"
                    else
                        echo -e "${RED}Key file not found: ${CUSTOM_KEY_PATH}${NC}"; exit 1
                    fi
                else
                    # A default access list on the home makes it readable by the group, and ssh refuses it
                    if ssh-keygen -t ed25519 -f ~/.ssh/id_ed25519 -N "" -q && chmod 600 ~/.ssh/id_ed25519; then
                        SSH_KEY="$DEFAULT_SSH_KEY"
                        echo -e "${GREEN}SSH key generated: ${SSH_KEY}${NC}"
                    else
                        echo -e "${RED}Failed to generate SSH key${NC}"; exit 1
                    fi
                fi
            fi
            echo ""
        else
            SSH_KEY="${SSH_KEY/#\~/$HOME}"
            if [ ! -f "$SSH_KEY" ]; then
                echo -e "${RED}SSH key not found: ${SSH_KEY}${NC}"; exit 1
            fi
        fi
    fi

    if ! command -v sshpass &> /dev/null; then
        echo -e "${YELLOW}sshpass not found. Installing...${NC}"
        if sudo apt update -qq && sudo apt install -y -qq sshpass; then
            echo -e "${GREEN}sshpass installed${NC}"
        else
            echo -e "${RED}Failed to install sshpass${NC}"; exit 1
        fi
    fi
}

get_password() {
    if [ -z "$PASSWORD" ]; then
        echo -e "${YELLOW}Enter SSH password (used for all devices):${NC}"
        read -s PASSWORD
        echo ""
        [ -z "$PASSWORD" ] && echo -e "${RED}Password cannot be empty${NC}" && exit 1
    fi
}

# Why ssh did not get in: the last line it wrote.
ssh_failure() {
    local device=$1 said=$2 code=$3
    if [[ "$code" == 5 ]]; then
        # sshpass, asked for the password once more. A switch that asks
        # through PAM (TACACS+, RADIUS) gives no reason then.
        echo "Permission denied: this password was not accepted"
    elif [[ "$said" == *"REMOTE HOST IDENTIFICATION HAS CHANGED"* ]]; then
        echo "host key changed; if the switch was installed again or replaced: ssh-keygen -R $device"
    else
        grep -v 'ssh-copy-id: INFO: ' <<< "$said" | sed -n '/[^[:space:]]/h; ${x; s/.*ssh-copy-id: ERROR: //; p;}'
    fi
}

# A wrong password is a failed login on every switch, and where one server checks it for all of
# them (RADIUS, TACACS+, LDAP) fifty at once lock the account everywhere. So one switch is asked
# at a time until one takes it, and none any more after two refusals: each can count twice there, and
# many lock at the fifth. Three that neither take nor refuse it, as when that server does not answer,
# hold the others up no longer.
NOT_TRIED="not tried: two switches refused this password, and where one server checks it for all of them (RADIUS, TACACS+) more tries can lock the account"
may_try_password() {
    [[ ! -e "$TRIES/taken" ]] || return 0
    exec 9> "$TRIES/turn" && flock 9
    [[ ! -e "$TRIES/taken" ]] || { exec 9>&-; return 0; }
    [[ $(wc -l < "$TRIES/refused") -lt 2 ]] || { exec 9>&-; return 1; }
    [[ $(wc -l < "$TRIES/unclear") -lt 3 ]] || exec 9>&-
}
# 0: a switch took it, 5: one refused it, -: it was not asked for; any other status says nothing about it
password_said() {
    case "$1" in
        -) ;;
        0) touch "$TRIES/taken" ;;
        5) echo "$BASHPID" >> "$TRIES/refused" ;;
        *) echo "$BASHPID" >> "$TRIES/unclear" ;;
    esac
    exec 9>&-
}

process_device() {
    local device=$1
    local user=$2
    local hostname=$3
    local key_status="--"
    local sudo_status="--"
    local said code
    # The password goes through the environment and stdin. In a command every
    # user could read it in the list of processes, here and on the switch.
    local -x SSHPASS="$PASSWORD"

    # Step 1: SSH Key Distribution
    if $DO_KEY; then
        if said=$(ssh -o BatchMode=yes -o ConnectTimeout=5 -o LogLevel=ERROR "$user@$device" exit 2>&1); then
            key_status="${GREEN}EXISTS${NC}"
        elif [[ "$said" == "ssh: "* ]]; then
            # No connection: each further step would only wait for one again.
            echo -e "  ${hostname}\t${device}\tKey: ${RED}FAILED${NC} ($said)\tSudo: --"
            return
        elif ! may_try_password; then
            key_status="${RED}FAILED${NC} ($NOT_TRIED)"
        # A wrong password ends ssh-copy-id before it removes the folder it
        # makes in ~/.ssh, so that is not the ~/.ssh of this account.
        elif said=$(d=$(mktemp -d) && trap 'rm -rf -- "$d"' EXIT && mkdir -m 700 "$d/.ssh" &&
                HOME=$d timeout -k 5 60 sshpass -e ssh-copy-id -o StrictHostKeyChecking=no -o ConnectTimeout=10 -i "$SSH_KEY" "$user@$device" 2>&1 >/dev/null); then
            password_said 0
            key_status="${GREEN}SENT${NC}"
        else
            code=$?
            password_said "$code"
            key_status="${RED}FAILED${NC} ($(ssh_failure "$device" "$said" "$code"))"
        fi
    fi

    # Step 2: Passwordless Sudo Setup. Without the key each step would try the password again
    if $DO_SUDO && [[ "$key_status" != *FAILED* ]]; then
        local target="/etc/sudoers.d/10_$user"
        local -a on_switch=(timeout -k 5 60 sshpass -e ssh -o StrictHostKeyChecking=no -o ConnectTimeout=10 -o LogLevel=ERROR "$user@$device")
        # Asked first: a sudo that wants no password would leave it in the file.
        if ssh -o BatchMode=yes -o StrictHostKeyChecking=no -o ConnectTimeout=10 -o LogLevel=ERROR "$user@$device" \
                "sudo -n true" < /dev/null 2>/dev/null; then
            sudo_status="${GREEN}OK${NC}"
        elif ! may_try_password; then
            sudo_status="${RED}FAILED${NC} ($NOT_TRIED)"
        elif said=$("${on_switch[@]}" "sudo -n true" < /dev/null 2>&1); then
            password_said -
            sudo_status="${GREEN}OK${NC}"
        elif code=$?; [[ "$code" == 5 ]]; then
            password_said 5
            sudo_status="${RED}FAILED${NC} ($(ssh_failure "$device" "$said" 5))"
        elif said=$(printf '%s\n' "$PASSWORD" "$user ALL=(ALL) NOPASSWD:ALL" | "${on_switch[@]}" \
                "sudo -S -p '' /bin/sh -c 'cat > $target && chmod 440 $target'" 2>&1); then
            password_said 0
            sudo_status="${GREEN}OK${NC}"
        else
            code=$?
            [[ "$said" != *"try again"* && "$said" != *"incorrect password"* ]] || code=5
            password_said "$code"
            sudo_status="${RED}FAILED${NC} ($(ssh_failure "$device" "$said" "$code"))"
        fi
    fi

    echo -e "  ${hostname}\t${device}\tKey: ${key_status}\tSudo: ${sudo_status}"
}

main() {
    echo -e "${BLUE}NFA SSH Key + Sudo Setup${NC}"
    echo "=================================="

    check_dependencies
    get_password

    TRIES=$(mktemp -d) && touch "$TRIES/refused" "$TRIES/unclear" || exit 1
    local total=${#devices[@]}
    echo -e "${BLUE}Processing $total devices...${NC}"
    echo ""

    local supports_wait_n=true
    if ! ( : & wait -n ) 2>/dev/null; then
        supports_wait_n=false
    fi

    local job_count=0
    # In another order each time: two with a password of their own may not hold up all the others for good
    for device in $(printf '%s\n' "${!devices[@]}" | shuf); do
        IFS=' ' read -r user hostname <<< "${devices[$device]}"
        process_device "$device" "$user" "$hostname" &
        ((job_count++))

        # Limit parallel jobs
        if [ $job_count -ge $MAX_PARALLEL ]; then
            if [[ "$supports_wait_n" == "true" ]]; then
                wait -n 2>/dev/null || true
                ((job_count--))
            else
                # Bash without wait -n: drain the whole batch before refilling.
                wait || true
                job_count=0
            fi
        fi
    done

    wait || true
    rm -rf -- "$TRIES"

    echo ""
    echo "=================================="
    echo -e "${GREEN}Done. Test: ssh <user>@<device> 'sudo whoami'${NC}"
}

main "$@"
