"""Host update guardrails without a daemon. See docker/test-host-update.sh for real migrations."""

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
