import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

// Edit BGP Profile dialog of the VRF page: the Enable EVPN and Enable BFD
// boxes of a peer group show what the role reads. Ansible (YAML 1.1) reads a
// plain no or off as false, while the server returns those words as text; a
// box ticked for them would post "on" from an untouched dialog and the save
// would switch the address family on for every device on the profile.

const page = fs.readFileSync(new URL('../html/vrf-report.html', import.meta.url), 'utf8');
const script = page.match(/<script>([\s\S]*?)<\/script>/)[1];

class Element {
    constructor() {
        this.value = ''; this.checked = false; this.textContent = ''; this.innerHTML = '';
        this.style = {}; this.children = []; this.classList = { add() {}, remove() {} };
    }
    appendChild(child) { this.children.push(child); }
}

function open(peerGroups) {
    const elements = new Map();
    const element = id => {
        if (!elements.has(id)) elements.set(id, new Element());
        return elements.get(id);
    };
    const context = vm.createContext({
        document: { getElementById: element, createElement: () => new Element(), addEventListener() {} },
        fetch: async () => ({ json: async () => ({ success: true }) }),
        alert() {},
    });
    vm.runInContext(script, context);
    vm.runInContext(`bgpProfiles = ${JSON.stringify({ P: { peer_groups: peerGroups } })};`, context);
    context.openEditBgpProfileModal('P');
    const boxes = {};
    for (const entry of element('edit-bgp-peer-groups-container').children) {
        const name = /class="pg-name" value="([^"]*)"/.exec(entry.innerHTML)[1];
        boxes[name] = {
            evpn: /class="pg-evpn" checked/.test(entry.innerHTML),
            bfd: /class="pg-bfd" checked/.test(entry.innerHTML),
        };
    }
    return { context, boxes };
}

const group = flags => ({ peer_type: 'external', ...flags });

test('a flag written as no or off opens unticked', () => {
    const { boxes } = open({
        A: group({ enable_evpn: 'no', enable_bfd: 'no' }), B: group({ enable_evpn: 'Off', enable_bfd: 'OFF' }),
        C: group({ enable_evpn: false, enable_bfd: false }), D: group({}),
        E: group({ enable_evpn: ' no ', enable_bfd: 'false' }),
    });
    for (const name of ['A', 'B', 'C', 'D', 'E']) assert.deepEqual(boxes[name], { evpn: false, bfd: false }, name);
});

test('a flag the role reads as on opens ticked', () => {
    const { boxes } = open({
        A: group({ enable_evpn: true, enable_bfd: true }), B: group({ enable_evpn: 'yes', enable_bfd: 'On' }),
        C: group({ enable_evpn: 1, enable_bfd: 1 }), D: group({ enable_evpn: 'enabled', enable_bfd: 'enabled' }),
    });
    for (const name of ['A', 'B', 'C', 'D']) assert.deepEqual(boxes[name], { evpn: true, bfd: true }, name);
});

test('the reading is the one update-bgp-profile compares a save with', () => {
    const { context } = open({});
    const on = [true, 'yes', 'on', 'TRUE', 1, 'enabled', '0'];
    const off = [false, null, undefined, '', 0, 'no', 'No', 'off', 'false', ' off '];
    for (const value of on) assert.equal(context.bgpGroupFlagOn(value), true, String(value));
    for (const value of off) assert.equal(context.bgpGroupFlagOn(value), false, String(value));
});

test('no peer-group flag is read by plain truthiness anywhere in the page', () => {
    assert.doesNotMatch(script, /[^(]pg\.enable_(evpn|bfd)\s*\?/);
    assert.equal(script.match(/bgpGroupFlagOn\(pg\.enable_evpn\)/g).length, 2);
    assert.equal(script.match(/bgpGroupFlagOn\(pg\.enable_bfd\)/g).length, 2);
});
