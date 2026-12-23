"""Host update guardrails without a daemon. See docker/test-host-update.sh for real migrations."""

import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import pty
import tarfile
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'docker/nfa-docker-update.sh'


@pytest.fixture
def updater():
    payload = SCRIPT.read_text().split("<<'PY'\n", 1)[1].rsplit('\nPY\n', 1)[0]
    namespace = {'__name__': 'host_updater'}
    exec(compile(payload, str(SCRIPT), 'exec'), namespace)
    return namespace


def image_archive(directory, *, arch='amd64', tags=None, oci=True, bad_config=False):
    """Docker save uses a config ID on classic Docker and a manifest ID on containerd."""
    archive = directory / ('nfa-' + arch + '.tar.gz')
    config = json.dumps({
        'os': 'linux', 'architecture': arch,
        'config': {'Labels': {'version': '0.1.69', 'org.opencontainers.image.revision': 'b' * 40},
                   'Entrypoint': ['/docker-entrypoint.sh']},
    }).encode()
    config_id = 'sha256:' + hashlib.sha256(config).hexdigest()
    manifest = json.dumps({'config': {'digest': 'invalid' if bad_config else config_id}}).encode()
    manifest_id = 'sha256:' + hashlib.sha256(manifest).hexdigest()
    record = {'Config': 'config.json', 'Layers': ['layer.tar'], 'RepoTags': tags or ['nfa:0.1.69']}
    members = {'manifest.json': json.dumps([record]).encode(), 'config.json': config, 'layer.tar': b'test'}
    if oci:
        members[manifest_id.replace('sha256:', 'blobs/sha256/')] = manifest
        members['index.json'] = json.dumps({'manifests': [{'digest': manifest_id}]}).encode()
    with tarfile.open(archive, 'w:gz') as tar:
        for name, value in members.items():
            entry = tarfile.TarInfo(name)
            entry.size = len(value)
            tar.addfile(entry, io.BytesIO(value))
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    Path(str(archive) + '.sha256').write_text(f'{digest}  {archive.name}\n')
    return archive, config_id, manifest_id


@pytest.mark.parametrize('arch,oci', [('amd64', False), ('amd64', True), ('arm64', True)])
def test_accepts_verified_docker_archives(updater, tmp_path, arch, oci):
    path, config, manifest = image_archive(tmp_path, arch=arch, oci=oci)
    release, identities, tags = updater['verify_archive'](path, arch, '0.1.50')
    assert release == '0.1.69' and tags == ['nfa:0.1.69']
    assert identities == ({config, manifest} if oci else {config})


@pytest.mark.parametrize('options,arch,current,error', [
    ({'bad_config': True}, 'amd64', '0.1.50', 'Inconsistent OCI'),
    ({'tags': ['nfa:0.1.69', 'unrelated:latest']}, 'amd64', '0.1.50', 'tags'),
    ({}, 'arm64', '0.1.50', 'architecture'),
    ({}, 'amd64', '0.1.70', 'downgrade'),
])
def test_refuse_wrong_image_before_load(updater, tmp_path, options, arch, current, error):
    path, _, _ = image_archive(tmp_path, **options)
    with pytest.raises(RuntimeError, match=error):
        updater['verify_archive'](path, arch, current)


def test_archive_checks_require_exactly_one_matching_basename(updater, tmp_path):
    path, _, _ = image_archive(tmp_path)
    sidecar = Path(str(path) + '.sha256')
    line = sidecar.read_text()
    for data in (line + line, line.replace(path.name, 'other.gz'), line[:64], '0' * 64 + line[64:]):
        sidecar.write_text(data)
        with pytest.raises(RuntimeError, match='SHA-256'):
            updater['verify_archive'](path, 'amd64', '0.1.50')


