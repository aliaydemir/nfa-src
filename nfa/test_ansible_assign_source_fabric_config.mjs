import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

// Fabric Config page, Assign VRFs dialog, run from the page's own script in a
// node vm. assign-vrfs answers needs_source for a VRF whose copyable
// definitions differ: the dialog stays open and offers the devices to copy it
// from, sends nothing before every ticked VRF it asks about has one chosen,
// and then repeats the request with sources and source_variants. Names and
// values of the answer are shown as text.

const page = fs.readFileSync(new URL('../html/fabric-config.html', import.meta.url), 'utf8');
const script = page.match(/<script>([\s\S]*?)<\/script>/)[1];
// Only elements the page markup defines exist: a dialog that loses one fails here
const PAGE_IDS = new Set([...page.matchAll(/<[a-z0-9]+\b[^>]*\bid="([^"]+)"/g)].map(m => m[1]));

const decode = text => text.replace(/&(amp|lt|gt|quot|#39);/g,
    (_, name) => ({ amp: '&', lt: '<', gt: '>', quot: '"', '#39': "'" })[name]);
const camel = name => name.replace(/-([a-z])/g, (_, letter) => letter.toUpperCase());
// The inputs of a piece of markup, as a browser builds them
const inputsOf = html => [...html.matchAll(/<input\b([^>]*)>/g)].map(([, attrs]) => {
    const input = { dataset: {}, checked: /\schecked\b/.test(attrs.replace(/"[^"]*"/g, '""')) };
    for (const [, name, value] of attrs.matchAll(/([a-z-]+)="([^"]*)"/g)) {
        if (name.startsWith('data-')) input.dataset[camel(name.slice(5))] = decode(value);
        else input[name] = decode(value);
    }
    return input;
});
// The text a user reads in a piece of markup
const textOf = html => decode(html.replace(/<[^>]*>/g, '').replace(/\s+/g, ' ').trim());

class Element {
    constructor() {
        this.style = {}; this.dataset = {}; this.textContent = ''; this.disabled = false; this.className = '';
        this.html = ''; this.inputs = [];
        const classes = new Set();
        this.classList = { add: c => classes.add(c), remove: c => classes.delete(c), contains: c => classes.has(c) };
    }
    get innerHTML() { return this.html; }
    set innerHTML(html) { this.html = String(html); this.inputs = inputsOf(this.html); }
}

const settle = () => new Promise(resolve => setImmediate(resolve));

// The page with device leaf-a selected. answers: the replies of assign-vrfs in
// the order they are given; vrfs: what get-available-vrfs lists.
function open(answers, vrfs = ['blue', 'red']) {
    const elements = new Map(), calls = [], events = [];
    const element = id => {
        assert.ok(PAGE_IDS.has(id), `the page has no element #${id}`);
        if (!elements.has(id)) elements.set(id, new Element());
        return elements.get(id);
    };
    const select = selector => {
        const m = /^#([\w-]+) input((?:\[[a-z-]+="[^"]*"\])*)(:checked)?$/.exec(selector);
        assert.ok(m, `unexpected selector ${selector}`);
        const wanted = [...m[2].matchAll(/\[([a-z-]+)="([^"]*)"\]/g)];
        return element(m[1]).inputs.filter(input =>
            wanted.every(([, name, value]) => input[name] === value) && (!m[3] || input.checked));
    };
    const context = vm.createContext({
        console: { error() {}, log() {} },
        URLSearchParams,
        // init() stops at the auth check, the dialog is driven directly
        NFAAuth: { check: async () => false },
        document: {
            getElementById: element, addEventListener() {},
            querySelectorAll: select, querySelector: selector => select(selector)[0] ?? null,
        },
        fetch: async (url, options = {}) => {
            const call = { action: new URL(url, 'http://nfa.test').searchParams.get('action'),
                body: options.body ? JSON.parse(options.body) : null };
            calls.push(call);
            if (call.action === 'get-available-vrfs') {
                return { json: async () => ({ success: true, vrfs: vrfs.map(name => ({ name, l3vni: 5000 })) }) };
            }
            if (call.action === 'get-device') return { json: async () => ({ success: true, config: { vrfs: { default: {} } } }) };
            assert.equal(call.action, 'assign-vrfs');
            assert.ok(answers.length > 0, 'an assign-vrfs request nothing was prepared for');
            return { json: async () => answers.shift() };
        },
        recordEvent: name => events.push(name),
    });
    vm.runInContext(script, context);
    const run = code => vm.runInContext(code, context);
    run(`selectedDevice = 'leaf-a'; selectDevice = async () => recordEvent('selectDevice');`);
    const sources = () => element('assign-vrf-sources');
    // The radio buttons of the dialog with the text of their label
    const options = () => [...sources().innerHTML.matchAll(/<label\b[^>]*>([\s\S]*?)<\/label>/g)].map(([, inner]) => {
        const [{ name, value }] = inputsOf(inner);
        return { input: sources().inputs.find(i => i.name === name && i.value === value), text: textOf(inner) };
    });
    return {
        element, calls, events, run, sources, options,
        posts: () => calls.filter(c => c.action === 'assign-vrfs').map(c => c.body),
        async openDialog(...ticked) {
            await run('openAssignVrfModal()');
            for (const name of ticked) this.tick(name);
        },
        tick(name, on = true) {
            const box = element('assign-vrf-list').inputs.find(i => i.type === 'checkbox' && i.value === name);
            assert.ok(box, `no checkbox for VRF ${name}`);
            box.checked = on;
        },
        // Choose the device in the block of the VRF with that position
        choose(block, device) {
            const mine = options().filter(o => o.input.name === `assign-vrf-source-${block}`);
            const wanted = mine.find(o => o.text === device || o.text.startsWith(device + ' '));
            assert.ok(wanted, `no option ${device} in block ${block}`);
            for (const o of mine) o.input.checked = o === wanted;
        },
        async assign() {
            await run('assignVrfs()');
            await settle();
        },
        // The alert or result the page shows, and takes it away again
        shown() {
            if (!element('output-modal').classList.contains('visible')) return null;
            run('hideOutputModal()');
            return { title: element('output-modal-title').textContent, html: element('output-modal-content').innerHTML };
        },
        dialogOpen: () => element('assign-vrf-modal').classList.contains('visible'),
        button: () => element('btn-assign-vrfs'),
    };
}

const BLUE = [
    { device: 'leaf-2', devices: ['leaf-2', 'leaf-3'], variant: 'aaaaaaaaaaaa',
        differs: [{ key: 'route_target.import', value: null }] },
    { device: 'leaf-1', devices: ['leaf-1'], variant: 'bbbbbbbbbbbb',
        differs: [{ key: 'route_target.import', value: '65000:5120' }] },
];
const RED = [
    { device: 'leaf-a1', devices: ['leaf-a1'], variant: 'cccccccccccc', differs: [{ key: 'l3vni', value: '5130' }] },
    { device: 'leaf-b1', devices: ['leaf-b1'], variant: 'dddddddddddd', differs: [{ key: 'l3vni', value: '5131' }] },
];
const ASK_TEXT = 'Nothing was assigned to leaf-a. VRF blue is defined differently on leaf-1 and leaf-2 (+1 more): '
    + 'choose the device to copy it from (reload this page if it does not ask).';
const ask = (needs_source, extra = {}) => ({ success: false, error: ASK_TEXT,
    refused: Object.keys(needs_source).map(name => `VRF ${name} is defined differently`), needs_source, ...extra });

test('a needs_source answer keeps the dialog open and offers the devices', async () => {
    const p = open([ask({ blue: BLUE }, { not_offered: { blue: [
        { device: 'border-1', reasons: ['bgp.peers'] },
        { device: 'border-2', reasons: ['lo 192.0.2.8/32', 'bgp.peers'] }] } })]);
    await p.openDialog('blue');
    assert.equal(p.sources().innerHTML, '');
    await p.assign();
    // the first request names no source
    assert.deepEqual(p.posts(), [{ device: 'leaf-a', vrfs: ['blue'] }]);
    assert.equal(p.dialogOpen(), true);
    assert.deepEqual(p.events, []);
    // the block says what to do, so no error is shown on top of it
    assert.equal(p.shown(), null);
    const html = p.sources().innerHTML;
    assert.ok(html.includes('VRF "blue" is defined differently on the devices that have it. Copy it from:'), html);
    assert.deepEqual(p.options().map(o => o.text), [
        'leaf-2 (+1 more) route_target.import: not set',
        'leaf-1 route_target.import: 65000:5120',
    ]);
    // the other devices of the first option are in a title
    assert.ok(html.includes('title="leaf-3">(+1 more)</span>'), html);
    assert.ok(textOf(html).endsWith('Not offered, they hold values of their own device: '
        + 'border-1 (bgp.peers), border-2 (lo 192.0.2.8/32; bgp.peers)'), textOf(html));
    // nothing is chosen for the user
    assert.deepEqual(p.options().map(o => o.input.checked), [false, false]);
    assert.ok(p.options().every(o => o.input.type === 'radio' && o.input.name === 'assign-vrf-source-0'));
    assert.equal(p.button().textContent, 'Assign from selected devices');
    assert.equal(p.button().disabled, false);
});

test('a click without a choice sends nothing and names the VRF', async () => {
    const p = open([ask({ blue: BLUE, red: RED })]);
    await p.openDialog('blue', 'red');
    await p.assign();
    assert.equal(p.posts().length, 1);

    await p.assign();
    assert.deepEqual(p.shown(), { title: 'Error',
        html: '<div style="color: #ff6b6b;">Choose the device to copy VRF blue from.</div>' });
    p.choose(0, 'leaf-1');
    await p.assign();
    assert.equal(p.shown().html, '<div style="color: #ff6b6b;">Choose the device to copy VRF red from.</div>');
    assert.equal(p.posts().length, 1);
    assert.equal(p.dialogOpen(), true);
    assert.equal(p.button().textContent, 'Assign from selected devices');
    assert.equal(p.button().disabled, false);
    // the choice that was made is still there
    assert.deepEqual(p.options().map(o => o.input.checked), [false, true, false, false]);
});

test('a choice is sent with its variant and the result says where the VRF came from', async () => {
    const p = open([ask({ blue: BLUE }), { success: true, added: ['blue', 'red'],
        copied_from: { blue: 'leaf-1', red: 'leaf-a1' } }]);
    await p.openDialog('blue', 'red');
    await p.assign();
    p.choose(0, 'leaf-1');
    await p.assign();
    assert.deepEqual(p.posts()[1], { device: 'leaf-a', vrfs: ['blue', 'red'],
        sources: { blue: 'leaf-1' }, source_variants: { blue: 'bbbbbbbbbbbb' } });
    assert.equal(p.dialogOpen(), false);
    assert.deepEqual(p.events, ['selectDevice']);
    const shown = p.shown();
    assert.equal(shown.title, 'VRFs Assigned');
    assert.ok(shown.html.includes('✓ 2 VRF(s) assigned to leaf-a'), shown.html);
    assert.ok(shown.html.includes('>blue copied from leaf-1</div>'), shown.html);
    // red was copied without a question, so it is not reported
    assert.ok(!shown.html.includes('red copied from'), shown.html);
    assert.ok(shown.html.includes('Run <strong>Generate</strong>, then <strong>Deploy</strong>, to apply changes.'), shown.html);
    assert.equal(p.sources().innerHTML, '');
    assert.equal(p.button().textContent, 'Assign Selected');
});

test('only VRFs that are still ticked need a choice and are sent with one', async () => {
    const p = open([ask({ blue: BLUE, red: RED }), { success: true, added: ['blue'], copied_from: { blue: 'leaf-2' } }]);
    await p.openDialog('blue', 'red');
    await p.assign();
    p.tick('red', false);
    p.choose(0, 'leaf-2');
    p.choose(1, 'leaf-b1');
    await p.assign();
    assert.deepEqual(p.posts()[1], { device: 'leaf-a', vrfs: ['blue'],
        sources: { blue: 'leaf-2' }, source_variants: { blue: 'aaaaaaaaaaaa' } });
    const { html } = p.shown();
    assert.ok(html.includes('>blue copied from leaf-2</div>'), html);
});

test('names and values of the answer are shown as text', async () => {
    const vrf = 'a"b<i>\'c';
    const device = 'leaf<img src=x onerror=1>"1';
    const p = open([
        ask({ [vrf]: [
            { device, devices: [device, 'leaf"<b>2</b>'], variant: 'v"1', differs: [{ key: 'k<u>"', value: '<s>"v\'</s>' }] },
            { device: 'leaf-9', devices: ['leaf-9'], variant: 'v2', differs: [{ key: 'k<u>"', value: null }] },
        ] }, { not_offered: { [vrf]: [{ device: 'edge<b>', reasons: ['lo <img src=y>', '{{ x }}, which a"b does not define'] }] } }),
        { success: true, added: [vrf], copied_from: { [vrf]: device } },
    ], [vrf]);
    await p.openDialog(vrf);
    await p.assign();
    const html = p.sources().innerHTML;
    for (const markup of ['<i>', '<img', '<b>', '<u>', '<s>']) assert.ok(!html.includes(markup), markup + ' in ' + html);
    assert.ok(html.includes('VRF "a&quot;b&lt;i&gt;&#39;c" is defined differently'), html);
    assert.ok(html.includes('title="leaf&quot;&lt;b&gt;2&lt;/b&gt;">(+1 more)</span>'), html);
    assert.deepEqual(p.options().map(o => o.text), [
        `${device} (+1 more) k<u>": <s>"v'</s>`,
        'leaf-9 k<u>": not set',
    ]);
    assert.ok(textOf(html).endsWith('Not offered, they hold values of their own device: '
        + 'edge<b> (lo <img src=y>; {{ x }}, which a"b does not define)'), textOf(html));
    // no name is part of a script: no tag has a handler, the radio buttons carry positions only
    assert.ok(!/<[^>]*\son[a-z]+\s*=/.test(html), html);
    assert.deepEqual(p.options().map(o => [o.input.name, o.input.value]),
        [['assign-vrf-source-0', '0'], ['assign-vrf-source-0', '1']]);

    await p.assign();
    assert.equal(p.shown().html,
        '<div style="color: #ff6b6b;">Choose the device to copy VRF a&quot;b&lt;i&gt;&#39;c from.</div>');

    p.choose(0, device);
    await p.assign();
    // the names go back as they came
    assert.deepEqual(p.posts()[1], { device: 'leaf-a', vrfs: [vrf], sources: { [vrf]: device }, source_variants: { [vrf]: 'v"1' } });
    const shown = p.shown();
    assert.ok(shown.html.includes('>a&quot;b&lt;i&gt;&#39;c copied from leaf&lt;img src=x onerror=1&gt;&quot;1</div>'), shown.html);
    assert.ok(!shown.html.includes('<img'), shown.html);
});

test('long values are cut, long lists are capped', async () => {
    const long = 'x'.repeat(59) + 'YZ<';
    const differs = Array.from({ length: 8 }, (_, i) => ({ key: `key${i}`, value: i === 0 ? long : `v${i}` }));
    const p = open([ask({ blue: [
        { device: 'leaf-1', devices: ['leaf-1'], variant: 'v1', differs },
        { device: 'leaf-2', devices: ['leaf-2'], variant: 'v2', differs: differs.map(d => ({ key: d.key, value: null })) },
    ] }, { not_offered: { blue: Array.from({ length: 8 }, (_, i) => ({ device: `edge-${i}`, reasons: ['bgp.peers'] })) } })]);
    await p.openDialog('blue');
    await p.assign();
    const html = p.sources().innerHTML;
    // 60 characters are shown, the whole value is in the title
    assert.ok(html.includes(`key0: <span title="${'x'.repeat(59)}YZ&lt;">${'x'.repeat(59)}Y...</span>`), html);
    assert.equal(p.options()[0].text,
        `leaf-1 key0: ${'x'.repeat(59)}Y..., key1: v1, key2: v2, key3: v3, key4: v4, key5: v5, +2 more`);
    assert.ok(p.options()[1].text.endsWith('key5: not set, +2 more'), p.options()[1].text);
    assert.ok(textOf(html).endsWith('edge-4 (bgp.peers), edge-5 (bgp.peers), +2 more'), textOf(html));
    assert.ok(!html.includes('edge-6'), html);
});

test('a refused choice shows why and asks again with the new options', async () => {
    const changed = 'Nothing was assigned to leaf-a. VRF blue on leaf-1 was changed after the choice was offered. '
        + 'Choose the device again.';
    const fresh = [BLUE[0], { ...BLUE[1], variant: 'eeeeeeeeeeee', differs: [{ key: 'route_target.import', value: '65000:5999' }] }];
    const p = open([
        ask({ blue: BLUE, red: RED }),
        { success: false, error: changed, refused: ['VRF blue on leaf-1 was changed'], needs_source: { blue: fresh } },
        { success: true, added: ['blue', 'red'], copied_from: { blue: 'leaf-1', red: 'leaf-b1' } },
    ]);
    await p.openDialog('blue', 'red');
    await p.assign();
    p.choose(0, 'leaf-1');
    p.choose(1, 'leaf-b1');
    await p.assign();
    assert.deepEqual(p.posts()[1], { device: 'leaf-a', vrfs: ['blue', 'red'],
        sources: { blue: 'leaf-1', red: 'leaf-b1' }, source_variants: { blue: 'bbbbbbbbbbbb', red: 'dddddddddddd' } });
    assert.deepEqual(p.shown(), { title: 'Error', html: `<div style="color: #ff6b6b;">Error: ${changed}</div>` });
    assert.equal(p.dialogOpen(), true);
    assert.deepEqual(p.options().map(o => o.text), [
        'leaf-2 (+1 more) route_target.import: not set',
        'leaf-1 route_target.import: 65000:5999',
        'leaf-a1 l3vni: 5130',
        'leaf-b1 l3vni: 5131',
    ]);
    // the option that was chosen for blue is gone; the choice for red, which
    // the answer does not ask about again, stays
    assert.deepEqual(p.options().map(o => o.input.checked), [false, false, false, true]);
    assert.equal(p.button().textContent, 'Assign from selected devices');

    await p.assign();
    assert.ok(p.shown().html.includes('Choose the device to copy VRF blue from.'));
    p.choose(0, 'leaf-1');
    await p.assign();
    assert.deepEqual(p.posts()[2], { device: 'leaf-a', vrfs: ['blue', 'red'],
        sources: { blue: 'leaf-1', red: 'leaf-b1' }, source_variants: { blue: 'eeeeeeeeeeee', red: 'dddddddddddd' } });
    const { html } = p.shown();
    assert.ok(html.includes('>blue copied from leaf-1<br>red copied from leaf-b1</div>'), html);
});

test('a choice whose option is offered again is kept', async () => {
    const p = open([ask({ blue: BLUE }), ask({ blue: BLUE, red: RED })]);
    await p.openDialog('blue', 'red');
    await p.assign();
    p.choose(0, 'leaf-2');
    await p.assign();
    // red needs a choice as well; the text of the answer is shown because a choice was sent
    assert.ok(p.shown().html.includes('Nothing was assigned to leaf-a.'));
    assert.deepEqual(p.options().map(o => o.input.checked), [true, false, false, false]);
    assert.ok(p.sources().innerHTML.includes('VRF "red" is defined differently'));
});

test('the answer text is shown when another VRF is refused as well', async () => {
    const error = ASK_TEXT + ' VRF oob holds device-specific values on every device that has it (leaf-1: lo 192.0.2.1/32). '
        + 'Add the VRF to leaf-a.yaml in Fabric Editor with the values of this device.';
    const p = open([{ success: false, error, refused: ['VRF blue is defined differently', 'VRF oob holds'],
        needs_source: { blue: BLUE } }], ['blue', 'oob']);
    await p.openDialog('blue', 'oob');
    await p.assign();
    assert.deepEqual(p.shown(), { title: 'Error', html: `<div style="color: #ff6b6b;">Error: ${error}</div>` });
    assert.equal(p.options().length, 2);
    assert.equal(p.button().textContent, 'Assign from selected devices');
});

test('a refusal that asks nothing keeps the choices that were made', async () => {
    const error = 'Nothing was assigned to leaf-a. VRF blue cannot get its L3VNI VLAN on this device: <b>taken</b>';
    const p = open([ask({ blue: BLUE }), { success: false, error }]);
    await p.openDialog('blue');
    await p.assign();
    p.choose(0, 'leaf-1');
    await p.assign();
    assert.equal(p.shown().html, '<div style="color: #ff6b6b;">Error: Nothing was assigned to leaf-a. VRF blue cannot get '
        + 'its L3VNI VLAN on this device: &lt;b&gt;taken&lt;/b&gt;</div>');
    assert.equal(p.dialogOpen(), true);
    assert.deepEqual(p.options().map(o => o.input.checked), [false, true]);
    assert.equal(p.button().textContent, 'Assign from selected devices');
    assert.equal(p.button().disabled, false);
});

test('a refused choice the answer does not ask about again takes its block away', async () => {
    // leaf-1 was edited after the question: one definition of blue is left,
    // which needs no choice, so the answer has no needs_source
    const refusals = [
        'VRF blue on leaf-1 was changed after the choice was offered. Choose the device again.',
        'VRF blue: leaf-1 does not define it (the inventory may have changed). Choose the device again.',
        'VRF blue on leaf-1 holds device-specific values (bgp.peers) and cannot be copied to leaf-a',
    ];
    for (const refusal of refusals) {
        const error = 'Nothing was assigned to leaf-a. ' + refusal;
        const p = open([
            ask({ blue: BLUE }),
            { success: false, error, refused: [refusal] },
            { success: true, added: ['blue'] },
        ]);
        await p.openDialog('blue');
        await p.assign();
        p.choose(0, 'leaf-1');
        await p.assign();
        assert.deepEqual(p.shown(), { title: 'Error', html: `<div style="color: #ff6b6b;">Error: ${error}</div>` });
        assert.equal(p.dialogOpen(), true);
        // the options that were offered are no longer what the devices hold
        assert.equal(p.sources().innerHTML, '', refusal);
        assert.equal(p.button().textContent, 'Assign Selected');
        assert.equal(p.button().disabled, false);

        // the next click does not repeat the choice that was refused
        await p.assign();
        assert.deepEqual(p.posts()[2], { device: 'leaf-a', vrfs: ['blue'] });
        assert.equal(p.dialogOpen(), false);
        assert.ok(!p.shown().html.includes('copied from'));
    }
});

test('only the block of the VRF that was refused goes', async () => {
    const refusal = 'VRF blue on leaf-1 was changed after the choice was offered. Choose the device again.';
    const p = open([
        ask({ blue: BLUE, red: RED, 'blue-2': RED }),
        { success: false, error: 'Nothing was assigned to leaf-a. ' + refusal, refused: [refusal] },
        { success: true, added: ['blue', 'red', 'blue-2'], copied_from: { blue: 'leaf-2', red: 'leaf-b1', 'blue-2': 'leaf-a1' } },
    ], ['blue', 'red', 'blue-2']);
    await p.openDialog('blue', 'red', 'blue-2');
    await p.assign();
    p.choose(0, 'leaf-1');
    p.choose(1, 'leaf-b1');
    p.choose(2, 'leaf-a1');
    await p.assign();
    assert.ok(p.shown().html.includes('was changed after the choice was offered'));
    // red and blue-2 were not refused: their blocks and choices stay, in the
    // positions the dialog reads them back from
    const html = p.sources().innerHTML;
    assert.ok(!html.includes('VRF "blue" is defined differently'), html);
    assert.ok(html.includes('VRF "red" is defined differently') && html.includes('VRF "blue-2" is defined differently'), html);
    assert.deepEqual(p.options().map(o => [o.input.name, o.text, o.input.checked]), [
        ['assign-vrf-source-0', 'leaf-a1 l3vni: 5130', false],
        ['assign-vrf-source-0', 'leaf-b1 l3vni: 5131', true],
        ['assign-vrf-source-1', 'leaf-a1 l3vni: 5130', true],
        ['assign-vrf-source-1', 'leaf-b1 l3vni: 5131', false],
    ]);
    assert.equal(p.button().textContent, 'Assign from selected devices');

    await p.assign();
    assert.deepEqual(p.posts()[2], { device: 'leaf-a', vrfs: ['blue', 'red', 'blue-2'],
        sources: { red: 'leaf-b1', 'blue-2': 'leaf-a1' }, source_variants: { red: 'dddddddddddd', 'blue-2': 'cccccccccccc' } });
    // blue was copied without a choice in the end, so it is not reported
    const shown = p.shown();
    assert.ok(shown.html.includes('>red copied from leaf-b1<br>blue-2 copied from leaf-a1</div>'), shown.html);
});

test('closing or opening the dialog forgets the question', async () => {
    const p = open([ask({ blue: BLUE }), ask({ blue: BLUE }), { success: true, added: ['red'] }]);
    await p.openDialog('blue');
    await p.assign();
    assert.equal(p.options().length, 2);

    p.run('closeAssignVrfModal()');
    assert.equal(p.dialogOpen(), false);
    assert.equal(p.sources().innerHTML, '');
    assert.equal(p.button().textContent, 'Assign Selected');

    await p.openDialog('blue');
    assert.equal(p.sources().innerHTML, '');
    await p.assign();
    assert.deepEqual(p.posts()[1], { device: 'leaf-a', vrfs: ['blue'] });
    p.choose(0, 'leaf-1');

    // opened again without a close in between
    await p.openDialog('red');
    assert.equal(p.sources().innerHTML, '');
    assert.equal(p.button().textContent, 'Assign Selected');
    await p.assign();
    assert.deepEqual(p.posts()[2], { device: 'leaf-a', vrfs: ['red'] });
    assert.ok(!p.shown().html.includes('copied from'));
});

test('a refusal without needs_source is shown as before', async () => {
    const p = open([{ success: false, error: 'Nothing was assigned to leaf-a. VRF oob holds <b>values</b>.', refused: ['x'] }]);
    await p.openDialog('blue');
    await p.assign();
    assert.deepEqual(p.shown(), { title: 'Error',
        html: '<div style="color: #ff6b6b;">Error: Nothing was assigned to leaf-a. VRF oob holds &lt;b&gt;values&lt;/b&gt;.</div>' });
    assert.equal(p.sources().innerHTML, '');
    assert.equal(p.button().textContent, 'Assign Selected');
    assert.equal(p.dialogOpen(), true);
});
