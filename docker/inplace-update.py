#!/usr/bin/env python3
"""Put a newer NFA release into the container it runs in.

A container cannot replace its image, but the files of NFA in it can be
replaced. Setup → Update NFA does that in two parts:

  stage    While NFA runs: check the release, lay its files out beside the
           running ones (docker/app-layout.sh of the release, the steps of the
           Dockerfile under another root) and note that an update is waiting.
           Nothing of the running NFA is touched. The container is then
           started again.

  boot     First thing of the next start, before any service runs: put the
           files in place and hand over to the start script of the release.
           The files they replace are kept until the release has started.
           If its first start does not get as far as a web server that
           answers, the start after it puts the old files back. Where that
           fails, their copy is kept and every later start tries again.

  renew    Just before the web server of that start: the page that follows the
           update keeps waiting for its end.

  started  Once the web server of a start answers: an update that got this
           far is kept. Also writes down which NFA last used the data of
           this deployment, so that a container created again from an older
           image is noticed.

The image is not changed. A container that is created again runs the NFA of
its image; that is also the way back from an update made here.

What is replaced: the web root and the service tree as a whole, except what
is mounted there and the directories that hold data; the commands and the
root-owned programs file by file; the nginx site and the start script. A
tree that is itself on a volume is not replaced: the release is refused.

Between releases three things have to stay as they are: the arguments of
docker/app-layout.sh, the keys of state.json that "stage" of one release
writes and "boot" of the next reads (state, from, to, log, job), and
docker/IMAGE_LEVEL being one whole number.
"""

import argparse
import fcntl
import hashlib
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import time

STATE_DIR = '/var/lib/nfa-inplace'
IMAGE_LEVEL = 'usr/local/share/nfa/image-level'
IMAGE_VERSION = 'usr/local/share/nfa/image-version'
RUNNING_VERSION = 'var/www/html/VERSION'
CONFIG_DIR = 'home/nfa/nfa/config'
# The highest NFA that has started with the data of this deployment.
DATA_VERSION = 'home/nfa/nfa/system-config/.nfa-version'

# Replaced as a whole.
TREES = ('var/www/html', 'home/nfa/nfa')
# Never touched inside them, mounted or not: what the guide puts on volumes.
KEEP = frozenset((
    'home/nfa/nfa/monitor-results',
    'home/nfa/nfa/lldp-results',
    'home/nfa/nfa/alert-states',
    'home/nfa/nfa/system-config',
    'home/nfa/nfa/config',
    'var/www/html/configs',
    'var/www/html/hstr',
    'var/www/html/generated_config_folder',
    'var/www/html/provision-uploads',
))
# A standalone Assets refresh can be newer than the last full collection.
# Preserve its two reports across both applying and rolling back a release.
ASSET_REPORTS = frozenset(('home/nfa/nfa/assets.ini', 'var/www/html/assets.ini'))
# Older daemons recorded completed requests in the service tree. The requests
# themselves survive its replacement. Keep these records for the new daemon's
# legacy lookup, including a request completed just before the restart.
LEGACY_TRIGGER_MARKS = frozenset((
    'home/nfa/nfa/.last_monitor_trigger_check',
    'home/nfa/nfa/.last_configs_trigger_check',
    'home/nfa/nfa/.last_transceiver_trigger_check',
    'home/nfa/nfa/.last_monitor_trigger_check.retry',
    'home/nfa/nfa/.last_configs_trigger_check.retry',
))
# Replaced file by file: other programs live in these directories too.
FILE_DIRS = ('usr/local/bin', 'usr/local/libexec')
START_SCRIPT = 'docker-entrypoint.sh'
FILES = ('etc/nginx/sites-available/nfa', START_SCRIPT)
# The start script down to this line is part of the image (see there).
HOOK_ENDS = '# ─── update hook ends ───\n'
# Files of earlier releases that this one no longer has, as paths inside
# FILE_DIRS. They are removed when the release is put in place.
RETIRED = ()

VERSION_RE = re.compile(r'\A[0-9]+(?:\.[0-9]+){1,3}\Z')
# States in which the container's files are between two releases.
BETWEEN = ('applying', 'started')
REEXEC = 10
HOST_UPDATE = 'Update on the host that runs the container, with the steps under Updating in DOCKER.md.'


class Refused(Exception):
    """The release is not put in; the message says why."""


def say(text):
    print(text, flush=True)


def read_text(path):
    try:
        with open(path, encoding='utf-8') as handle:
            return handle.read()
    except (OSError, UnicodeError):
        return ''


def read_version(path):
    # Only a missing note (first boot) or invalid text can be replaced.
    # A failed read must not authorize an older release or rewrite the note.
    try:
        with open(path, encoding='utf-8') as handle:
            text = handle.read().strip()
    except (FileNotFoundError, UnicodeError):
        return ''
    except OSError as error:
        raise Refused(f'Cannot read version at {path}: {error}. Retry the operation.') from error
    return text if VERSION_RE.match(text) else ''


def version_key(text):
    return tuple(int(part) for part in text.split('.'))


def start_script_head(path):
    """The start script from its first line to the end of the update hook."""
    text = read_text(path)
    end = text.find(HOOK_ENDS)
    return text[:end + len(HOOK_ENDS)] if end > 0 else ''


