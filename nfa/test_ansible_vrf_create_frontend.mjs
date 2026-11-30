import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

// Create VRF dialogs (VRF page and Fabric Config): a BGP profile is only
// preselected when a profile named OVERLAY_LEAF exists. Otherwise the list
// opens on an empty choice and the VRF is not created until one is picked.
// A refused create shows every reason the backend gave, as text.

const read = name => fs.readFileSync(new URL(`../html/${name}`, import.meta.url), 'utf8');
const fragment = (source, start, end) =>
    source.slice(source.indexOf(start), source.indexOf(end, source.indexOf(start)));

const vrfPage = read('vrf-report.html');
const configPage = read('fabric-config.html');
const PLACEHOLDER = '<option value="">Select BGP profile...</option>';

const options = html => [...html.matchAll(/<option value="([^"]*)"([^>]*)>/g)]
    .map(m => ({ value: m[1], selected: /\bselected\b/.test(m[2]) }));

class Element {
    constructor() {
        this.value = ''; this.checked = false; this.disabled = false; this.textContent = '';
        this.style = {}; this.html = ''; this.parentElement = { style: {} };
        this.classList = { add() {}, remove() {} };
    }
    get innerHTML() { return this.html; }
    // Like a browser, a select shows its selected option, or else its first one
    set innerHTML(html) {
        this.html = String(html);
        const list = options(this.html);
        if (list.length) this.value = (list.find(o => o.selected) || list[0]).value;
    }
    reset() {}
    focus() {}
}

// One page with its Create VRF dialog; ids are the ids of that page.
function dialog({ code, ids, alertName, globals = {} }) {
    const elements = new Map(), alerts = [], posts = [];
    const element = id => {
        if (!elements.has(id)) elements.set(id, new Element());
        return elements.get(id);
    };
    let profiles = [];
    let createResult = { success: true, devices_created: 1 };
    const context = vm.createContext({
        document: {
            getElementById: element,
            querySelector: () => element('create-button'),
            querySelectorAll: () => [{ value: 'leaf1' }],
        },
        fetch: async (url, request) => {
            if (request) posts.push({ url, body: JSON.parse(request.body) });
            const data = url.includes('get-bgp-profiles')
                ? { success: true, profiles: profiles.map(name => ({ name })) }
                : createResult;
            return { json: async () => data };
        },
        escapeHtml: value => String(value).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;'),
        [alertName]: message => alerts.push(message),
        ...globals,
    });
    vm.runInContext(code, context);
    return {
        alerts, posts, element,
        async open(names) {
            profiles = names;
            await context[ids.open]();
            return element(ids.profile);
        },
        async create({ profile, leakFrom = null, result = null }) {
            if (result) createResult = result;
            element(ids.name).value = 'green';
            element(ids.l3vni).value = '10002';
            element(ids.leaking).checked = leakFrom !== null;
            element(ids.leakFrom).value = leakFrom || '';
            element(ids.profile).value = profile;
            await context.createVrf();
        },
    };
}

const vrfReportDialog = () => dialog({
    code: [
        fragment(vrfPage, 'async function openCreateVrfModal()', 'async function loadCreateDeviceList()'),
        fragment(vrfPage, 'async function createVrf()', '// ===== Assign VRF to Devices Modal ====='),
    ].join('\n'),
    ids: { open: 'openCreateVrfModal', profile: 'create-bgp-profile', name: 'create-vrf-name',
        l3vni: 'create-l3vni', leaking: 'create-leaking-enabled', leakFrom: 'create-leak-from' },
    alertName: 'alert',
    globals: { loadCreateDeviceList: async () => {}, closeCreateVrfModal() {}, loadData() {} },
});

const fabricConfigDialog = (extra = {}) => dialog({
    code: [
        fragment(configPage, 'async function openVrfModal()', 'function closeVrfModal()'),
        fragment(configPage, 'async function createVrf()', '// Open Assign VRF Modal'),
    ].join('\n'),
    ids: { open: 'openVrfModal', profile: 'vrf-bgp-profile', name: 'vrf-name',
        l3vni: 'vrf-l3vni', leaking: 'vrf-leaking-enabled', leakFrom: 'vrf-leak-from' },
    alertName: 'showAlert',
    globals: { selectedDevice: 'leaf1', closeVrfModal() {}, selectDevice: async () => {}, showOutputModal() {},
        ...extra },
});

