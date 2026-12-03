#!/usr/bin/env python3
"""Setup > NetAgent: check and unpack a NetAgent archive.

NetAgent is installed from one .tar.gz that holds its two code files and the
pages of its web UI, the archive its own guide makes with `git archive` (see
"Without git" in NetAgent's README). Setup uploads that archive; the job that
installs it runs this file as the NFA service user:

    python3 netagent_setup.py stage ARCHIVE DIRECTORY

unpacks the archive into DIRECTORY, checks that the parts NetAgent needs are
there, and prints the directory that holds them. Anything else ends with one
line on stderr and status 1, and nothing of the archive is used.

    python3 netagent_setup.py unit-runs UNIT DIRECTORY

prints the program netagent.service starts and ends with status 0 when that
is DIRECTORY/netagent, with status 4 when it is another one: a service that
runs NetAgent from somewhere else was not installed here and is left alone.
Status 3, and nothing printed, says that no such unit is installed.
"""

import os
import pathlib
import re
import shlex
import shutil
import sys
import tarfile

# What the service needs to start and to serve its pages.
REQUIRED = ("netagent", "netagent_part2.py", "web/app.html", "web/login.html", "web/requester.html")
MAX_MEMBERS = 5000
MAX_MEMBER_BYTES = 64 * 1024 * 1024
MAX_TOTAL_BYTES = 256 * 1024 * 1024


class ArchiveError(ValueError):
    """The archive cannot be used; the message says why."""


def _parts(name):
    if not isinstance(name, str) or not name or "\\" in name or "\x00" in name:
        raise ArchiveError("the archive holds an unsafe member name")
    path = pathlib.PurePosixPath(name)
    parts = tuple(part for part in path.parts if part not in ("", "."))
    if path.is_absolute() or ".." in parts or not parts:
        raise ArchiveError("the archive holds an unsafe member path: " + name[:160])
    if len(name) > 4096 or any(len(part.encode("utf-8")) > 255 for part in parts):
        raise ArchiveError("a member path of the archive is too long")
    return parts


def extract(archive_path, destination):
    """Unpack regular files and directories only, inside `destination`."""
    try:
        with tarfile.open(archive_path, mode="r:gz") as archive:
            members = archive.getmembers()
            if len(members) > MAX_MEMBERS:
                raise ArchiveError("the archive holds too many members")
            planned, seen, total = [], set(), 0
            for member in members:
                if member.isdir() and member.name.rstrip("/") in ("", "."):
                    continue
                parts = _parts(member.name)
                normalized = "/".join(parts)
                if normalized in seen:
                    raise ArchiveError("the archive holds a member twice: " + normalized[:160])
                seen.add(normalized)
                if not (member.isdir() or member.isfile()):
                    raise ArchiveError("links and devices are not accepted: " + normalized[:160])
                if member.size < 0 or member.size > MAX_MEMBER_BYTES:
                    raise ArchiveError("a member of the archive is too large: " + normalized[:160])
                total += member.size
                if total > MAX_TOTAL_BYTES:
                    raise ArchiveError("the archive unpacks to more than 256 MiB")
                planned.append((member, parts))
            root = os.path.realpath(destination)
            for member, parts in planned:
                target = os.path.join(root, *parts)
                parent = target if member.isdir() else os.path.dirname(target)
                os.makedirs(parent, mode=0o755, exist_ok=True)
                if os.path.commonpath((root, os.path.realpath(parent))) != root:
                    raise ArchiveError("a member of the archive leaves the directory it is unpacked in")
                if member.isdir():
                    continue
                source = archive.extractfile(member)
                if source is None:
                    raise ArchiveError("a member of the archive cannot be read")
                with source, open(target, "xb") as output:
                    shutil.copyfileobj(source, output, length=1024 * 1024)
                os.chmod(target, (member.mode & 0o777) or 0o644)
    except (OSError, tarfile.TarError) as exc:
        raise ArchiveError("the archive cannot be unpacked: %s" % exc) from exc


