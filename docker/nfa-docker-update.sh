#!/usr/bin/env bash
# Standalone host-side updater for direct docker run deployments. See DOCKER.md.
# Keep the Python payload here so the offline updater is a single verified file.
set -euo pipefail
umask 077
exec python3 -I -u - "$@" <<'PY'
import argparse
from contextlib import suppress
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import time

SITE = 'https://aliaydemir.com'
APP = '/home/nfa/nfa'
WEB = '/var/www/html'
CONFIG = APP + '/config'
STATE = '/home/nfa/.nfa-state'
VOLUMES = {
    'data': APP + '/monitor-results', 'lldp-data': APP + '/lldp-results',
    'alert-state': APP + '/alert-states', 'lldp-jobs': '/var/lib/nfa/lldp-jobs',
    'assets-jobs': '/var/lib/nfa/assets-jobs', 'upgrade-jobs': '/var/lib/nfa/upgrade-jobs',
    'ai-state': '/var/lib/nfa/ai', 'provision-jobs': '/var/lib/nfa/provision-jobs',
    'provision-state': '/var/lib/nfa/provision-state', 'dhcp-state': '/var/lib/dhcp',
    'configs': WEB + '/configs', 'hstr': WEB + '/hstr',
    'generated-configs': WEB + '/generated_config_folder',
    'provision-files': WEB + '/provision-uploads', 'system-config': APP + '/system-config',
    'app-config': CONFIG, 'ssh': '/home/nfa/.ssh', 'ansible': '/home/nfa/ansible',
    'netagent': '/home/nfa/netagent', 'setup-state': STATE, 'triggers': '/var/lib/nfa/triggers',
}
# The entrypoint only points these files into config/ when it is mounted.
CONFIG_FILES = [
    APP + '/devices.yaml', APP + '/tracking.yaml', APP + '/notifications.yaml', APP + '/bmc.yaml',
    WEB + '/topology.dot', WEB + '/topology_config.yaml', WEB + '/inventory.json',
    WEB + '/cumulus-ztp.sh', WEB + '/serial-mapping.txt', WEB + '/display-aliases.json',
    '/etc/nfa-users.conf',
]
# The publisher renames the entire web reports tree. Never turn it into a mount.
WEB_REPORTS = WEB + '/monitor-results'
EXTRA_FILES = [
    # The matching run.last-job is already on the state volume.
    APP + '/.run.log',
    APP + '/assets.ini', WEB + '/assets.ini', WEB + '/device-cache.json',
    WEB + '/fabric-scan-cache.json', '/var/lib/nfa/config-provenance.json',
    WEB + '/lldp_results.ini', WEB + '/problems-lldp_results.ini', WEB + '/topology/topology.js',
]
EXTRA_FILES += [APP + '/.last_' + k + '_trigger_check' + suffix
                for k in ('monitor', 'configs', 'transceiver') for suffix in ('', '.retry')]
# Options of docker run that the new container would not get. Docker leaves
# these fields empty unless the option was given, so they are refused before
# anything is created. The rest is compared in check_candidate.
UNSUPPORTED = {
    'Annotations': 'annotation', 'BlkioDeviceReadBps': 'device-read-bps',
    'BlkioDeviceReadIOps': 'device-read-iops', 'BlkioDeviceWriteBps': 'device-write-bps',
    'BlkioDeviceWriteIOps': 'device-write-iops', 'BlkioWeight': 'blkio-weight',
    'BlkioWeightDevice': 'blkio-weight-device', 'CapAdd': 'cap-add', 'CapDrop': 'cap-drop',
    'CgroupParent': 'cgroup-parent', 'CpuPeriod': 'cpu-period', 'CpuQuota': 'cpu-quota',
    'CpuRealtimePeriod': 'cpu-rt-period', 'CpuRealtimeRuntime': 'cpu-rt-runtime',
    'CpuShares': 'cpu-shares', 'CpusetCpus': 'cpuset-cpus', 'CpusetMems': 'cpuset-mems',
    'DeviceCgroupRules': 'device-cgroup-rule', 'DeviceRequests': 'gpus', 'Devices': 'device',
    'Dns': 'dns', 'DnsOptions': 'dns-option', 'DnsSearch': 'dns-search', 'ExtraHosts': 'add-host',
    'GroupAdd': 'group-add', 'Init': 'init', 'Links': 'link', 'Memory': 'memory',
    'MemoryReservation': 'memory-reservation', 'MemorySwap': 'memory-swap', 'NanoCpus': 'cpus',
    'OomKillDisable': 'oom-kill-disable', 'OomScoreAdj': 'oom-score-adj', 'PidMode': 'pid',
    'PidsLimit': 'pids-limit', 'ReadonlyRootfs': 'read-only', 'StorageOpt': 'storage-opt',
    'Sysctls': 'sysctl', 'Tmpfs': 'tmpfs', 'UTSMode': 'uts', 'Ulimits': 'ulimit',
    'UsernsMode': 'userns', 'VolumeDriver': 'volume-driver',
}


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def docker(*args, stdin=None, stdout=subprocess.PIPE, timeout=300):
    # Avoid echoing environment values, labels and inspect output on failure.
    result = subprocess.run(['docker', *args], stdin=stdin or subprocess.DEVNULL,
                            stdout=stdout, timeout=timeout)
    require(result.returncode == 0, 'docker ' + args[0] + ' failed')
    return result.stdout.decode().strip() if result.stdout is not None else ''