def test_check_paths_cover_entrypoint_and_not_the_atomic_publication(updater):
    entry = (ROOT / 'docker/docker-entrypoint.sh').read_text()
    paths = {line.split()[2] for line in entry.splitlines() if line.strip().startswith('_setup_config_file ')}
    assert set(updater['CONFIG_FILES']) == paths
    volumes = set(updater['VOLUMES'].values())
    assert len(volumes) == 21
    assert '/home/nfa/nfa/.run.log' in updater['EXTRA_FILES']
    assert updater['STATE'] in volumes and updater['WEB_REPORTS'] not in volumes


def container():
    return {
        'Id': 'a' * 64, 'Name': '/nfa', 'State': {'Running': True},
        'NetworkSettings': {'Networks': {'bridge': {}}}, 'Mounts': [],
        'HostConfig': {'NetworkMode': 'bridge', 'AutoRemove': False, 'PublishAllPorts': False,
                       'VolumesFrom': None, 'Privileged': True, 'RestartPolicy': {'Name': 'unless-stopped'},
                       'PortBindings': {'80/tcp': [{'HostIp': '::1', 'HostPort': '8090'}]}},
        'Config': {'Entrypoint': ['/docker-entrypoint.sh'], 'Cmd': None, 'User': '',
                   'Env': ['TZ=UTC', 'SECRET=keep=this'], 'Hostname': 'a' * 12,
                   'Labels': {'version': '0.1.50', 'site': 'lab'}},
    }


def test_recreates_only_overrides_and_preserves_fixed_ports(updater):
    source = container()
    base = {'Labels': {'version': '0.1.50'}, 'Env': ['TZ=UTC']}
    args, overrides = updater['create_args'](source, base, updater['deployment'](source))
    assert overrides == {'TZ': 'UTC', 'SECRET': 'keep=this'}
    assert 'keep=this' not in str(args) and 'version=0.1.50' not in args
    assert '[::1]:8090:80/tcp' in args and '--privileged' in args and 'site=lab' in args
    source['HostConfig']['PortBindings']['80/tcp'][0]['HostPort'] = ''
    with pytest.raises(RuntimeError, match='fixed'):
        updater['create_args'](source, base, {})


@pytest.mark.parametrize('case', ['compose', 'mount', 'network', 'provision', 'auto-remove'])
def test_unsupported_options_are_not_silently_removed(updater, case):
    source = container()
    if case == 'compose':
        source['Config']['Labels']['com.docker.compose.project'] = 'example'
    elif case == 'mount':
        source['Mounts'] = [{'Destination': '/home/nfa/.ssh', 'Type': 'bind'}]
    elif case == 'network':
        source['NetworkSettings']['Networks']['extra'] = {}
    elif case == 'provision':
        source['Config']['Env'].append('NFA_PROVISION_STATE_DIR=/other')
    else:
        source['HostConfig']['AutoRemove'] = True
    with pytest.raises(RuntimeError):
        updater['deployment'](source)


def test_another_writer_is_a_blocker(updater):
    updater['docker'] = Mock(return_value='old\nother')
    with pytest.raises(RuntimeError, match='Shared'):
        updater['check_writers']('old', {'/home/nfa/.ssh': 'keys'})


@pytest.fixture
def source_probe(updater, tmp_path, monkeypatch, capsys):
    """Run the real container preflight against a private tree."""
    for identity in ('etc/nfa-users.conf', 'home/nfa/nfa/devices.yaml', 'etc/nfa.conf'):
        path = tmp_path / identity
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()

    def probe(*args):
        assert args[:5] == ('exec', 'src', 'python3', '-I', '-c')
        code = args[5]
        for prefix in ('/home/', '/etc/', '/var/'):
            code = code.replace("'" + prefix, "'" + str(tmp_path) + prefix)
        with monkeypatch.context() as patch:
            patch.setattr('sys.argv', ['-c', '[[],[]]'])
            patch.setattr('subprocess.check_output', Mock(return_value=getattr(probe, 'ps', '')))
            exec(code, {})
        return capsys.readouterr().out

    updater['docker'] = probe
    return lambda: updater['source_files']('src', {})


