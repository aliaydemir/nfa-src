import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

// Fabric Config page, Edit Bond, run from the page's own script in a node vm.
// bonding_ports.j2 renders lacp-bypass for every value of lacp_bypass that
// Jinja takes as true. The Bonds table showed "Yes" for such a value while the
// dialog ticked the box only for the boolean true, so a dialog saved untouched
// posted lacp_bypass: false and the backend deleted the key.

const page = fs.readFileSync(new URL('../html/fabric-config.html', import.meta.url), 'utf8');
const script = page.match(/<script>([\s\S]*?)<\/script>/)[1];
const PAGE_IDS = new Set([...page.matchAll(/<[a-z0-9]+\b[^>]*\bid="([^"]+)"/g)].map(m => m[1]));

class Element {
    constructor() {
        this.style = {}; this.dataset = {}; this.textContent = ''; this.innerHTML = ''; this.value = '';
        this.on = false; this.disabled = false; this.className = '';
        this.classList = { add() {}, remove() {}, contains: () => false };
    }
    get checked() { return this.on; }
    set checked(state) { this.on = Boolean(state); }
    addEventListener() {}
}

function open() {
    const elements = new Map(), posts = [];
    const element = id => {
        assert.ok(PAGE_IDS.has(id), `the page has no element #${id}`);
        if (!elements.has(id)) elements.set(id, new Element());
        return elements.get(id);
    };
    const context = vm.createContext({
        console: { error() {}, log() {} }, URLSearchParams,
        NFAAuth: { check: async () => false },
        document: { getElementById: element, addEventListener() {} },
        fetch: async (url, options = {}) => {
            if (new URL(url, 'http://nfa.test').searchParams.get('action') === 'update-interface') posts.push(JSON.parse(options.body));
            return { json: async () => ({ success: true }) };
        },
    });
    vm.runInContext(script, context);
    const run = code => vm.runInContext(code, context);
    run('selectDevice = async () => true; selectedDevice = "fw1";');
    return { element, posts, run };
}

// What get-device (PyYAML) returns for the value, and what the role does with it
const CASES = [
    [true, true], [1, true], ['yes', true], ['true', true], ['{{ fw_lacp_bypass }}', true], ['false', true],
    [false, false], [0, false], ['', false], [null, false], [undefined, false], [[], false], [{}, false],
];

for (const [stored, bypass] of CASES) {
    test(`lacp_bypass ${JSON.stringify(stored)}: the dialog opens ${bypass ? 'ticked' : 'unticked'} and an untouched save posts ${bypass}`, async () => {
        const p = open();
        const bond = { description: 'up', bond_members: ['swp1', 'swp2'], sw_port_profile: '' };
        if (stored !== undefined) bond.lacp_bypass = stored;
        p.run(`openBondEditModal("bond_uplink", "", "up", ${JSON.stringify(encodeURIComponent(JSON.stringify(bond)))})`);
        assert.equal(p.element('interface-edit-lacp-bypass').checked, bypass);
        await p.run('saveInterfaceEdit()');
        assert.equal(p.posts.length, 1);
        assert.equal(p.posts[0].lacp_bypass, bypass);
    });
}

test('the Bonds table and the dialog read the flag with the same function', () => {
    assert.match(script, /const lacpBypass = bondLacpBypass\(cfg\);/);
    assert.match(script, /getElementById\('interface-edit-lacp-bypass'\)\.checked = bondLacpBypass\(config\);/);
});