def inspect(container):
    return json.loads(docker('container', 'inspect', container))[0]


def architecture():
    system, cpu = docker('info', '--format', '{{.OSType}} {{.Architecture}}').split()
    arch = {'amd64': 'amd64', 'x86_64': 'amd64', 'arm64': 'arm64', 'aarch64': 'arm64'}.get(cpu)
    require(system == 'linux' and arch, 'Expected a Linux amd64 or arm64 Docker engine')
    return arch


def version(value):
    require(isinstance(value, str) and re.fullmatch(r'[0-9]+(?:\.[0-9]+){2}', value),
            'Expected an NFA release version')
    return tuple(map(int, value.split('.')))


def digest(stream):
    h = hashlib.sha256()
    for block in iter(lambda: stream.read(1024 * 1024), b''):
        h.update(block)
    return h.hexdigest()


def checksum(path):
    with path.open('rb') as f:
        return digest(f)


def verify_archive(path, arch, current):
    with Path(str(path) + '.sha256').open('rb') as f:
        line = f.read(512)
    require(re.fullmatch(rb'[0-9a-f]{64}  ' + re.escape(os.fsencode(path.name)) + rb'\n?', line),
            'Invalid SHA-256 file or image filename')
    require(checksum(path) == line[:64].decode(), 'Image SHA-256 mismatch')
    with tarfile.open(path, 'r:gz') as archive:
        members = {m.name: m for m in archive.getmembers()}
        require(len(members) == len(archive.getmembers()), 'Duplicate archive member')

        def read(name):
            m = members.get(name)
            require(m and m.isfile() and 0 < m.size <= 4 * 1024 * 1024, 'Invalid image metadata')
            return archive.extractfile(m).read()

        record, = json.loads(read('manifest.json'))
        raw = read(record['Config'])
        data = json.loads(raw)
        labels = data['config']['Labels']
        release = labels['version']
        require(version(release) >= version(current), 'Refusing to downgrade the running NFA')
        require(data['os'] == 'linux' and data['architecture'] == arch,
                'Wrong image architecture for this Docker host')
        require(re.fullmatch('[a-f0-9]{40}', labels.get('org.opencontainers.image.revision', ''))
                and data['config']['Entrypoint'] == ['/docker-entrypoint.sh'], 'Invalid NFA image')
        tag = 'nfa:' + release
        tags = record['RepoTags']
        require(isinstance(tags, list) and tag in tags and set(tags) <= {tag, 'nfa:latest'},
                'Unexpected image tags')
        require(record['Layers'] and all(k in members and members[k].isfile() and members[k].size
                                         for k in record['Layers']), 'Missing image layers')
        # Classic Docker reports the config digest. The containerd image
        # store reports a manifest or index digest for the same image.
        config_id = 'sha256:' + hashlib.sha256(raw).hexdigest()
        ids = {config_id}
        if 'index.json' in members:
            def check_descriptor(desc, depth=0):
                identity = desc['digest']
                require(depth < 3 and re.fullmatch('sha256:[0-9a-f]{64}', identity),
                        'Unexpected OCI descriptor')
                blob = read(identity.replace('sha256:', 'blobs/sha256/'))
                require('sha256:' + hashlib.sha256(blob).hexdigest() == identity, 'Bad OCI digest')
                obj = json.loads(blob)
                if 'manifests' in obj:
                    child, = obj['manifests']
                    check_descriptor(child, depth + 1)
                else:
                    require(obj['config']['digest'] == config_id, 'Inconsistent OCI image')
                ids.add(identity)

            for descriptor in json.loads(read('index.json'))['manifests']:
                named = descriptor.get('annotations', {}).get('io.containerd.image.name', '')
                require(not named or named in {prefix + t for t in tags for prefix in
                                              ('', 'docker.io/library/')}, 'Unexpected OCI tag')
                check_descriptor(descriptor)
    return release, ids, tags


def get_archive(source, arch, work):
    name = source.name if source else 'nfa-' + arch + '.tar.gz'
    for suffix in ('.sha256', ''):
        destination = work / (name + suffix)
        if source:
            original = Path(str(source) + suffix)
            require(original.is_file(), 'Missing file ' + str(original))
            shutil.copyfile(original, destination)
        else:
            subprocess.run(['curl', '-qfsSL', '--proto', '=https', '--proto-redir', '=https',
                            '--retry', '2', '--connect-timeout', '20', '--max-time', '1800',
                            '-o', str(destination), SITE + '/' + destination.name], check=True)
    return work / name