def read_level(path):
    text = read_text(path).strip()
    return int(text) if re.fullmatch(r'[1-9][0-9]{0,5}', text) else None


def write_atomic(path, text, mode):
    temporary = f'{path}.new'
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(descriptor, 'w', encoding='utf-8') as handle:
        handle.write(text)
        handle.flush()
        os.fsync(handle.fileno())
    os.chmod(temporary, mode)
    os.replace(temporary, path)
    sync_directory(os.path.dirname(path))


def sync_directory(path):
    """Make a rename or a removal in this directory last through a power loss."""
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def mount_points():
    """Where something is mounted in this container."""
    points = set()
    source = os.environ.get('NFA_INPLACE_MOUNTINFO', '/proc/self/mountinfo')
    try:
        with open(source, encoding='utf-8') as handle:
            lines = handle.read().splitlines()
    except (OSError, UnicodeError) as error:
        raise Refused(f'Could not verify container mounts: {error}') from error
    for line in lines:
        fields = line.split(' ')
        if len(fields) < 6 or not fields[4].startswith('/'):
            raise Refused('Invalid container mount table.')
        point = re.sub(r'\\([0-7]{3})', lambda match: chr(int(match.group(1), 8)), fields[4])
        points.add(os.path.normpath(point))
    if not points:
        raise Refused('Empty container mount table.')
    return points


def is_mounted(path, mounts):
    if os.path.islink(path):
        return False
    parent = os.path.realpath(os.path.dirname(path))
    return os.path.join(parent, os.path.basename(path)) in mounts


