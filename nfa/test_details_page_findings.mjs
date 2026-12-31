// The findings at the top of the Details page: drawn, dated and linked as on
// the maps, never those of the device that was open before.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import test from 'node:test';
import vm from 'node:vm';

const D = createRequire(import.meta.url)('../html/topology/v2-details.js');
const page = readFileSync(new URL('../html/device.html', import.meta.url), 'utf8');
const source = page.slice(page.indexOf('        async function loadFindings('), page.indexOf('        async function loadDeviceData('));

const element = tag => ({ tag, children: [], dataset: {}, hidden: false, textContent: '', className: '',
    appendChild(child) { this.children.push(child); return child; }, replaceChildren() { this.children = []; } });
function open(answer, { status = 'OK' } = {}) {
    const box = element('div'), state = { generation: 1, asked: [], statuses: new Map() };
    // The list of the switches comes after the reports, with their states
    const deviceListReady = new Promise(done => setImmediate(() => { state.statuses.set('leaf-01', status); done(); }));
    const context = vm.createContext({ console, Date, encodeURIComponent, deviceListReady,
        document: { getElementById: () => box, createElement: element }, window: { TopologyV2Details: D },
        deviceStatuses: state.statuses, isCurrentDeviceRequest: (_device, generation) => generation === state.generation,
        fetch: async url => { state.asked.push(url); return answer(); } });
    vm.runInContext(source + '\nthis.load = loadFindings;', context);
    const text = node => [node.textContent, ...node.children.map(text)].filter(Boolean).join(' | ');
    return { box, state, text: () => text(box), load: device => context.load({ device, generation: 1 }) };
}
const reply = body => () => ({ ok: true, status: 200, json: async () => ({ success: true, reports: {}, wiring: {}, ...body }) });
const at = Date.now() / 1000 - 240;
const reports = { hardware: { generated_at: at, rows: [{ device: 'leaf-01', health: 'CRITICAL', services: 'frr is not running' }] },
    flap: { generated_at: at, rows: [{ device: 'leaf-01', interface: 'swp1', status: 'warning' }] } };

test('each finding has its page, and the time of the analysis is said once', async () => {
    const view = open(reply({ reports, wiring: { problems: 1, missing: false } }));
    await view.load('leaf-01');
    assert.deepEqual(view.state.asked, ['/fabric-api.sh?action=get-device-reports&device=leaf-01']);
    assert.equal(view.box.className, 'device-findings crit');
    assert.equal(view.text(), '3 findings, analysed 4 min ago | 1 link with a wiring problem | Hardware health critical: frr is not running | 1 port flapping');
    const items = view.box.children[1].children;
    assert.deepEqual(items.map(item => [item.className, item.children[0].href]),
        [['warn', '/lldp.html'], ['crit', '/monitor-results/hardware-analysis.html'], ['warn', '/monitor-results/link-flap-analysis.html']]);
});

test('a report that the last scans did not write again says how old it is', async () => {
    const view = open(reply({ reports: { ...reports, hardware: { ...reports.hardware, generated_at: at - 10800 } } }));
    await view.load('leaf-01');
    assert.equal(view.text(), '2 findings, analysed 4 min ago | Hardware health critical: frr is not running | report of 3 h 4 min ago | 1 port flapping');
});

test('nothing found, no report, no answer: three different things', async () => {
    const well = open(reply({ reports: { hardware: { generated_at: at, rows: [{ device: 'leaf-01', health: 'GOOD' }] } } }));
    await well.load('leaf-01');
    assert.deepEqual([well.box.className, well.text()], ['device-findings ok', 'No open problem in the reports. Analysed 4 min ago.']);
    const unseen = open(reply({}));
    await unseen.load('leaf-01');
    assert.deepEqual([unseen.box.className, unseen.text()], ['device-findings unknown', 'No report covers this device yet.']);
    for (const [answer, why] of [[() => ({ ok: false, status: 502 }), 'HTTP 502'], [reply({ success: false, error: 'busy' }), 'busy']]) {
        const view = open(answer);
        await view.load('leaf-01');
        assert.equal(view.text(), `The findings could not be read (${why}).`);
    }
});

test('a switch that does not answer, also when the page is opened with its address', async () => {
    // "Nothing found" in green: judged before the page knew that it is unreachable
    const view = open(reply({}), { status: 'UNREACHABLE' });
    await view.load('leaf-01');
    assert.match(view.text(), /^1 finding \| Unreachable/);
});

test('another device was chosen meanwhile', async () => {
    const view = open(reply({ reports }));
    view.box.dataset.device = 'leaf-09';
    const loading = view.load('leaf-01');
    assert.equal(view.box.hidden, true);        // what stood there is not said of this one
    view.state.generation = 2;
    await loading;
    assert.deepEqual([view.box.hidden, view.text()], [true, '']);
});

test('a tab that was left open reads the findings and the state of the scan again', () => {
    const search = readFileSync(new URL('../html/search.html', import.meta.url), 'utf8');
    for (const [text, from, to, call] of [[page, "        document.addEventListener('visibilitychange'", '        // The findings of the maps', 'loadFindings'],
        [search, '            const again = ', '            setInterval(again', 'checkScanStatus']]) {
        let seen = null, asked = 0;
        const written = [];
        const context = vm.createContext({ document: { hidden: true, addEventListener: (_name, run) => { seen = run; } }, getDeviceRequestContext: () => ({ device: 'leaf-01' }), [call]: () => { asked += 1; },
            shownSubtitle: ['leaf-01', '2026-12-30T22:00:00Z'], updateContentSubtitle: (...line) => written.push(line.join(' ')) });
        vm.runInContext(text.slice(text.indexOf(from), text.indexOf(to, text.indexOf(from))), context);
        seen();
        assert.equal(asked, 0);
        context.document.hidden = false;
        seen();
        assert.equal(asked, 1, call);
        assert.deepEqual(written, call === 'loadFindings' ? ['leaf-01 2026-12-30T22:00:00Z'] : []);      // "Snapshot updated 1h ago", after twelve hours
    }
});
