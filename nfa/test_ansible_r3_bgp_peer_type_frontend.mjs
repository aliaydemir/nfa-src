import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

// Edit BGP Profile dialog of the VRF page: the Type box of a peer group shows
// the peer_type the file has. roles/nvue_yaml renders the value as remote-as,
// so a remote AS number is a value like external and internal, and a group
// without the key renders no remote-as. A box that offers External and
// Internal alone shows External for both, and an untouched save posts it.

const page = fs.readFileSync(new URL('../html/vrf-report.html', import.meta.url), 'utf8');
const script = page.match(/<script>([\s\S]*?)<\/script>/)[1];

const unescape = text => text.replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'").replace(/&amp;/g, '&');

// One control of a peer group entry, read from its markup as a browser does:
// a select without a selected option shows and submits its first option
function control(html, cls) {
    const tag = new RegExp(`<(input|select|textarea)\\b([^>]*class="${cls}"[^>]*)>`).exec(html);
    const [whole, kind, attrs] = tag;
    const rest = html.slice(tag.index + whole.length);
    if (kind === 'input' && /type="checkbox"/.test(attrs)) return { checked: /\schecked(\s|$)/.test(attrs) };
    if (kind === 'input') return { value: unescape((/value="([^"]*)"/.exec(attrs) || [, ''])[1]) };
    if (kind === 'textarea') return { value: unescape(rest.slice(0, rest.indexOf('</textarea>'))) };
    const options = [...rest.slice(0, rest.indexOf('</select>')).matchAll(/<option value="([^"]*)"([^>]*)>([^<]*)<\/option>/g)]
        .map(match => ({ value: unescape(match[1]), selected: /\bselected\b/.test(match[2]), text: unescape(match[3]) }));
    const shown = options.filter(option => option.selected).pop() || options[0];
    return { value: shown.value, text: shown.text, options: options.map(option => option.value) };
}

class Element {
    constructor() {
        this.value = ''; this.checked = false; this.textContent = ''; this.innerHTML = '';
        this.style = {}; this.children = []; this.classList = { add() {}, remove() {} };
    }
    appendChild(child) { this.children.push(child); }
    reset() {}
    querySelectorAll() { return this.children; }
    querySelector(selector) { return control(this.innerHTML, selector.slice(1)); }
}

function load() {
    const elements = new Map(), posts = [];
    const element = id => {
        if (!elements.has(id)) elements.set(id, new Element());
        return elements.get(id);
    };
    const context = vm.createContext({
        document: { getElementById: element, createElement: () => new Element(), addEventListener() {}, querySelector: () => null },
        fetch: async (url, request) => {
            posts.push({ url, body: JSON.parse(request.body) });
            return { json: async () => ({ success: true }) };
        },
        alert() {},
    });
    vm.runInContext(script, context);
    vm.runInContext('loadData = () => {};', context);
    return { context, element, posts };
}

// Opens the dialog on profile P; pick may choose another Type before Save
async function openAndSave(peerGroups, pick = {}) {
    const { context, element, posts } = load();
    vm.runInContext(`bgpProfiles = ${JSON.stringify({ P: { peer_groups: peerGroups } })};`, context);
    context.openEditBgpProfileModal('P');
    const types = {};
    for (const entry of element('edit-bgp-peer-groups-container').children) {
        const name = entry.querySelector('.pg-name').value;
        types[name] = entry.querySelector('.pg-type');
        if (name in pick) {
            const read = entry.querySelector.bind(entry);
            entry.querySelector = selector => selector === '.pg-type' ? { value: pick[name] } : read(selector);
        }
    }
    await context.saveBgpProfile();
    assert.equal(posts.length, 1);
    assert.match(posts[0].url, /action=update-bgp-profile/);
    return { types, groups: posts[0].body.peer_groups };
}

test('a remote AS number is shown and an untouched save posts it back', async () => {
    const { types, groups } = await openAndSave({ FW: { peer_type: 4200100200 }, TXT: { peer_type: '65010' } });
    assert.equal(types.FW.value, '4200100200');
    assert.equal(types.FW.text, '4200100200');
    assert.deepEqual(types.FW.options, ['4200100200', 'external', 'internal']);
    assert.equal(groups.FW.peer_type, '4200100200');
    assert.equal(groups.TXT.peer_type, '65010');
});

test('a group without peer_type shows no type and an untouched save sends none', async () => {
    const { types, groups } = await openAndSave({ NONE: { description: 'x' }, NULL: { peer_type: null }, EMPTY: { peer_type: '' } });
    for (const name of ['NONE', 'NULL', 'EMPTY']) {
        assert.equal(types[name].value, '', name);
        assert.equal(types[name].text, '(not set)', name);
        assert.deepEqual(types[name].options, ['', 'external', 'internal'], name);
        assert.equal('peer_type' in groups[name], false, name);
        // the other fields of the group are still sent
        assert.equal(groups[name].enable_bfd, false, name);
        assert.equal(groups[name].enable_evpn, false, name);
    }
});

test('external and internal open with the two options only', async () => {
    const { types, groups } = await openAndSave({ E: { peer_type: 'external' }, I: { peer_type: 'internal' } });
    assert.deepEqual(types.E, { value: 'external', text: 'External', options: ['external', 'internal'] });
    assert.deepEqual(types.I, { value: 'internal', text: 'Internal', options: ['external', 'internal'] });
    assert.equal(groups.E.peer_type, 'external');
    assert.equal(groups.I.peer_type, 'internal');
});

test('a type that is picked in the dialog is posted', async () => {
    const { groups } = await openAndSave({ FW: { peer_type: 4200100200 }, NONE: {} }, { FW: 'external', NONE: 'internal' });
    assert.equal(groups.FW.peer_type, 'external');
    assert.equal(groups.NONE.peer_type, 'internal');
});

test('the stored value is escaped in the option', async () => {
    const { types } = await openAndSave({ X: { peer_type: '"><b>1' } });
    assert.equal(types.X.value, '"><b>1');
    assert.deepEqual(types.X.options, ['"><b>1', 'external', 'internal']);
});

test('a new peer group and the Create dialog offer External and Internal only', async () => {
    const { context, element } = load();
    context.addPeerGroupEntry('edit-bgp-peer-groups-container');
    const added = element('edit-bgp-peer-groups-container').children[0];
    assert.deepEqual(added.querySelector('.pg-type'), { value: 'external', text: 'External', options: ['external', 'internal'] });
    context.openCreateBgpProfileModal();
    const created = control(element('bgp-peer-groups-container').innerHTML, 'pg-type');
    assert.deepEqual(created, { value: 'external', text: 'External', options: ['external', 'internal'] });
});
