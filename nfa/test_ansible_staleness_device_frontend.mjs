import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

// Fabric Config: a write that replaces or indexes into what the page shows of
// the device (relay save and delete, interface and bond edit, sub-interface
// create, EVPN-MH save) posts the host_vars revision get-device returned. When
// the backend refuses it as a conflict the page reloads the device, closes the
// form and says that nothing was saved, instead of reporting success.

const page = fs.readFileSync(new URL('../html/fabric-config.html', import.meta.url), 'utf8');
const script = page.match(/<script>([\s\S]*?)<\/script>/)[1];

const decode = text => text.replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'").replace(/&amp;/g, '&');
const settle = async () => { for (let i = 0; i < 20; i++) await new Promise(resolve => setImmediate(resolve)); };
// The <select> elements of the page, with their static options
const SELECTS = new Map([...page.matchAll(/<select id="([^"]+)"([^>]*)>([\s\S]*?)<\/select>/g)]
    .map(m => [m[1], { multiple: /\smultiple\b/.test(m[2]), markup: m[3] }]));

class Option {
    constructor(value = '', selected = false, text = '') {
        this.value = value; this.selected = selected; this.textContent = text; this.style = {}; this.attributes = {};
    }
    setAttribute(name, value) { this.attributes[name] = String(value); }
    remove() { this.select.options.splice(this.select.options.indexOf(this), 1); }
}

class Element {
    constructor(id) {
        this.id = id; this.text = ''; this.html = ''; this.textContent = ''; this.style = {}; this.dataset = {};
        this.checked = false; this.disabled = false; this.options = null;
        const classes = new Set();
        this.classList = { add: c => classes.add(c), remove: c => classes.delete(c), contains: c => classes.has(c),
            toggle: (c, on) => (on ? classes.add(c) : classes.delete(c)) };
        if (SELECTS.has(id)) {
            this.multiple = SELECTS.get(id).multiple; this.options = []; this.innerHTML = SELECTS.get(id).markup;
        }
    }
    get innerHTML() { return this.html; }
    // Like a browser, replacing the markup of a select rebuilds its options
    set innerHTML(html) {
        this.html = String(html);
        if (!this.options) return;
        this.options = [...this.html.matchAll(/<option value="([^"]*)"([^>]*)>([^<]*)/g)]
            .map(m => Object.assign(new Option(decode(m[1]), /\sselected\b/.test(m[2]), decode(m[3])), { select: this }));
        if (!this.multiple && this.options.length && !this.options.some(o => o.selected)) this.options[0].selected = true;
    }
    get value() {
        if (!this.options) return this.text;
        const selected = this.options.find(o => o.selected);
        return selected ? selected.value : '';
    }
    set value(value) {
        if (!this.options) { this.text = String(value); return; }
        let found = false;
        for (const option of this.options) { option.selected = !found && option.value === String(value); found = found || option.selected; }
    }
    get selectedOptions() { return this.options.filter(o => o.selected); }
    querySelector(selector) {
        const byValue = selector.match(/^option\[value="([^"]*)"\]$/);
        if (byValue) return this.options.find(o => o.value === byValue[1]) || null;
        const byAttribute = selector.match(/^option\[([a-z-]+)\]$/);
        return byAttribute ? (this.options.find(o => byAttribute[1] in o.attributes) || null) : null;
    }
    appendChild(option) { option.select = this; this.options.push(option); }
    addEventListener() {}
    reset() {}
    focus() {}
}

const DEVICE = 'leaf1';
const BOND = { description: 'to_srv-01', bond_members: ['swp20'], evpn_mh_id: 1, sw_port_profile: 'ACCESS_100' };
const CONFIG = {
    lo_ip: '192.0.2.1/32',
    vrfs: { RED: { l3vni: 60001 }, BLUE: { l3vni: 60002 } },
    vxlan_int: { RED: 4001, BLUE: 4002 },
    vlan_templates: ['P_RED', 'P_BLUE'],
    interfaces: { swp1: { description: 'uplink' } },
    bonds: { bond_srv01: BOND },
    evpn_mh: { sysmac: '44:38:39:ff:0a:00', df_preference: 40000 },
    dhcp_relay: [
        { vrf: 'RED', interfaces: ['vlan111'], servers: ['198.51.100.10'], upstream: ['vlan4001_l3'] },
        { vrf: 'BLUE', interfaces: ['vlan112'], servers: ['198.51.100.30'], upstream: ['vlan4002_l3'] },
    ],
};
const VLAN_PROFILES = {
    P_RED: { vlan_id: '111', vlan_count: 1, vrf: 'RED', vlans: { 111: { vrf: 'RED' } } },
    P_BLUE: { vlan_id: '112', vlan_count: 1, vrf: 'BLUE', vlans: { 112: { vrf: 'BLUE' } } },
};
const CONFLICT = { success: false, conflict: true, current_revision: 'r2',
    error: 'leaf1.yaml was changed on the server after this page loaded it. Nothing was saved. ' +
        'Reload to see the current values, then repeat your change.' };