def environment(config):
    return dict(item.split('=', 1) for item in config['Env'])


def restart_policy(host):
    policy = host['RestartPolicy']
    name = policy['Name'] or 'no'
    if name == 'on-failure' and policy['MaximumRetryCount']:
        name += ':' + str(policy['MaximumRetryCount'])
    return name


def unsupported_options(cfg, host):
    found = [option for key, option in UNSUPPORTED.items() if host.get(key)]
    # The engine's own default is private or shareable.
    if (host.get('IpcMode') or '').startswith(('host', 'container:')):
        found.append('ipc')
    # A privileged container gets a label entry without the option.
    if any(not item.startswith('label') for item in host.get('SecurityOpt') or []):
        found.append('security-opt')
    found += [option for key, option in (('Tty', 'tty'), ('OpenStdin', 'interactive'),
                                         ('Domainname', 'domainname')) if cfg.get(key)]
    return ['--' + option for option in sorted(found)]


def deployment(source):
    cfg, host = source['Config'], source['HostConfig']
    labels = cfg.get('Labels') or {}
    require(not any(k.startswith(('com.docker.compose.', 'com.docker.swarm.')) for k in labels),
            'Managed container. Use the Compose or orchestrator update procedure in DOCKER.md')
    require(cfg['Entrypoint'] == ['/docker-entrypoint.sh'] and not cfg['Cmd']
            and not cfg['User'] and labels.get('version'), 'Expected a standard NFA container')
    require(not host['AutoRemove'] and host['NetworkMode'] in ('bridge', 'default', 'host')
            and not host['PublishAllPorts'] and not host['VolumesFrom'],
            'Unsupported container lifecycle or network. Use the manual procedure in DOCKER.md')
    found = unsupported_options(cfg, host)
    require(not found, 'The container was created with docker run options that this update does not '
            'carry over: ' + ', '.join(found) + '. Use the manual procedure in DOCKER.md')
    networks = source['NetworkSettings']['Networks']
    if source['State']['Running']:
        network = 'host' if host['NetworkMode'] == 'host' else 'bridge'
        require(set(networks) == {network}, 'Multiple networks require the manual update in DOCKER.md')
    paths = {'NFA_SYSTEM_CONFIG_DIR': VOLUMES['system-config'],
             'NFA_PROVISION_STATE_DIR': VOLUMES['provision-state'],
             'NFA_INPLACE_DIR': '/var/lib/nfa-inplace', 'NFA_DIR': APP, 'WEB_ROOT': WEB,
             'ANSIBLE_DIR': VOLUMES['ansible'], 'EDITOR_ROOT': '/home/nfa'}
    settings = environment(cfg)
    for key, path in paths.items():
        value = settings.get(key)
        if value and not (key == 'ANSIBLE_DIR' and value == 'NoNe'):
            require(os.path.normpath(value) == path, 'Custom ' + key + '. Use DOCKER.md')
    mounted = {}
    for mount in source['Mounts']:
        dest = mount['Destination']
        require(dest in VOLUMES.values() and mount['Type'] == 'volume' and mount['RW']
                and mount.get('Driver') == 'local' and mount.get('Name') not in mounted.values(),
                'Custom or shared mount at ' + dest + '. Use the manual procedure in DOCKER.md')
        mounted[dest] = mount['Name']
    for spec in host.get('Mounts') or []:
        options = spec.get('VolumeOptions') or {}
        require(not options.get('Subpath') and not options.get('DriverConfig'),
                'Volume subpaths and custom drivers require manual migration')
    return mounted


def create_args(source, base, mounts):
    cfg, host = source['Config'], source['HostConfig']
    args = ['--network', host['NetworkMode'], '--restart', restart_policy(host)]
    if host['Privileged']:
        args.append('--privileged')
    # The engine records its own log and shared memory defaults as if they had
    # been given, so an option cannot be told from a default: pass them all.
    log = host.get('LogConfig') or {}
    if log.get('Type'):
        args += ['--log-driver', log['Type']]
    for key, value in (log.get('Config') or {}).items():
        args += ['--log-opt', key + '=' + value]
    if host.get('ShmSize'):
        args += ['--shm-size', str(host['ShmSize'])]
    if cfg['Hostname'] and cfg['Hostname'] != source['Id'][:12] and host['NetworkMode'] != 'host':
        args += ['--hostname', cfg['Hostname']]
    for port, bindings in (host['PortBindings'] or {}).items():
        for binding in bindings:
            ip, public = binding['HostIp'], binding['HostPort']
            require(public.isdigit() and int(public) > 0, 'Use fixed published ports for this update')
            if ':' in ip:
                ip = '[' + ip + ']'
            args += ['--publish', (ip + ':' if ip else '') + public + ':' + port]
    for path, name in mounts.items():
        args += ['--mount', 'type=volume,source=' + name + ',target=' + path + ',volume-nocopy']
    for key, value in (cfg.get('Labels') or {}).items():
        if (base.get('Labels') or {}).get(key) != value:
            args += ['--label', key + '=' + value]
    # Pass values through a private env file, never the Docker client environment.
    variables = {}
    defaults = environment(base)
    for key, value in environment(cfg).items():
        if key in defaults and defaults[key] == value and key != 'TZ':
            continue
        require(re.fullmatch('[A-Za-z_][A-Za-z_0-9]*', key) and '\n' not in value and '\r' not in value,
                'Unsupported environment override')
        variables[key] = value
    return args, variables


