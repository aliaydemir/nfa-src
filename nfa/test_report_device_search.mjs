import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

// The device search of a report keeps finding a device whose name the P2P
// aliases rewrote in the table after the search list was built.
const fragment = (file, start, end) => {
    const source = fs.readFileSync(new URL(file, import.meta.url), 'utf8');
    const from = source.indexOf(start), to = source.indexOf(end, from);
    assert.ok(from >= 0 && to > from, file);
    return source.slice(from, to);
};

for (const [file, shown] of [
    ['bgp_analyzer.py', 'Showing neighbors for device: Rack 1 Leaf (2 neighbors)'],
    ['generate_hardware_html.py', 'Showing device: Rack 1 Leaf'],
    ['process_log_data.py', 'Showing logs for device: Rack 1 Leaf'],
]) test(`${file}: a device is found by its key while aliases are shown`, () => {
    const row = key => ({ dataset: { deviceKey: key }, cells: [{ textContent: ` ${key} ` }], style: {},
        classList: { contains: () => false } });
    const rows = [row('leaf10'), row('leaf2'), row('leaf2')];
    const elements = {};
    const element = id => elements[id] || (elements[id] = { style: {}, options: [], appendChild(option) { this.options.push(option); } });
    const context = vm.createContext({
        allRows: rows, selectedDevice: '', deviceSearchActive: false, currentFilter: '',
        clearBgpDetailRows() {}, removeDetailRows() {}, resetMessageSearch() {},
        document: {
            getElementById: element, createElement: () => ({}), querySelectorAll: () => [],
            querySelector: () => ({ querySelectorAll: () => rows }),
        },
    });
    vm.runInContext(fragment(file, '        function populateDeviceList()', '        function clearDeviceSearch()'), context);
    context.populateDeviceList();
    const options = element('deviceSearch').options.map(option => [option.value, option.textContent]);
    assert.deepEqual(options, [['leaf2', 'leaf2'], ['leaf10', 'leaf10']]);

    for (const item of rows) if (item.dataset.deviceKey === 'leaf2') item.cells[0].textContent = 'Rack 1 Leaf';
    context.filterByDevice(options[0][0]);
    assert.deepEqual(rows.map(item => item.style.display), ['none', '', '']);
    assert.equal(element('filter-text').textContent, shown);
});