const NOT_SAVED = 'Not saved: the configuration of leaf1 was changed since this page loaded it. ' +
    'The page now shows the current configuration - check it and repeat your change.';
const NOT_SAVED_NOT_RELOADED = 'Not saved: the configuration of leaf1 was changed since this page loaded it, ' +
    'and it could not be reloaded - see the error on the page.';

// A page with the device loaded. revisions: what successive get-device calls
// return (the last one repeats); { error } stands for a load the backend
// answers with that error and an Error for a request that fails.
// write: the answer to every POST
async function open({ revisions, write = { success: true } }) {
    const elements = new Map(), calls = [], modals = [];
    // duringLoad: called once, while the next get-device request is on its way
    const hooks = { duringLoad: null };
    const element = id => {
        if (!elements.has(id)) elements.set(id, new Element(id));
        return elements.get(id);
    };
    let loads = 0;
    const context = vm.createContext({
        console: { error: () => {}, log: () => {} },
        URLSearchParams, setTimeout: () => 0,
        window: { location: { search: '' } },
        NFAAuth: { check: async () => false, isAdmin: () => true },
        document: { getElementById: element, createElement: () => new Option(), querySelectorAll: () => [],
            querySelector: () => null, addEventListener: () => {}, body: new Element('body') },
        fetch: async (url, options = {}) => {
            const query = new URL(url, 'http://nfa.test').searchParams;
            const call = { action: query.get('action'), body: options.body ? JSON.parse(options.body) : null };
            calls.push(call);
            let data = write;
            if (call.action === 'get-all-leaked-subnets') data = { success: true, leaked_subnets: {} };
            if (call.action === 'get-device') {
                const revision = revisions[Math.min(loads++, revisions.length - 1)];
                const hook = hooks.duringLoad;
                hooks.duringLoad = null;
                if (hook) hook();
                if (revision instanceof Error) throw revision;
                data = { success: true, config: JSON.parse(JSON.stringify(CONFIG)),
                    device_info: { hostname: DEVICE, group: 'leaf', ip: null },
                    port_profiles: {}, vlan_to_vrf: {}, vlan_profiles: VLAN_PROFILES, vxlan_int_mapping: {} };
                if (revision && typeof revision === 'object') data = { success: false, error: revision.error };
                else if (revision !== undefined) data.revision = revision;
            }
            return { ok: true, status: 200, json: async () => data };
        },
    });
    vm.runInContext(script, context);
    // Every modal the page shows, in order: [title, text]
    const showOutputModal = context.showOutputModal;
    context.showOutputModal = (title, content, ...rest) => {
        modals.push([title, String(content).replace(/<[^>]+>/g, '').replace(/\s+/g, ' ').trim()]);
        return showOutputModal(title, content, ...rest);
    };
    await context.selectDevice(DEVICE);
    return { context, element, modals, hooks, loads: () => loads,
        visible: id => element(id).classList.contains('visible'),
        posts: () => calls.filter(c => c.body !== null) };
}

const openBond = p => p.context.openBondEditModal('bond_srv01', 'ACCESS_100', 'to_srv-01', encodeURIComponent(JSON.stringify(BOND)));
const deleteRelay = async (p, index) => { p.context.confirmDeleteDhcpRelay(index); await p.context.executeDeleteDhcpRelay(); };
const submit = { preventDefault() {} };