class Deployment:
    """The paths of one container; another root and state directory in the tests."""

    def __init__(self, root='/', state_dir=STATE_DIR, mounts=None):
        self.root = os.path.realpath(root)
        self.state_dir = state_dir
        self._mounts = mounts
        self.pending = os.path.join(state_dir, 'pending', 'root')
        self.pending_complete = os.path.join(state_dir, 'pending', 'complete')
        self.previous = os.path.join(state_dir, 'previous')
        self.previous_complete = os.path.join(state_dir, 'previous', 'complete')
        self.tool = os.path.join(state_dir, 'tool.py')

    def live(self, relative):
        return os.path.join(self.root, relative)

    @property
    def mounts(self):
        # On rollback, record the protected state before any fallible read.
        if self._mounts is None:
            self._mounts = mount_points()
        return self._mounts

    # ── state ──
    def state(self):
        # This record owns the recovery tree. Do not use read_text(), which
        # treats I/O errors like an unconfigured optional setting.
        try:
            with open(os.path.join(self.state_dir, 'state.json'), encoding='utf-8') as handle:
                value = json.load(handle)
        except FileNotFoundError as error:
            if os.path.lexists(self.previous):
                raise Refused('Missing update state. Keeping the rollback files.') from error
            return {}
        except (OSError, ValueError) as error:
            raise Refused(f'Cannot read update state ({error}). Keeping the recovery files.') from error
        if not isinstance(value, dict) or value.get('state') not in (
                'preparing', 'pending', 'applying', 'started', 'restoring', 'active', 'failed'):
            raise Refused('Invalid update state. Keeping the recovery files.')
        if value.get('state') == 'applying' and value.pop('restoring', False):
            value['state'] = 'restoring'
        return value

    def write_state(self, state):
        os.makedirs(self.state_dir, mode=0o755, exist_ok=True)
        # A failed restore can leave the old entrypoint and helper in place.
        # Through 0.1.12 'started' removes the backup and tool.py for any
        # unfamiliar state. Use its protected 'applying' state on disk, with
        # the direction for the next boot. The UI still sees 'restoring'.
        saved = dict(state, state='applying', restoring=True) if state['state'] == 'restoring' else state
        write_atomic(os.path.join(self.state_dir, 'state.json'),
                     json.dumps(saved, indent=1, sort_keys=True) + '\n', 0o600)
        try:
            self.write_status(state)
        except (OSError, Refused) as exc:
            if state['state'] in ('failed', 'restoring'):
                # The rollback decision is durable. Finish its job log even
                # when the public copy cannot be published yet.
                say(f'⚠ Could not publish rollback status ({exc}).')
                return
            if state['state'] != 'pending':
                raise
            # The rename above has already committed the next boot. Never
            # tell Setup to terminate the job as failed after that decision.
            try:
                self.write_status(state)
            except (OSError, Refused) as retry:
                say(f'⚠ Update prepared. Public status unavailable ({exc}, {retry}). '
                    'Restart to apply the prepared release.')

    def write_status(self, state=None):
        """What the web UI may know; it cannot read state.json."""
        state = self.state() if state is None else state
        running = read_version(self.live(RUNNING_VERSION))
        data = read_version(self.live(DATA_VERSION))
        status = {
            'image_version': read_version(self.live(IMAGE_VERSION)),
            'image_level': read_level(self.live(IMAGE_LEVEL)),
            'version': running,
            'data_version': data,
            'behind_data': bool(running and data and version_key(running) < version_key(data)),
            'last': {key: state[key] for key in ('state', 'from', 'to', 'at', 'reason')
                     if key in state},
        }
        os.makedirs(self.state_dir, mode=0o755, exist_ok=True)
        write_atomic(os.path.join(self.state_dir, 'status.json'),
                     json.dumps(status, indent=1, sort_keys=True) + '\n', 0o644)
        return status

    def log_rollback(self, state, message):
        state = dict(state, failure_log_pending=True)
        self.write_state(state)
        # The next 'started' callback may be from an older release. Retry a
        # transient log error before handing control to the restored helper.
        for _ in range(2):
            if self.log(state, message, done=1) is not False:
                state.pop('failure_log_pending')
                self.write_state(state)
                return

    def log(self, state, text, done=None):
        """Report progress. Confirmation retries incomplete terminal writes."""
        say(text)
        path, job = state.get('log'), state.get('job')
        if not isinstance(path, str) or not os.path.isabs(path):
            return
        if not isinstance(job, str) or not re.fullmatch(r'[a-f0-9]{32}', job):
            return
        # Setup replaces the log for each new job. Check the marker and
        # append on one descriptor so late callbacks stay with their job.
        try:
            descriptor = os.open(path, os.O_RDWR | os.O_APPEND | os.O_NONBLOCK |
                                 getattr(os, 'O_NOFOLLOW', 0))
            try:
                if not stat.S_ISREG(os.fstat(descriptor).st_mode):
                    return
                marker = f'__NFA_JOB__:{job}\n'.encode()
                if os.pread(descriptor, len(marker), 0) != marker:
                    return
                message = text.rstrip('\n') + '\n'
                if done is not None:
                    end = f'__NFA_DONE__:{done}\n'
                    offset = os.fstat(descriptor).st_size - len(end)
                    if offset >= 0 and os.pread(descriptor, len(end), offset) == end.encode():
                        # The previous write may be visible even though its
                        # fsync failed or the writer stopped before syncing.
                        os.fsync(descriptor)
                        return
                    message += end
                payload = memoryview(message.encode())
                while payload:
                    written = os.write(descriptor, payload)
                    if not written:
                        raise OSError('short write to update log')
                    payload = payload[written:]
                if done is not None:
                    os.fsync(descriptor)
            finally:
                os.close(descriptor)
        except FileNotFoundError:
            return  # Setup may already have retired the log.
        except OSError as error:
            if done == 1:
                return False  # Retry after the old application is running.
            if done == 0:
                # The active state is committed. Keep stages until the
                # entrypoint retries this job and its marker is confirmed.
                raise Refused(f'Could not confirm update in the job log: {error}') from error

    def renew_job(self, state):
        """Have Setup wait for the end of this job once its web server is back.

        The restart ended the process of the job, and Setup calls a job without
        one interrupted when its place is two minutes old. The download or this
        start alone can take longer, and 'started' writes the end only after
        the web server has answered.
        """
        path, job = state.get('log'), state.get('job')
        if not isinstance(path, str) or not os.path.isabs(path):
            return
        nofollow = getattr(os, 'O_NOFOLLOW', 0) | os.O_NONBLOCK
        try:
            place = os.open(os.path.splitext(path)[0] + '.active',
                            os.O_RDONLY | os.O_DIRECTORY | nofollow)
        except OSError:
            return  # The job has ended and freed its place.
        try:
            def inside(name, flags):
                return os.open(name, flags | nofollow, dir_fd=place)
            with open('job_id', encoding='ascii', opener=inside) as handle:
                if handle.read(64).strip() != job:
                    return
            with open('created', 'r+', encoding='ascii', opener=inside) as handle:
                handle.truncate(0)
                handle.write('%d\n' % time.time())
        except (OSError, ValueError) as error:
            say(f'⚠ Could not renew the update job in Setup ({error}).')
        finally:
            os.close(place)

    # ── what is left alone ──
    def left_alone(self, relative, *paths):
        # A standalone Assets job publishes device identities together with
        # its report. Do not retain a cache detached from that report.
        if (relative == 'var/www/html/device-cache.json'
                and stat.S_ISREG(entry_mode(self.live('var/www/html/assets.ini')) or 0)
                and stat.S_ISREG(entry_mode(self.live(relative)) or 0)):
            return True
        # A scheduled diff needs the last pending marks for unchecked hosts.
        # Skip the empty release placeholder too, so rollback preserves absence.
        # The entrypoint creates the cache if missing on a successful start.
        if relative == 'var/www/html/fabric-scan-cache.json':
            mode = entry_mode(self.live(relative))
            if mode is None or stat.S_ISREG(mode):
                return True
        # Setup tracks the last manual run across an in-place restart.
        if relative == 'home/nfa/nfa/.run.log' and stat.S_ISREG(entry_mode(self.live(relative)) or 0):
            return True
        if relative in ASSET_REPORTS and stat.S_ISREG(entry_mode(self.live(relative)) or 0):
            return True
        return (relative in KEEP or relative in LEGACY_TRIGGER_MARKS
                or any(is_mounted(path, self.mounts) for path in paths))


def volume_under(deployment, relative):
    """The mount a tree stands on as a whole, as a path of the container; '' on its own file system.

    Such a tree is the volume's, not the image's: replacing it would remove
    what else the volume holds (on a bind mount, files of the host), and a
    container created again would run the image with a web root or a service
    tree of another release.
    """
    path = deployment.live(relative)
    while len(path) > len(deployment.root):
        if is_mounted(path, deployment.mounts):
            return '/' + os.path.relpath(path, deployment.root)
        path = os.path.dirname(path)
    return ''


