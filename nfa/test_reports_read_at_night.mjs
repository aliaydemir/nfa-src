/* What the reports say to somebody who reads them at three in the morning: details that could not be loaded, the reason in the file, and the day of a file name. */
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const read = name => fs.readFileSync(new URL('../' + name, import.meta.url), 'utf8');
const between = (text, from, to) => { const at = text.indexOf(from); assert.ok(at > 0, from); return text.slice(at, text.indexOf(to, at)); };

test('the details of an optic that could not be loaded are not "no anomalies"', async () => {
    const page = read('nfa/optical_analyzer.py'), at = page.indexOf('        let opticalDetailToken = 0;');
    const source = page.slice(at, page.indexOf('\n        }\n', page.indexOf('function renderDetailPanel(row, data) {')) + 11);
    for (const [ports, said, title] of [[null, 'could not be loaded', 'CRITICAL'], [{ swp1: { health: 'critical', anomalies: [] } }, 'No anomalies recorded', 'CRITICAL'], [{}, 'No anomalies recorded', 'UNKNOWN']]) {
        let shown;
        const row = { classList: { contains: () => true, add() {} }, nextElementSibling: null, dataset: { deviceKey: 'leaf-1', port: 'swp1', health: 'critical' }, after: detail => { shown = detail.innerHTML; } };
        const context = vm.createContext({ removeDetailRows() {}, esc: String, laneText: () => '', opticalDeviceDetails: async () => ports, document: { body: { contains: () => true }, createElement: () => ({}) } });
        vm.runInContext(source, context);
        context.toggleDetails(row);
        await new Promise(resolve => setTimeout(resolve));
        assert.ok(shown.includes(said) && shown.includes(title), shown);
        assert.equal(shown.includes('were not recorded'), ports !== null);          // nobody knows that of what was not loaded
    }
});

test('the file of Hardware says why', () => {
    const context = vm.createContext({});
    vm.runInContext(between(read('nfa/generate_hardware_html.py'), '        function hwReported(d) {', '        // CSV Download Function'), context);
    const well = { power_status: { summary: 'PSU status OK', grade: 'EXCELLENT' }, fan_health: { summary: 'Fans OK', grade: 'EXCELLENT' }, sensor_alarms: null, clock: 'synchronized', services: 'All services run', rebooted: null, service_restarts: null };
    assert.equal(context.hwReported(well), '');
    assert.equal(context.hwReported({}), '');
    assert.equal(context.hwReported({ ...well, clock: 'no time service sets the clock', services: 'nvued is not running (failed)', power_status: { summary: 'PSU2: bad', grade: 'CRITICAL' } }),
        'PSU2: bad; no time service sets the clock; nvued is not running (failed)');
});

test('the day in the name of a file is that of its time', () => {
    // At two in the morning in Istanbul the file of a report was named after yesterday, with the time of today
    for (const name of [...fs.readdirSync(new URL('../nfa', import.meta.url)).filter(file => file.endsWith('.py') && !file.startsWith('test_')).map(file => 'nfa/' + file), ...fs.readdirSync(new URL('../html', import.meta.url)).filter(file => file.endsWith('.html')).map(file => 'html/' + file)])
        assert.doesNotMatch(read(name), /toISOString\(\)\.slice\(0, ?10\)/, name);
    process.env.TZ = 'Europe/Istanbul';
    assert.equal(new Date('2026-12-31T23:10:00Z').toLocaleDateString('sv-SE'), '2027-01-01');
});
