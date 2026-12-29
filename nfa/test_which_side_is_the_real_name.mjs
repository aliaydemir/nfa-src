// A pasted table of names comes in either order, and the real name ends up on
// the left. Setup wanted "real name, label" and Results "label, real name":
// the same table was right on one page and upside down on the other.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const read = name => readFileSync(new URL('../html/' + name, import.meta.url), 'utf8');
const between = (text, from, to) => text.slice(text.indexOf(from), text.indexOf(to, text.indexOf(from)));
const known = { devices: ['dc1-leaf-01', 'DC1-Leaf-02', 'gpu-7'], interfaces: ['swp1', 'swp2', 'enP22p3s0f0np0'] };

function page(name) {
    const rows = [], area = { value: '' }, box = { replaceChildren() { rows.length = 0; }, appendChild: row => rows.push(row) };
    const context = vm.createContext({
        document: { getElementById: id => (/bulk/i.test(id) ? area : box) }, console,
        aliasesKnown: known, aliasKnown: known, markAliasEditorDirty() {}, markAliasesDirty() {}, setStatus() {}, collectAliasRows() {},
        aliasSectionInfo: () => ({ container: 'rows', title: 'device name' }), createAliasRow: (section, real, label) => [real, label],
        addAliasRow: (container, real, label) => rows.push([real, label]),
    });
    if (name === 'setup.html') {
        const html = read(name);
        vm.runInContext(between(html, 'function splitAliasBulkLine(line)', '// Tables come with either name first')
            + between(html, 'function realNameFirst(rows, known)', 'function uploadAliases(input)'), context);
        return (section, text) => { area.value = text; context.importAliasBulk(section); return rows.map(row => [...row]); };
    }
    vm.runInContext(between(read(name), 'function realNameFirst(rows, known)', 'function publishLldpAliasUpdate()'), context);
    return (section, text) => {
        area.value = text;
        context.importAliasRows(section === 'devices' ? 'deviceAliasRows' : 'portAliasRows', 'bulk');
        return rows.map(row => [...row]);
    };
}

for (const name of ['setup.html', 'lldp.html']) {
    test(name + ' puts the names NFA knows on the left', () => {
        const paste = page(name);
        const devices = [['dc1-leaf-01', 'L1'], ['dc1-leaf-02', 'L2'], ['new-leaf-3', 'L3']];
        assert.deepEqual(paste('devices', devices.map(row => row.join('\t')).join('\n')), devices);
        assert.deepEqual(paste('devices', devices.map(row => [row[1], row[0]].join('\t')).join('\n')), devices);
        assert.deepEqual(paste('interfaces', 'M1\tenP22p3s0f0np0\nP1\tswp1'), [['enP22p3s0f0np0', 'M1'], ['swp1', 'P1']]);
        assert.deepEqual(paste('interfaces', 'swp1,P1\nswp2,P2'), [['swp1', 'P1'], ['swp2', 'P2']]);
    });
}

test('each page keeps its order for names that NFA does not know', () => {
    assert.deepEqual(page('setup.html')('devices', 'a\tb\nc\td'), [['a', 'b'], ['c', 'd']]);
    assert.deepEqual(page('lldp.html')('devices', 'a\tb\nc\td'), [['b', 'a'], ['d', 'c']]);
    // As many known on the one side as on the other: a renamed fabric
    assert.deepEqual(page('setup.html')('devices', 'dc1-leaf-01\tgpu-7'), [['dc1-leaf-01', 'gpu-7']]);
});

test('both editors take the known names from the answer with the aliases', () => {
    assert.match(read('setup.html'), /aliasesKnown = d\.known \|\| \{\};/);
    assert.match(read('lldp.html'), /aliasKnown = data\.known \|\| \{\};/);
});