for (const [label, open] of [['VRF page', vrfReportDialog], ['Fabric Config', fabricConfigDialog]]) {
    test(`${label}: no profile is preselected when OVERLAY_LEAF does not exist`, async () => {
        const select = await open().open(['DEFAULT_PROFILE_LEAF', 'POD_OVERLAY_LEAF']);
        assert.ok(select.innerHTML.startsWith(PLACEHOLDER), select.innerHTML);
        assert.deepEqual(options(select.innerHTML).map(o => o.value),
            ['', 'DEFAULT_PROFILE_LEAF', 'POD_OVERLAY_LEAF']);
        assert.equal(options(select.innerHTML).some(o => o.selected), false);
        assert.equal(select.value, '');
    });

    test(`${label}: OVERLAY_LEAF is still preselected when it exists`, async () => {
        const select = await open().open(['BORDER_LEAF', 'OVERLAY_LEAF']);
        assert.equal(select.innerHTML.includes(PLACEHOLDER), false);
        assert.deepEqual(options(select.innerHTML).filter(o => o.selected).map(o => o.value), ['OVERLAY_LEAF']);
        assert.equal(select.value, 'OVERLAY_LEAF');
    });

    test(`${label}: a VRF is not created before a profile is chosen`, async () => {
        const page = open();
        await page.create({ profile: '' });
        assert.deepEqual(page.alerts, ['Please select a BGP profile']);
        assert.deepEqual(page.posts, []);
    });

    test(`${label}: the chosen profile is posted`, async () => {
        const page = open();
        await page.create({ profile: 'POD_OVERLAY_LEAF' });
        assert.equal(page.posts.length, 1);
        assert.match(page.posts[0].url, /action=create-vrf-bulk$/);
        assert.equal(page.posts[0].body.bgp_profile, 'POD_OVERLAY_LEAF');
        assert.deepEqual(page.posts[0].body.devices, ['leaf1']);
    });

    test(`${label}: route leaking needs no profile and posts none`, async () => {
        const page = open();
        await page.create({ profile: '', leakFrom: 'shared' });
        assert.equal(page.posts.length, 1);
        assert.equal(page.posts[0].body.bgp_profile, null);
        assert.equal(page.posts[0].body.leak_from_vrf, 'shared');
        assert.equal(page.alerts.includes('Please select a BGP profile'), false);
    });
}

test('VRF page: a refusal per device is shown next to the skipped devices', async () => {
    // Nothing created: leaf2 already has the VRF, leaf1 is refused. The
    // response then has a warning and device_errors but no error.
    const page = vrfReportDialog();
    await page.create({ profile: 'POD_OVERLAY_LEAF', result: {
        success: false, vrf_name: 'green', devices_created: 0, devices_list: [], devices_skipped: ['leaf2'],
        device_errors: { leaf1: 'VLAN 4001 is already the L3VNI VLAN of VRF red' },
        warning: 'VRF already existed (skipped) on: leaf2',
    } });
    assert.deepEqual(page.alerts, ['Error: VRF already existed (skipped) on: leaf2\n\n'
        + 'Errors:\nleaf1: VLAN 4001 is already the L3VNI VLAN of VRF red']);
});

test('VRF page: an error that already lists the devices is shown once', async () => {
    const error = 'VRF was not created on any device: leaf1: VLAN 4001 is already the L3VNI VLAN of VRF red';
    const page = vrfReportDialog();
    await page.create({ profile: 'POD_OVERLAY_LEAF', result: {
        success: false, devices_created: 0, devices_list: [], devices_skipped: [],
        device_errors: { leaf1: 'VLAN 4001 is already the L3VNI VLAN of VRF red' }, error,
    } });
    assert.deepEqual(page.alerts, ['Error: ' + error]);
    const skipped = vrfReportDialog();
    await skipped.create({ profile: 'POD_OVERLAY_LEAF', result: {
        success: false, devices_skipped: ['leaf1'], warning: 'VRF already existed (skipped) on: leaf1',
    } });
    assert.deepEqual(skipped.alerts, ['Error: VRF already existed (skipped) on: leaf1']);
});

test('Fabric Config: a refusal that quotes inventory names is shown as text', async () => {
    // showAlert puts its text into innerHTML; the refusal names a VRF read
    // from another inventory file
    const page = fabricConfigDialog();
    await page.create({ profile: 'POD_OVERLAY_LEAF', result: {
        success: false,
        error: 'L3VNI 10002 is already used by VRF <img src=x onerror=alert(1)> on leaf1; each VRF needs its own L3VNI',
    } });
    assert.deepEqual(page.alerts, ['Error: L3VNI 10002 is already used by VRF &lt;img src=x onerror=alert(1)&gt; '
        + 'on leaf1; each VRF needs its own L3VNI']);
});

test('Fabric Config: profile names and warnings of a created VRF are shown as text', async () => {
    const shown = [];
    const open = () => fabricConfigDialog({ showOutputModal: (title, html) => shown.push(html) });
    await open().create({ profile: '', leakFrom: 'shared', result: {
        success: true, leaking_configured: true, tenant_profile: '<b>T', shared_profile: 'S<i>',
    } });
    assert.match(shown[0], /New VRF uses profile: <strong>&lt;b&gt;T<\/strong>/);
    assert.match(shown[0], /Updated <strong>S&lt;i&gt;<\/strong> to import from green/);
    await open().create({ profile: '', leakFrom: 'shared', result: {
        success: true, warning: 'No profile found that imports from <u>shared',
    } });
    assert.match(shown[1], /⚠ No profile found that imports from &lt;u&gt;shared</);
});