def replacement_dirs():
    return TREES + FILE_DIRS + tuple(os.path.dirname(f) for f in FILES if '/' in f)


def check_layout(deployment):
    for directory in replacement_dirs():
        volume = volume_under(deployment, directory)
        if volume:
            raise Refused(f'/{directory} is on a volume of its own, mounted on {volume}')
    if not is_mounted(deployment.live(CONFIG_DIR), deployment.mounts):
        raise Refused('The settings volume is no longer mounted.')


def copy_owner_and_mode(source_stat, target, link=False):
    if os.geteuid() == 0:
        os.lchown(target, source_stat.st_uid, source_stat.st_gid)
    if not link:
        os.chmod(target, stat.S_IMODE(source_stat.st_mode))


def copy_entry(source, target):
    """One file or link, put in place with a rename."""
    source_stat = os.lstat(source)
    temporary = f'{target}.nfa-new'
    # A directory is never removed for a file: it may hold something mounted.
    for path in (temporary, target):
        if os.path.isdir(path) and not os.path.islink(path):
            raise OSError(f'a directory is in the way: {path}')
    if os.path.lexists(temporary):
        os.unlink(temporary)
    if stat.S_ISLNK(source_stat.st_mode):
        os.symlink(os.readlink(source), temporary)
        copy_owner_and_mode(source_stat, temporary, link=True)
    elif stat.S_ISREG(source_stat.st_mode):
        shutil.copyfile(source, temporary, follow_symlinks=False)
        copy_owner_and_mode(source_stat, temporary)
    else:
        raise OSError(f'neither a file nor a link: {source}')
    os.replace(temporary, target)


def clear_tree(deployment, directory, relative):
    """Empty a tree except what is left alone. True if nothing had to stay."""
    empty = True
    for name in os.listdir(directory):
        path = os.path.join(directory, name)
        inner = f'{relative}/{name}'
        if deployment.left_alone(inner, path):
            empty = False
        elif os.path.isdir(path) and not os.path.islink(path):
            if clear_tree(deployment, path, inner):
                os.rmdir(path)
            else:
                empty = False
        else:
            os.unlink(path)
    return empty


def copy_tree(deployment, source, target, relative):
    """Copy a tree over another, past what is left alone on either side."""
    source_stat = os.lstat(source)
    if os.path.lexists(target) and (os.path.islink(target) or not os.path.isdir(target)):
        os.unlink(target)
    os.makedirs(target, exist_ok=True)
    copy_owner_and_mode(source_stat, target)
    for name in sorted(os.listdir(source)):
        source_path = os.path.join(source, name)
        target_path = os.path.join(target, name)
        inner = f'{relative}/{name}'
        entry = os.lstat(source_path)
        if deployment.left_alone(inner, source_path, target_path):
            if stat.S_ISDIR(entry.st_mode) and not os.path.lexists(target_path):
                os.mkdir(target_path)
                copy_owner_and_mode(entry, target_path)
            continue
        if stat.S_ISDIR(entry.st_mode):
            copy_tree(deployment, source_path, target_path, inner)
        elif stat.S_ISREG(entry.st_mode) or stat.S_ISLNK(entry.st_mode):
            copy_entry(source_path, target_path)
        # A socket or a pipe belongs to a process that is gone by now.


def entry_mode(path):
    """Distinguish a missing name from a filesystem error, including for links."""
    try:
        return os.lstat(path).st_mode
    except FileNotFoundError:
        return None


def require_directory(path):
    if not stat.S_ISDIR(os.stat(path).st_mode):
        raise NotADirectoryError(path)


def staged_files(deployment, stage):
    """The file-by-file part of a stage, as relative paths."""
    found = []
    for directory in FILE_DIRS:
        base = os.path.join(stage, directory)
        require_directory(base)
        found += [f'{directory}/{name}' for name in sorted(os.listdir(base))
                  if not stat.S_ISDIR(os.lstat(os.path.join(base, name)).st_mode)]
    found += [name for name in FILES if entry_mode(os.path.join(stage, name)) is not None]
    return found


def stage_manifest(root, added=()):
    """Inventory the exact staged tree, including symlinks and empty directories.

    The rollback removal list identifies paths absent from the old release.
    Never follow links: they usually refer to paths in the running container.
    """
    files = {}

    def visit(path):
        info = os.lstat(path)
        if stat.S_ISLNK(info.st_mode):
            content = os.readlink(path)
        elif stat.S_ISREG(info.st_mode):
            digest = hashlib.sha256()
            with open(path, 'rb') as handle:
                for block in iter(lambda: handle.read(1024 * 1024), b''):
                    digest.update(block)
            content = digest.hexdigest()
        elif stat.S_ISDIR(info.st_mode):
            content = None
            for name in os.listdir(path):
                visit(os.path.join(path, name))
        else:
            raise OSError(f'Unsupported entry in update stage: {path}')
        files[os.path.relpath(path, root)] = [info.st_mode, info.st_uid, info.st_gid, content]

    visit(root)
    return {'files': files, 'added': list(added)}


