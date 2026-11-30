import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

// Fabric Exit: the add dialog keeps the VRF's BGP profile and never offers to
// create one, a peer that is one shared profile entry is announced before it
// is saved or deleted, and a peer without a managed subinterface can be saved.
// The backend has the last word: it names users of a profile the list did not
// show, and it checks the profile when the list could not be loaded.

const page = fs.readFileSync(new URL('../html/fabric-exit.html', import.meta.url), 'utf8');
const script = page.match(/<script>([\s\S]*?)<\/script>/)[1];
// Like a browser, an id the page markup does not declare is null
const pageIds = new Set([...page.replace(/<script[\s\S]*?<\/script>/g, '').matchAll(/\bid="([^"]+)"/g)].map(m => m[1]));
const settle = () => new Promise(resolve => setImmediate(resolve));

class Element {
    constructor() {
        this.value = ''; this.textContent = ''; this.style = {}; this.dataset = {};
        this.checked = false; this.disabled = false; this.readOnly = false; this.html = '';
        const classes = new Set();
        this.classList = { add: c => classes.add(c), remove: c => classes.delete(c), contains: c => classes.has(c) };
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
        if (!pageIds.has(id)) return null;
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

test('the page declares every element the peer dialogs fill', () => {
    for (const id of ['edit-shared-warning', 'edit-interface-hint', 'add-profile-hint', 'delete-shared-warning']) {
        assert.ok(pageIds.has(id), `fabric-exit.html has no element with id="${id}"`);
    }
});

const HINT_DEFAULT = 'Profile is determined by the VRF configuration';
const HINT_NO_GROUP = 'BGP profile FW_ONLY has no external peer group. Add a peer group named External to it ' +
    '(VRF Report > BGP Profiles), or set fabric_exit: true on the peer group that holds its external peers, then add the peer.';

const LISTS = {
    'list-external-peers': { success: true, peers: [], devices: [],
        bgp_profiles: { WITH_EXIT: { has_external: true, peer_group: 'WAN', bfd_enabled: false } } },
    'list-vtep-devices': { success: true, devices: [{ hostname: 'edge-a', ip: '' }] },
    'get-device': { success: true, config: {
        vrfs: { svc: { bgp: { bgp_profile: 'WITH_EXIT' } }, fw: { bgp: { bgp_profile: 'FW_ONLY' } }, bare: {} },
        interfaces: { swp25: {} } } },
};

async function addDialog(vrf, addReply = { success: true }, lists = LISTS) {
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

test('the page cannot ask for a per-device border profile', () => {
    for (const gone of ['OVERLAY_BORDER', 'create_border_profile', 'border_profile_suffix', 'will be created']) {
        assert.ok(!page.includes(gone), gone);
    }
});

test('add dialog keeps the VRF profile and saves the peer for this device', async () => {
    const p = await addDialog('svc', { success: true, bgp_profile: 'WITH_EXIT', peer_group: 'WAN', profile_created: false });
    assert.equal(p.element('add-profile').value, 'WITH_EXIT');
    assert.equal(p.element('add-profile-hint').textContent,
        'The peer is saved on this device only (host_vars), in peer group WAN of this profile. The profile is not changed.');
    await fillAndSave(p);
    const [add] = p.posts('add-external-peer');
    assert.deepEqual(Object.keys(add.body).sort(), ['device', 'interface', 'local_ip', 'policy_direction',
        'policy_name', 'remote_peer', 'soft_reconfiguration', 'vlan_id', 'vrf', 'weight']);
    assert.deepEqual([add.body.device, add.body.vrf, add.body.interface], ['edge-a', 'svc', 'swp25.3101']);
    assert.equal(p.element('result-modal-title').textContent, 'Peer Added');
    assert.equal(p.element('result-modal-details').textContent,
        'Saved in host_vars of edge-a: peer group WAN of profile WITH_EXIT');
});

test('add dialog explains a profile without an external peer group and sends nothing', async () => {
    const p = await addDialog('fw');
    assert.equal(p.element('add-profile').value, 'FW_ONLY');
    assert.equal(p.element('add-profile-hint').textContent, HINT_NO_GROUP);
    await fillAndSave(p);
    assert.deepEqual(p.posts('add-external-peer'), []);
    assert.equal(p.element('result-modal-title').textContent, 'Cannot Add Peer');
    assert.equal(p.element('result-modal-message').textContent, HINT_NO_GROUP);
});

test('add dialog says what is missing for a VRF without a BGP profile', async () => {
    const p = await addDialog('bare');
    assert.equal(p.element('add-profile').value, '');
    const hint = 'This VRF has no BGP profile. Assign a BGP profile to the VRF, then add the peer.';
    assert.equal(p.element('add-profile-hint').textContent, hint);
    await fillAndSave(p);
    assert.deepEqual(p.posts('add-external-peer'), []);
    assert.equal(p.element('result-modal-message').textContent, hint);
});

test('add dialog hint goes back to its default text', async () => {
    const p = await addDialog('fw');
    // back to the "Select VRF..." placeholder
    p.element('add-vrf').value = '';
    p.context.onAddVrfChange();
    assert.equal(p.element('add-profile').value, '');
    assert.equal(p.element('add-profile-hint').textContent, HINT_DEFAULT);

    p.element('add-vrf').value = 'fw';
    p.context.onAddVrfChange();
    assert.equal(p.element('add-profile-hint').textContent, HINT_NO_GROUP);
    // reopening the dialog
    p.context.openAddPeerModal();
    assert.equal(p.element('add-profile-hint').textContent, HINT_DEFAULT);
});

test('add dialog leaves the check to the backend when the profile list did not load', async () => {
    // which profiles have an external peer group is then unknown, not "none"
    const lists = { ...LISTS, 'list-external-peers': { success: false, error: 'bgp_profiles.yaml could not be read' } };
    const p = await addDialog('svc', { success: true, bgp_profile: 'WITH_EXIT', peer_group: 'WAN', profile_created: false }, lists);
    assert.equal(p.element('add-profile').value, 'WITH_EXIT');
    assert.equal(p.element('add-profile-hint').textContent, 'The BGP profile list could not be loaded. ' +
        'Whether this profile has an external peer group is checked when the peer is saved.');
    await fillAndSave(p);
    assert.equal(p.posts('add-external-peer').length, 1);
    assert.equal(p.element('result-modal-title').textContent, 'Peer Added');
    assert.equal(p.element('result-modal-details').textContent,
        'Saved in host_vars of edge-a: peer group WAN of profile WITH_EXIT');

    // the backend's refusal is shown as it is
    const refusal = { success: false, error: 'BGP profile FW_ONLY (VRF fw on edge-a) has no external peer group. Nothing was changed.' };
    const q = await addDialog('fw', refusal, lists);
    await fillAndSave(q);
    assert.equal(q.posts('add-external-peer').length, 1);
    assert.equal(q.element('result-modal-title').textContent, 'Add Failed');
    assert.equal(q.element('result-modal-message').textContent, refusal.error);

    // a VRF without a BGP profile cannot take a peer, whatever the list says
    const r = await addDialog('bare', { success: true }, lists);
    await fillAndSave(r);
    assert.deepEqual(r.posts('add-external-peer'), []);
    assert.equal(r.element('result-modal-title').textContent, 'Cannot Add Peer');

    // once the list loads again the dialog knows the profiles
    lists['list-external-peers'] = LISTS['list-external-peers'];
    await q.context.loadExternalPeers();
    await q.context.onAddDeviceChange();
    q.element('add-vrf').value = 'fw';
    q.context.onAddVrfChange();
    assert.equal(q.element('add-profile-hint').textContent, HINT_NO_GROUP);
});

const row = (overrides = {}) => ({
    device: 'edge-a', vrf: 'default', bgp_profile: 'UNDERLAY', peer_group: 'External',
    source: 'profile', shared_with: ['edge-b/default', 'edge-c/default'], interface: '', local_ip: '', local_ip_cidr: '',
    remote_peer: '192.0.2.20', weight: null, policy_name: null, policy_direction: null,
    soft_reconfiguration: false, bfd_enabled: false, ...overrides,
});
const anyReply = call => ({ ...(LISTS[call.action] || {}), success: true,
    message: 'Deleted external peer 192.0.2.20 from BGP profile UNDERLAY (edge-a/default, edge-b/default, edge-c/default)' });

test('a shared profile-level peer is announced and confirmed on save and delete', async () => {
    const p = harness(anyReply);
    p.context.openEditModal(row());
    assert.equal(p.element('edit-shared-warning').textContent, 'This peer is defined in BGP profile UNDERLAY and ' +
        'is shared with: edge-b/default, edge-c/default. Saving or deleting it changes all of them.');
    assert.equal(p.element('edit-shared-warning').style.display, 'block');
    await p.context.savePeerEdit();
    const [update] = p.posts('update-external-peer');
    // the row has no managed subinterface: blank interface and local IP are sent as they are
    assert.deepEqual([update.body.interface, update.body.local_ip, update.body.apply_to_shared], ['', '', true]);
    assert.equal(p.element('edit-local-ip').readOnly, true);

    p.context.deletePeer();
    assert.equal(p.element('delete-shared-warning').textContent,
        'This peer is defined in a shared BGP profile. It is also removed from: edge-b/default, edge-c/default');
    assert.equal(p.element('delete-shared-warning').style.display, 'block');
    await p.context.confirmDeletePeer();
    const [del] = p.posts('delete-external-peer');
    assert.equal(del.body.apply_to_shared, true);
    // the reply names every device/VRF the delete reached
    assert.equal(p.element('result-modal-title').textContent, 'Peer Deleted');
    assert.equal(p.element('result-modal-details').textContent,
        'Deleted external peer 192.0.2.20 from BGP profile UNDERLAY (edge-a/default, edge-b/default, edge-c/default)');
});

test('a peer that is not shared is saved and deleted without the confirmation', async () => {
    const notShared = [
        row({ vrf: 'svc', bgp_profile: 'WITH_EXIT', source: 'host', shared_with: [], remote_peer: '192.0.2.30' }),
        // a host-level row never counts as shared, whatever it carries
        row({ source: 'host' }),
        // the only device/VRF on the profile
        row({ shared_with: [] }),
        // a reply without the two fields
        (({ source, shared_with, ...rest }) => rest)(row()),
    ];
    for (const peer of notShared) {
        const p = harness(anyReply);
        // a shared peer was open before: its state does not carry over to the next dialog
        p.context.openEditModal(row());
        p.context.openEditModal(peer);
        assert.equal(p.element('edit-shared-warning').style.display, 'none');
        assert.equal(p.element('edit-shared-warning').textContent, '');
        await p.context.savePeerEdit();
        assert.ok(!('apply_to_shared' in p.posts('update-external-peer')[0].body));
        p.context.deletePeer();
        assert.equal(p.element('delete-shared-warning').style.display, 'none');
        assert.equal(p.element('delete-shared-warning').textContent, '');
        await p.context.confirmDeletePeer();
        assert.ok(!('apply_to_shared' in p.posts('delete-external-peer')[0].body));
    }
});

test('a peer without a managed subinterface is saved with its BGP settings only', async () => {
    const p = harness(anyReply);
    p.context.openEditModal(row({ source: 'host', shared_with: [], weight: 50 }));
    assert.equal(p.element('edit-local-ip').readOnly, true);
    assert.equal(p.element('edit-interface-hint').textContent,
        'This peer does not use a subinterface managed on this page (for example an SVI). Only its BGP settings are saved.');
    // the pinned, blank interface option is left as it is
    assert.equal(p.element('edit-interface').innerHTML, '<option value=""></option>');
    await p.context.savePeerEdit();
    const [update] = p.posts('update-external-peer');
    assert.deepEqual([update.body.interface, update.body.original_interface, update.body.local_ip, update.body.weight],
        ['', '', '', 50]);
    assert.equal(p.element('result-modal-title').textContent, 'Success');

    // a subinterface peer opened after it can change its local IP again
    p.context.openEditModal(row({ interface: 'swp25.3101', local_ip: '198.51.100.0', local_ip_cidr: '198.51.100.0/31' }));
    assert.equal(p.element('edit-local-ip').readOnly, false);
    assert.equal(p.element('edit-interface-hint').textContent, 'Subinterface for this external connection');
});

// The backend counts every inventory file that uses the profile (group_vars
// too); the list only marks rows as shared that it has itself
const SHARED_WITH = ['edge-b/default', 'group_vars/leaf/vrfs.yaml (VRF default)'];
const sharedRefusal = verb => ({ success: false, shared: true, shared_with: SHARED_WITH,
    error: `Peer 192.0.2.20 is defined in BGP profile UNDERLAY (peer group External), which is also used by: ${SHARED_WITH.join(', ')}. ${verb} Nothing was changed.` });
const refuseUnconfirmed = call => {
    if (call.action === 'update-external-peer' && !call.body.apply_to_shared) return sharedRefusal('Saving changes the neighbor on all of them.');
    if (call.action === 'delete-external-peer' && !call.body.apply_to_shared) return sharedRefusal('Deleting it removes the neighbor from all of them.');
    return anyReply(call);
};

test('a share the list did not show is named by the backend and confirmed by saving again', async () => {
    const p = harness(refuseUnconfirmed);
    p.context.openEditModal(row({ shared_with: [] }));
    assert.equal(p.element('edit-shared-warning').style.display, 'none');
    await p.context.savePeerEdit();
    // refused: the dialog stays open and now names the users of the profile
    assert.ok(!('apply_to_shared' in p.posts('update-external-peer')[0].body));
    assert.ok(p.element('edit-peer-modal').classList.contains('visible'));
    assert.equal(p.element('edit-shared-warning').textContent, 'This peer is defined in BGP profile UNDERLAY and ' +
        `is shared with: ${SHARED_WITH.join(', ')}. Saving or deleting it changes all of them.`);
    assert.equal(p.element('edit-shared-warning').style.display, 'block');
    assert.equal(p.element('result-modal-title').textContent, 'Shared Peer');
    assert.equal(p.element('result-modal-message').textContent, sharedRefusal('Saving changes the neighbor on all of them.').error);
    assert.equal(p.element('result-modal-details').textContent, 'Save again to change all of them.');

    await p.context.savePeerEdit();
    assert.equal(p.posts('update-external-peer').length, 2);
    assert.equal(p.posts('update-external-peer')[1].body.apply_to_shared, true);
    assert.equal(p.element('result-modal-title').textContent, 'Success');
    assert.ok(!p.element('edit-peer-modal').classList.contains('visible'));

    // the next dialog starts from its own row again
    p.context.openEditModal(row({ shared_with: [] }));
    assert.equal(p.element('edit-shared-warning').style.display, 'none');
    await p.context.savePeerEdit();
    assert.ok(!('apply_to_shared' in p.posts('update-external-peer')[2].body));
});

test('a share the list did not show is named by the backend and confirmed by deleting again', async () => {
    const p = harness(refuseUnconfirmed);
    p.context.openEditModal(row({ shared_with: [] }));
    p.context.deletePeer();
    assert.equal(p.element('delete-shared-warning').style.display, 'none');
    await p.context.confirmDeletePeer();
    // refused: the confirmation stays open and now names the users of the profile
    assert.ok(!('apply_to_shared' in p.posts('delete-external-peer')[0].body));
    assert.ok(p.element('delete-peer-modal').classList.contains('visible'));
    assert.equal(p.element('delete-shared-warning').textContent, 'This peer is defined in a shared BGP profile. ' +
        `It is also removed from: ${SHARED_WITH.join(', ')}. Nothing was deleted yet: press Delete Peer again to remove it from all of them.`);
    assert.equal(p.element('delete-shared-warning').style.display, 'block');

    await p.context.confirmDeletePeer();
    assert.equal(p.posts('delete-external-peer').length, 2);
    assert.equal(p.posts('delete-external-peer')[1].body.apply_to_shared, true);
    assert.equal(p.element('result-modal-title').textContent, 'Peer Deleted');
    assert.ok(!p.element('delete-peer-modal').classList.contains('visible'));
});

test('a refusal that is still a share after the confirmation is shown as an error', async () => {
    const p = harness(call => /external-peer$/.test(call.action) ? sharedRefusal('Saving changes the neighbor on all of them.') : anyReply(call));
    // The dialog named everyone the refusal names. A refusal that names
    // somebody else is a question to confirm, not an error.
    p.context.openEditModal(row({ shared_with: SHARED_WITH }));
    await p.context.savePeerEdit();
    assert.equal(p.posts('update-external-peer')[0].body.apply_to_shared, true);
    assert.equal(p.element('result-modal-title').textContent, 'Error');
});