def check_writers(src, mounted):
    if not mounted:
        return
    filters = [item for name in mounted.values() for item in ('--filter', 'volume=' + name)]
    running = docker('ps', '--no-trunc', '--quiet', *filters).splitlines()
    require(set(running) == {src}, 'Shared Docker volumes or a stopped source. Check other containers')


def state_writable(src):
    # Test as the same user that creates .active and opens the Setup job locks.
    return docker('exec', '--user', 'nfa', src, 'bash', '-c', '''
        cd /home/nfa/.nfa-state && test -w . || exit 0
        for job in run update netagent; do
            for suffix in .start.lock .last-job .log -run.sh; do
                f="$job$suffix"
                test ! -L "$f" || exit 0
                test ! -e "$f" || { test -f "$f" && test -w "$f"; } || exit 0
            done
        done
        echo writable
    ''') == 'writable'


def source_files(src, mounted):
    # One read-only pass. Check again immediately before stopping the source.
    folders = list(VOLUMES.values()) + [WEB_REPORTS]
    files = EXTRA_FILES + ([] if CONFIG in mounted else CONFIG_FILES)
    probe = r'''
import fcntl, glob, json, os, re, stat, subprocess, sys, time
from contextlib import ExitStack
from pathlib import Path
dirs, files = json.loads(sys.argv[1])
def check(ok, message):
    if not ok:
        sys.exit(message)
for recovery in ('/home/nfa/nfa/system-config/.backup-import-recovery',
                 '/home/nfa/.nfa-state/.backup-import-recovery'):
    # Even a missing or unreadable manifest inside the live recovery
    # directory blocks startup. Retired and temporary siblings are inert.
    check(not os.path.lexists(recovery), 'Finish restore recovery before updating: ' + recovery)
check(not os.path.lexists('/var/lib/nfa-inplace/pending'), 'Finish the pending update first')

def stale_reservation(marker):
    # Mirror Setup's 120-second launch grace. A PID, a held launch lock,
    # unexpected metadata or a nonstandard job must still block the update.
    # This probe also serves --check, so leave cleanup to Setup's log view.
    if marker.stem not in ('run', 'update', 'netagent'):
        return False
    try:
        with ExitStack() as stack:
            lock = marker.with_suffix('.start.lock')
            if os.path.lexists(lock):
                if not stat.S_ISREG(lock.lstat().st_mode):
                    return False
                handle = stack.enter_context(lock.open('rb'))
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            meta = marker.lstat()
            if (not stat.S_ISDIR(meta.st_mode) or os.path.lexists(marker.with_suffix('.pid'))
                    or set(os.listdir(marker)) != {'job_id', 'created'}):
                return False
            for item in (marker / 'job_id', marker / 'created'):
                info = item.lstat()
                if not stat.S_ISREG(info.st_mode) or info.st_size > 64:
                    return False
            created = int((marker / 'created').read_text())
            return (created > 0 and time.time() - max(created, meta.st_mtime) >= 120
                    and bool(re.fullmatch('[a-f0-9]{32}', (marker / 'job_id').read_text().strip())))
    except (OSError, ValueError):
        return False

for marker in Path('/home/nfa/.nfa-state').glob('*.active'):
    check(stale_reservation(marker),
          'Check ' + marker.name + ' in Setup. Wait for the job to finish or reopen its log '
          'after two minutes to clear an interrupted launch, then retry.')
    print('Expired reservation ' + marker.name + '. Reopen its log in Setup to clear it.', file=sys.stderr)
def work():
    for line in subprocess.check_output(['ps', '-eo', 'pid=,args='], text=True).splitlines():
        pid, _, cmd = line.strip().partition(' ')
        if (pid != str(os.getpid()) and not re.search(r'sh -c .*sleep 30 .*fabric-scan', cmd)
                and re.search(r'(?:^|[ /])(?:monitor\.sh|check_alerts\.py|/usr/local/bin/nfa|check-lldp\.sh|get-configs\.sh|get-conf|ansible-playbook|collect-transceiver-fw\.sh|nfa-provision-runner|provision-worker|upgrade-worker|--(?:upgrade|discovery|deploy)-worker|assets\.sh|fabric-scan\.sh|inventory-api\.sh|setup-api\.sh|nfa-provision-scheduler)(?: |$)', cmd)):
            return True
    return False
# Cron's scheduler is there for a second of every minute, and an update that looked just then was refused
for _look in range(6):
    if not work():
        break
    time.sleep(2)
else:
    check(False, 'NFA work is active. Wait for jobs to finish and retry')
for ext in ('bin', 'img', 'iso'):
    for path in glob.glob('/var/www/html/*.' + ext):
        check(os.path.islink(path), 'Move legacy provisioning images into provision-uploads first')
for path in dirs + files:
    if os.path.lexists(path):
        check(not os.path.islink(path) and (os.path.isdir(path) if path in dirs else os.path.isfile(path)),
              'Unexpected data path type at ' + path)
for path in ('/etc/nfa-users.conf', '/home/nfa/nfa/devices.yaml', '/etc/nfa.conf'):
    check(os.path.isfile(path), 'Missing NFA identity file ' + path)
print(json.dumps([p for p in dirs + files if os.path.exists(p)]))
'''
    paths = json.loads(docker('exec', src, 'python3', '-I', '-c', probe, json.dumps([folders, files])))
    require(set(paths) <= set(folders + files) and set(mounted) <= set(paths),
            'Missing or unexpected data paths')
    return paths


