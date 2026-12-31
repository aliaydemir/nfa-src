import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const read = name => readFileSync(new URL('../' + name, import.meta.url), 'utf8');
const scope = read('html/lifecycle-scope.js');
const exporter = read('nfa/duplicate_analyzer.py');

// The report's click handler builds all three sections after the scope's
// capture listener has prepared them, before that listener restores styles.
test('Duplicate CSV intersects the commissioning scope with column filters in every section', () => {
    const makeRow = (name, hiddenClass) => ({
        cells: [{ innerText: name }], style: { display: '' }, hidden: false,
        classList: { contains: key => key === hiddenClass },
        querySelector: () => null,
    });
    const tables = Object.fromEntries(['ipt', 'mact', 'apt'].map(id => {
        const rows = [
            makeRow('commissioning-leaf'),
            makeRow('handed-over-leaf', 'nfa-lifecycle-hidden'),
            makeRow('filtered-commissioning-leaf', 'tf-hidden'),
        ];
        return [id, {
            tHead: { rows: [{ cells: [{ innerText: 'Switch' }] }] }, tBodies: [{ rows }],
            querySelectorAll: () => rows.filter(row => row.classList.contains('nfa-lifecycle-hidden')),
        }];
    }));
    const cleanups = [];
    const document = {
        getElementById: id => tables[id], querySelector: selector => tables[selector.slice(1)],
        querySelectorAll: selector => Object.values(tables).flatMap(table => table.querySelectorAll(selector)),
        body: { classList: { contains: () => false } },
    };
    const page = vm.createContext({
        document, location: { pathname: '/monitor-results/duplicate-analysis.html' },
        state: { scope: 'commissioning' }, HIDDEN_CLASS: 'nfa-lifecycle-hidden', GLOBAL_CLASS: 'nfa-lifecycle-global-only',
        applyNow: () => {}, isDownloadControl: () => true,
        setTimeout: restore => cleanups.push(restore),
    });
    vm.runInContext(scope.slice(scope.indexOf('function scopedTableForPath()'), scope.indexOf('function csvEscape'))
        + scope.slice(scope.indexOf('function prepareScopedCSV('), scope.indexOf('function failClosed('))
        + exporter.slice(exporter.indexOf('function tableCSV('), exporter.indexOf('function downloadCSV()')), page);
    page.prepareScopedCSV({ target: {} });
    for (const id of Object.keys(tables)) {
        assert.equal(JSON.stringify(page.tableCSV(id)), JSON.stringify([['Switch'], ['commissioning-leaf']]), id);
    }
    cleanups.forEach(restore => restore());
    assert.equal(tables.mact.tBodies[0].rows[1].style.display, '');
});

test('the file of Config Drift has no column of buttons', () => {
    const source = readFileSync(new URL('process_config_drift_data.py', import.meta.url), 'utf8').replaceAll('\\\\', '\\');
    const row = (...texts) => ({ style: {}, classList: { contains: () => false }, querySelector: () => null, cells: texts.map(innerText => ({ innerText })) });
    const table = { tHead: { rows: [row('Detected', 'First Change', 'Diff')] }, tBodies: [{ rows: [row('2026-12-30 04:00', '- mtu  9216', '▶ diff')] }] };
    const page = vm.createContext({ document: { getElementById: () => table } });
    vm.runInContext(source.slice(source.indexOf('function tableCSV('), source.indexOf('function downloadCSV()')), page);
    assert.equal(JSON.stringify(page.tableCSV('evt')), JSON.stringify([['Detected', 'First Change'], ['2026-12-30 04:00', '- mtu 9216']]));
});
