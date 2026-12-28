import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

// Fabric Exit: a Save or Delete of a shared profile-level peer carries the
// names the dialog showed, and is asked again when the backend names another
// user. The add dialog reads the profile list again before it refuses. A list
// that skipped a host_vars file says so. A peer on lo or on a routed port has
// no Local IP to edit. The delete confirmation only promises to remove the
// subinterface of its own row, and names one that another row holds.

const page = fs.readFileSync(new URL('../html/fabric-exit.html', import.meta.url), 'utf8');
const script = page.match(/<script>([\s\S]*?)<\/script>/)[1];
const settle = () => new Promise(resolve => setImmediate(resolve));

class Element {
    constructor() {
        this.value = ''; this.textContent = ''; this.style = {}; this.dataset = {};
        this.checked = false; this.disabled = false; this.readOnly = false; this.html = '';
        const classes = new Set();
        this.classList = { add: c => classes.add(c), remove: c => classes.delete(c), contains: c => classes.has(c),
            toggle: (c, on) => { if (on) classes.add(c); else classes.delete(c); } };
    }
    get innerHTML() { return this.html; }
    // Like a browser, a select shows its first option after its markup is replaced
    set innerHTML(html) { this.html = String(html); if (this.options.length) this.value = this.options[0].value; }
    // <option value=".." data-x=".."> with its dataset, as the browser exposes it
    get options() {
        return [...this.html.matchAll(/<option value="([^"]*)"([^>]*)>/g)].map(m => {
            const dataset = {};
            for (const attr of m[2].matchAll(/data-([a-z-]+)="([^"]*)"/g)) {
                dataset[attr[1].replace(/-([a-z])/g, (_, c) => c.toUpperCase())] = attr[2];
            }
            return { value: m[1], dataset };
        });
    }
    get selectedIndex() { return this.options.findIndex(o => o.value === this.value); }
    addEventListener() {}
}

function harness(handler) {
    const elements = new Map(), calls = [];
    const element = id => {
        if (!elements.has(id)) elements.set(id, new Element());
        return elements.get(id);
    };
    const context = vm.createContext({
        console: { error: () => {}, log: () => {} },
        document: { getElementById: element, addEventListener: () => {} },
        fetch: async (url, options = {}) => {
            const query = new URL(url, 'http://nfa.test').searchParams;
            const call = { action: query.get('action'), body: options.body ? JSON.parse(options.body) : null };
            calls.push(call);
            return { ok: true, status: 200, json: async () => handler(call) };
        },
    });
    vm.runInContext(script, context);
    return { context, element, calls, posts: action => calls.filter(c => c.action === action) };
}

const LISTS = {
    'list-external-peers': { success: true, peers: [], devices: [],
        bgp_profiles: { WITH_EXIT: { has_external: true, peer_group: 'WAN', bfd_enabled: false } } },
    'list-vtep-devices': { success: true, devices: [{ hostname: 'edge-a', ip: '' }] },
    'get-device': { success: true, config: {
        vrfs: { svc: { bgp: { bgp_profile: 'WITH_EXIT' } }, fw: { bgp: { bgp_profile: 'FW_ONLY' } }, bare: {} },
        interfaces: { swp25: {} } } },
};

const row = (overrides = {}) => ({
    device: 'edge-a', vrf: 'default', bgp_profile: 'UNDERLAY', peer_group: 'External',
    source: 'profile', shared_with: ['edge-b/default'], interface: '', local_ip: '', local_ip_cidr: '',
    remote_peer: '192.0.2.20', weight: null, policy_name: null, policy_direction: null,
    soft_reconfiguration: false, bfd_enabled: false, ...overrides,
});
const anyReply = call => ({ ...(LISTS[call.action] || {}), success: true,
    message: 'Deleted external peer 192.0.2.20 from BGP profile UNDERLAY (edge-a/default, edge-b/default)' });

// ---------------------------------------------------------------------------
// The confirmation names who it covers

