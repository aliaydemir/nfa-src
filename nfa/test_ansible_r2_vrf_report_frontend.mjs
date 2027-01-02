import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

// VRF page: get-vrf-report leaves out the devices of a host_vars file it
// cannot read and says so in its warning. The page shows that warning above
// the table and in the Delete dialog, whose device list is then too short.
// Assign counts a device as added only when the backend says it added the
// VRF there; for a device that has it already the reply lists nothing.

const page = fs.readFileSync(new URL('../html/vrf-report.html', import.meta.url), 'utf8');
const script = page.match(/<script>([\s\S]*?)<\/script>/)[1];

const WARNING = 'Some host_vars files could not be parsed: leaf9.yaml';

class Element {
    constructor() {
        this.value = ''; this.checked = false; this.disabled = false; this.textContent = '';
        this.innerHTML = ''; this.style = {}; this.classList = { add() {}, remove() {} };
    }
}

// The page script with its fetch answered by replies(url, body)
function load(replies) {
    const elements = new Map(), alerts = [], posts = [];
    const element = id => {
        if (!elements.has(id)) elements.set(id, new Element());
        return elements.get(id);
    };
    let checked = [];
    const context = vm.createContext({
        document: {
            getElementById: element,
            querySelector: () => element('apply-button'),
            // The boxes of the Assign dialog: the devices of the VRF, which were ticked, and those ticked now
            querySelectorAll() {
                const had = Object.values(vm.runInContext('vrfData', context)).flatMap(vrf => vrf.devices);
                return [...new Set([...had, ...checked])].map(value => ({ value, checked: checked.includes(value), defaultChecked: had.includes(value) }));
            },
            addEventListener() {},
        },
        confirm: () => true,
        fetch: async (url, request) => {
            const body = request ? JSON.parse(request.body) : null;
            if (body?.devices) {    // one request for many devices, an answer for each
                const { devices, ...rest } = body;
                const results = devices.map(device => {
                    posts.push({ url, body: { device, ...rest } });
                    return { ...replies(url, { device, ...rest }), device };
                });
                return { json: async () => ({ success: results.every(r => r.success), results }) };
            }
            if (request) posts.push({ url, body });
            return { json: async () => replies(url, body) };
        },
        alert: message => alerts.push(message),
    });
    vm.runInContext(script, context);
    return { context, element, alerts, posts, check(devices) { checked = devices; } };
}

const report = extra => url => url.includes('get-vrf-report')
    ? { success: true, vrfs: { oob: { name: 'oob', devices: ['leaf1'] } }, device_count: 1, ...extra }
    : { success: true, bgp_profiles: {} };

test('the report warning is shown above the table', async () => {
    const { context, element } = load(report({ warning: WARNING }));
    await context.loadData();
    const html = element('content-area').innerHTML;
    assert.match(html, /^<div id="report-warning"/);
    assert.ok(html.includes(`${WARNING}. The VRFs of these devices are missing from this report.`), html);
    assert.ok(html.indexOf('report-warning') < html.indexOf('<table class="data-table">'));
});

test('the report warning is shown when no VRF could be read at all', async () => {
    const { context, element } = load(report({ vrfs: {}, device_count: 0, warning: WARNING }));
    await context.loadData();
    const html = element('content-area').innerHTML;
    assert.ok(html.includes(`${WARNING}. The VRFs of these devices are missing from this report.`), html);
    assert.ok(html.endsWith('<div class="no-data">No VRF profiles found.</div>'), html);
});

test('a report without a warning shows none', async () => {
    const { context, element } = load(report({}));
    await context.loadData();
    assert.ok(!element('content-area').innerHTML.includes('report-warning'));
    assert.match(element('content-area').innerHTML, /^\s*<table class="data-table">/);
});

