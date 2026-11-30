import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

// BGP profile dialogs of the VRF page show a profile the way roles/nvue_yaml
// reads it: an absent redistribute key is off, a flag written the Ansible way
// (yes, on) is on, and a peer group has BFD when it names a bfd.profile (which
// the form cannot switch off) or sets enable_bfd.

const page = fs.readFileSync(new URL('../html/vrf-report.html', import.meta.url), 'utf8');
const script = page.match(/<script>([\s\S]*?)<\/script>/)[1];

class Element {
    constructor() {
        this.value = ''; this.checked = false; this.textContent = ''; this.innerHTML = '';
        this.style = {}; this.children = []; this.classList = { add() {}, remove() {} };
    }
    appendChild(child) { this.children.push(child); }
}

function open(profiles) {
    const elements = new Map();
    const element = id => {
        if (!elements.has(id)) elements.set(id, new Element());
        return elements.get(id);
    };
    const context = vm.createContext({
        document: { getElementById: element, createElement: () => new Element(), addEventListener() {} },
    });
    vm.runInContext(script, context);
    vm.runInContext(`bgpProfiles = ${JSON.stringify(profiles)};`, context);
    return { context, element };
}

const bfdBox = html => /<input type="checkbox" class="pg-bfd"([^>]*)>/.exec(html)[1];

const PROFILES = {
    V6_ONLY: { ipv6_unicast_af: { redistribute_connected_routes: true }, l2vpn_evpn_af: { enable_evpn: true } },
    NO_CONNECTED_KEY: { ipv4_unicast_af: { redistribute_static_routes: true } },
    EDGE: {
        ipv4_unicast_af: { redistribute_connected_routes: true },
        peer_groups: {
            WITH_PROFILE: { peer_type: 'external', bfd: { profile: 'overlay' } },
            LEGACY_ON: { peer_type: 'external', enable_bfd: true },
            NO_BFD: { peer_type: 'external' },
            NULL_PROFILE: { peer_type: 'external', bfd: { profile: null } },
        },
    },
};

test('edit dialog ticks Redistribute Connected only when the profile sets it', () => {
    const { context, element } = open(PROFILES);
    for (const [name, checked] of [['V6_ONLY', false], ['NO_CONNECTED_KEY', false], ['EDGE', true]]) {
        context.openEditBgpProfileModal(name);
        assert.equal(element('edit-bgp-redistribute-connected').checked, checked, name);
    }
});

test('edit dialog reads a flag the way Ansible does', () => {
    // bgp_profiles.yaml reaches the page through a YAML 1.2 loader, which
    // leaves the YAML 1.1 booleans yes/on/no/off as text
    const flags = (connected, statik, type5, evpn) => ({
        ipv4_unicast_af: { redistribute_connected_routes: connected, redistribute_static_routes: statik,
            export_to_evpn_type5: type5 },
        l2vpn_evpn_af: { enable_evpn: evpn },
    });
    const { context, element } = open({
        ON: flags('yes', 'On', 'TRUE', 'YES'),
        OFF: flags('no', 'off', false, 'No'),
        OTHER: flags('', 'nope', 1, null),
    });
    const ids = ['edit-bgp-redistribute-connected', 'edit-bgp-redistribute-static',
        'edit-bgp-export-evpn-type5', 'edit-bgp-enable-evpn'];
    for (const [name, checked] of [['ON', true], ['OFF', false], ['OTHER', false]]) {
        context.openEditBgpProfileModal(name);
        assert.deepEqual(ids.map(id => element(id).checked), ids.map(() => checked), name);
    }
});

test('saving the edit dialog untouched posts a yes flag as on', async () => {
    const { context, element } = open({
        P: { ipv4_unicast_af: { redistribute_connected_routes: 'yes', redistribute_static_routes: false } },
    });
    const posts = [];
    element('edit-bgp-peer-groups-container').querySelectorAll = () => [];
    Object.assign(context, {
        fetch: async (url, request) => {
            posts.push(JSON.parse(request.body));
            return { json: async () => ({ success: true }) };
        },
        alert() {},
    });
    vm.runInContext('closeEditBgpProfileModal = () => {}; loadData = () => {};', context);
    context.openEditBgpProfileModal('P');
    await context.saveBgpProfile();
    assert.equal(posts.length, 1);
    assert.equal(posts[0].redistribute_connected, true);
    assert.equal(posts[0].redistribute_static, false);
});

test('edit dialog shows BFD on and locked for a peer group with bfd.profile', () => {
    const { context, element } = open(PROFILES);
    context.openEditBgpProfileModal('EDGE');
    const [withProfile, legacyOn, noBfd, nullProfile] =
        element('edit-bgp-peer-groups-container').children.map(child => child.innerHTML);
    assert.match(bfdBox(withProfile), /\schecked\b/);
    assert.match(bfdBox(withProfile), /\sdisabled\b/);
    assert.match(withProfile, /\(profile overlay, set in YAML\)/);
    assert.match(bfdBox(legacyOn), /\schecked\b/);
    assert.doesNotMatch(bfdBox(legacyOn), /\sdisabled\b/);
    for (const html of [legacyOn, noBfd, nullProfile]) assert.doesNotMatch(html, /set in YAML/);
    for (const html of [noBfd, nullProfile]) {
        assert.doesNotMatch(bfdBox(html), /\schecked\b/);
        assert.doesNotMatch(bfdBox(html), /\sdisabled\b/);
    }
});

test('view dialog reports BFD the way the role renders it', () => {
    const { context, element } = open(PROFILES);
    context.viewBgpProfile('EDGE');
    const shown = [...element('view-bgp-content').innerHTML.matchAll(/BFD: <strong>([^<]*)<\/strong>/g)]
        .map(m => m[1]);
    assert.deepEqual(shown, ['Yes (profile overlay)', 'Yes', 'No', 'No']);
});

test('a bfd.profile name is escaped in both dialogs', () => {
    const { context, element } = open({
        P: { peer_groups: { G: { peer_type: 'external', bfd: { profile: '<b>x' } } } },
    });
    context.openEditBgpProfileModal('P');
    assert.match(element('edit-bgp-peer-groups-container').children[0].innerHTML, /\(profile &lt;b&gt;x, set in YAML\)/);
    context.viewBgpProfile('P');
    assert.match(element('view-bgp-content').innerHTML, /BFD: <strong>Yes \(profile &lt;b&gt;x\)<\/strong>/);
});