// The list named edge-b only; the backend also finds a group_vars user
const SHARED_WITH = ['edge-b/default', 'group_vars/leaf/vrfs.yaml (VRF default)'];
const sharedRefusal = verb => ({ success: false, shared: true, shared_with: SHARED_WITH,
    error: `Peer 192.0.2.20 is defined in BGP profile UNDERLAY (peer group External), which is also used by: ${SHARED_WITH.join(', ')}. ${verb} Nothing was changed.` });
const refusalFor = call => sharedRefusal(call.action === 'update-external-peer'
    ? 'Saving changes the neighbor on all of them.' : 'Deleting it removes the neighbor from all of them.');
// What the backend does: the flag alone confirms nobody, every user has to be named
const refuseUnnamed = call => {
    if (!/^(update|delete)-external-peer$/.test(call.action)) return anyReply(call);
    const confirmed = call.body.confirmed_shared || [];
    return SHARED_WITH.every(name => confirmed.includes(name)) ? anyReply(call) : refusalFor(call);
};

test('a save confirms the users the dialog named and is asked again for one it did not name', async () => {
    const p = harness(refuseUnnamed);
    p.context.openEditModal(row());
    await p.context.savePeerEdit();
    const [first] = p.posts('update-external-peer');
    assert.equal(first.body.apply_to_shared, true);
    assert.deepEqual(first.body.confirmed_shared, ['edge-b/default']);
    // refused: nothing was saved, the dialog stays open and names every user
    assert.ok(p.element('edit-peer-modal').classList.contains('visible'));
    assert.equal(p.element('result-modal-title').textContent, 'Shared Peer');
    assert.equal(p.element('result-modal-details').textContent, 'Save again to change all of them.');
    assert.equal(p.element('edit-shared-warning').textContent, 'This peer is defined in BGP profile UNDERLAY and ' +
        'is shared with: edge-b/default, group_vars/leaf/vrfs.yaml (VRF default). Saving or deleting it changes all of them.');

    await p.context.savePeerEdit();
    assert.equal(p.posts('update-external-peer').length, 2);
    assert.deepEqual(p.posts('update-external-peer')[1].body.confirmed_shared, SHARED_WITH);
    assert.equal(p.element('result-modal-title').textContent, 'Success');
    assert.ok(!p.element('edit-peer-modal').classList.contains('visible'));
});

test('a delete confirms the users the dialog named and is asked again for one it did not name', async () => {
    const p = harness(refuseUnnamed);
    p.context.openEditModal(row());
    p.context.deletePeer();
    await p.context.confirmDeletePeer();
    const [first] = p.posts('delete-external-peer');
    assert.equal(first.body.apply_to_shared, true);
    assert.deepEqual(first.body.confirmed_shared, ['edge-b/default']);
    // refused: nothing was deleted, the confirmation stays open and names every user
    assert.ok(p.element('delete-peer-modal').classList.contains('visible'));
    assert.equal(p.element('delete-shared-warning').textContent, 'This peer is defined in a shared BGP profile. ' +
        'It is also removed from: edge-b/default, group_vars/leaf/vrfs.yaml (VRF default). ' +
        'Nothing was deleted yet: press Delete Peer again to remove it from all of them.');

    await p.context.confirmDeletePeer();
    assert.equal(p.posts('delete-external-peer').length, 2);
    assert.deepEqual(p.posts('delete-external-peer')[1].body.confirmed_shared, SHARED_WITH);
    assert.equal(p.element('result-modal-title').textContent, 'Peer Deleted');
    assert.ok(!p.element('delete-peer-modal').classList.contains('visible'));
});

test('the names a save was refused for are also sent by a delete from the same dialog', async () => {
    const p = harness(refuseUnnamed);
    p.context.openEditModal(row());
    await p.context.savePeerEdit();
    p.context.deletePeer();
    assert.equal(p.element('delete-shared-warning').textContent, 'This peer is defined in a shared BGP profile. ' +
        'It is also removed from: edge-b/default, group_vars/leaf/vrfs.yaml (VRF default)');
    await p.context.confirmDeletePeer();
    assert.deepEqual(p.posts('delete-external-peer').map(c => c.body.confirmed_shared), [SHARED_WITH]);
    assert.equal(p.element('result-modal-title').textContent, 'Peer Deleted');
});