def verify_stage(root, added=()):
    path = os.path.join(os.path.dirname(root), 'manifest.json')
    with open(path, encoding='utf-8') as handle:
        expected = json.load(handle)
    if expected != stage_manifest(root, added):
        raise ValueError(f'Update stage does not match its saved manifest: {root}')


def keep_previous(deployment):
    """Copy what is about to be replaced; complete or not there at all."""
    marker = deployment.previous_complete
    if entry_mode(marker) is not None:
        return
    if entry_mode(deployment.previous) is not None:
        shutil.rmtree(deployment.previous)
    root = os.path.join(deployment.previous, 'root')
    os.makedirs(root, mode=0o700)
    # Even an empty directory must be distinguishable from a missing backup.
    for directory in FILE_DIRS:
        os.makedirs(os.path.join(root, directory), exist_ok=True)
    for tree in TREES:
        os.makedirs(os.path.dirname(os.path.join(root, tree)), exist_ok=True)
        copy_tree(deployment, deployment.live(tree), os.path.join(root, tree), tree)
    added = []
    for relative in staged_files(deployment, deployment.pending) + list(RETIRED):
        live = deployment.live(relative)
        mode = entry_mode(live)
        if mode is None:
            added.append(relative)
            continue
        if is_mounted(live, deployment.mounts) or stat.S_ISDIR(mode):
            continue
        os.makedirs(os.path.dirname(os.path.join(root, relative)), exist_ok=True)
        copy_entry(live, os.path.join(root, relative))
    write_atomic(os.path.join(deployment.previous, 'added.json'), json.dumps(added) + '\n', 0o600)
    write_atomic(os.path.join(deployment.previous, 'manifest.json'),
                 json.dumps(stage_manifest(root, added)) + '\n', 0o600)
    os.sync()
    write_atomic(marker, 'complete\n', 0o600)


def put_in_place(deployment, stage, remove_files=()):
    """Make the container's files those of a stage (a release or what it replaced)."""
    check_layout(deployment)
    files = staged_files(deployment, stage)
    for tree in TREES:
        source = os.path.join(stage, tree)
        if not os.path.isdir(source):
            raise OSError(f'{tree} is missing from {stage}')
        clear_tree(deployment, deployment.live(tree), tree)
        copy_tree(deployment, source, deployment.live(tree), tree)
    for relative in files:
        live = deployment.live(relative)
        if is_mounted(live, deployment.mounts):
            say(f'  left as mounted: /{relative}')
            continue
        os.makedirs(os.path.dirname(live), exist_ok=True)
        copy_entry(os.path.join(stage, relative), live)
    for relative in remove_files:
        live = deployment.live(relative)
        mode = entry_mode(live)
        if mode is not None and not is_mounted(live, deployment.mounts) and not stat.S_ISDIR(mode):
            os.unlink(live)
    os.sync()


def tree_bytes(path):
    total = 0
    for directory, _names, files in os.walk(path):
        for name in files:
            try:
                total += os.lstat(os.path.join(directory, name)).st_size
            except OSError:
                pass
    return total


def live_bytes(deployment):
    """The size of what is copied aside before a release is put in place."""
    total = 0

    def measure(directory, relative):
        nonlocal total
        try:
            names = os.listdir(directory)
        except OSError:
            return
        for name in names:
            path = os.path.join(directory, name)
            inner = f'{relative}/{name}'
            if deployment.left_alone(inner, path):
                continue
            if os.path.isdir(path) and not os.path.islink(path):
                measure(path, inner)
            else:
                try:
                    total += os.lstat(path).st_size
                except OSError:
                    pass

    for tree in TREES:
        measure(deployment.live(tree), tree)
    return total


def stages_left(deployment):
    return any(entry_mode(path) is not None for path in (
        os.path.join(deployment.state_dir, 'pending'), deployment.previous, deployment.tool))


def forget_stages(deployment):
    """Remove what an update laid out and kept.

    Only once state.json no longer refers to it: a start that found a state
    of 'pending' or 'started' beside half of these files would use them. The
    marks that call them complete go first.
    """
    for marker in (deployment.pending_complete, deployment.previous_complete):
        try:
            os.unlink(marker)
        except FileNotFoundError:
            continue
        sync_directory(os.path.dirname(marker))
    for path in (os.path.join(deployment.state_dir, 'pending'), deployment.previous):
        # A partial cleanup still blocks the next stage. Retry a transient
        # unlink failure here, then let the startup confirmation retry.
        for attempt in range(2):
            if entry_mode(path) is None:
                break
            try:
                shutil.rmtree(path)
                break
            except OSError as error:
                if attempt:
                    raise Refused(f'Could not finish update cleanup: {error}') from error
    if os.path.lexists(deployment.tool):
        os.unlink(deployment.tool)
    sync_directory(deployment.state_dir)