test('a relay delete carries the revision the list was loaded with', async () => {
    const p = await open({ revisions: ['r1'] });
    await deleteRelay(p, 0);
    assert.deepEqual(p.posts(), [{ action: 'delete-dhcp-relay', body: { device: DEVICE, index: 0, expected_revision: 'r1' } }]);
    assert.equal(p.modals.at(-1)[0], 'DHCP Relay Deleted');
});

test('a refused relay delete reloads the device and says that nothing was saved', async () => {
    const p = await open({ revisions: ['r1', 'r2'], write: CONFLICT });
    const loadsBefore = p.loads();
    await deleteRelay(p, 0);
    assert.equal(p.loads(), loadsBefore + 1);
    assert.deepEqual(p.modals, [['Warning', NOT_SAVED]]);
    assert.equal(p.element('output-modal-header').className, 'output-modal-header warning');
    // The reload brought the current revision: the next write carries it
    await deleteRelay(p, 1);
    assert.deepEqual(p.posts().map(c => c.body.expected_revision), ['r1', 'r2']);
});

test('a bond edit carries the revision and a refused save closes the form', async () => {
    const p = await open({ revisions: ['r1', 'r2'], write: CONFLICT });
    openBond(p);
    assert.equal(p.visible('interface-edit-modal'), true);
    p.element('interface-edit-description').value = 'to_srv-01 (rack 7)';
    await p.context.saveInterfaceEdit();
    assert.deepEqual(p.posts().map(c => [c.action, c.body]), [['update-interface', {
        device: DEVICE, interface_name: 'bond_srv01', interface_type: 'bond', description: 'to_srv-01 (rack 7)',
        profile: 'ACCESS_100', bond_members: ['swp20'], evpn_mh_id: '1', lacp_bypass: false, expected_revision: 'r1',
    }]]);
    // The form is closed: left open it would post its old values with the reloaded revision
    assert.equal(p.visible('interface-edit-modal'), false);
    assert.deepEqual(p.modals, [['Warning', NOT_SAVED]]);
    assert.equal(p.loads(), 2);
    assert.equal(p.element('btn-save-interface-edit').disabled, false);
});

test('a relay edit carries the revision and a refused save closes the form', async () => {
    const p = await open({ revisions: ['r1', 'r2'], write: CONFLICT });
    p.context.editDhcpRelay(0);
    await settle();
    assert.equal(p.visible('dhcp-relay-modal'), true);
    p.element('dhcp-relay-servers').value = '198.51.100.99';
    await p.context.saveDhcpRelay();
    assert.deepEqual(p.posts().map(c => [c.action, c.body]), [['save-dhcp-relay', {
        device: DEVICE, index: 0, vrf: 'RED', interfaces: ['vlan111'], servers: ['198.51.100.99'],
        upstream: ['vlan4001_l3'], expected_revision: 'r1',
    }]]);
    assert.equal(p.visible('dhcp-relay-modal'), false);
    assert.deepEqual(p.modals, [['Warning', NOT_SAVED]]);
    assert.equal(p.element('btn-save-dhcp-relay').disabled, false);
});

test('a sub-interface create carries the revision and a refused save closes the form', async () => {
    const p = await open({ revisions: ['r1', 'r2'], write: CONFLICT });
    p.context.openCreateSubifModal();
    p.element('subif-parent').value = 'swp1';
    p.element('subif-id').value = '100';
    p.element('subif-vlan').value = '100';
    p.element('subif-ip').value = '192.0.2.65/31';
    await p.context.saveCreateSubif();
    const body = p.posts().at(-1).body;
    assert.deepEqual([p.posts().at(-1).action, body.interface_name, body.interface_type, body.expected_revision],
        ['update-interface', 'swp1.100', 'subif', 'r1']);
    assert.equal(p.visible('create-subif-modal'), false);
    assert.deepEqual(p.modals, [['Warning', NOT_SAVED]]);
    assert.equal(p.element('btn-create-subif').disabled, false);
});

test('an EVPN-MH save carries the revision and a refusal is not reported as saved', async () => {
    const p = await open({ revisions: ['r1', 'r2'], write: CONFLICT });
    p.context.openEvpnMhModal(true);
    await p.context.saveEvpnMh(submit);
    assert.deepEqual(p.posts(), [{ action: 'save-evpn-mh', body: {
        device: DEVICE, evpn_mh: { sysmac: '44:38:39:ff:0a:00', df_preference: 40000 }, expected_revision: 'r1',
    } }]);
    assert.equal(p.visible('evpn-mh-modal'), false);
    assert.deepEqual(p.modals, [['Warning', NOT_SAVED]]);
    assert.equal(p.loads(), 2);
});