test('a row that is not shared sends neither the flag nor names', async () => {
    const p = harness(anyReply);
    p.context.openEditModal(row({ shared_with: [] }));
    await p.context.savePeerEdit();
    p.context.deletePeer();
    await p.context.confirmDeletePeer();
    for (const call of [...p.posts('update-external-peer'), ...p.posts('delete-external-peer')]) {
        assert.ok(!('apply_to_shared' in call.body) && !('confirmed_shared' in call.body), call.action);
    }
});

test('a refusal that names nobody new is an error, not another question', async () => {
    const p = harness(call => /external-peer$/.test(call.action) ? refusalFor(call) : anyReply(call));
    p.context.openEditModal(row({ shared_with: SHARED_WITH }));
    for (const clicks of [1, 2]) {
        await p.context.savePeerEdit();
        assert.equal(p.posts('update-external-peer').length, clicks);
        assert.equal(p.element('result-modal-title').textContent, 'Error');
    }
    p.context.deletePeer();
    for (const clicks of [1, 2]) {
        await p.context.confirmDeletePeer();
        assert.equal(p.posts('delete-external-peer').length, clicks);
        assert.equal(p.element('result-modal-title').textContent, 'Delete Failed');
    }
});

// ---------------------------------------------------------------------------
// The add dialog and a profile list that went stale

const HINT_NO_GROUP = 'BGP profile FW_ONLY has no external peer group. Add a peer group named External to it ' +
    '(VRF Report > BGP Profiles), or set fabric_exit: true on the peer group that holds its external peers, then add the peer.';

async function addDialog(vrf, addReply, lists) {
    const p = harness(call => call.action === 'add-external-peer' ? addReply : lists[call.action]);
    await p.context.loadExternalPeers();
    p.context.openAddPeerModal();
    p.element('add-device').value = 'edge-a';
    await p.context.onAddDeviceChange();
    p.element('add-vrf').value = vrf;
    p.context.onAddVrfChange();
    return p;
}

async function fillAndSave(p) {
    p.element('add-parent-interface').value = 'swp25';
    p.element('add-vlan-id').value = '3101';
    p.element('add-local-ip').value = '198.51.100.0/31';
    p.element('add-remote-peer').value = '198.51.100.1';
    await p.context.saveNewPeer();
    await settle();
}

test('add dialog asks again before refusing a profile that had no external peer group', async () => {
    const lists = { ...LISTS };
    const added = { success: true, bgp_profile: 'FW_ONLY', peer_group: 'External', profile_created: false };
    const p = await addDialog('fw', added, lists);
    assert.equal(p.element('add-profile-hint').textContent, HINT_NO_GROUP);
    await fillAndSave(p);
    // the list still says so: refused here, with the same text
    assert.deepEqual(p.posts('add-external-peer'), []);
    assert.equal(p.element('result-modal-title').textContent, 'Cannot Add Peer');
    assert.equal(p.element('result-modal-message').textContent, HINT_NO_GROUP);
    assert.equal(p.element('add-save-btn').disabled, false);

    // the group is added elsewhere while the page stays open
    lists['list-external-peers'] = { success: true, peers: [], devices: [], bgp_profiles: {
        ...LISTS['list-external-peers'].bgp_profiles, FW_ONLY: { has_external: true, peer_group: 'External', bfd_enabled: false } } };
    await fillAndSave(p);
    assert.equal(p.posts('add-external-peer').length, 1);
    assert.equal(p.element('add-profile-hint').textContent,
        'The peer is saved on this device only (host_vars), in peer group External of this profile. The profile is not changed.');
    assert.equal(p.element('result-modal-title').textContent, 'Peer Added');
    assert.equal(p.element('result-modal-details').textContent, 'Saved in host_vars of edge-a: peer group External of profile FW_ONLY');
});

