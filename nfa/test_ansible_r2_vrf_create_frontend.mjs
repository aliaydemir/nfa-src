import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

// Create VRF dialog of the VRF page: the VXLAN Interface VLAN is posted as it
// was typed and create-vrf-bulk decides (1-4094). The page must not turn 0
// into "no VLAN" or 12.7 into VLAN 12 before the backend sees the entry.

const page = fs.readFileSync(new URL('../html/vrf-report.html', import.meta.url), 'utf8');
const start = page.indexOf('async function createVrf()');
const code = page.slice(start, page.indexOf('// ===== Assign VRF to Devices Modal =====', start));

const VLAN_ERROR = 'Invalid VXLAN Interface VLAN (must be 1-4094)';

class Element {
    constructor() { this.value = ''; this.checked = false; this.disabled = false; this.textContent = ''; }
}

// The dialog filled in for VRF green on leaf1, with the VLAN field as given
async function create(vlan, { validity, result = { success: true, devices_created: 1 } } = {}) {
    const elements = new Map(), alerts = [], posts = [];
    const element = id => {
        if (!elements.has(id)) elements.set(id, new Element());
        return elements.get(id);
    };
    const context = vm.createContext({
        document: {
            getElementById: element,
            querySelector: () => element('create-button'),
            querySelectorAll: () => [{ value: 'leaf1' }],
        },
        fetch: async (url, request) => {
            posts.push({ url, body: JSON.parse(request.body) });
            return { json: async () => result };
        },
        alert: message => alerts.push(message),
        closeCreateVrfModal() {}, loadData() {},
    });
    vm.runInContext(code, context);
    element('create-vrf-name').value = 'green';
    element('create-l3vni').value = '10002';
    element('create-bgp-profile').value = 'POD_OVERLAY_LEAF';
    element('create-vxlan-int').value = vlan;
    if (validity) element('create-vxlan-int').validity = validity;
    await context.createVrf();
    return { alerts, posts };
}

test('a VXLAN Interface VLAN is posted as typed, 0 is not turned into no VLAN', async () => {
    for (const [typed, posted] of [['0', '0'], ['00', '00'], ['0.5', '0.5'], ['12.7', '12.7'], ['1e3', '1e3'],
        ['4063', '4063'], [' 4063 ', '4063'], ['', null], ['  ', null]]) {
        const { posts } = await create(typed, { validity: { badInput: false } });
        assert.equal(posts.length, 1, typed);
        assert.match(posts[0].url, /action=create-vrf-bulk$/);
        assert.strictEqual(posts[0].body.vxlan_int, posted, typed);
    }
});

test('an entry the browser cannot read as a number is refused, not treated as blank', async () => {
    // A number field reports text it cannot parse (a lone "e" or "-") as an empty value
    const { alerts, posts } = await create('', { validity: { badInput: true } });
    assert.deepEqual(alerts, [VLAN_ERROR]);
    assert.deepEqual(posts, []);
});

test('the refusal of the backend is shown for a VLAN it does not take', async () => {
    const { alerts, posts } = await create('0', { result: { success: false, error: VLAN_ERROR } });
    assert.strictEqual(posts[0].body.vxlan_int, '0');
    assert.deepEqual(alerts, [`Error: ${VLAN_ERROR}`]);
});