@pytest.mark.parametrize('parent', ['home/nfa/nfa/system-config', 'home/nfa/.nfa-state'])
def test_restore_directory_blocks_update_even_with_broken_manifest(source_probe, tmp_path, parent):
    recovery = tmp_path / parent / '.backup-import-recovery'
    recovery.mkdir(parents=True)
    with pytest.raises(SystemExit, match='restore recovery'):
        source_probe()
    (recovery / 'manifest.json').write_text('{}')
    with pytest.raises(SystemExit, match='restore recovery'):
        source_probe()
    recovery.rename(recovery.with_name(recovery.name + '.committed-123'))
    assert source_probe() == []


def test_only_expired_unclaimed_reservations_pass_the_read_only_probe(source_probe, tmp_path):
    marker = tmp_path / 'home/nfa/.nfa-state/run.active'
    marker.mkdir(parents=True)
    (marker / 'job_id').write_text('a' * 32)
    (marker / 'created').write_text('1000')
    with pytest.raises(SystemExit, match='run.active'):
        source_probe()
    os.utime(marker, (1000, 1000))
    assert source_probe() == []
    assert marker.is_dir()
    with marker.with_suffix('.start.lock').open('a') as reservation:
        fcntl.flock(reservation, fcntl.LOCK_EX)
        with pytest.raises(SystemExit, match='run.active'):
            source_probe()
    marker.with_suffix('.pid').write_text(str(os.getpid()))
    with pytest.raises(SystemExit, match='run.active'):
        source_probe()


@pytest.mark.parametrize('answer,expected', [(b'\n', False), (b'no\n', False), (b'y\n', True)])
def test_interactive_confirmation_on_nonseekable_terminal(updater, answer, expected):
    master, slave = pty.openpty()
    try:
        updater['open'] = lambda name, mode: open(os.ttyname(slave), mode)
        os.write(master, answer)
        assert updater['confirm']('nfa', '0.1.69') == expected
    finally:
        os.close(slave)
        os.close(master)


def test_snapshot_failure_starts_source_without_candidate_housekeeping(updater):
    source = container()
    source['State']['Running'] = False
    updater['inspect'] = lambda cid: {source['Id']: source}[cid]
    updater['docker'] = Mock()
    updater['wait_ready'] = Mock()
    args = SimpleNamespace(container='nfa', timeout=60)
    updater['recover'](args, source, 'not-created', 'retained', 'stamp', '0.1.50')
    updater['docker'].assert_called_once_with('start', source['Id'])
    updater['wait_ready'].assert_called_once_with(source['Id'], 60, '0.1.50')


@pytest.mark.parametrize('arch', ['amd64', 'arm64'])
def test_online_downloads_are_arch_specific_and_redispatch_only_over_https(updater, tmp_path, arch, monkeypatch):
    fetch = Mock()
    monkeypatch.setattr(updater['subprocess'], 'run', fetch)
    path = updater['get_archive'](None, arch, tmp_path)
    assert path == tmp_path / f'nfa-{arch}.tar.gz'
    for call, suffix in zip(fetch.call_args_list, ('.sha256', '')):
        argv = call.args[0]
        assert argv[-1] == f'https://aliaydemir.com/nfa-{arch}.tar.gz{suffix}'
        assert argv[argv.index('--proto') + 1] == argv[argv.index('--proto-redir') + 1] == '=https'
        assert call.kwargs['check']
    assert fetch.call_count == 2