# ── stage ──
def check_release(deployment, source):
    """Raise Refused unless this release can be put into this container."""
    image_level = read_level(deployment.live(IMAGE_LEVEL))
    if image_level is None:
        raise Refused('The image of this container does not say what it holds, so a release '
                      'cannot be put into it from inside. ' + HOST_UPDATE)
    release = read_version(os.path.join(source, 'VERSION'))
    if not release:
        raise Refused('The archive is not an NFA release: it has no usable VERSION file.')
    for name in ('docker/app-layout.sh', 'docker/inplace-update.py', 'docker/IMAGE_LEVEL'):
        if not os.path.isfile(os.path.join(source, name)):
            raise Refused(f'NFA {release} is from before updates from inside a container: '
                          f'the archive has no {name}. ' + HOST_UPDATE)
    release_level = read_level(os.path.join(source, 'docker/IMAGE_LEVEL'))
    if release_level is None:
        raise Refused(f'docker/IMAGE_LEVEL of NFA {release} is not a number.')
    if release_level > image_level:
        raise Refused(f'NFA {release} needs a newer image than the one this container was '
                      f'created from (image level {release_level}, this image has {image_level}). '
                      + HOST_UPDATE)
    head = start_script_head(deployment.live(START_SCRIPT))
    if not head or start_script_head(os.path.join(source, 'docker', START_SCRIPT)) != head:
        raise Refused(f'NFA {release} begins its start differently from the image of this '
                      'container: the first lines of the start script, which take a release out '
                      'again if it does not start, are not those of this image. ' + HOST_UPDATE)
    running = read_version(deployment.live(RUNNING_VERSION))
    if not running:
        raise Refused('Cannot verify the running version. No update was staged.')
    if version_key(release) < version_key(running):
        raise Refused(f'NFA {release} is older than NFA {running}, which is running. To go '
                      'back to the NFA of the image, create the container again on the host.')
    earlier = deployment.state()
    if earlier.get('failure_log_pending'):
        raise Refused('The previous rollback still awaits confirmation in the job log. '
                      'Wait for startup to finish before preparing another release.')
    if earlier.get('state') in BETWEEN:
        raise Refused(f"NFA {earlier.get('to', '?')} is being put in place. Start the container "
                      'again on the host and wait for it to come up.')
    # A running web server commits the active release before its data
    # version and terminal job record have been acknowledged. A second
    # preparation would erase both the recovery copy and the pending job.
    if earlier.get('state') == 'active' and stages_left(deployment):
        raise Refused('The running release still awaits confirmation. '
                      'Wait for startup to finish before preparing another release.')
    if earlier.get('state') == 'restoring':
        raise Refused(f"NFA {earlier.get('from', '?')} could not be put back after an update that "
                      'failed; its files are kept for the next start. Start the container again '
                      'on the host, or create it again to return to the NFA of its image.')
    for tree in replacement_dirs():
        volume = volume_under(deployment, tree)
        if volume:
            raise Refused(f'/{tree} of this container is on a volume of its own (mounted on '
                          f'{volume}). A release put in from inside would replace what that '
                          'volume holds. ' + HOST_UPDATE)
    if not is_mounted(deployment.live(CONFIG_DIR), deployment.mounts):
        raise Refused('This container keeps its settings inside itself: nothing is mounted on '
                      f'/{CONFIG_DIR}. Putting a release in would set them back to those of the '
                      'image. Use the steps for a container without volumes under Updating in '
                      'DOCKER.md, which carry the settings over.')
    # The release laid out, and beside it the files it replaces.
    needed = (64 * 1024 * 1024
              + sum(tree_bytes(os.path.join(source, name)) for name in ('html', 'nfa', 'bin'))
              + tree_bytes(deployment.live('var/www/html/monaco'))
              + live_bytes(deployment))
    os.makedirs(deployment.state_dir, mode=0o755, exist_ok=True)
    free = shutil.disk_usage(deployment.state_dir).free
    if free < needed:
        raise Refused(f'Not enough room in the container for the release and for the files it '
                      f'replaces: {needed // (1024 * 1024)} MB are needed, '
                      f'{free // (1024 * 1024)} MB are free.')
    return running, release


def stage(deployment, source, log, job):
    source = os.path.realpath(source)
    running, release = check_release(deployment, source)
    say(f'--- NFA {release} can be put into this container (running: NFA {running or "?"}) ---')
    state = {'state': 'preparing', 'from': running, 'to': release, 'log': log, 'job': job,
             'at': int(time.time())}
    # A release that was waiting is given up here, before its files go.
    deployment.write_state(state)
    forget_stages(deployment)
    os.makedirs(os.path.dirname(deployment.pending), mode=0o700)
    os.chmod(os.path.dirname(deployment.pending), 0o700)
    layout = subprocess.run(
        ['bash', os.path.join(source, 'docker/app-layout.sh'), source, deployment.pending,
         deployment.root],
        stdin=subprocess.DEVNULL, check=False)
    problem = ''
    if layout.returncode != 0:
        problem = f'laying out its files failed (exit {layout.returncode})'
    elif read_version(os.path.join(deployment.pending, RUNNING_VERSION)) != release:
        problem = 'the files laid out are not those of the release'
    else:
        script = os.path.join(deployment.pending, START_SCRIPT)
        checked = subprocess.run(['bash', '-n', script], stdin=subprocess.DEVNULL,
                                 capture_output=True, text=True, check=False)
        if checked.returncode != 0:
            problem = 'its start script does not parse: ' + checked.stderr.strip()[-300:]
    if problem:
        reason = f'NFA {release} was not prepared: {problem}. Nothing was changed.'
        deployment.write_state(dict(state, state='failed', reason=reason))
        forget_stages(deployment)
        raise Refused(reason)
    shutil.copyfile(os.path.join(source, 'docker/inplace-update.py'), deployment.tool)
    os.chmod(deployment.tool, 0o700)
    os.sync()
    write_atomic(deployment.pending_complete, 'complete\n', 0o600)
    try:
        deployment.write_state(dict(state, state='pending', at=int(time.time())))
    except OSError as error:
        # The private rename can be visible even when the directory sync
        # fails. Disarm boot before reporting a failed preparation to Setup.
        reason = f'Could not commit preparation of NFA {release}: {error}'
        try:
            os.unlink(deployment.pending_complete)
            sync_directory(os.path.dirname(deployment.pending_complete))
        finally:
            deployment.write_state(dict(state, state='failed', reason=reason))
        raise Refused(reason) from error
    say(f'--- NFA {release} is prepared; it is put in place when the container starts again ---')
    return 0