def manifest(path):
    # Never extract container files on the host. Include hidden files and numeric ownership.
    records = {}
    with tarfile.open(path, 'r|*') as tar:
        for m in tar:
            name = os.path.normpath(m.name)
            require(not m.name.startswith('/') and '..' not in m.name.split('/') and name not in records,
                    'Unsafe or duplicate path in ' + path.name)
            if m.isfile():
                value = digest(tar.extractfile(m))
            elif m.isdir():
                value = None
            elif m.issym() or m.islnk():
                value = m.linkname
                require(not m.islnk() or (not value.startswith('/') and '..' not in value.split('/')),
                        'Invalid hard link')
            else:
                raise RuntimeError('Unexpected file type in ' + path.name)
            records[name] = [m.type.decode(), value, m.uid, m.gid, m.mode]
    require(records, 'Empty data archive ' + path.name)
    return records


def pack(container, path, archive):
    with archive.open('wb') as out:
        docker('cp', '-a', container + ':' + path, '-', stdout=out, timeout=3600)
    return manifest(archive)


def snapshot(src, backup, paths):
    expected, mapping = {}, {}
    for key, path in {**VOLUMES, 'web-reports': WEB_REPORTS}.items():
        if path in paths:
            mapping[key] = path + '/.'
    for index, path in enumerate(CONFIG_FILES + EXTRA_FILES):
        if path in paths:
            prefix = 'config-' if path in CONFIG_FILES else 'extra-'
            mapping[prefix + str(index)] = path
    (backup / 'paths.json').write_text(json.dumps(mapping, indent=2))
    for key, origin in mapping.items():
        records = pack(src, origin, backup / (key + '.tar'))
        if origin in CONFIG_FILES:
            name = Path(origin).name
            require(set(records) == {name} and name not in expected.setdefault(CONFIG, {}),
                    'Ambiguous unmounted configuration at ' + origin)
            expected[CONFIG].update(records)
        else:
            expected[os.path.normpath(origin)] = records
    for path in (CONFIG, VOLUMES['system-config']):
        required = ('devices.yaml', 'nfa-users.conf') if path == CONFIG else ('nfa.conf',)
        require(all(expected.get(path, {}).get(k, [''])[0] == '0' for k in required),
                'Missing or indirect identity file in ' + path)
    sums = {p.name: checksum(p) for p in sorted(backup.iterdir())}
    (backup / 'SHA256SUMS').write_text(''.join(f'{v}  {k}\n' for k, v in sums.items()))
    require(all(checksum(backup / k) == v for k, v in sums.items()), 'Backup verification failed')
    print('Offline backup verified at', backup)
    return mapping, expected


# Only fresh, empty Docker volumes are writable in this helper. The host backup
# is read-only. Never restore an old web root or application over the new image.
RESTORE = r'''
set -eu
for key in "$@"; do
    dir="/restore/$key"
    test -d "$dir" && test -z "$(ls -A "$dir")" || exit 1
    if test -f "/snapshot/$key.tar"; then
        tar --numeric-owner --same-owner -xpf "/snapshot/$key.tar" -C "$dir"
    fi
    if test "$key" = app-config; then
        for file in /snapshot/config-*.tar; do
            test -f "$file" || continue
            tar --keep-old-files --numeric-owner --same-owner -xpf "$file" -C "$dir"
        done
    fi
    if test "$key" = setup-state; then
        chown nfa:nfa "$dir"
        chmod u+rwx "$dir"
        for job in run update netagent; do
            for suffix in .start.lock .last-job .log -run.sh; do
                f="$dir/$job$suffix"
                test ! -L "$f" || exit 1
                test -e "$f" || continue
                test -f "$f" && test "$(stat -c %h "$f")" = 1 || exit 1
                chown nfa:nfa "$f"
                chmod u+rw "$f"
            done
        done
    elif test "$key" = netagent && test -z "$(ls -A "$dir")"; then
        chown nfa:nfa "$dir"
    fi
done
'''


