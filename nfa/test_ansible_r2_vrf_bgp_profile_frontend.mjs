import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

// Edit BGP Profile dialog of the VRF page: emptying the Peers or the
// Description box of a peer group that has one stored posts an empty value,
// which update-bgp-profile applies. A box that the dialog opened empty stays
// out of the request: roles/nvue_yaml treats a group with a peers key, even an
// empty one, differently from a group without it.

const page = fs.readFileSync(new URL('../html/vrf-report.html', import.meta.url), 'utf8');
const script = page.match(/<script>([\s\S]*?)<\/script>/)[1];

class Element {
    constructor() {
        this.value = ''; this.checked = false; this.textContent = ''; this.innerHTML = '';
        this.style = {}; this.children = []; this.classList = { add() {}, remove() {} };
    }
    appendChild(child) { this.children.push(child); }
}

// One peer group entry of the dialog, as its inputs read when Save is clicked
const entry = (name, { description = '', peers = '' } = {}) => {
    const fields = {
        '.pg-name': { value: name }, '.pg-type': { value: 'external' },
        '.pg-bfd': { checked: false }, '.pg-evpn': { checked: false },
        '.pg-description': { value: description }, '.pg-peers': { value: peers },
    };
    return { querySelector: selector => fields[selector] };
};

// Opens the dialog on profile P and saves it with the given entries
async function save(peerGroups, entries) {
    const elements = new Map(), posts = [];
    const element = id => {
        if (!elements.has(id)) elements.set(id, new Element());
        return elements.get(id);
    };
    const context = vm.createContext({
        document: { getElementById: element, createElement: () => new Element(), addEventListener() {} },
        fetch: async (url, request) => {
            posts.push(JSON.parse(request.body));
            return { json: async () => ({ success: true }) };
        },
        alert() {},
    });
    vm.runInContext(script, context);
    vm.runInContext(`bgpProfiles = ${JSON.stringify({ P: { peer_groups: peerGroups } })};` +
        'closeEditBgpProfileModal = () => {}; loadData = () => {};', context);
    context.openEditBgpProfileModal('P');
    element('edit-bgp-peer-groups-container').querySelectorAll = () => entries;
    await context.saveBgpProfile();
    assert.equal(posts.length, 1);
    return posts[0];
}

const STORED = {
    FW: { peer_type: 'external', description: 'firewalls', peers: { '10.0.0.9': { weight: 5 } } },
    UPLINKS: { peer_type: 'external', peers: ['swp1', 'swp2'] },
    AUTO: { peer_type: 'external' },
};
const BASE = { peer_type: 'external', enable_bfd: false, enable_evpn: false };

test('an emptied Peers or Description box is posted as an empty value', async () => {
    const post = await save(STORED, [
        entry('FW', { peers: ' ' }), entry('UPLINKS'), entry('AUTO'), entry('ADDED', { peers: ' ' }),
    ]);
    assert.deepEqual(post.peer_groups.FW, { ...BASE, description: '', peers: {} });
    assert.deepEqual(post.peer_groups.UPLINKS, { ...BASE, peers: [] });
    // Nothing was stored for these boxes, so nothing is sent for them
    assert.deepEqual(post.peer_groups.AUTO, BASE);
    assert.deepEqual(post.peer_groups.ADDED, BASE);
    assert.deepEqual(post.removed_peer_groups, []);
});

test('boxes that hold their value are posted with it', async () => {
    const post = await save(STORED, [
        entry('FW', { description: 'firewalls', peers: '10.0.0.9' }),
        entry('UPLINKS', { peers: 'swp1\nswp2' }), entry('AUTO'),
    ]);
    assert.deepEqual(post.peer_groups, {
        FW: { ...BASE, description: 'firewalls', peers: { '10.0.0.9': {} } },
        UPLINKS: { ...BASE, peers: ['swp1', 'swp2'] },
        AUTO: BASE,
    });
});

test('a box that showed nothing sends nothing', async () => {
    // An empty peers key and a blank description fill their boxes with nothing
    const post = await save({
        EMPTY_MAP: { peer_type: 'external', peers: {} },
        EMPTY_LIST: { peer_type: 'external', peers: [], description: '' },
        BLANK: { peer_type: 'external', description: '  ' },
    }, [entry('EMPTY_MAP'), entry('EMPTY_LIST'), entry('BLANK')]);
    assert.deepEqual(post.peer_groups, { EMPTY_MAP: BASE, EMPTY_LIST: BASE, BLANK: BASE });
});

test('a renamed group is a new group and sends no empty value', async () => {
    const post = await save(STORED, [entry('FW2'), entry('UPLINKS', { peers: 'swp1\nswp2' }), entry('AUTO')]);
    assert.deepEqual(post.peer_groups.FW2, BASE);
    assert.deepEqual(post.removed_peer_groups, ['FW']);
});