@pytest.mark.parametrize('tag', ['absent', 'config', 'manifest', 'other'])
def test_read_only_check_verifies_local_tag_before_apply(updater, tmp_path, monkeypatch, tag):
    archive, config, manifest = image_archive(tmp_path)
    source = container()
    source['State']['Health'] = {'Status': 'healthy'}
    source['Image'] = 'old'
    local = {'config': config, 'manifest': manifest, 'other': 'other-image'}
    tags = {} if tag == 'absent' else {'nfa:0.1.69': local[tag]}

    def docker(*args, **kwargs):
        if args[:2] == ('image', 'inspect'):
            return json.dumps([{'Config': source['Config']}])
        if args[0] == 'exec':
            return ''
        raise AssertionError(args)

    updater.update(docker=docker, architecture=lambda: 'amd64', inspect=lambda _: source,
                   running_version=lambda _: '0.1.68', source_files=lambda *args: [],
                   installed=lambda: tags, replace=Mock())
    monkeypatch.setenv('DOCKER_HOST', 'unix:///mock')
    monkeypatch.delenv('DOCKER_CONTEXT', raising=False)
    monkeypatch.setattr(os, 'geteuid', lambda: 0)
    monkeypatch.setattr(updater['sys'], 'platform', 'linux')
    monkeypatch.setattr(updater['sys'], 'argv', ['-', '--check', '--archive', str(archive)])
    if tag == 'other':
        with pytest.raises(RuntimeError, match='A different local image has tag nfa:0.1.69'):
            updater['main']()
        with pytest.raises(RuntimeError, match='A different local image has tag nfa:0.1.69'):
            updater['apply'](SimpleNamespace(), source, [], {}, '0.1.68', '0.1.69', {config, manifest}, [], archive)
    else:
        updater['main']()
    updater['replace'].assert_not_called()


@pytest.mark.parametrize('correct', [True, False])
def test_load_before_replacement_and_verify_the_loaded_identity(updater, tmp_path, correct):
    archive, identity, manifest = image_archive(tmp_path)
    options = SimpleNamespace(backup_dir=tmp_path, container='nfa')
    loaded = {'nfa:0.1.69': manifest if correct else 'wrong-image'}
    updater['installed'] = Mock(side_effect=[{}, loaded])
    updater['docker'] = Mock()
    updater['replace'] = Mock()
    args = (options, container(), [], {}, '0.1.50', '0.1.69', {identity, manifest}, ['nfa:0.1.69'], archive)
    if correct:
        updater['apply'](*args)
        assert updater['replace'].call_args.args[-2] == manifest
    else:
        with pytest.raises(RuntimeError, match='Loaded image'):
            updater['apply'](*args)
        updater['replace'].assert_not_called()
    updater['docker'].assert_called_once_with('load', '--input', str(archive), timeout=1800)


def test_failed_update_restores_previous_latest_tag(updater, tmp_path):
    archive, identity, _ = image_archive(tmp_path)
    options = SimpleNamespace(backup_dir=tmp_path, container='nfa')
    loaded = {'nfa:0.1.69': identity, 'nfa:latest': identity}
    updater['installed'] = Mock(side_effect=[{'nfa:latest': 'old'}, loaded, loaded])
    updater['docker'] = Mock()
    updater['replace'] = Mock(side_effect=RuntimeError('test failure'))
    with pytest.raises(RuntimeError, match='test failure'):
        updater['apply'](options, container(), [], {}, '0.1.50', '0.1.69', {identity},
                         ['nfa:0.1.69', 'nfa:latest'], archive)
    updater['docker'].assert_called_with('image', 'tag', 'old', 'nfa:latest')


@pytest.mark.parametrize('has_latest', [True, False])
@pytest.mark.parametrize('existing', [True, False])
def test_retry_reconciles_only_tags_in_the_verified_archive(updater, tmp_path, has_latest, existing):
    options = SimpleNamespace(backup_dir=tmp_path, container='nfa')
    version = 'nfa:0.1.72'
    tags = [version, 'nfa:latest'] if has_latest else [version]
    initial = {'nfa:latest': 'old'} if existing else {}
    installed = initial.copy()

    def docker(*args, **kwargs):
        if args[0] == 'load':
            assert version not in installed
            installed.update(dict.fromkeys(tags, 'new'))
        elif args == ('image', 'rm', 'nfa:latest'):
            assert installed[version] == installed.pop('nfa:latest')
        else:
            assert args[:2] == ('image', 'tag')
            installed[args[3]] = args[2]

    updater['installed'] = lambda: installed.copy()
    updater['docker'] = docker
    updater['replace'] = Mock(side_effect=[RuntimeError('temporary failure'), None])
    args = (options, container(), [], {}, '0.1.71', '0.1.72', {'new'}, tags, tmp_path / 'image')
    with pytest.raises(RuntimeError, match='temporary failure'):
        updater['apply'](*args)
    assert installed == {**initial, version: 'new'}
    updater['apply'](*args)
    assert installed.get('nfa:latest') == ('new' if has_latest else initial.get('nfa:latest'))


