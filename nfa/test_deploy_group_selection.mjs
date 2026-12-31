import test from 'node:test';
import fs from 'node:fs';
import vm from 'node:vm';
import assert from 'node:assert/strict';

const pages = [
    ['provision', 'bcToggleGroupDevices', []],
    ['fabric-deploy', 'toggleGroupDevices', []],
    ['telemetry', 'toggleGroupDevices', []],
    ['vlan-report', 'toggleGroupDevices', ['create-vlan-devices']],
    ['vrf-report', 'toggleGroupDevices', ['create-vrf-devices']],
];

for (const [page, callback, args] of pages) {
    test(page + ' selects exactly one role even when punctuation differs', () => {
        const source = fs.readFileSync(new URL('../html/' + page + '.html', import.meta.url), 'utf8');
        const fn = source.match(new RegExp('^( *)function ' + callback + '\\([^\\n]*[\\s\\S]*?\\n\\1\\}', 'm'))[0];
        const encoder = source.match(/const groupId = ((?:role|group)\.replace\(.*?\));/)[1];
        for (const second of ['leaf-b', 'leaf_a', 'leaf_2d_a', 'leaf.a']) {
            const devices = ['leaf-a', second, 'spine'].map(role => ({
                role, key: vm.runInNewContext(encoder, {group: role, role}),
                dataset: {ip: role}, value: role, checked: false
            }));
            const noop = () => {};
            const scope = {
                document: {
                    querySelectorAll: selector => devices.filter(d => selector.includes('data-group="' + d.key + '"')),
                    getElementById: () => ({checked: true})
                },
                updateSelectedCount: noop, bcSetSel: noop, bcUpdateCounts: noop, updateCounts: noop,
                syncDeviceCheckboxes: (name, on) => devices.filter(d => d.value === name).forEach(d => { d.checked = on; })
            };
            vm.runInNewContext(fn, scope);
            scope[callback](...(page === 'telemetry' ? ['enable'] : []), devices[0].key, ...args);
            assert.deepEqual(devices.filter(d => d.checked).map(d => d.role), ['leaf-a']);
        }
    });
}