def find_source(directory):
    """The directory with NetAgent's files: the archive's root, or its one top directory."""
    candidates = [directory]
    try:
        entries = sorted(os.listdir(directory))
    except OSError as exc:
        raise ArchiveError("the unpacked archive cannot be read: %s" % exc) from exc
    if len(entries) == 1 and os.path.isdir(os.path.join(directory, entries[0])):
        candidates.append(os.path.join(directory, entries[0]))
    for candidate in candidates:
        if os.path.isfile(os.path.join(candidate, REQUIRED[0])):
            missing = [name for name in REQUIRED
                       if not os.path.isfile(os.path.join(candidate, *name.split("/")))]
            if missing:
                raise ArchiveError("the archive lacks " + ", ".join(missing)
                                   + ": copy the code files and web/ of one version together")
            return candidate
    raise ArchiveError("this is not a NetAgent archive: it has no file named netagent")


def stage(archive_path, destination):
    extract(archive_path, destination)
    return find_source(destination)


SYSTEM_UNIT_DIRECTORY = "/etc/systemd/system"
# Where systemd reads drop-ins of a unit of /etc/systemd/system besides
# its own directory, the ones it prefers first.
_OTHER_UNIT_DIRECTORIES = ("/run/systemd/system", "/usr/local/lib/systemd/system",
                           "/usr/lib/systemd/system", "/lib/systemd/system")


def _exec_start(lines, command):
    """The ExecStart the [Service] section of these lines leaves `command` as."""
    section = ""
    for line in lines:
        line = line.strip()
        if line.startswith("[") and line.endswith("]"):
            section = line
        elif section == "[Service]" and line.startswith("ExecStart="):
            command = line[len("ExecStart="):].strip()  # an empty one resets it
    return command


def installed_unit(unit_path):
    """The unit file systemd loads under the name of `unit_path`; "" without one.

    A unit of /etc/systemd/system that is not there may still be one a
    package installed: systemd then takes it from its other directories.
    """
    if os.path.isfile(unit_path):
        return unit_path
    directory, name = os.path.split(unit_path)
    if directory == SYSTEM_UNIT_DIRECTORY:
        for place in _OTHER_UNIT_DIRECTORIES:
            if os.path.isfile(os.path.join(place, name)):
                return os.path.join(place, name)
    return ""


def _unit_files(unit_path):
    """The unit file, then its drop-ins in the order systemd applies them."""
    directory, name = os.path.split(unit_path)
    places = [directory]
    if directory == SYSTEM_UNIT_DIRECTORY:
        places += _OTHER_UNIT_DIRECTORIES
    dropins = {}
    for place in reversed(places):  # the preferred directory has the last word on a name
        try:
            names = os.listdir(os.path.join(place, name + ".d"))
        except OSError:
            continue
        for found in names:
            if found.endswith(".conf"):
                dropins[found] = os.path.join(place, name + ".d", found)
    return [installed_unit(unit_path) or unit_path] + [dropins[found] for found in sorted(dropins)]


def _loaded_command(unit_path):
    """The command systemd has loaded for the unit: what a restart starts."""
    if os.path.dirname(unit_path) != SYSTEM_UNIT_DIRECTORY:
        return ""
    try:
        import subprocess
        shown = subprocess.run(
            ["systemctl", "show", "-p", "ExecStart", os.path.basename(unit_path)],
            capture_output=True, text=True, timeout=10).stdout
    except (OSError, ValueError, subprocess.SubprocessError):
        return ""
    found = re.search(r"argv\[\]=(.*?) ; ", shown)
    return found.group(1).strip() if found else ""