test('a refusal does not say that the page shows the current configuration when the reload failed', async () => {
    // The file can be left unparseable by whatever changed it (an Editor save, a git pull)
    const broken = 'while scanning for the next token in "leaf1.yaml", line 20, column 1';
    for (const [failed, shown] of [[{ error: broken }, broken], [new Error('Failed to fetch'), 'Failed to fetch']]) {
        const p = await open({ revisions: ['r1', failed], write: CONFLICT });
        openBond(p);
        await p.context.saveInterfaceEdit();
        assert.deepEqual(p.modals, [['Warning', NOT_SAVED_NOT_RELOADED]]);
        assert.equal(p.element('output-modal-header').className, 'output-modal-header warning');
        assert.ok(decode(p.element('content-area').innerHTML).includes('Failed to load device: ' + shown));
        assert.equal(p.visible('interface-edit-modal'), false);
        // The page keeps the revision it had: a repeated write is refused again
        await deleteRelay(p, 0);
        assert.equal(p.posts().at(-1).body.expected_revision, 'r1');
    }
});

test('a refusal says nothing about the page when another device was selected during the reload', async () => {
    const p = await open({ revisions: ['r1', 'r2', 'r3'], write: CONFLICT });
    p.hooks.duringLoad = () => { p.context.selectDevice('leaf2'); };
    await deleteRelay(p, 0);
    await settle();
    assert.equal(p.element('content-title').textContent, 'leaf2');
    assert.deepEqual(p.modals, [['Warning', 'Not saved: the configuration of leaf1 was changed since this page loaded it.']]);
});

test('accepted writes are reported as before and the next one carries the reloaded revision', async () => {
    const p = await open({ revisions: ['r1', 'r2', 'r3'] });
    openBond(p);
    await p.context.saveInterfaceEdit();
    assert.equal(p.modals.at(-1)[0], 'Interface Updated');
    assert.equal(p.visible('interface-edit-modal'), false);
    p.context.openEvpnMhModal(true);
    await p.context.saveEvpnMh(submit);
    await settle();
    assert.equal(p.modals.at(-1)[0], 'EVPN Multihoming Saved');
    await deleteRelay(p, 0);
    assert.deepEqual(p.posts().map(c => [c.action, c.body.expected_revision]),
        [['update-interface', 'r1'], ['save-evpn-mh', 'r2'], ['delete-dhcp-relay', 'r3']]);
    assert.ok(!p.modals.some(m => m[0] === 'Warning'));
});

test('without a revision from the backend none is sent', async () => {
    // An older backend sends no revision; a device without a host_vars file has an empty one
    for (const revision of [undefined, '']) {
        const p = await open({ revisions: [revision] });
        await deleteRelay(p, 0);
        openBond(p);
        await p.context.saveInterfaceEdit();
        assert.deepEqual(p.posts().map(c => 'expected_revision' in c.body), [false, false]);
        assert.deepEqual(p.posts()[0].body, { device: DEVICE, index: 0 });
    }
});

test('a delete names its target and the state of the page: a colleague may have given the bond to another server', async () => {
    const p = await open({ revisions: ['r1'] });
    await p.context.executeDeleteInterface('bond_srv01', 'bond');
    assert.deepEqual(p.posts(), [{ action: 'delete-bond', body: { device: DEVICE, name: 'bond_srv01', expected_revision: 'r1' } }]);
});

test('another error from the backend is shown as an error, without a reload', async () => {
    const p = await open({ revisions: ['r1'], write: { success: false, error: 'DHCP relay entry not found' } });
    const loadsBefore = p.loads();
    await deleteRelay(p, 0);
    assert.equal(p.loads(), loadsBefore);
    assert.deepEqual(p.modals, [['Error', 'Error: DHCP relay entry not found']]);
    // The form of a refused edit stays open for a correction
    openBond(p);
    await p.context.saveInterfaceEdit();
    assert.equal(p.visible('interface-edit-modal'), true);
    assert.equal(p.loads(), loadsBefore);
});
