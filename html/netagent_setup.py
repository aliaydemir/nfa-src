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
"""

import os
import pathlib
import re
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
  cp -a "$SRC"/. "$DEST"/ || { echo "ERROR: could not copy NetAgent into $DEST"; exit 1; }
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
      echo "--- NetAgent is running (pid $new); what it printed at its start: ---"
      sleep "${NETAGENT_START_PAUSE:-2}"
      tail -n 40 "$SERVICE_LOG" 2>/dev/null | sed 's/\x1b\[[0-9;]*m//g'
    else
      echo "ERROR: the container did not start NetAgent; see $SERVICE_LOG"
    fi
    exit "$rc"
  fi
  if [ -f "$UNIT" ]; then
    echo "--- the service is installed already: restarting it ---"
    sudo -n systemctl restart netagent 2>&1
    rc=$?
  else
    echo "--- ./netagent --install ---"
    NO_COLOR=1 ./netagent --install 2>&1 | sed 's/\x1b\[[0-9;]*m//g'
    rc=${PIPESTATUS[0]}
  fi
  echo "--- netagent.service: $(systemctl is-active netagent 2>/dev/null || true) (exit $rc) ---"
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
