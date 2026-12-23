"""The CLI destination and migration guards agree with the web inventory."""
import pytest
from nfa.fabric_inventory import command_target, inventory_info
from nfa.migration_bounce import with_group_vrfs


def test_only_primary_inventory_resolves_commands(tmp_path):
    inv = tmp_path / 'inventory'
    inv.mkdir()
    (inv / 'hosts').write_text('[old]\nleaf1 ansible_host=192.0.2.90\n')
    ini = inv / 'inventory.ini'
    ini.write_text('[leaf] # group\n"leaf1":2222 ansible_host=192.0.2.1\n')
    conf = {'NFA_DIR': str(tmp_path)}
    assert command_target(conf, tmp_path, 'leaf1') == ('192.0.2.1', 'cumulus')
    ini.write_text('[leaf]\nleaf1 # ansible_host=192.0.2.90\n')
    assert command_target(conf, tmp_path, 'leaf1')[0] is None
    ini.write_text('[leaf]\nleaf1 ansible_host=x\n[second]\nleaf1 ansible_host=y\n')
    with pytest.raises(ValueError, match='Conflicting'):
        command_target(conf, tmp_path, 'leaf1')


@pytest.mark.parametrize('scalar', ['42', '" 42 "', '"42"'])
def test_yaml_identity_takes_precedence(tmp_path, scalar):
    inv = tmp_path / 'inventory'
    inv.mkdir()
    (inv / 'inventory.ini').write_text('[old]\n42 ansible_host=192.0.2.90\n')
    devices = tmp_path / 'devices.yaml'
    devices.write_text('devices:\n  192.0.2.1: {username: ops, hostname: ' + scalar + '}\n')
    conf = {'NFA_DIR': str(tmp_path)}
    assert command_target(conf, tmp_path, '42') == ('192.0.2.1', 'ops')
    devices.write_text(devices.read_text()+'  192.0.2.2: {hostname: 42}\n')
    with pytest.raises(ValueError, match='devices.yaml could not be parsed'):
        command_target(conf, tmp_path, '42')


@pytest.mark.parametrize('entry', ['[leaf]\n"leaf1":2222', '[leaf]\nleaf[1:2]', '[leaf] # comment\nleaf1',
                                   '[mgmt]\nleaf1\n[leaf]\nleaf1', '[rack]\nleaf1\n[leaf:children]\nrack'])
def test_migration_membership_and_independent_mlag(tmp_path, entry):
    inv = tmp_path / 'inventory'
    group = inv / 'group_vars/leaf'
    group.mkdir(parents=True)
    (inv / 'inventory.ini').write_text(entry+'\n')
    (group / 'vrfs.yml').write_text('vrfs: {default: {bgp: {peers: [swp49]}}}\n')
    (group / 'mlag.yaml').write_text('mlag: {peerlink_members: [swp31]}\n')
    assert 'leaf' in inventory_info(tmp_path, 'leaf1')[0]
    assert with_group_vrfs(tmp_path, 'leaf1', {})['vrfs']['default']['bgp']['peers'] == ['swp49']
    assert with_group_vrfs(tmp_path, 'leaf1', {'vrfs': {}}) == {
        'vrfs': {}, 'mlag': {'peerlink_members': ['swp31']}}
    (group / 'vrfs.yaml').write_text('vrfs: {}\n')
    with pytest.raises(ValueError, match='Conflicting'):
        with_group_vrfs(tmp_path, 'leaf1', {})


@pytest.mark.parametrize('row', [{}, {'hostname':0}, {'hostname':{'name':'leaf1'}},
                                 {'hostname':'leaf1','role':{'a':'leaf'}}])
def test_invalid_ipam_fabric_rows_cannot_propose_removal(row):
    import sys
    from pathlib import Path
    with pytest.MonkeyPatch.context() as patch:
        patch.syspath_prepend(str(Path(__file__).resolve().parents[1] / 'html'))
        import inventory_bundle
        with pytest.raises(ValueError, match='IPAM fabric row 1'):
            inventory_bundle.validate_ipam_structure({'fabric':[row, {'hostname':'leaf2'}]})


def test_flat_yaml_and_legacy_ini_user_defaults(tmp_path):
    inv = tmp_path / 'inventory'
    inv.mkdir()
    (inv / 'inventory.ini').write_text('[old]\nleaf1 ansible_host=192.0.2.90\n')
    conf = {'NFA_DIR':str(tmp_path)}
    devices = tmp_path / 'devices.yaml'
    devices.write_text('defaults: {username: ops}\n192.0.2.2: leaf2 @leaf\n')
    assert command_target(conf, tmp_path, 'leaf1') == ('192.0.2.90','cumulus')
    assert command_target(conf, tmp_path, 'leaf1', use_default_for_ini=True) == ('192.0.2.90','ops')
    devices.write_text('192.0.2.1: {hostname: leaf1, username: " ops "}\n')
    assert command_target(conf, tmp_path, 'leaf1') == ('192.0.2.1','ops')