test('add dialog leaves the check to the backend when the profile list cannot be read again', async () => {
    const refusal = { success: false, error: 'BGP profile FW_ONLY (VRF fw on edge-a) has no external peer group. Nothing was changed.' };
    for (const unreadable of [{ success: false, error: 'bgp_profiles.yaml could not be read' }, undefined]) {
        const lists = { ...LISTS };
        const p = await addDialog('fw', refusal, lists);
        // an error reply, or no JSON at all
        lists['list-external-peers'] = unreadable;
        await fillAndSave(p);
        assert.equal(p.posts('add-external-peer').length, 1);
        assert.equal(p.element('result-modal-title').textContent, 'Add Failed');
        assert.equal(p.element('result-modal-message').textContent, refusal.error);
    }
});

test('add dialog reads the profile list again only when it is about to refuse', async () => {
    const lists = { ...LISTS };
    // a profile that has its group, and a VRF without a profile
    const p = await addDialog('svc', { success: true, bgp_profile: 'WITH_EXIT', peer_group: 'WAN' }, lists);
    await fillAndSave(p);
    const q = await addDialog('bare', { success: true }, lists);
    await fillAndSave(q);
    assert.deepEqual(q.posts('add-external-peer'), []);
    assert.equal(q.element('result-modal-title').textContent, 'Cannot Add Peer');
    // the first read is the page load; the second follows the successful add
    assert.equal(p.posts('list-external-peers').length, 2);
    assert.equal(q.posts('list-external-peers').length, 1);
});

test('the number of peers with BFD is green when there is one', async () => {
    for (const [peers, text, green] of [[[], '0/0', false], [[row(), row()], '0/2', false],
        [[row(), row({ bfd_enabled: true })], '1/2', true]]) {
        const p = harness(call => ({ ...LISTS, 'list-external-peers': { ...LISTS['list-external-peers'], peers } })[call.action]);
        await p.context.loadExternalPeers();
        assert.equal(p.element('bfd-enabled').textContent, text);
        assert.equal(p.element('bfd-card').classList.contains('card-success'), green, text);
    }
});

// ---------------------------------------------------------------------------
// A list that skipped a host_vars file

test('a list that skipped unparsable host_vars files says so above the table and in the add dialog', async () => {
    const warning = 'Some host_vars files could not be parsed: edge-b.yaml';
    let replies = {
        'list-external-peers': { success: true, peers: [], devices: [], bgp_profiles: {}, warning,
            errors: { 'edge-b.yaml': 'could not determine a constructor' } },
        'list-vtep-devices': { success: true, devices: [{ hostname: 'edge-a', ip: '' }], warning },
    };
    const p = harness(call => replies[call.action]);
    await p.context.loadExternalPeers();
    assert.equal(p.element('list-warning').style.display, 'block');
    assert.equal(p.element('list-warning').textContent, 'Some host_vars files could not be parsed: edge-b.yaml. ' +
        'External peers of these devices are not shown and the counts above are incomplete.');
    p.context.openAddPeerModal();
    assert.equal(p.element('add-device-warning').style.display, 'block');
    assert.equal(p.element('add-device-warning').textContent, 'Some host_vars files could not be parsed: edge-b.yaml. ' +
        'These devices cannot be selected until the file is fixed.');

    // the file parses again: the next load takes both notices away
    replies = { 'list-external-peers': { success: true, peers: [], devices: [], bgp_profiles: {} },
        'list-vtep-devices': { success: true, devices: [{ hostname: 'edge-a', ip: '' }, { hostname: 'edge-b', ip: '' }] } };
    await p.context.loadExternalPeers();
    for (const id of ['list-warning', 'add-device-warning']) {
        assert.equal(p.element(id).style.display, 'none');
        assert.equal(p.element(id).textContent, '');
    }

    // a list that failed has its own error and no notice
    replies = { 'list-external-peers': { success: false, error: 'bgp_profiles.yaml could not be read', warning },
        'list-vtep-devices': { success: false, error: 'host_vars could not be read', warning } };
    await p.context.loadExternalPeers();
    for (const id of ['list-warning', 'add-device-warning']) {
        assert.equal(p.element(id).style.display, 'none');
        assert.equal(p.element(id).textContent, '');
    }
});