def restore(candidate, image, backup, fresh, mapping, expected):
    if fresh:
        args = ['--mount', f'type=bind,source={backup},target=/snapshot,readonly']
        for key, name in fresh.items():
            args += ['--mount', f'type=volume,source={name},target=/restore/{key},volume-nocopy']
        docker('run', '--pull=never', '--rm', '--network', 'none', '--read-only', '--entrypoint',
               '/bin/bash', *args, image, '-ec', RESTORE, '--', *fresh, timeout=3600)
    for key, path in mapping.items():
        if path in EXTRA_FILES or key == 'web-reports':
            dest = WEB_REPORTS if key == 'web-reports' else str(Path(path).parent)
            with (backup / (key + '.tar')).open('rb') as f:
                docker('cp', '-a', '-', candidate + ':' + dest + '/', stdin=f, timeout=3600)
    with tempfile.TemporaryDirectory(dir=backup) as tmp:
        for path, snapshot_files in expected.items():
            origin = path if path in EXTRA_FILES else path + '/.'
            copied = pack(candidate, origin, Path(tmp) / 'readback.tar')
            for name, entry in snapshot_files.items():
                changed_owner = (path == WEB_REPORTS and name == '.') or (
                    'netagent' in fresh and path == VOLUMES['netagent'] and name == '.') or (
                    'setup-state' in fresh and path == STATE and (name == '.' or re.fullmatch(
                        r'(run|update|netagent)(\.start\.lock|\.last-job|\.log|-run\.sh)', name)))
                require(name in copied and (copied[name] == entry or
                        (changed_owner and copied[name][:2] == entry[:2])),
                        'Data verification failed at ' + path + '/' + name)
    print('Verified all archived files in the stopped replacement')


def running_version(src):
    return docker('exec', src, 'cat', WEB + '/VERSION')


def wait_ready(container, timeout, release):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        current = inspect(container)
        require(current['State']['Running'], 'Container exited while starting')
        if current['State']['Health']['Status'] == 'healthy':
            require(running_version(container) == release, 'Unexpected running NFA version')
            return current
        time.sleep(2)
    raise RuntimeError('Timed out waiting for the Docker health check')


def check_candidate(source, new, mounts, image, overrides):
    require(new['Image'] == image and deployment(new) == mounts, 'Unexpected image or mount plan')
    ignored = {'Binds', 'Mounts', 'ConsoleSize', 'ContainerIDFile'}
    a, b = source['HostConfig'], new['HostConfig']
    changed = [k for k in sorted(set(a) | set(b))
               if k not in ignored and (a.get(k) or None) != (b.get(k) or None)]
    require(not changed, 'Cannot reproduce Docker setting ' + ', '.join(changed) + '. See DOCKER.md')
    for k in ('Tty', 'OpenStdin', 'Domainname', 'WorkingDir'):
        require(source['Config'].get(k) == new['Config'].get(k), 'Custom ' + k + ' needs manual review')
    require(overrides.items() <= environment(new['Config']).items(), 'Environment mismatch')


def recover(options, source, candidate, retained, stamp, current):
    # A stop, rename or start may have succeeded even if the CLI was interrupted.
    # Never let housekeeping on a still-unstarted candidate block the old service.
    name, src = options.container, source['Id']
    if inspect(src)['Name'] == '/' + retained:
        replacement = inspect(candidate)
        if replacement['Name'] == '/' + name:
            if replacement['State']['Running']:
                docker('stop', '--time', '30', candidate)
            require(not inspect(candidate)['State']['Running'], 'Replacement still running')
            docker('rename', candidate, name + '-failed-' + stamp)
        docker('rename', src, name)
    require(inspect(src)['Name'] == '/' + name, 'Original container name changed unexpectedly')
    if not inspect(src)['State']['Running']:
        docker('start', src)
    if restart_policy(inspect(src)['HostConfig']) != restart_policy(source['HostConfig']):
        docker('update', '--restart=' + restart_policy(source['HostConfig']), src)
    wait_ready(src, options.timeout, current)


def discard(temp_name, stamp_label, stamp, backup):
    # The source was never stopped: nothing here is needed for a recovery, and
    # inspect.json holds the environment of the container. An interrupted
    # docker command may still have done its work, so ask Docker what exists.
    with suppress(Exception):
        if docker('ps', '--all', '--quiet', '--filter', 'name=' + temp_name):
            docker('rm', temp_name)
    with suppress(Exception):
        volumes = docker('volume', 'ls', '--quiet', '--filter', 'label=' + stamp_label + '=' + stamp)
        if volumes:
            docker('volume', 'rm', *volumes.splitlines())
    for file in ('inspect.json', 'volumes.json'):
        with suppress(OSError):
            (backup / file).unlink()


