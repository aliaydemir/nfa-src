import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

// VRF Report page, 'Assign "<vrf>" to Devices' dialog, run from the page's
// own script in a node vm. A device for which assign-vrfs answers
// needs_source is not a failure: after the adds the dialog stays open, says
// what was done and asks once for the device to copy the VRF from. The choice
// is sent for exactly the devices that wait, the removals follow it (a removal
// before the choice could take away the definition that is offered), and the
// usual message at the end has the totals of everything the dialog did.

const page = fs.readFileSync(new URL('../html/vrf-report.html', import.meta.url), 'utf8');
const script = page.match(/<script>([\s\S]*?)<\/script>/)[1];
// Only elements the page markup defines exist: a dialog that loses one fails here
const PAGE_IDS = new Set([...page.matchAll(/<[a-z0-9]+\b[^>]*\bid="([^"]+)"/g)].map(m => m[1]));
const DIALOG = page.slice(page.indexOf('<div class="modal" id="assign-vrf-modal">'));

const decode = text => text.replace(/&(amp|lt|gt|quot|#39);/g,
    (_, name) => ({ amp: '&', lt: '<', gt: '>', quot: '"', '#39': "'" })[name]);
// The inputs of a piece of markup, as a browser builds them
const inputsOf = html => [...html.matchAll(/<input\b([^>]*)>/g)].map(([, attrs]) => {
    const input = { checked: /\schecked\b/.test(attrs.replace(/"[^"]*"/g, '""')) };
    input.defaultChecked = input.checked;
    for (const [, name, value] of attrs.matchAll(/([a-z-]+)="([^"]*)"/g)) input[name] = decode(value);
    return input;
});
// The text a user reads in a piece of markup
const textOf = html => decode(html.replace(/<br>|<\/(div|label)>/g, ' ').replace(/<[^>]*>/g, '').replace(/\s+/g, ' ').trim());

class Element {
    constructor() {
        this.style = {}; this.textContent = ''; this.disabled = false; this.html = ''; this.inputs = [];
        const classes = new Set();
        this.classList = { add: c => classes.add(c), remove: c => classes.delete(c), contains: c => classes.has(c) };
    }
    get innerHTML() { return this.html; }
    set innerHTML(html) { this.html = String(html); this.inputs = inputsOf(this.html); }
}

const settle = () => new Promise(resolve => setImmediate(resolve));

// The page with VRF blue on the devices in has. answer(call) replies to every
// assign-vrfs and unassign-vrf request; a success is applied to what the
// next reload of the report shows.
function open(answer, has = ['leaf-1', 'leaf-9'], devices = ['leaf-1', 'leaf-4', 'leaf-5', 'leaf-6', 'leaf-9']) {
    const elements = new Map(), calls = [], alerts = [], state = { loads: 0, has: [...has], requests: [], locked: 0, asked: [], yes: true, list: null };
    const element = id => {
        assert.ok(PAGE_IDS.has(id), `the page has no element #${id}`);
        if (!elements.has(id)) elements.set(id, new Element());
        return elements.get(id);
    };
    const button = new Element();
    const select = selector => {
        const m = /^(?:#([\w-]+) )?input((?:\[[a-z-]+="[^"]*"\])*)(:checked)?$/.exec(selector);
        assert.ok(m, `unexpected selector ${selector}`);
        const wanted = [...m[2].matchAll(/\[([a-z-]+)="([^"]*)"\]/g)];
        const pool = m[1] ? element(m[1]).inputs : [...elements.values()].flatMap(e => e.inputs);
        return pool.filter(input => wanted.every(([, name, value]) => input[name] === value) && (!m[3] || input.checked));
    };
    const context = vm.createContext({
        console: { error() {}, log() {} },
        alert: text => alerts.push(String(text)),
        confirm: text => { state.asked.push(String(text)); return state.yes; },
        document: {
            getElementById: element, addEventListener() {},
            querySelectorAll: select,
            querySelector(selector) {
                if (selector !== '#assign-vrf-modal .btn-create') return select(selector)[0] ?? null;
                // the one button of the dialog with that class
                assert.equal(DIALOG.match(/class="btn btn-create"/g).length, 1);
                return button;
            },
        },
        fetch: async (url, options = {}) => {
            const call = { action: new URL(url, 'http://nfa.test').searchParams.get('action'),
                body: options.body ? JSON.parse(options.body) : null };
            if (call.action === 'list-devices') {
                if (state.list) return state.list();
                return { json: async () => ({ success: true, devices: { leaf: devices } }) };
            }
            if (call.action === 'assign-vrfs' && state.locked-- > 0) {
                return { json: async () => ({ success: false, locked: true, error: 'Another operation is in progress' }) };
            }
            if (call.action === 'assign-vrfs') {
                // Many devices in one request, an answer for each: here every
                // device is a call of its own.
                const { devices, ...rest } = call.body, results = [];
                state.requests.push(devices.length);
                for (const device of devices) {
                    calls.push({ ...call, body: { device, ...rest } });
                    const reply = await answer(calls.at(-1));
                    if (reply.success && reply.added?.length) state.has.push(device);
                    results.push({ ...reply, device });
                }
                return { json: async () => ({ success: results.every(r => r.success), results }) };
            }
            calls.push(call);
            const reply = await answer(call);
            if (reply.success && call.action === 'unassign-vrf') state.has = state.has.filter(d => d !== call.body.device);
            return { json: async () => reply };
        },
        state,
    });
    vm.runInContext(script, context);
    const run = code => vm.runInContext(code, context);
    // The report as the server has it; the table itself is not part of the dialog
    run(`loadData = () => { state.loads++; vrfData = { blue: { devices: [...state.has] }, 'gr"ee<n>': { devices: [] } }; };
        loadData(); state.loads = 0;`);
    const choice = () => element('assign-source-choice');
    const options = () => [...choice().innerHTML.matchAll(/<label\b[^>]*>([\s\S]*?)<\/label>/g)].map(([, inner]) => {
        const [{ name, value }] = inputsOf(inner);
        return { input: choice().inputs.find(i => i.name === name && i.value === value), text: textOf(inner) };
    });
    return {
        element, calls, alerts, state, run, button, choice, options,
        posts: () => calls.map(c => [c.action, c.body]),
        // Open the dialog and leave exactly these devices ticked
        async openDialog(vrf, ...ticked) {
            await run(`openAssignVrfToDevices(${JSON.stringify(vrf)})`);
            for (const box of element('assign-device-list').inputs) box.checked = ticked.includes(box.value);
        },
        choose(device) {
            const all = options();
            const wanted = all.find(o => o.text === device || o.text.startsWith(device + ' '));
            assert.ok(wanted, `no option ${device}`);
            for (const o of all) o.input.checked = o === wanted;
        },
        async apply() {
            await run('assignVrfToDevices()');
            await settle();
        },
        dialogOpen: () => element('assign-vrf-modal').classList.contains('visible'),
        // What the dialog body shows: the device checkboxes or the choice
        asking() {
            const shown = ['assign-device-hint', 'assign-device-controls', 'assign-device-list', 'assign-source-choice']
                .map(id => element(id).style.display);
            if (shown.join() === 'none,none,none,') return true;
            assert.deepEqual(shown, ['', 'flex', '', 'none']);
            assert.equal(choice().innerHTML, '');
            return false;
        },
    };
}

const OPTIONS = [
    { device: 'leaf-2', devices: ['leaf-2', 'leaf-3'], variant: 'aaaaaaaaaaaa',
        differs: [{ key: 'route_target.import', value: null }] },
    { device: 'leaf-1', devices: ['leaf-1'], variant: 'bbbbbbbbbbbb',
        differs: [{ key: 'route_target.import', value: '65000:5120' }] },
];
const NOT_OFFERED = [{ device: 'border-1', reasons: ['bgp.peers'] }, { device: 'border-2', reasons: ['lo 192.0.2.8/32', 'bgp.peers'] }];
const ask = (vrf = 'blue', options = OPTIONS, not_offered = NOT_OFFERED) => ({
    success: false, error: `Nothing was assigned. VRF ${vrf} is defined differently: choose the device to copy it from.`,
    refused: [`VRF ${vrf} is defined differently`], needs_source: { [vrf]: options }, not_offered: { [vrf]: not_offered },
});
const added = { success: true, added: ['blue'] };
// leaf-4 gets the VRF without a question, leaf-5 and leaf-6 need a choice
const firstPass = call => call.action === 'unassign-vrf' ? { success: true }
    : call.body.sources ? { success: true, added: ['blue'], copied_from: call.body.sources }
        : call.body.device === 'leaf-4' ? added : ask();
const CHOSEN = { sources: { blue: 'leaf-1' }, source_variants: { blue: 'bbbbbbbbbbbb' } };

test('devices that need a choice wait while the other adds run, and the removals wait with them', async () => {
    const p = open(firstPass);
    await p.openDialog('blue', 'leaf-1', 'leaf-4', 'leaf-5', 'leaf-6');
    assert.equal(p.asking(), false);
    await p.apply();
    // leaf-9 is not removed yet: its definition may be the one to copy
    assert.deepEqual(p.posts(), [
        ['assign-vrfs', { device: 'leaf-4', vrfs: ['blue'] }],
        ['assign-vrfs', { device: 'leaf-5', vrfs: ['blue'] }],
        ['assign-vrfs', { device: 'leaf-6', vrfs: ['blue'] }],
    ]);
    assert.deepEqual(p.state.has, ['leaf-1', 'leaf-9', 'leaf-4']);
    // nothing failed: no message yet, the dialog asks instead
    assert.deepEqual(p.alerts, []);
    assert.equal(p.dialogOpen(), true);
    assert.equal(p.state.loads, 1);
    assert.equal(p.asking(), true);
    const text = textOf(p.choice().innerHTML);
    // a first question needs no reason: the text of the answer is not shown
    assert.ok(text.startsWith('Added to 1 device(s), removed from 0 device(s). The VRF is removed from leaf-9 after this '
        + 'choice. VRF "blue" is defined differently on the devices that have it. Choose the device to copy it from '
        + 'for: leaf-5, leaf-6 '), text);
    assert.deepEqual(p.options().map(o => o.text), [
        'leaf-2 (+1 more) route_target.import: not set',
        'leaf-1 route_target.import: 65000:5120',
    ]);
    assert.ok(p.choice().innerHTML.includes('title="leaf-3">(+1 more)</span>'));
    assert.ok(text.endsWith('Not offered, they hold values of their own device: '
        + 'border-1 (bgp.peers), border-2 (lo 192.0.2.8/32; bgp.peers)'), text);
    assert.deepEqual(p.options().map(o => o.input.checked), [false, false]);
    assert.equal(p.button.textContent, 'Assign from selected device');
    assert.equal(p.button.disabled, false);
});

test('the choice is sent for exactly the devices that wait and the message has all totals', async () => {
    const p = open(firstPass);
    await p.openDialog('blue', 'leaf-1', 'leaf-4', 'leaf-5', 'leaf-6');
    await p.apply();
    p.calls.length = 0;

    // without a choice nothing is sent
    await p.apply();
    assert.deepEqual(p.alerts, ['Choose the device to copy VRF blue from.']);
    assert.deepEqual(p.posts(), []);
    assert.equal(p.asking(), true);
    assert.equal(p.button.textContent, 'Assign from selected device');

    p.choose('leaf-1');
    await p.apply();
    // leaf-4 has the VRF by now and is not sent again; the removal that
    // waited for the choice comes last
    assert.deepEqual(p.posts(), [
        ['assign-vrfs', { device: 'leaf-5', vrfs: ['blue'], ...CHOSEN }],
        ['assign-vrfs', { device: 'leaf-6', vrfs: ['blue'], ...CHOSEN }],
        ['unassign-vrf', { device: 'leaf-9', vrf: 'blue' }],
    ]);
    assert.deepEqual(p.state.has, ['leaf-1', 'leaf-4', 'leaf-5', 'leaf-6']);
    assert.equal(p.dialogOpen(), false);
    assert.deepEqual(p.alerts.slice(1), ['VRF "blue" updated:\n+ Added to 3 device(s)\n- Removed from 1 device(s)']);
    assert.equal(p.state.loads, 2);
    assert.equal(p.asking(), false);
    assert.equal(p.button.textContent, 'Apply Changes');
    assert.equal(p.button.disabled, false);
});

test('failed operations are listed while the dialog asks and in the message at the end', async () => {
    const refusedRemove = 'Cannot remove VRF blue from leaf-9: it is still referenced by <b>dhcp_relay[0]</b>.';
    const p = open(call => call.action === 'unassign-vrf' ? { success: false, error: refusedRemove }
        : call.body.device === 'leaf-4' ? { success: false, error: 'VRF "blue" holds <i>values</i>' }
            : !call.body.sources ? ask()
                : call.body.device === 'leaf-5' ? { success: true, added: [] }
                    : { success: false, error: 'Nothing was assigned to leaf-6. VRF blue cannot get its L3VNI VLAN' });
    await p.openDialog('blue', 'leaf-1', 'leaf-4', 'leaf-5', 'leaf-6');
    await p.apply();
    assert.deepEqual(p.alerts, []);
    const html = p.choice().innerHTML;
    assert.ok(textOf(html).startsWith('Added to 0 device(s), removed from 0 device(s). The VRF is removed from leaf-9 '
        + 'after this choice. Some operations failed: Add leaf-4: VRF "blue" holds <i>values</i> VRF "blue" is defined'),
    textOf(html));
    assert.ok(html.includes('Some operations failed:<br>Add leaf-4: VRF &quot;blue&quot; holds &lt;i&gt;values&lt;/i&gt;</div>'), html);
    assert.ok(!html.includes('<i>') && !html.includes('<b>'), html);

    p.choose('leaf-2');
    await p.apply();
    // a device that has the VRF by now is not a failure; any other refusal
    // is, and so is the removal that ran after the choice
    assert.deepEqual(p.alerts, ['Some operations failed:\nAdd leaf-4: VRF "blue" holds <i>values</i>'
        + '\nAdd leaf-6: Nothing was assigned to leaf-6. VRF blue cannot get its L3VNI VLAN\nRemove leaf-9: ' + refusedRemove]);
    assert.equal(p.dialogOpen(), false);
});

test('a device the VRF reached meanwhile is reported as already there', async () => {
    const p = open(call => !call.body.sources ? ask() : call.body.device === 'leaf-5' ? { success: true, added: [] } : added);
    await p.openDialog('blue', 'leaf-1', 'leaf-9', 'leaf-5', 'leaf-6');
    await p.apply();
    p.choose('leaf-2');
    await p.apply();
    assert.deepEqual(p.alerts, ['VRF "blue" updated:\n+ Added to 1 device(s)\n- Removed from 0 device(s)'
        + '\n\nNothing added on 1 device(s), the VRF is already defined there: leaf-5']);
});

test('a device that is asked about again stays and the choice is drawn from the new answer', async () => {
    const fresh = [OPTIONS[0], { device: 'leaf-1', devices: ['leaf-1'], variant: 'eeeeeeeeeeee',
        differs: [{ key: 'route_target.import', value: '65000:5999' }] }];
    const p = open(call => !call.body.sources ? ask()
        : call.body.source_variants.blue === 'eeeeeeeeeeee' || call.body.device === 'leaf-5' ? added
            : { ...ask('blue', fresh, []), error: `Nothing was assigned to ${call.body.device}. VRF blue on leaf-1 was <changed>. `
                + 'Choose the device again.' });
    await p.openDialog('blue', 'leaf-1', 'leaf-9', 'leaf-4', 'leaf-5', 'leaf-6');
    await p.apply();
    assert.ok(textOf(p.choice().innerHTML).includes('Choose the device to copy it from for: leaf-4, leaf-5, leaf-6'));
    p.choose('leaf-1');
    await p.apply();
    // leaf-5 was added; leaf-4 and leaf-6 were refused with a new question
    assert.deepEqual(p.alerts, []);
    assert.equal(p.dialogOpen(), true);
    assert.equal(p.asking(), true);
    assert.equal(p.state.loads, 2);
    // the first answer that asks again says why
    const text = textOf(p.choice().innerHTML);
    assert.ok(text.startsWith('Added to 1 device(s), removed from 0 device(s). Nothing was assigned to leaf-4. VRF blue on '
        + 'leaf-1 was <changed>. Choose the device again. VRF "blue" is defined differently on the '
        + 'devices that have it. Choose the device to copy it from for: leaf-4, leaf-6 '), text);
    assert.ok(p.choice().innerHTML.includes('leaf-1 was &lt;changed&gt;. Choose'), p.choice().innerHTML);
    assert.deepEqual(p.options().map(o => o.text), [
        'leaf-2 (+1 more) route_target.import: not set',
        'leaf-1 route_target.import: 65000:5999',
    ]);
    assert.ok(!text.includes('Not offered'), text);
    assert.deepEqual(p.options().map(o => o.input.checked), [false, false]);
    assert.equal(p.button.textContent, 'Assign from selected device');
    assert.equal(p.button.disabled, false);

    p.calls.length = 0;
    p.choose('leaf-1');
    await p.apply();
    const again = { sources: { blue: 'leaf-1' }, source_variants: { blue: 'eeeeeeeeeeee' } };
    assert.deepEqual(p.posts(), [
        ['assign-vrfs', { device: 'leaf-4', vrfs: ['blue'], ...again }],
        ['assign-vrfs', { device: 'leaf-6', vrfs: ['blue'], ...again }],
    ]);
    assert.deepEqual(p.alerts, ['VRF "blue" updated:\n+ Added to 3 device(s)\n- Removed from 0 device(s)']);
    assert.equal(p.dialogOpen(), false);
});

test('closing the dialog instead of choosing says which devices got nothing and removes nothing', async () => {
    for (const failing of [false, true]) {
        const p = open(call => failing && call.body.device === 'leaf-4' ? { success: false, error: 'no such profile' }
            : firstPass(call));
        await p.openDialog('blue', 'leaf-1', 'leaf-4', 'leaf-5', 'leaf-6');
        await p.apply();
        p.calls.length = 0;
        p.run('closeAssignVrfModal()');
        assert.equal(p.dialogOpen(), false);
        assert.deepEqual(p.alerts, [(failing ? 'Some operations failed:\nAdd leaf-4: no such profile'
            : 'VRF "blue" updated:\n+ Added to 1 device(s)\n- Removed from 0 device(s)')
            + '\n\nNot assigned, no device to copy from was chosen: leaf-5, leaf-6'
            + '\nNot removed, the removals were to follow that choice: leaf-9']);
        assert.equal(p.state.loads, 2);
        // the removal that waited for the choice is dropped with it
        assert.deepEqual(p.posts(), []);
        assert.ok(p.state.has.includes('leaf-9'));
        assert.equal(p.asking(), false);
        assert.equal(p.button.textContent, 'Apply Changes');

        // closing once more reports nothing
        p.run('closeAssignVrfModal()');
        assert.equal(p.alerts.length, 1);
        assert.equal(p.state.loads, 2);
    }
});

test('a device the VRF is taken from can still be chosen: the removals follow the choice', async () => {
    // blue moves from leaf-1 to leaf-5, and leaf-1 is the only device with its definition
    const p = open(call => call.action === 'unassign-vrf' ? { success: true } : call.body.sources ? added : ask());
    await p.openDialog('blue', 'leaf-9', 'leaf-5');
    await p.apply();
    assert.deepEqual(p.posts(), [['assign-vrfs', { device: 'leaf-5', vrfs: ['blue'] }]]);
    assert.deepEqual(p.state.has, ['leaf-1', 'leaf-9']);
    assert.ok(textOf(p.choice().innerHTML).startsWith('Added to 0 device(s), removed from 0 device(s). The VRF is removed '
        + 'from leaf-1 after this choice. VRF "blue" is defined differently'), textOf(p.choice().innerHTML));
    assert.deepEqual(p.options().map(o => o.text), [
        'leaf-2 (+1 more) route_target.import: not set',
        'leaf-1 route_target.import: 65000:5120',
    ]);

    p.choose('leaf-1');
    await p.apply();
    // leaf-1 still has the definition when leaf-5 copies it, and loses the VRF after that
    assert.deepEqual(p.posts().slice(1), [
        ['assign-vrfs', { device: 'leaf-5', vrfs: ['blue'], ...CHOSEN }],
        ['unassign-vrf', { device: 'leaf-1', vrf: 'blue' }],
    ]);
    assert.deepEqual(p.alerts, ['VRF "blue" updated:\n+ Added to 1 device(s)\n- Removed from 1 device(s)']);
    assert.deepEqual(p.state.has, ['leaf-9', 'leaf-5']);
    assert.equal(p.dialogOpen(), false);
    assert.equal(p.asking(), false);
});

test('the removals wait through a second question and are dropped when the dialog is closed', async () => {
    const p = open(call => call.body.sources && call.body.device === 'leaf-5' ? added : ask(), ['leaf-1', 'leaf-9', 'le<b>af'],
        ['leaf-1', 'leaf-4', 'leaf-5', 'leaf-6', 'leaf-9', 'le<b>af']);
    await p.openDialog('blue', 'leaf-1', 'leaf-5', 'leaf-6');
    await p.apply();
    p.choose('leaf-2');
    await p.apply();
    // leaf-6 is asked about again: still nothing is removed
    assert.deepEqual(p.posts().map(([action, body]) => [action, body.device]),
        [['assign-vrfs', 'leaf-5'], ['assign-vrfs', 'leaf-6'], ['assign-vrfs', 'leaf-5'], ['assign-vrfs', 'leaf-6']]);
    assert.equal(p.asking(), true);
    const html = p.choice().innerHTML;
    assert.ok(html.includes('Added to 1 device(s), removed from 0 device(s). The VRF is removed from leaf-9, le&lt;b&gt;af '
        + 'after this choice.</div>'), html);

    p.calls.length = 0;
    p.run('closeAssignVrfModal()');
    assert.deepEqual(p.posts(), []);
    assert.deepEqual(p.alerts, ['VRF "blue" updated:\n+ Added to 1 device(s)\n- Removed from 0 device(s)'
        + '\n\nNot assigned, no device to copy from was chosen: leaf-6'
        + '\nNot removed, the removals were to follow that choice: leaf-9, le<b>af']);
});

// Apply Changes beside "Loading..." or "Error loading devices" found no box, took every device for
// one that was unticked, and removed the VRF with its L3VNI from all of them
test('without the list of the devices nothing is removed', async () => {
    let answer;
    const p = open(() => ({ success: true, remaining_devices: 0 }));
    p.state.list = () => new Promise(resolve => { answer = body => resolve({ json: async () => body }); });
    const opened = p.run(`openAssignVrfToDevices('blue')`);
    assert.equal(p.button.disabled, true);
    await p.apply();
    answer({ success: false, error: 'the <inventory> is locked' });
    await opened;
    assert.equal(textOf(p.element('assign-device-list').innerHTML), 'Error loading devices: the <inventory> is locked');
    assert.equal(p.button.disabled, true);
    await p.apply();
    assert.deepEqual([p.posts(), p.alerts], [[], ['No changes made', 'No changes made']]);
    p.state.list = null;
    await p.openDialog('blue', 'leaf-1');
    assert.equal(p.button.disabled, false);
    await p.apply();
    assert.deepEqual(p.posts(), [['unassign-vrf', { device: 'leaf-9', vrf: 'blue' }]]);
});

test('a list that comes when the dialog shows another VRF is not its list', async () => {
    const answers = [], p = open(() => added);
    p.state.list = () => new Promise(resolve => answers.push(() => resolve({ json: async () => ({ success: true, devices: { leaf: ['leaf-1', 'leaf-9'] } }) })));
    const first = p.run(`openAssignVrfToDevices('blue')`), second = p.run(`openAssignVrfToDevices('gr"ee<n>')`);
    answers[1]();
    await second;
    answers[0]();
    await first;
    assert.deepEqual(p.element('assign-device-list').inputs.map(box => box.checked), [false, false]);
});

test('a device that inventory.ini does not have keeps the VRF', async () => {
    const p = open(call => call.action === 'unassign-vrf' ? { success: true } : added, ['leaf-1', 'spare-7']);
    await p.openDialog('blue', 'leaf-1', 'leaf-4');
    await p.apply();
    assert.deepEqual(p.posts(), [['assign-vrfs', { device: 'leaf-4', vrfs: ['blue'] }]]);
    await p.openDialog('blue', 'leaf-4');
    await p.apply();
    assert.deepEqual([p.state.has, p.state.asked], [['spare-7', 'leaf-4'], []]);
});

// The definition stands on the devices: with the last one its numbers were gone, and the page had not said so
test('the last devices of a VRF are asked for', async () => {
    const p = open(() => ({ success: true, remaining_devices: 0 }));
    p.state.yes = false;
    await p.openDialog('blue');
    await p.apply();
    assert.deepEqual([p.posts(), p.state.asked.length, p.dialogOpen()], [[], 1, true]);
    assert.match(p.state.asked[0], /^VRF "blue" is then on no device any more\. Its L3VNI, its VLAN and its BGP settings go with it, .*\n\nRemove it from all 2 devices\?$/);
    p.state.yes = true;
    await p.apply();
    assert.deepEqual(p.state.has, []);
    // One after the other with the x of its chip
    p.state.has = ['leaf-1', 'leaf-9'];
    p.run('loadData()');
    for (const [device, last] of [['leaf-1', ''], ['leaf-9', 'This is its last device. Its L3VNI, its VLAN and its BGP settings go with it, and it leaves this list.']]) {
        p.run(`confirmRemoveFromDevice('blue', '${device}')`);
        assert.equal(p.element('remove-single-last').textContent, last);
        await p.run('confirmRemoveSingle()');
    }
    assert.match(p.alerts.at(-1), /^VRF "blue" removed from leaf-9\nIt was the last one: no device has the VRF any more\.$/);
});

// The new one refused, and the VRF was gone from the fabric: the message named only the refusal
test('a VRF that moves stays where it is when nobody gets it', async () => {
    for (const [reply, has, said] of [
        [{ success: false, error: 'VLAN 4001 is a VLAN for servers there' }, ['leaf-1'], /Add leaf-4: VLAN 4001 .*\n.*Not removed from leaf-1: no other device has the VRF, and its definition would be gone\./],
        [added, ['leaf-4'], /Added to 1 device\(s\)\n- Removed from 1 device\(s\)$/],
    ]) {
        const p = open(call => call.action === 'unassign-vrf' ? { success: true } : reply, ['leaf-1']);
        await p.openDialog('blue', 'leaf-4');
        await p.apply();
        assert.deepEqual([p.state.has, p.state.asked], [has, []]);
        assert.match(p.alerts.at(-1), said);
    }
    // One that keeps it is enough
    const p = open(call => call.action === 'unassign-vrf' ? { success: true, remaining_devices: 1 } : { success: false, error: 'no lo_ip' });
    await p.openDialog('blue', 'leaf-1', 'leaf-4');
    await p.apply();
    assert.deepEqual(p.state.has, ['leaf-1']);
});

test('the last one is named when somebody else took the VRF from the others', async () => {
    const p = open(() => ({ success: true, remaining_devices: 0 }));
    await p.openDialog('blue', 'leaf-1');
    await p.apply();
    assert.match(p.alerts.at(-1), /leaf-9 was the last one: no device has the VRF any more\./);
});

// [leafs] and [hall1] have it: each device was removed twice, and the second answer was "not found"
test('a device that stands in two groups of the inventory is one device', async () => {
    const p = open(() => ({ success: true }), ['leaf-1'], ['leaf-1', 'leaf-4', 'leaf-1', 'leaf-4']);
    await p.openDialog('blue', 'leaf-1');
    p.element('assign-device-list').inputs[0].checked = false;
    await p.apply();
    assert.deepEqual([p.posts(), p.alerts], [[], ['No changes made']]);
    await p.openDialog('blue');
    await p.apply();
    assert.match(p.state.asked[0], /Remove it from leaf-1\?$/);
    assert.deepEqual(p.posts(), [['unassign-vrf', { device: 'leaf-1', vrf: 'blue' }]]);
});

test('the next opening of the dialog starts without the question, also for another VRF', async () => {
    const other = 'gr"ee<n>';
    const p = open(call => call.body.vrfs?.[0] === 'blue' ? firstPass(call) : { success: true, added: [other] });
    await p.openDialog('blue', 'leaf-1', 'leaf-9', 'leaf-5');
    await p.apply();
    assert.equal(p.asking(), true);

    // opened again without a close in between: nothing is reported, nothing is left
    await p.openDialog(other, 'leaf-4');
    assert.deepEqual(p.alerts, []);
    assert.equal(p.asking(), false);
    assert.equal(p.button.textContent, 'Apply Changes');
    assert.equal(p.element('assign-vrf-title').textContent, `Assign "${other}" to Devices`);
    assert.deepEqual(p.element('assign-device-list').inputs.map(i => i.value), ['leaf-1', 'leaf-4', 'leaf-5', 'leaf-6', 'leaf-9']);

    p.calls.length = 0;
    await p.apply();
    assert.deepEqual(p.posts(), [['assign-vrfs', { device: 'leaf-4', vrfs: [other] }]]);
    assert.deepEqual(p.alerts, [`VRF "${other}" updated:\n+ Added to 1 device(s)\n- Removed from 0 device(s)`]);
});

test('names and values of the answer are shown as text', async () => {
    const vrf = 'gr"ee<n>';
    const device = 'leaf<img src=x onerror=1>"1';
    const p = open(call => call.body.sources ? { success: true, added: [vrf] } : ask(vrf, [
        { device, devices: [device, 'leaf"<b>2</b>'], variant: 'v"1', differs: [{ key: 'k<u>"', value: '<s>"v\'</s>' }] },
        { device: 'leaf-9', devices: ['leaf-9'], variant: 'v2', differs: [{ key: 'k<u>"', value: null }] },
    ], [{ device: 'edge<b>', reasons: ['lo <img src=y>'] }]));
    await p.openDialog(vrf, 'leaf-4');
    await p.apply();
    const html = p.choice().innerHTML;
    for (const markup of ['<n>', '<img', '<b>', '<u>', '<s>']) assert.ok(!html.includes(markup), markup + ' in ' + html);
    assert.ok(html.includes('VRF "gr&quot;ee&lt;n&gt;" is defined differently'), html);
    assert.ok(html.includes('title="leaf&quot;&lt;b&gt;2&lt;/b&gt;">(+1 more)</span>'), html);
    assert.deepEqual(p.options().map(o => o.text), [`${device} (+1 more) k<u>": <s>"v'</s>`, 'leaf-9 k<u>": not set']);
    assert.ok(textOf(html).endsWith('Not offered, they hold values of their own device: edge<b> (lo <img src=y>)'), textOf(html));
    // no name is part of a script: no tag has a handler, the radio buttons carry positions only
    assert.ok(!/<[^>]*\son[a-z]+\s*=/.test(html), html);
    assert.deepEqual(p.options().map(o => [o.input.name, o.input.value]),
        [['assign-vrf-source', '0'], ['assign-vrf-source', '1']]);

    await p.apply();
    assert.deepEqual(p.alerts, [`Choose the device to copy VRF ${vrf} from.`]);
    p.choose(device);
    await p.apply();
    assert.deepEqual(p.posts().at(-1), ['assign-vrfs',
        { device: 'leaf-4', vrfs: [vrf], sources: { [vrf]: device }, source_variants: { [vrf]: 'v"1' } }]);
});

test('long values are cut, long lists are capped', async () => {
    const differs = Array.from({ length: 8 }, (_, i) => ({ key: `key${i}`, value: i === 0 ? 'x'.repeat(59) + 'YZ<' : `v${i}` }));
    const p = open(() => ask('blue', [
        { device: 'leaf-1', devices: ['leaf-1'], variant: 'v1', differs },
        { device: 'leaf-2', devices: ['leaf-2'], variant: 'v2', differs: differs.map(d => ({ key: d.key, value: null })) },
    ], Array.from({ length: 8 }, (_, i) => ({ device: `edge-${i}`, reasons: ['bgp.peers'] }))));
    await p.openDialog('blue', 'leaf-1', 'leaf-9', 'leaf-4');
    await p.apply();
    const html = p.choice().innerHTML;
    assert.ok(html.includes(`key0: <span title="${'x'.repeat(59)}YZ&lt;">${'x'.repeat(59)}Y...</span>`), html);
    assert.equal(p.options()[0].text,
        `leaf-1 key0: ${'x'.repeat(59)}Y..., key1: v1, key2: v2, key3: v3, key4: v4, key5: v5, +2 more`);
    assert.ok(textOf(html).endsWith('edge-4 (bgp.peers), edge-5 (bgp.peers), +2 more'), textOf(html));
});

test('a close while the chosen device is being sent asks nothing more', async () => {
    let p = null;
    p = open(call => {
        if (!call.body.sources) return ask();
        // the user closes the dialog while the first request runs
        if (call.body.device === 'leaf-5') p.run('closeAssignVrfModal()');
        return call.body.device === 'leaf-5' ? added : ask();
    });
    await p.openDialog('blue', 'leaf-1', 'leaf-9', 'leaf-5', 'leaf-6');
    await p.apply();
    p.choose('leaf-1');
    await p.apply();
    // one message, when the requests are done; leaf-6 would have needed another choice
    assert.deepEqual(p.alerts, ['VRF "blue" updated:\n+ Added to 1 device(s)\n- Removed from 0 device(s)'
        + '\n\nNot assigned, no device to copy from was chosen: leaf-6']);
    assert.equal(p.dialogOpen(), false);
    assert.equal(p.asking(), false);
    assert.equal(p.run('assignSourceChoice'), null);
});

test('a close while the chosen device is being sent leaves the removals undone when a device still waits', async () => {
    let p = null;
    p = open(call => {
        if (!call.body.sources) return ask();
        if (call.body.device === 'leaf-5') p.run('closeAssignVrfModal()');
        return call.body.device === 'leaf-5' ? added : ask();
    });
    // leaf-9 is unticked: its removal waits for the choice
    await p.openDialog('blue', 'leaf-1', 'leaf-5', 'leaf-6');
    await p.apply();
    p.choose('leaf-1');
    await p.apply();
    assert.ok(p.posts().every(([action]) => action === 'assign-vrfs'), JSON.stringify(p.posts()));
    assert.deepEqual(p.alerts, ['VRF "blue" updated:\n+ Added to 1 device(s)\n- Removed from 0 device(s)'
        + '\n\nNot assigned, no device to copy from was chosen: leaf-6'
        + '\nNot removed, the removals were to follow that choice: leaf-9']);
    assert.equal(p.run('assignSourceChoice'), null);
});

test('hundreds of devices go in requests of fifty, and the button says how far it is', async () => {
    // One request for each switch read all host files again: 15 minutes for 460
    const all = Array.from({ length: 121 }, (_, i) => `leaf-${i + 1}`), seen = [];
    const p = open(call => {
        if (seen.at(-1) !== p.button.textContent) seen.push(p.button.textContent);
        return call.body.device === 'leaf-77' ? { success: false, error: 'no lo_ip' } : added;
    }, ['leaf-1'], all);
    await p.openDialog('blue', ...all);
    await p.apply();
    assert.deepEqual(p.state.requests, [50, 50, 20]);
    assert.deepEqual(seen, ['Adding 1 to 50 of 120...', 'Adding 51 to 100 of 120...', 'Adding 101 to 120 of 120...']);
    assert.equal(p.state.has.length, 120);
    assert.match(p.alerts.at(-1), /Add leaf-77: no lo_ip/);
});

test('switches that found the project locked are sent again, and not for ever', async () => {
    for (const [locked, has] of [[99, 3], [Infinity, 1]]) {
        const p = open(() => added, ['leaf-1']);
        p.state.locked = locked;
        p.run('setTimeout = done => done()');
        await p.openDialog('blue', 'leaf-1', 'leaf-4', 'leaf-5');
        await p.apply();
        assert.equal(p.state.has.length, has);
        assert.equal(/Another operation is in progress/.test(p.alerts.at(-1)), has === 1, p.alerts.at(-1));
    }
});

test('closing the dialog while it waits for another job ends the job', async () => {
    // It went away, and the VRF came to the switches minutes later.
    const p = open(() => added);
    p.state.locked = Infinity;
    p.run('setTimeout = done => { closeAssignVrfModal(); state.openThen = document.getElementById("assign-vrf-modal").classList.contains("visible"); done(); }');
    await p.openDialog('blue', 'leaf-1', 'leaf-4', 'leaf-5');
    await p.apply();
    assert.deepEqual([p.state.openThen, p.dialogOpen(), p.state.has, p.calls], [true, false, ['leaf-1', 'leaf-9'], []]);
    for (const line of ['Add leaf-4: stopped', 'Add leaf-5: stopped', 'Remove leaf-9: stopped']) assert.ok(p.alerts.at(-1).includes(line), p.alerts.at(-1));
    assert.deepEqual([p.button.disabled, p.button.textContent], [false, 'Apply Changes']);
    // The next opening works as ever.
    p.state.locked = 0;
    await p.openDialog('blue', 'leaf-1', 'leaf-4', 'leaf-9');
    await p.apply();
    assert.deepEqual([p.state.has, p.dialogOpen()], [['leaf-1', 'leaf-9', 'leaf-4'], false]);
});