# ── boot ──
def checked_backup(deployment):
    """Validate all recovery files and the removal list before touching live files."""
    if not os.path.exists(deployment.previous_complete):
        raise OSError('the files it replaced were not kept')
    # Validate the whole removal list before changing even the first tree.
    # Errors must leave the recovery state and backup intact for retry.
    with open(os.path.join(deployment.previous, 'added.json'), encoding='utf-8') as handle:
        added = json.load(handle)
    if not isinstance(added, list) or any(
            not isinstance(name, str) or os.path.normpath(name) != name or
            (name not in FILES and os.path.dirname(name) not in FILE_DIRS)
            for name in added):
        raise ValueError('Invalid rollback file list')
    root = os.path.join(deployment.previous, 'root')
    verify_stage(root, added)
    return root, added


def put_back(deployment):
    """Make the container's files those an update replaced, from the copy that was kept."""
    root, added = checked_backup(deployment)
    put_in_place(deployment, root, remove_files=added)


def give_up(deployment, state, reason, changed):
    """End an update without the release. With changed, put the replaced files back."""
    settled, phase = True, 'failed'
    if changed:
        # A SIGKILL during put_back must not leave the state at 'started'.
        # On disk 'restoring' is the 'applying' state understood by every
        # entrypoint, so a failed helper stops the boot before any services.
        deployment.write_state(dict(state, state='restoring', why=reason, at=int(time.time())))
        try:
            put_back(deployment)
        except Exception as error:  # noqa: BLE001 - whatever it is, it is reported
            settled = False
            why = reason
            reason += f' Putting NFA {state.get("from", "?")} back failed as well ({error})'
            # Missing markers do not prove that the live files are safe to
            # start. Protect any remaining backup from the started callback.
            phase = 'restoring'
            state = dict(state, why=why)
            reason += ('. It is tried again when the container is started again; creating '
                       'the container again on the host returns it to the NFA of its image.')
    state = dict(state, state=phase, at=int(time.time()), reason=reason)
    deployment.log_rollback(state, f'--- {reason} ---')
    if settled:
        forget_stages(deployment)


def boot(deployment):
    state = deployment.state()
    phase = state.get('state')
    release = state.get('to', '?')
    earlier = state.get('from', '?')
    if phase in ('pending', 'applying'):
        changed = phase == 'applying'
        try:
            if not os.path.isfile(deployment.pending_complete) or not os.path.isdir(deployment.pending):
                raise OSError('its prepared files are gone')
            verify_stage(deployment.pending)
            # Asked again here: the release may have been prepared by the
            # program of an image that did not ask.
            check_layout(deployment)
            # Once files have been replaced, what is in place is no longer
            # what was there before: only a copy made earlier can stand for it.
            if not changed:
                keep_previous(deployment)
            checked_backup(deployment)
            deployment.write_state(dict(state, state='applying'))
            changed = True
            put_in_place(deployment, deployment.pending, remove_files=RETIRED)
        except Exception as error:  # noqa: BLE001 - whatever it is, the old files come back
            give_up(deployment, state,
                    f'NFA {release} could not be put in place ({error}); NFA {earlier} stays.',
                    changed)
            return REEXEC if changed else 0
        state = dict(state, state='started', at=int(time.time()))
        deployment.write_state(state)
        deployment.log(state, f'--- NFA {release} is in place; starting it ---')
        return REEXEC
    if phase == 'started':
        give_up(deployment, state,
                f'NFA {release} did not get as far as its web server when it was started; '
                f'NFA {earlier} was put back.', True)
        return REEXEC
    if phase == 'restoring':
        # An earlier start could not put the old files back and kept their copy.
        # Rewrite the legacy spelling before the first destructive operation.
        deployment.write_state(state)
        interrupted = 'reason' not in state or state.pop('failure_log_pending', False)
        try:
            put_back(deployment)
        except Exception as error:  # noqa: BLE001 - the copy stays for the start after this one
            say(f'⚠ NFA {earlier} could not be put back ({error}); the next start tries again.')
            return 0
        state = dict(state, state='failed', at=int(time.time()),
                     reason=state.get('why') or f'NFA {earlier} was put back.')
        state.pop('why', None)
        message = f'--- NFA {earlier} was put back when the container was started again ---'
        if interrupted:
            deployment.log_rollback(state, message)
        else:
            deployment.write_state(state)
            deployment.log(state, message)
        forget_stages(deployment)
        return REEXEC
    return 0