test('the notices have their place in the page', () => {
    const before = (first, second) => page.indexOf(first) !== -1 && page.indexOf(first) < page.indexOf(second);
    assert.ok(before('<div id="list-warning" style="display: none;', '<div class="table-container">'));
    const addDialogMarkup = page.slice(page.indexOf('id="add-peer-modal"'), page.indexOf('<!-- Success/Error Modal -->'));
    assert.ok(addDialogMarkup.includes('id="add-device-warning" style="display: none;'));
    const deleteMarkup = page.slice(page.indexOf('id="delete-peer-modal"'), page.indexOf('<script>'));
    assert.match(deleteMarkup, /id="delete-subif-note">\s*This will also remove the associated subinterface\s*<\/p>/);
    assert.match(deleteMarkup, /<p style="display: none;[^>]*id="delete-left-subif-warning"><\/p>/);
});

// ---------------------------------------------------------------------------
// A peer on lo or on a routed port

test('a peer on lo or on a routed port is saved with its BGP settings only', async () => {
    const unmanaged = [
        row({ source: 'host', shared_with: [], weight: 50, interface: 'lo', local_ip: 'lo', local_ip_cidr: 'lo' }),
        row({ source: 'host', shared_with: [], weight: 50, interface: 'swp11', local_ip: '198.51.100.9', local_ip_cidr: '198.51.100.9/29' }),
    ];
    for (const peer of unmanaged) {
        const p = harness(anyReply);
        p.context.openEditModal(peer);
        assert.equal(p.element('edit-local-ip').readOnly, true);
        assert.equal(p.element('edit-local-ip').value, peer.local_ip_cidr);
        assert.equal(p.element('edit-interface-hint').textContent, `This peer uses ${peer.interface}, which is not a ` +
            'subinterface managed on this page. Only its BGP settings are saved; the Local IP is shown for reference.');
        // an untouched save is not stopped by a Local IP that is no address
        await p.context.savePeerEdit();
        assert.equal(p.element('result-modal-title').textContent, 'Success');

        // whatever the field holds, no Local IP is sent
        p.context.openEditModal(peer);
        p.element('edit-local-ip').value = '198.51.100.11/29';
        await p.context.savePeerEdit();
        assert.deepEqual(p.posts('update-external-peer').map(c =>
            [c.body.interface, c.body.original_interface, c.body.local_ip, c.body.weight]),
        [[peer.interface, peer.interface, '', 50], [peer.interface, peer.interface, '', 50]]);
    }
});

test('a subinterface peer still has its Local IP checked and sent', async () => {
    const p = harness(anyReply);
    p.context.openEditModal(row({ source: 'host', shared_with: [], interface: 'swp25.3101',
        local_ip: '198.51.100.0', local_ip_cidr: '198.51.100.0/31' }));
    assert.equal(p.element('edit-local-ip').readOnly, false);
    assert.equal(p.element('edit-interface-hint').textContent, 'Subinterface for this external connection');
    p.element('edit-local-ip').value = 'lo';
    await p.context.savePeerEdit();
    assert.deepEqual(p.posts('update-external-peer'), []);
    assert.equal(p.element('result-modal-title').textContent, 'Invalid Input');
    assert.equal(p.element('result-modal-message').textContent, 'Local IP is not a valid IP address');

    p.element('edit-local-ip').value = '198.51.100.2/31';
    await p.context.savePeerEdit();
    assert.deepEqual(p.posts('update-external-peer').map(c => [c.body.interface, c.body.local_ip]),
        [['swp25.3101', '198.51.100.2/31']]);
});

// ---------------------------------------------------------------------------
// What a delete leaves behind

const entry = { vrf: 'svc', bgp_profile: 'WITH_EXIT', remote_peer: '198.51.100.1' };
const LEFT_ONE = 'Not removed: subinterface swp25.3101 on edge-b (VRF svc). It is on the link to this peer, and only the ' +
    'subinterface of the row being deleted is removed. Cancel and delete the peer from the edge-b / svc row ' +
    'to remove it with the peer, or delete it afterwards in Fabric Config.';

async function withRows(rows) {
    const lists = { ...LISTS, 'list-external-peers': { ...LISTS['list-external-peers'], peers: rows } };
    const p = harness(call => ({ ...(lists[call.action] || {}), success: true }));
    await p.context.loadExternalPeers();
    return p;
}

test('deleting a shared peer from a row without its subinterface names the subinterface that stays', async () => {
    const other = row({ ...entry, shared_with: ['edge-b/svc'] });
    const owner = row({ ...entry, device: 'edge-b', interface: 'swp25.3101', local_ip: '198.51.100.0',
        local_ip_cidr: '198.51.100.0/31', shared_with: ['edge-a/svc'] });
    const hostPeer = row({ ...entry, device: 'edge-b', source: 'host', shared_with: [], interface: 'swp26.3200',
        remote_peer: '198.51.100.9' });
    const p = await withRows([other, owner, hostPeer]);

    // the row that does not hold the subinterface: it is named, and nothing claims it is removed
    p.context.openEditModal(other);
    p.context.deletePeer();
    assert.equal(p.element('delete-subif-note').style.display, 'none');
    assert.equal(p.element('delete-left-subif-warning').style.display, 'block');
    assert.equal(p.element('delete-left-subif-warning').textContent, LEFT_ONE);
    // the request is the one the row always sent
    await p.context.confirmDeletePeer();
    assert.deepEqual(p.posts('delete-external-peer').map(c => [c.body.device, c.body.interface]), [['edge-a', '']]);

    // the row that holds it: removed with the peer, nothing stays
    p.context.openEditModal(owner);
    p.context.deletePeer();
    assert.equal(p.element('delete-subif-note').style.display, 'block');
    assert.equal(p.element('delete-left-subif-warning').style.display, 'none');
    assert.equal(p.element('delete-left-subif-warning').textContent, '');

    // a host-level peer is this device's own entry
    p.context.openEditModal(hostPeer);
    p.context.deletePeer();
    assert.equal(p.element('delete-subif-note').style.display, 'block');
    assert.equal(p.element('delete-left-subif-warning').style.display, 'none');
});

test('a delete that leaves several subinterfaces, or one next to its own, sends the user to Fabric Config', async () => {
    const first = row({ ...entry, interface: 'swp25.3101', shared_with: ['edge-b/svc', 'edge-c/svc'] });
    const second = row({ ...entry, device: 'edge-b', interface: 'swp7.3101', shared_with: ['edge-a/svc', 'edge-c/svc'] });
    const third = row({ ...entry, device: 'edge-c', shared_with: ['edge-a/svc', 'edge-b/svc'] });
    const p = await withRows([first, second, third]);

    // its own subinterface goes, the one on edge-b stays: no single row removes both
    p.context.openEditModal(first);
    p.context.deletePeer();
    assert.equal(p.element('delete-subif-note').style.display, 'block');
    assert.equal(p.element('delete-left-subif-warning').textContent, 'Not removed: subinterface swp7.3101 on edge-b (VRF svc). ' +
        'It is on the link to this peer, and only the subinterface of the row being deleted is removed. ' +
        'Delete it afterwards in Fabric Config.');

    p.context.openEditModal(third);
    p.context.deletePeer();
    assert.equal(p.element('delete-subif-note').style.display, 'none');
    assert.equal(p.element('delete-left-subif-warning').textContent, 'Not removed: subinterface swp25.3101 on edge-a (VRF svc), ' +
        'subinterface swp7.3101 on edge-b (VRF svc). They are on links to this peer, and only the subinterface of the row ' +
        'being deleted is removed. Delete them afterwards in Fabric Config.');
});

test('a peer on lo or on a routed port has no subinterface the delete could remove', async () => {
    for (const iface of ['lo', 'swp11', '']) {
        const p = await withRows([]);
        p.context.openEditModal(row({ source: 'host', shared_with: [], interface: iface }));
        p.context.deletePeer();
        assert.equal(p.element('delete-subif-note').style.display, 'none', iface);
        assert.equal(p.element('delete-left-subif-warning').style.display, 'none', iface);
    }
});