test('the VRFs that only a group has are named, also when no device has one', async () => {
    const note = 'This report counts the VRFs in the files of the devices, not those of a group: blue, red of group_vars/leaf/vrfs.yaml';
    let { context, element } = load(report({ group_vrfs: { 'group_vars/leaf/vrfs.yaml': ['blue', 'red'] } }));
    await context.loadData();
    const html = element('content-area').innerHTML;
    assert.ok(html.includes(note + '.</div>') && html.indexOf(note) < html.indexOf('<table class="data-table">'), html);
    ({ context, element } = load(report({ vrfs: {}, warning: WARNING, group_vrfs: Object.fromEntries(['leaf/vrfs', 'leaf<1>', 'x2', 'x3', 'x4', 'x5']
        .map(name => [`group_vars/${name}.yaml`, ['blue', 'red']])) })));
    await context.loadData();
    const empty = element('content-area').innerHTML;
    assert.ok(empty.startsWith('<div id="report-warning"') && empty.includes(note + '; ') && empty.includes('leaf&lt;1&gt;') && empty.includes(' and 2 more files.</div>'), empty);
    assert.ok(empty.endsWith('<div class="no-data">No VRF profiles found.</div>'));
});

test('the warning text is escaped', async () => {
    const { context, element } = load(report({ warning: 'could not be parsed: <b>.yaml' }));
    await context.loadData();
    assert.ok(element('content-area').innerHTML.includes('could not be parsed: &lt;b&gt;.yaml.'));
});

test('the delete dialog repeats the warning', async () => {
    const { context, element } = load(report({ warning: WARNING }));
    await context.confirmDeleteVrf('oob');
    const html = element('affected-devices-list').innerHTML;
    assert.match(html, /This VRF is used by 1 device\(s\)/);
    // delete-vrf-global does not change a file it cannot read
    assert.ok(html.includes(`${WARNING}. Devices in these files are not listed above. ` +
        'The delete does not change a file it cannot read: it reports that file as failed ' +
        'and the VRF stays defined there. Fix these files first.'), html);
    assert.ok(!html.includes('removes the VRF from them'), html);
});

test('the delete dialog shows no warning for a complete report', async () => {
    const { context, element } = load(report({}));
    await context.confirmDeleteVrf('oob');
    const html = element('affected-devices-list').innerHTML;
    assert.match(html, /This VRF is used by 1 device\(s\)/);
    assert.ok(!html.includes('not listed above'), html);
});

// Assign dialog of VRF oob, which device a has: b and c are ticked as well
async function assign(added) {
    const loaded = load((url, body) => {
        if (url.includes('assign-vrfs')) return { success: true, ...added(body.device) };
        return report({})(url);
    });
    vm.runInContext(`vrfData = { oob: { devices: ['a'] } }; assigningVrfName = 'oob'; loadData = () => {};`,
        loaded.context);
    loaded.check(['a', 'b', 'c']);
    await loaded.context.assignVrfToDevices();
    return loaded;
}

test('assign counts only what the backend added', async () => {
    const { alerts, posts } = await assign(device => ({ added: device === 'b' ? ['oob'] : [] }));
    assert.deepEqual(posts.map(p => [p.url.split('action=')[1], p.body]), [
        ['assign-vrfs', { device: 'b', vrfs: ['oob'] }],
        ['assign-vrfs', { device: 'c', vrfs: ['oob'] }],
    ]);
    assert.deepEqual(alerts, ['VRF "oob" updated:\n+ Added to 1 device(s)\n- Removed from 0 device(s)' +
        '\n\nNothing added on 1 device(s), the VRF is already defined there: c']);
});

test('assign reports every add the backend made in the usual text', async () => {
    const { alerts, posts } = await assign(() => ({ added: ['oob'] }));
    assert.equal(posts.length, 2);
    assert.deepEqual(alerts, ['VRF "oob" updated:\n+ Added to 2 device(s)\n- Removed from 0 device(s)']);
});

test('a reply without an added list counts as an add', async () => {
    const { alerts } = await assign(() => ({}));
    assert.deepEqual(alerts, ['VRF "oob" updated:\n+ Added to 2 device(s)\n- Removed from 0 device(s)']);
});

// ---- Remove / Delete VRF: what the server could not clean up ---------------------

const removal = result => url => (url.includes('unassign-vrf') || url.includes('delete-vrf-global')) ? result
    : url.includes('get-vrf-report') ? { success: true, vrfs: {}, device_count: 0 } : { success: true, bgp_profiles: {} };