@pytest.mark.parametrize('command', [
    '/bin/bash /usr/local/bin/nfa', 'python3 ./check_alerts.py',
    'python3 ./check_alerts.py --assets-only',
])
def test_update_refuses_scheduled_alert_stage(updater, source_probe, command):
    updater['docker'].ps = '99 ' + command
    with pytest.raises(SystemExit, match='NFA work is active'):
        source_probe()


def test_reopen_log_clears_only_old_empty_unclaimed_reservation(tmp_path, source_probe):
    import ast
    import re
    import shutil
    import subprocess
    import time

    if not shutil.which("flock"):
        pytest.skip("launch lock requires flock")
    source = (ROOT / 'html/setup-api.sh').read_text().split("python3 << 'PYTHON'\n", 1)[1].rsplit('\nPYTHON', 1)[0]
    safety = (ROOT / 'html/setup_safety.py').read_text()
    state = tmp_path / 'home/nfa/.nfa-state'
    marker = state / 'update.active'
    marker.mkdir(parents=True)

    def run(args, **kw):
        # Use the real script as the fixture owner, without sudo.
        return subprocess.run(['bash', *args[5:]], **kw)
    namespace = dict(os=os, time=time, re=re, nfa_user='nfa', subprocess=SimpleNamespace(run=run),
                     _read_service_file=lambda path: Path(path).read_text() if Path(path).is_file() else '',
                     load_setup_safety=lambda: SimpleNamespace(**namespace))
    for body in (source, safety):
        for node in ast.parse(body).body:
            if isinstance(node, ast.FunctionDef) and node.name in (
                    "background_job_status", "release_background_job", "completion_belongs_to_job",
                    "classify_background_job"):
                exec(compile(ast.Module(body=[node], type_ignores=[]), 'fixture', 'exec'), namespace)

    def reopen():
        return namespace['background_job_status'](str(state), 'update', False, None)
    reopen()
    assert marker.is_dir()
    os.utime(marker, (1000, 1000))
    with pytest.raises(SystemExit, match='update.active'):
        source_probe()
    pid = state / 'update.pid'
    pid.touch()
    reopen()
    assert marker.is_dir()
    pid.unlink()
    (marker / 'extra').touch()
    os.utime(marker, (1000, 1000))
    reopen()
    assert marker.is_dir()
    (marker / 'extra').unlink()
    os.utime(marker, (1000, 1000))
    reopen()
    assert not marker.exists()
    assert source_probe() == []

    for record in ("", "a"*32+" 99999999 900"):
        marker.mkdir()
        (marker / 'job_id').touch()
        pid.write_text("b"*32+" "+str(os.getpid())+" 1")
        os.utime(marker, (1000, 1000))
        reopen()
        assert marker.is_dir() and pid.exists()
        pid.write_text(record)
        reopen()
        assert not marker.exists() and not pid.exists()
        assert source_probe() == []

    for metadata in ({"job_id":""}, {"created":"100"}, {"job_id":"", "created":"100"}):
        marker.mkdir()
        for key, value in metadata.items():
            (marker / key).write_text(value)
        os.utime(marker, (1000, 1000))
        reopen()
        assert not marker.exists()
        assert source_probe() == []

    marker.mkdir()
    outside = tmp_path / "unrelated"
    outside.touch()
    (marker / "job_id").symlink_to(outside)
    os.utime(marker, (1000, 1000))
    reopen()
    assert (marker / "job_id").is_symlink()
    assert outside.exists()