def replace(options, source, paths, mounted, current, release, image, backup):
    name, src = options.container, source['Id']
    stamp = time.strftime('%Y%m%d-%H%M%S', time.gmtime()) + '-' + secrets.token_hex(4)
    stamp_label = 'io.nfa.host-update.id'
    retained = name + '-pre-update-' + stamp
    temp_name = name + '-candidate-' + stamp
    base = json.loads(docker('image', 'inspect', source['Image']))[0]['Config']
    fresh = {key: name + '-' + stamp + '-' + key
             for key, path in VOLUMES.items() if path not in mounted}
    mounts = {**mounted, **{VOLUMES[k]: v for k, v in fresh.items()}}
    args, overrides = create_args(source, base, mounts)
    stopping = False
    try:
        (backup / 'inspect.json').write_text(json.dumps(source, indent=2))
        (backup / 'volumes.json').write_text(json.dumps(mounts, indent=2))
        print('Private backup directory:', backup)
        print('Previous container will be retained as', retained)
        for volume in fresh.values():
            docker('volume', 'create', '--label', 'io.nfa.host-update.container=' + name,
                   '--label', stamp_label + '=' + stamp, volume)
            details = json.loads(docker('volume', 'inspect', volume))[0]
            require(details['Labels'].get(stamp_label) == stamp, 'Unexpected existing volume ' + volume)
        with tempfile.NamedTemporaryFile(mode='w', dir=backup) as env:
            for key, value in overrides.items():
                env.write(key + '=' + value + '\n')
            env.flush()
            candidate = docker('create', '--pull=never', '--name', temp_name,
                               '--env-file', env.name, *args, image)
        check_candidate(source, inspect(candidate), mounts, image, overrides)
        again = inspect(name)
        require(again['Id'] == src and again['State']['StartedAt'] == source['State']['StartedAt']
                and again['HostConfig'] == source['HostConfig'] and running_version(src) == current,
                'Source changed during preparation. Retry')
        require(paths == source_files(src, mounted), 'Data paths changed during preparation. Retry')
        check_writers(src, deployment(again))
        print('Stopping', name, 'for a consistent snapshot')
        stopping = True
        docker('stop', '--time', '45', src)
        require(inspect(src)['State']['Status'] == 'exited', 'Could not stop the source')
        mapping, expected = snapshot(src, backup, paths)
        restore(candidate, image, backup, fresh, mapping, expected)
        docker('update', '--restart=no', src)
        docker('rename', src, retained)
        docker('rename', candidate, name)
        docker('start', candidate)
        ready = wait_ready(candidate, options.timeout, release)
        require(not ready['RestartCount'], 'Replacement restarted unexpectedly')
        check_candidate(source, ready, mounts, image, overrides)
        require(state_writable(candidate), 'Setup job state is not writable by nfa')
        print('NFA', release, 'is healthy. Previous container:', retained, '(stopped)')
    except BaseException:
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            signal.signal(sig, signal.SIG_IGN)
        if not stopping:
            discard(temp_name, stamp_label, stamp, backup)
            with suppress(OSError):
                print('The update ended before the container was stopped. It keeps running, and what',
                      'the update had created was removed.', file=sys.stderr)
            raise
        with suppress(OSError):
            print('Replacement failed. Recovery information:', backup, file=sys.stderr)
        recover(options, source, candidate, retained, stamp, current)
        with suppress(OSError):
            print('Restored the original container. Shared volumes may have changed.', file=sys.stderr)
        with suppress(Exception):
            docker('update', '--restart=no', candidate)
        raise


def installed():
    lines = docker('image', 'ls', '--no-trunc', '--format', '{{.Tag}} {{.ID}}', 'nfa')
    return {'nfa:' + tag: identity for tag, identity in (line.split() for line in lines.splitlines())}


def check_release_tag(release, ids):
    before = installed()
    target = 'nfa:' + release
    require(target not in before or before[target] in ids, 'A different local image has tag ' + target)
    return before, target


def apply(options, source, paths, mounted, current, release, ids, tags, archive):
    # A separate --check cannot guarantee the tag is unchanged at apply time.
    before, target = check_release_tag(release, ids)
    backup = Path(tempfile.mkdtemp(prefix=options.container + '-update-', dir=options.backup_dir))
    try:
        if before.get(target) not in ids:
            with open(archive, 'rb') as f:     # may lie where a snap cannot look
                docker('load', stdin=f, timeout=1800)
        loaded = installed()
        image = loaded.get(target)
        require(image in ids, 'Loaded image does not match the verified archive')
        # A rollback keeps the verified version tag cached but restores latest.
        # On retry, reconcile only the tags supplied by this archive.
        if 'nfa:latest' in tags and loaded.get('nfa:latest') != image:
            docker('image', 'tag', image, 'nfa:latest')
        replace(options, source, paths, mounted, current, release, image, backup)
    except BaseException:
        # Only an empty directory goes: a backup that was taken stays.
        with suppress(OSError):
            backup.rmdir()
        latest = before.get('nfa:latest')
        if 'nfa:latest' in tags and latest not in ids:
            after = installed()
            if after.get('nfa:latest') in ids:
                if latest:
                    docker('image', 'tag', latest, 'nfa:latest')
                elif after.get(target) == after['nfa:latest']:
                    # Only undo the added alias. The release tag must remain.
                    docker('image', 'rm', 'nfa:latest')
        raise