def unit_executable(unit_path, loaded=_loaded_command):
    """The program a unit starts; "" when it names none.

    What systemd has loaded decides, where it tells: that is what a restart
    starts. Otherwise the unit file and its drop-ins are read: an
    ExecStart in netagent.service.d/override.conf replaces the unit's own.
    The unit is the one systemd takes under that name (installed_unit).
    """
    command = loaded(unit_path) if loaded else ""
    if not command:
        for index, path in enumerate(_unit_files(unit_path)):
            try:
                with open(path, encoding="utf-8", errors="replace") as handle:
                    command = _exec_start(handle.read().splitlines(), command)
            except OSError:
                if index == 0:
                    return ""
    try:
        words = shlex.split(command)
    except ValueError:
        return ""
    if not words:
        return ""
    words[0] = words[0].lstrip("-@:+!")
    # NetAgent itself, also when the unit starts it through an interpreter
    for word in words:
        if os.path.basename(word) == "netagent":
            return word
    return words[0]


def unit_runs(unit_path, directory):
    """Whether the unit starts the NetAgent of `directory`."""
    program = unit_executable(unit_path)
    return bool(program) and os.path.realpath(program) == os.path.realpath(
        os.path.join(directory, "netagent"))


# The job Setup starts as the NFA service user. The first lines keep the
# bookkeeping every Setup job keeps (see reserve_background_job in
# setup-api.sh): who runs it, and that the slot is free again afterwards.
INSTALL_SCRIPT = r"""#!/usr/bin/env bash
ACTIVE="__ACTIVE__"
PIDFILE="__PID__"
JOB_ID="__JOB__"
START_TIME=$(awk '{print $22}' "/proc/$$/stat" 2>/dev/null || true)
if [[ "$START_TIME" =~ ^[1-9][0-9]*$ ]]; then
    printf '%s %s %s\n' "$JOB_ID" "$$" "$START_TIME" > "$PIDFILE"
else
    printf '%s %s\n' "$JOB_ID" "$$" > "$PIDFILE"
fi
finish_job() { rc=$?; case "${ARCHIVE:-}" in /tmp/nfa-upload-src.*.tar.gz) rm -f -- "$ARCHIVE";; esac; exec 8>"${ACTIVE%.active}.start.lock"; if flock -x 8; then current=$(cat "$ACTIVE/job_id" 2>/dev/null || true); if [ "$current" = "$JOB_ID" ]; then rm -f "$PIDFILE" "$ACTIVE/job_id" "$ACTIVE/created"; rmdir "$ACTIVE" 2>/dev/null || true; fi; fi; trap - EXIT; exit "$rc"; }
trap finish_job EXIT
ARCHIVE="__ARCHIVE__"
LOG="__LOG__"
HELPER="__HELPER__"
DEST="__DEST__"
UNIT="__UNIT__"
# Set in a container only: where nfa-netagent-service leaves the process id
# of the NetAgent it runs, and where that NetAgent's output goes.
SUPERVISOR_PID="__SUPERVISOR_PID__"
SERVICE_LOG="__SERVICE_LOG__"
(
  STAGE=""
  trap '[ -z "$STAGE" ] || rm -rf "$STAGE"' EXIT
  echo "=== NetAgent install $(date) ==="
  if [ ! -f "$ARCHIVE" ]; then
    echo "ERROR: the uploaded archive is not there (or not readable by $(whoami)): $ARCHIVE"
    exit 1
  fi
  # A checkout is updated by git: files copied over it would leave it with
  # changes that NetAgent's own update then refuses to pull over.
  if [ -e "$DEST/.git" ]; then
    echo "ERROR: $DEST is a git checkout of NetAgent. Update it with NetAgent itself (./netagent --update, or Update in its web UI); nothing was changed."
    exit 1
  fi
  # A service that runs NetAgent from somewhere else was not installed
  # here: its restart would start the version it has, not the one copied.
  # The helper looks where systemd does: a unit a package left outside
  # /etc/systemd/system is that service as well.
  service=""
  if [ -z "$SUPERVISOR_PID" ]; then
    RUNS="$(python3 "$HELPER" unit-runs "$UNIT" "$DEST")"
    case $? in
      0) service=yes ;;
      3) ;;
      *)
        echo "ERROR: netagent.service runs ${RUNS:-another program}, not $DEST/netagent. That NetAgent was not installed from this page: update it where it is installed; nothing was changed."
        exit 1 ;;
    esac
  fi
  STAGE="$(mktemp -d "$HOME/.nfa-netagent-src.XXXXXXXX")" || exit 12
  echo "--- checking and unpacking the archive ---"
  SRC="$(python3 "$HELPER" stage "$ARCHIVE" "$STAGE")" || exit 1
  chmod +x "$SRC/netagent" || exit 12
  # netagent holds the SHA-256 of the code file beside it and refuses to
  # start with another one: this is what proves the archive is one version.
  echo "--- starting NetAgent once from the archive ---"
  STARTED="$(cd "$SRC" && NO_COLOR=1 python3 ./netagent --version 2>&1)"
  VERSION="$(printf '%s\n' "$STARTED" | tail -n 1)"
  case "$VERSION" in
    netagent\ *) echo "$VERSION" ;;
    *)
      printf '%s\n' "$STARTED" | tail -n 5
      echo "ERROR: NetAgent does not start from this archive; nothing was installed"
      exit 1 ;;
  esac
  mkdir -p "$DEST" || { echo "ERROR: cannot create $DEST"; exit 12; }
  echo "--- copying into $DEST (reports/, .netagent/ and netagent.conf stay as they are) ---"
  # The new files are complete below $DEST before one installed file is
  # touched, and each is then put in place by a rename: a copy that fails
  # half-way leaves the installed version as it was, and one that does not
  # start afterwards, or whose service does not come up, is taken back.
  rm -rf -- "$DEST"/.nfa-new.* "$DEST"/.nfa-old.* 2>/dev/null
  NEW="$DEST/.nfa-new.$$"
  OLD="$DEST/.nfa-old.$$"
  placed=()
  put_back() {
    local name
    for name in "${placed[@]}"; do
      rm -rf -- "$DEST/$name"
      if [ -e "$OLD/$name" ] || [ -L "$OLD/$name" ]; then mv -- "$OLD/$name" "$DEST/$name"; fi
    done
    rm -rf -- "$NEW" "$OLD"
  }
  if ! mkdir "$NEW" "$OLD" || ! cp -a "$SRC"/. "$NEW"/; then
    rm -rf -- "$NEW" "$OLD"
    echo "ERROR: could not copy NetAgent into $DEST; what was installed there was not touched"
    exit 1
  fi
  failed=""
  while IFS= read -r -d '' entry; do
    name="${entry##*/}"
    case "$name" in
      # What NetAgent and this page keep there is never the archive's.
      reports|.netagent|netagent.conf|.nfa-service|.etc) continue ;;
    esac
    if [ -e "$DEST/$name" ] || [ -L "$DEST/$name" ]; then
      mv -- "$DEST/$name" "$OLD/$name" || { failed="$name"; break; }
    fi
    placed+=("$name")
    mv -- "$entry" "$DEST/$name" || { failed="$name"; break; }
  done < <(find "$NEW" -mindepth 1 -maxdepth 1 -print0)
  if [ -z "$failed" ]; then
    INSTALLED="$(cd "$DEST" && NO_COLOR=1 python3 ./netagent --version 2>&1 | tail -n 1)"
    [ "$INSTALLED" = "$VERSION" ] || failed="netagent --version"
  fi
  if [ -n "$failed" ]; then
    put_back
    echo "ERROR: could not put NetAgent in place in $DEST ($failed); what was installed there was put back"
    exit 1
  fi
  rm -rf -- "$NEW"
  # The files that were installed stay in $OLD until NetAgent runs from the
  # new ones: a version that does not come up is taken back to them.
  previous=""
  [ ! -e "$OLD/netagent" ] || previous=yes
  cd "$DEST" || exit 12
  if [ -n "$SUPERVISOR_PID" ]; then
    # No systemd in a container: nfa-netagent-service runs NetAgent once it
    # is enabled, and starts it again at once when a restart is asked for.
    echo "--- enabling NetAgent; the container starts it ---"
    old="$(cat "$SUPERVISOR_PID" 2>/dev/null || true)"
    mkdir -p "$DEST/.nfa-service" && : > "$DEST/.nfa-service/restart" && : > "$DEST/.nfa-service/enabled" \
      || { echo "ERROR: could not write $DEST/.nfa-service"; exit 12; }
    [ -z "$old" ] || kill "$old" 2>/dev/null || true
    rc=1
    for attempt in $(seq 1 "${NETAGENT_START_ATTEMPTS:-45}"); do
      sleep "${NETAGENT_START_PAUSE:-2}"
      new="$(cat "$SUPERVISOR_PID" 2>/dev/null || true)"
      if [ -n "$new" ] && [ "$new" != "$old" ] && kill -0 "$new" 2>/dev/null; then rc=0; break; fi
    done
    if [ "$rc" -eq 0 ]; then
      # What it prints arrives after the process is there. The container
      # writes a line of its own into the log before every start: wait, for
      # a limited time, until something follows the last one.
      marked() { grep -q '^=== NetAgent start ' "$SERVICE_LOG" 2>/dev/null; }
      printed() { awk '/^=== NetAgent start /{mark=NR} END{exit !(mark && NR>mark)}' "$SERVICE_LOG" 2>/dev/null; }
      said=unknown
      if marked; then
        said=no
        for attempt in $(seq 1 "${NETAGENT_SAID_ATTEMPTS:-15}"); do
          if printed; then said=yes; break; fi
          sleep "${NETAGENT_START_PAUSE:-2}"
        done
      fi
      if [ "$said" = no ]; then
        echo "--- NetAgent is running (pid $new); it has printed nothing yet, see $SERVICE_LOG ---"
      else
        echo "--- NetAgent is running (pid $new); what it printed at its start: ---"
        sleep "${NETAGENT_START_PAUSE:-2}"
        if [ "$said" = yes ]; then
          awk '/^=== NetAgent start /{n=0; next} {line[++n]=$0} END{for(i=1;i<=n;i++) print line[i]}' "$SERVICE_LOG" 2>/dev/null
        else
          cat "$SERVICE_LOG" 2>/dev/null
        fi | tail -n 40 | sed 's/\x1b\[[0-9;]*m//g'
      fi
      # One that ended at its start is no install.
      kill -0 "$new" 2>/dev/null || rc=1
    fi
    if [ "$rc" -eq 0 ]; then
      rm -rf -- "$OLD"
    elif [ -n "$previous" ]; then
      put_back
      : > "$DEST/.nfa-service/restart"
      running="$(cat "$SUPERVISOR_PID" 2>/dev/null || true)"
      [ -z "$running" ] || kill "$running" 2>/dev/null || true
      echo "ERROR: the container did not start $VERSION; the version that was installed was put back and is started again; see $SERVICE_LOG"
    else
      echo "ERROR: the container did not start NetAgent; see $SERVICE_LOG"
    fi
    exit "$rc"
  fi
  # Whether netagent.service stays up: active at ${NETAGENT_STEADY_CHECKS:-3}
  # looks in a row. Its unit is of Type=simple, which is active the moment
  # it is started, also when NetAgent ends a second later (systemd then
  # waits before it starts it again): one look is no proof. STATE is the
  # last answer, the one the result of this job is decided by.
  STATE=""
  stays_up() {
    local attempt steady=0
    for attempt in $(seq 1 "${NETAGENT_START_ATTEMPTS:-10}"); do
      STATE="$(systemctl is-active netagent 2>/dev/null)"
      if [ "$STATE" = "active" ]; then
        steady=$((steady + 1))
        [ "$steady" -lt "${NETAGENT_STEADY_CHECKS:-3}" ] || return 0
      else
        steady=0
      fi
      sleep "${NETAGENT_START_PAUSE:-2}"
    done
    return 1
  }
  if [ -n "$service" ]; then
    echo "--- the service is installed already: restarting it ---"
    sudo -n systemctl restart netagent 2>&1
    rc=$?
    if [ "$rc" -eq 0 ]; then
      # A restart is accepted at once; the service that does not stay up
      # is the result of this job.
      stays_up || rc=1
    fi
    if [ "$rc" -eq 0 ]; then
      rm -rf -- "$OLD"
    else
      echo "ERROR: netagent.service did not come up with $VERSION; see: journalctl -u netagent"
      if [ -n "$previous" ]; then
        put_back
        echo "--- the version that was installed was put back: restarting it ---"
        sudo -n systemctl restart netagent 2>&1
        if stays_up; then
          echo "--- netagent.service runs the version that was installed again ---"
        else
          echo "ERROR: netagent.service did not come up with the version that was installed either"
        fi
      fi
    fi
  else
    echo "--- ./netagent --install ---"
    NO_COLOR=1 ./netagent --install 2>&1 | sed 's/\x1b\[[0-9;]*m//g'
    rc=${PIPESTATUS[0]}
    rm -rf -- "$OLD"
    # The installer ends once the service is started; one that does not
    # stay up is no install.
    if [ "$rc" -eq 0 ] && ! stays_up; then
      rc=1
      echo "ERROR: netagent.service was installed and did not come up; see: journalctl -u netagent"
    fi
  fi
  [ -n "$STATE" ] || STATE="$(systemctl is-active netagent 2>/dev/null || true)"
  echo "--- netagent.service: $STATE (exit $rc) ---"
  exit "$rc"
) >> "$LOG" 2>&1
rc=$?
printf '__NFA_DONE__:%s\n' "$rc" >> "$LOG"
exit "$rc"
"""

