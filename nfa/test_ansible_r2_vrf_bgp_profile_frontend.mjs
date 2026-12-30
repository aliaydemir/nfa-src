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
        this.style = {}; this.children = []; this.classList = { add() {}, remove() {} }; this.dataset = {};
    }
    appendChild(child) { this.children.push(child); }
}

// One peer group entry of the dialog, as its inputs read when Save is clicked
const entry = (name, { description = '', peers = '', stored, disabled } = {}) => {
    const fields = {
        '.pg-name': { value: name }, '.pg-type': { value: 'external' },
        '.pg-bfd': { checked: false }, '.pg-evpn': { checked: false },
        '.pg-description': { value: description }, '.pg-peers': { value: peers, disabled },
    };
    return { dataset: { stored }, querySelector: selector => fields[selector] };
};

// Opens the dialog on profile P and saves it with the given entries
async function save(peerGroups, entries, said = []) {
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
        alert(text) { said.push(text); },
    });
    vm.runInContext(script, context);
    vm.runInContext(`bgpProfiles = ${JSON.stringify({ P: { peer_groups: peerGroups } })};` +
        'closeEditBgpProfileModal = () => {}; loadData = () => {};', context);
    context.openEditBgpProfileModal('P');
    element('edit-bgp-peer-groups-container').querySelectorAll = () => entries;
    // Two clicks are one save
    await Promise.all([context.saveBgpProfile(), context.saveBgpProfile()]);
    assert.ok(posts.length < 2);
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

test('a group added under another name is a new one and sends no empty value', async () => {
    const post = await save(STORED, [entry('FW2'), entry('UPLINKS', { peers: 'swp1\nswp2' }), entry('AUTO')]);
    assert.deepEqual(post.peer_groups.FW2, BASE);
    assert.deepEqual([post.removed_peer_groups, post.renamed_peer_groups], [['FW'], {}]);
});

// Another name in the box wrote the group anew, without its password and its policies
test('another name in the box of a stored group renames it', async () => {
    const group = (name, stored, more) => entry(name, { stored, ...more });
    let post = await save(STORED, [group('PAIR', 'FW', { peers: ' ' }), group('UPLINKS', 'UPLINKS', { peers: 'swp1' }), group('AUTO', 'AUTO')]);
    assert.deepEqual([post.renamed_peer_groups, post.removed_peer_groups], [{ FW: 'PAIR' }, []]);
    assert.deepEqual(post.peer_groups.PAIR, { ...BASE, description: '', peers: {} });      // the emptied boxes of FW
    // The first one is deleted, and the second takes its name
    post = await save(STORED, [group('FW', 'UPLINKS'), group('AUTO', 'AUTO')]);
    assert.deepEqual([post.renamed_peer_groups, post.removed_peer_groups], [{ UPLINKS: 'FW' }, ['FW']]);
});

test('what would be lost without a word is not saved', async () => {
    for (const [entries, text] of [
        [[entry('FW'), entry('UPLINKS'), entry('FW')], 'Two peer groups are called FW.'],
        [[entry('FW'), entry('', { peers: 'swp9' })], 'A peer group with peers or a description has no name.'],
        [[entry('', { stored: 'FW' })], 'The peer group FW has no name now. Give it one, or delete it with its \u00d7.'],
    ]) {
        const said = [];
        assert.equal(await save(STORED, entries, said), undefined);
        assert.deepEqual([...new Set(said)], [text]);
    }
    // One that was added and left empty is nothing
    assert.deepEqual(Object.keys((await save(STORED, [entry('FW'), entry('')])).peer_groups), ['FW']);
});

test('several neighbors on one line are several', async () => {
    const post = await save({}, [entry('A', { peers: 'swp1, swp2\nswp3 swp4;swp5' }), entry('B', { peers: '10.0.0.1, 2001:db8::1' })]);
    assert.deepEqual(post.peer_groups.A.peers, ['swp1', 'swp2', 'swp3', 'swp4', 'swp5']);
    assert.deepEqual(post.peer_groups.B.peers, { '10.0.0.1': {}, '2001:db8::1': {} });
    // The blanks of an expression are its own: "{{" was a neighbor, and every save was refused
    const fw = await save({}, [entry('FW', { peers: '{{ fw1_ip }}\n  {{ fw2_ip }} \nswp3, swp4\n{% if x %}swp5{% endif %}' })]);
    assert.deepEqual(fw.peer_groups.FW.peers, ['{{ fw1_ip }}', '{{ fw2_ip }}', 'swp3', 'swp4', '{% if x %}swp5{% endif %}']);
});

test('an expression in the file is shown and not sent', async () => {
    const post = await save({ LAB: { peer_type: 'external', peers: '{{ lab_peers }}' } }, [entry('LAB', { stored: 'LAB', peers: '{{ lab_peers }}', disabled: true })]);
    assert.deepEqual(post.peer_groups.LAB, BASE);
    assert.match(page, /typeof pg\.peers === 'string'\) \{\s*peersHtml = `<code>/);
    // Enter in a box saves the form; without a handler the browser loads the page anew
    for (const [form, handler] of [['create-bgp-form', 'createBgpProfile'], ['edit-bgp-form', 'saveBgpProfile']])
        assert.ok(page.includes(`<form id="${form}" onsubmit="event.preventDefault(); ${handler}();">`));
});
