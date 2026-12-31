/* The Telemetry page as its administrator reads it: what a dialog says it did on the switches, and what a chart shows of a switch that has gone silent. */
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const html = fs.readFileSync(new URL('../html/telemetry.html', import.meta.url), 'utf8');
const between = (from, to) => { const at = html.indexOf(from); assert.ok(at > 0, from); return html.slice(at, html.indexOf(to, at)); };

function dialogs({ answers, selected }) {
    const elements = {}, log = [], notes = [];
    const element = id => elements[id] ||= { id, textContent: '', innerHTML: '', value: '', style: {}, classList: { add() {}, remove() {} } };
    element('collectorIP').value = '192.0.2.8';
    const context = vm.createContext({
        console, elements, log, notes,
        document: { getElementById: element, querySelectorAll: () => selected.map(value => ({ value })) },
        fetch: async url => ({ ok: true, url, json: async () => ({ running: true, success: true }) }),
        readNdjsonStream: async (response, line) => answers[/action=([\w-]+)/.exec(response.url)[1]].forEach(row => line(JSON.stringify(row))),
        addLogEntry: (text, grade, device) => log.push([text, grade, device].filter(Boolean).join('|')), showNotification: (text, grade) => notes.push(`${grade}: ${text}`),
        closeModal() {}, closeDisableModal() {}, showStackWarningModal() {},
    });
    vm.runInContext(between('        async function streamCapabilityCheck(devices) {', '    </script>'), context);
    return { context, title: () => elements.progressTitle.textContent, log, notes };
}
const capable = (...supported) => [{ done: true, supported, unsupported: [], errors: [] }];

test('a request that the server refused has changed no switch', async () => {
    // "Another config edit or Ansible job is running": it read "Telemetry Disabled", "Completed: 0 disabled, 0 failed" in green
    const refused = { success: false, error: 'Another config edit or Ansible job is running' };
    const page = dialogs({ selected: ['leaf-01', 'leaf-02'], answers: { 'check-telemetry-capability': capable('leaf-01', 'leaf-02'), 'run-telemetry-commands': [refused] } });
    await page.context.disableTelemetry();
    assert.equal(page.title(), 'Nothing Was Disabled');
    assert.ok(page.log.includes('Error: Another config edit or Ansible job is running|error'), page.log.join('\n'));
    assert.ok(page.log.includes('Completed: 0 disabled, 2 failed|info'));
    assert.deepEqual(page.notes, ['error: Telemetry was not disabled on any device']);
});

test('a switch that was not reached counts as failed', async () => {
    const answers = { 'check-telemetry-capability': [{ done: true, supported: ['leaf-01'], unsupported: [], errors: ['leaf-02'] }], 'run-telemetry-commands': [{ device: 'leaf-01', success: true }, { complete: true, success: 1, failed: 0 }] };
    const page = dialogs({ selected: ['leaf-01', 'leaf-02'], answers });
    await page.context.disableTelemetry();
    assert.equal(page.title(), 'Telemetry Disabled on 1 of 2');
    assert.ok(page.log.includes('Completed: 1 disabled, 1 failed|info'));
    assert.deepEqual(page.notes, ['error: Telemetry disabled on 1 devices (1 failed)']);
    await page.context.enableTelemetry();
    assert.equal(page.title(), 'Telemetry Enabled on 1 of 2');
    assert.equal(page.notes.at(-1), 'error: Telemetry enabled on 1/2 devices');
    const none = dialogs({ selected: ['leaf-02'], answers: { 'check-telemetry-capability': [{ done: true, supported: [], unsupported: [], errors: ['leaf-02'] }] } });
    await none.context.disableTelemetry();
    assert.deepEqual([none.title(), none.log.some(line => line.includes('No devices have telemetry export configured'))], ['Nothing Was Disabled', false]);
});

function charts() {
    const context = vm.createContext({ chartColors: ['#fff'], Date });
    vm.runInContext(between('        // The times of a chart, to the second', '        let statsRequestId = 0;') + between('        function updateChart(chart, results, unit) {', '        // Resize charts') .split('\n        async function ')[0], context);
    const heading = { dataset: {} }, chart = { data: {}, update() {}, canvas: { closest: () => ({ querySelector: () => heading }) } };
    return { draw(results, end) { results.end = end; context.updateChart(chart, results); return { labels: chart.data.labels.length, sets: chart.data.datasets, note: heading.dataset.shown }; } };
}
const series = (name, values) => ({ metric: { net_host_name: name }, values });

test('a switch that has gone silent leaves a gap, and the chart goes up to now', () => {
    const now = 1800000000.4, at = (step, value = '5') => [now - 600 + 30 * step, value];
    const drawn = charts().draw([series('leaf-01', [at(0), at(1), at(2)]), series('leaf-02', [at(0), at(1), at(8)])], now);
    assert.equal(drawn.labels, 21);                                    // ten minutes in steps of 30 seconds
    assert.deepEqual([...drawn.sets[0].data.slice(0, 5)], [5, 5, 5, null, null]);
    assert.equal(drawn.sets[1].data[8], 5);
    assert.equal(drawn.sets[0].spanGaps, 4);                           // a sample or two that were lost are no gap
});

test('of more than twenty switches the highest are drawn, and it says so', () => {
    const many = Array.from({ length: 33 }, (_, number) => series(`leaf-${number}`, [[1800000000, '1']]));
    many.push(series('spine-01', [[1800000000, '1000']]));
    const drawn = charts().draw(many, 1800000000);
    assert.equal(drawn.sets.length, 20);
    assert.equal(drawn.sets[0].label, 'spine-01');
    assert.equal(drawn.note, ' (the 20 highest of 34)');
    assert.equal(charts().draw(many.slice(0, 20), 1800000000).note, '');
});

test('dropped packets are the same in the card, the chart and the table', () => {
    const uses = html.match(/droppedRate\([\w]+, '\dm'\)/g);
    assert.deepEqual(uses, ["droppedRate(f, '5m')", "droppedRate(deviceFilter, '2m')", "droppedRate(scopeFilter, '5m')"]);
    const context = vm.createContext({});
    vm.runInContext(between('        const droppedRate =', '        async function updateStats(') + 'this.droppedRate = droppedRate;', context);
    const query = context.droppedRate('{a="b"}', '5m'), alert = fs.readFileSync(new URL('../telemetry/config/alert_rules.yaml', import.meta.url), 'utf8');
    for (const counter of ['if_in_discards', 'if_out_discards', 'ether_stats_drop_events']) {
        assert.ok(query.includes(`rate(cumulus_nvswitch_interface_${counter}{a="b"}[5m])`), query);
        assert.match(alert, new RegExp(`HighPacketDrops[\\s\\S]{0,300}${counter}`));
    }
});