UNIT_PATH = "/etc/systemd/system/netagent.service"
_PLAIN_PATH = re.compile(r"^/[A-Za-z0-9._/-]+$")


def render_install_script(*, archive, log, helper, destination, active, pid, job, unit=UNIT_PATH,
                          supervisor_pid="", service_log=""):
    """The job script with its paths filled in. Every path is a plain one.

    `supervisor_pid` and `service_log` are given in a container, where
    nfa-netagent-service runs NetAgent instead of systemd.
    """
    values = {"__ARCHIVE__": archive, "__LOG__": log, "__HELPER__": helper,
              "__DEST__": destination, "__ACTIVE__": active, "__PID__": pid,
              "__UNIT__": unit, "__SUPERVISOR_PID__": supervisor_pid,
              "__SERVICE_LOG__": service_log}
    optional = ("__SUPERVISOR_PID__", "__SERVICE_LOG__")
    if bool(supervisor_pid) != bool(service_log):
        raise ValueError("the supervisor's pid file and log are given together")
    for name, value in values.items():
        if name in optional and value == "":
            continue
        if not isinstance(value, str) or not _PLAIN_PATH.match(value) or ".." in value:
            raise ValueError("unsafe path for %s" % name.strip("_").lower())
    if not re.fullmatch(r"[a-f0-9]{32}", job or ""):
        raise ValueError("unsafe job id")
    script = INSTALL_SCRIPT.replace("__JOB__", job)
    for name, value in values.items():
        script = script.replace(name, value)
    return script


def main(argv):
    if len(argv) == 4 and argv[1] == "unit-runs":
        if not installed_unit(argv[2]):
            return 3
        print(unit_executable(argv[2]))
        return 0 if unit_runs(argv[2], argv[3]) else 4
    if len(argv) != 4 or argv[1] != "stage":
        print("usage: netagent_setup.py stage ARCHIVE DIRECTORY", file=sys.stderr)
        return 2
    try:
        print(stage(argv[2], argv[3]))
    except ArchiveError as exc:
        print("ERROR: %s" % exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