# ── started ──
def started(deployment):
    state = deployment.state()
    running = read_version(deployment.live(RUNNING_VERSION))
    if state.get('state') in ('applying', 'restoring') and running != state.get('from'):
        # A late callback can record the prior version, never the incomplete one.
        return 0
    if state.get('state') == 'started':
        if not running or running != state.get('to') or not os.path.isfile(deployment.pending_complete):
            raise Refused('The running release does not match the prepared update. '
                          'Its backup is kept for rollback on the next start.')
        state = dict(state, state='active', at=int(time.time()))
        deployment.write_state(state)
    if state.get('state') == 'failed' and state.get('failure_log_pending'):
        if deployment.log(state, f"--- {state['reason']} ---", done=1) is False:
            raise Refused('Could not confirm rollback in the job log. Retry confirmation.')
        state.pop('failure_log_pending')
        deployment.write_state(state)

    # The entrypoint retries nonzero confirmations. Keep the job open until
    # the data volume identifies the version that has actually used it.
    record = deployment.live(DATA_VERSION)
    recorded = read_version(record)
    if running:
        try:
            if not recorded or version_key(running) > version_key(recorded):
                require_directory(os.path.dirname(record))
                write_atomic(record, running + '\n', 0o644)
            elif state.get('state') == 'active' and stages_left(deployment):
                # The rename can be visible after directory fsync failed.
                # Retry the durability barrier before completing the job.
                sync_directory(os.path.dirname(record))
        except OSError as error:
            reason = f'Could not record NFA {running} beside its data: {error}'
            deployment.write_status(dict(state, reason=reason, state='unconfirmed'))
            raise Refused(reason) from error
    if state.get('state') == 'active' and stages_left(deployment):
        # Writing the public status can fail after the private state has
        # already committed. Complete the same job when confirmation retries.
        if not running or running != state.get('to'):
            raise Refused('The active release cannot be verified. Keeping the recovery files.')
        deployment.log(state, f"--- NFA {running} is running ---", done=0)
        forget_stages(deployment)
    elif state.get('state') in ('failed', 'preparing') and stages_left(deployment):
        # An update ended, or a preparation was cut short, before its files were removed.
        # Not while old files wait to be put back: their copy is the only one.
        forget_stages(deployment)
    status = deployment.write_status()
    if status['behind_data']:
        say(f"⚠ This container runs NFA {status['version']}, but its data was last used by "
            f"NFA {status['data_version']}: it was created again from an older image, or an "
            'update did not start. Update it again under Setup → Update NFA, or load the '
            'newer image on the host.')
    return 0


# ── renew ──
def renew(deployment):
    state = deployment.state()
    if state.get('state') == 'started':
        deployment.renew_job(state)
    return 0


def restart():
    """End the container's first process; Docker starts the container again."""
    os.kill(1, signal.SIGTERM)
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('command', choices=('stage', 'boot', 'renew', 'started', 'restart', 'manifest'))
    parser.add_argument('--source', help='stage: the extracted release')
    parser.add_argument('--log', default='', help='stage: the update log the web UI follows')
    parser.add_argument('--job', default='', help='stage: the id of that update job')
    parser.add_argument('--root', default='/', help=argparse.SUPPRESS)
    parser.add_argument('--state-dir', default=STATE_DIR, help=argparse.SUPPRESS)
    arguments = parser.parse_args(argv)
    if arguments.command == 'manifest':
        # Called by app-layout.sh under the staging process's existing lock.
        if not arguments.root.endswith('/pending/root'):
            parser.error('manifest requires a pending release directory')
        print(json.dumps(stage_manifest(arguments.root)))
        return 0
    if arguments.root == '/' and os.geteuid() != 0:
        print('nfa-inplace-update: has to run as root', file=sys.stderr)
        return 77
    # nginx can answer before the background 'started' check runs. An update
    # begun in that window looks like an interrupted preparation to its cleanup.
    # Keep the whole state transition under one lock, including the first read.
    # The state directory itself survives both cleanup and release replacement.
    os.makedirs(arguments.state_dir, mode=0o755, exist_ok=True)
    directory = os.open(arguments.state_dir, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(directory, fcntl.LOCK_EX)
        if arguments.command == 'restart':
            return restart()
        deployment = Deployment(arguments.root, arguments.state_dir)
        if arguments.command == 'stage':
            if not arguments.source:
                parser.error('stage needs --source')
            return stage(deployment, arguments.source, arguments.log, arguments.job)
        if arguments.command == 'boot':
            result = boot(deployment)
            # A caught write error can also leave a mixed tree. The hook
            # checks the protected state and exits on a nonzero return.
            if deployment.state().get('state') == 'restoring':
                return 1
            return result
        if arguments.command == 'renew':
            return renew(deployment)
        return started(deployment)
    except Refused as refusal:
        say(f'ERROR: {refusal}')
        return 3
    finally:
        os.close(directory)


if __name__ == '__main__':
    sys.exit(main())