def confirm(name, release):
    # stdin contains this program. Terminals do not support a seekable r+ stream.
    with open('/dev/tty', 'r') as reader, open('/dev/tty', 'w') as writer:
        print(f'Update {name} to {release}? [y/N] ', file=writer, end='', flush=True)
        return reader.readline().strip().lower() in ('y', 'yes')


def main():
    parser = argparse.ArgumentParser(prog='nfa-docker-update.sh',
                                     description='Update a direct docker run NFA deployment on its Linux host.')
    parser.add_argument('--container', default='nfa', help='running container name (default: nfa)')
    parser.add_argument('--archive', type=Path, help='local Docker image tar.gz with adjacent .sha256')
    parser.add_argument('--backup-dir', type=Path, help='parent directory (default: /var/backups, '
                        'or /root/nfa-backups where Docker is a snap package)')
    parser.add_argument('--timeout', type=int, default=120, help='seconds for the Docker health check')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--check', action='store_true', help='read-only inspection, no download or stop')
    mode.add_argument('--yes', action='store_true', help='skip interactive confirmation')
    options = parser.parse_args()
    require(sys.platform.startswith('linux') and os.geteuid() == 0, 'Run as root on the Linux Docker host')
    require(sys.version_info >= (3, 8), 'Python 3.8 or newer is required')
    require(re.fullmatch('[a-zA-Z0-9][a-zA-Z0-9_.-]*', options.container) and options.timeout > 0,
            'Invalid container name or timeout')
    require(options.backup_dir is None or options.backup_dir.is_absolute() and ',' not in str(options.backup_dir),
            'Use an absolute backup directory without commas')
    endpoint = os.environ.get('DOCKER_HOST')
    if not endpoint or os.environ.get('DOCKER_CONTEXT'):
        endpoint = docker('context', 'inspect', '--format', '{{.Endpoints.docker.Host}}')
    require(endpoint.startswith('unix:///'), 'Run on the Docker host with its local Docker context')
    if options.backup_dir is None:
        # Docker reads the backup as well. A snap package sees home folders only.
        snap = (shutil.which('docker') or '').startswith('/snap/') or docker(
            'info', '--format', '{{.DockerRootDir}}').startswith('/var/snap/')
        options.backup_dir = Path('/root/nfa-backups' if snap else '/var/backups')
    # Serialize image/tag changes even when different containers are targeted.
    if not options.check:
        lock = os.open('/run/nfa-docker-update.lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    arch = architecture()
    source = inspect(options.container)
    require(source['Name'] == '/' + options.container and source['State']['Running']
            and (source['State'].get('Health') or {}).get('Status') == 'healthy',
            'Expected the named, running, healthy NFA container')
    mounted = deployment(source)
    check_writers(source['Id'], mounted)
    base = json.loads(docker('image', 'inspect', source['Image']))[0]['Config']
    create_args(source, base, mounted)
    if STATE in mounted and not state_writable(source['Id']):
        print('Setup job state is not writable. Copying it to a new volume for permission repair.')
        del mounted[STATE]
    current = running_version(source['Id'])
    version(current)
    marker = docker('exec', source['Id'], 'sh', '-ec',
                    'p=/home/nfa/nfa/system-config/.nfa-version; if test -f "$p"; then cat "$p"; fi')
    minimum = max([current, marker or current], key=version)
    print('Current NFA:', current, 'Container:', options.container, 'Architecture:', arch)
    print('Reuse', len(mounted), 'mounts and create', len(VOLUMES) - len(mounted), 'named volumes')
    print('Network:', source['HostConfig']['NetworkMode'], 'Backup directory:', options.backup_dir)
    paths = source_files(source['Id'], mounted)
    if options.check:
        if options.archive:
            release, ids, _ = verify_archive(options.archive, arch, minimum)
            check_release_tag(release, ids)
            print('Verified local image:', release)
        print('Inspection complete. No changes made.')
        return
    options.backup_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=options.backup_dir) as work:
        print('Checking', options.archive or (SITE + '/nfa-' + arch + '.tar.gz'))
        archive = get_archive(options.archive, arch, Path(work))
        release, ids, tags = verify_archive(archive, arch, minimum)
        print('Verified image for NFA', release)
        if source['Image'] in ids and len(mounted) == len(VOLUMES) and current == release:
            print('Already running this image with all persistent volumes. No restart needed.')
            return
        print('This stops and replaces the container. Stop other NFA work until it finishes.')
        if not options.yes and not confirm(options.container, release):
            print('Cancelled. Container unchanged.')
            return
        apply(options, source, paths, mounted, current, release, ids, tags, archive)


def interrupt(signum, frame):
    raise InterruptedError('Interrupted by signal ' + str(signum))


if __name__ == '__main__':
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, interrupt)
    try:
        main()
    except Exception as error:
        sys.exit('NFA host update failed: ' + str(error))
PY