test('removing a VRF from a device shows the warning of the server', async () => {
    const remove = async result => {
        const { context, alerts } = load(removal(result));
        vm.runInContext('removeVrfName = "green"; removeDeviceName = "leaf1";', context);
        await context.confirmRemoveSingle();
        return alerts[0];
    };
    assert.equal(await remove({ success: true, leaking_removed: true }),
        'VRF "green" removed from leaf1\nLeaking references also cleaned up.');
    assert.equal(await remove({ success: true, leaking_removed: false, leaking_cleanup_failed: true,
        warning: 'leak cleanup failed: bgp_profiles.yaml: mapping values are not allowed here' }),
        'VRF "green" removed from leaf1\n\nNote: leak cleanup failed: bgp_profiles.yaml: mapping values are not allowed here' +
        '\nIf "green" is still listed under route_import.from_vrf of a BGP profile, remove it before you deploy.');
    assert.equal(await remove({ success: true, leaking_removed: false,
        warning: 'VRF is still defined in group_vars; leaking references were kept: group_vars/pod1/vrfs.yaml' }),
        'VRF "green" removed from leaf1\n\nNote: VRF is still defined in group_vars; leaking references were kept: ' +
        'group_vars/pod1/vrfs.yaml');
});

test('deleting a VRF shows the warning of the server', async () => {
    const { context, alerts, element } = load(removal({ success: true, devices_updated: ['leaf1', 'leaf2'], leaking_removed: false,
        warning: 'VRF is still defined in group_vars; leaking references were kept: group_vars/pod1/vrfs.yaml' }));
    vm.runInContext('deletingVrfName = "green";', context);
    element('delete-vrf-confirm-input').value = 'green';
    await context.confirmDelete();
    assert.equal(alerts[0], 'VRF "green" deleted successfully!\n\nRemoved from 2 device(s)\n\nNote: VRF is still defined in ' +
        'group_vars; leaking references were kept: group_vars/pod1/vrfs.yaml');
});

// Assign dialog of VRF green, which leaf1 and leaf2 have: both are unticked
async function unassignBoth(reply) {
    const loaded = load((url, body) => url.includes('unassign-vrf') ? reply(body.device) : report({})(url));
    vm.runInContext(`vrfData = { green: { devices: ['leaf1', 'leaf2'] } }; assigningVrfName = 'green'; loadData = () => {};`,
        loaded.context);
    loaded.check([]);
    await loaded.context.assignVrfToDevices();
    return loaded;
}

test('the assign dialog shows the warning of the server for a removal', async () => {
    const UPDATED = 'VRF "green" updated:\n+ Added to 0 device(s)\n- Removed from 2 device(s)';
    const KEPT = 'VRF is still defined in group_vars; leaking references were kept: group_vars/pod1/vrfs.yaml';
    const FAILED = 'leak cleanup failed: bgp_profiles.yaml: mapping values are not allowed here';
    const HINT = '\nIf "green" is still listed under route_import.from_vrf of a BGP profile, remove it before you deploy.';

    // Without a warning the text is the usual one
    let { alerts, posts } = await unassignBoth(() => ({ success: true, leaking_removed: false }));
    assert.deepEqual(posts.map(p => [p.url.split('action=')[1], p.body]), [
        ['unassign-vrf', { device: 'leaf1', vrf: 'green' }],
        ['unassign-vrf', { device: 'leaf2', vrf: 'green' }],
    ]);
    assert.deepEqual(alerts, [UPDATED]);

    // The clean-up runs with the last device and fails there
    ({ alerts } = await unassignBoth(device => device === 'leaf1'
        ? { success: true, leaking_removed: false, remaining_devices: 1 }
        : { success: true, leaking_removed: false, leaking_cleanup_failed: true, warning: FAILED }));
    assert.deepEqual(alerts, [`${UPDATED}\n\nNote:\nleaf2: ${FAILED}${HINT}`]);

    // group_vars still define the VRF: nothing failed, so no hint
    ({ alerts } = await unassignBoth(() => ({ success: true, leaking_removed: false, warning: KEPT })));
    assert.deepEqual(alerts, [`${UPDATED}\n\nNote:\nleaf1: ${KEPT}\nleaf2: ${KEPT}`]);

    // A removal that failed next to one that carried a warning: both are shown
    ({ alerts } = await unassignBoth(device => device === 'leaf1'
        ? { success: false, error: 'host_vars file not found' }
        : { success: true, leaking_removed: false, warning: KEPT }));
    assert.deepEqual(alerts, [`Some operations failed:\nRemove leaf1: host_vars file not found\n\nNote:\nleaf2: ${KEPT}`]);
});
