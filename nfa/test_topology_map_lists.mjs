// map-lists.js: the sheet with the wiring problems and the changes. The real
// script runs with the real rules (map-tools.js) on a page of plain objects.
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const require = createRequire(import.meta.url);
const L = require('../html/topology/v2-layout.js'), T = require('../html/topology/map-tools.js');
const source = readFileSync(new URL('../html/topology/map-lists.js', import.meta.url), 'utf8');

// As much of a document as the sheet uses. A text node is a plain string.
function browser() {
    const page = { active: null, saved: [], links: [] };
    class Element {
        constructor(tag) { Object.assign(this, { tag, kids: [], attributes: {}, events: {}, parent: null, scrollTop: 0, offsetHeight: 200, value: '', hidden: false, disabled: false }); }
        get classes() { return (this.attributes.class || '').split(' ').filter(Boolean); }
        get classList() {
            const put = (names) => { this.attributes.class = names.join(' '); };
            return { add: name => put([...new Set([...this.classes, name])]), remove: name => put(this.classes.filter(c => c !== name)),
                toggle: (name, on) => put(on ? [...new Set([...this.classes, name])] : this.classes.filter(c => c !== name)) };
        }
        setAttribute(name, value) { this.attributes[name] = String(value); }
        addEventListener(name, run) { (this.events[name] ||= []).push(run); }
        append(...nodes) { nodes.forEach(node => { if (node instanceof Element) node.parent = this; this.kids.push(node); }); }
        appendChild(node) { this.append(node); return node; }
        remove() { this.parent.kids = this.parent.kids.filter(kid => kid !== this); this.parent = null; }
        get textContent() { return this.kids.map(kid => (kid instanceof Element ? kid.textContent : kid)).join(''); }
        set textContent(text) {
            // What leaves the page cannot keep the keyboard.
            if (page.active && page.active !== this && this.contains(page.active)) page.active = null;
            this.kids = text === '' ? [] : [String(text)];
            // Nothing is left to be scrolled down in.
            this.scrollTop = 0;
        }
        contains(node) { for (let at = node; at; at = at.parent) if (at === this) return true; return false; }
        closest(tag) { for (let at = this; at; at = at.parent) if (at.tag === tag) return at; return null; }
        all(tag) { return this.kids.filter(kid => kid instanceof Element).flatMap(kid => (kid.tag === tag ? [kid] : []).concat(kid.all(tag))); }
        querySelectorAll(selector) { return selector === 'tbody tr' ? this.all('tbody').flatMap(body => body.all('tr')) : this.all(selector); }
        querySelector(selector) { return this.all(selector)[0] || null; }
        get children() { return this.kids.filter(kid => kid instanceof Element); }
        focus() { page.active = this; }
        fire(name, more = {}) {
            const event = { target: this, stopped: false, prevented: false, stopPropagation() { this.stopped = true; }, preventDefault() { this.prevented = true; }, ...more };
            for (let at = this; at && !event.stopped; at = at.parent) (at.events[name] || []).forEach(run => run(event));
            return event;
        }
        click() { if (this.attributes.download) page.links.push(this.attributes); return this.fire('click'); }
    }
    const document = { head: new Element('head'), body: new Element('body'), createElement: tag => new Element(tag),
        getElementById: id => document.head.kids.find(node => node.attributes.id === id) || null, get activeElement() { return page.active; } };
    const self = { TopologyMapTools: T };
    vm.runInNewContext(source, { self, document, Number, setTimeout: () => 0,
        nfaCSV: (csv) => { page.saved.push(csv); }, URL: { createObjectURL: () => 'blob:1', revokeObjectURL() {} } });
    return Object.assign(page, { Element, document, lists: self.TopologyMapLists });
}

const MADE = 1766000000;
const node = (id, name, icon = 'switch', more = {}) => ({ id, name, icon, layerSortPreference: icon === 'server' ? 9 : 5, primaryIP: 'N/A', ...more });
const cable = (a, aPort, b, bPort, state = 'no') => ({ srcDevice: a, srcIfName: aPort, tgtDevice: b, tgtIfName: bPort, is_missing: state, srcPortStatus: 'UP', tgtPortStatus: 'UP' });
const graph = (nodes, links, changes, made = MADE) => {
    const id = new Map(nodes.map(n => [n.name, n.id]));
    return { nodes, links: links.map((l, i) => ({ id: i, source: id.get(l.srcDevice), target: id.get(l.tgtDevice), ...l })), generatedEpoch: made, ...(changes ? { changes } : {}) };
};
const fabric = (extra = [], changes) => graph([node(0, 'leaf-01'), node(1, 'leaf-02'), node(2, 'spine-01'), node(3, 'gpu-01', 'server')], [
    cable('leaf-01', 'swp1', 'spine-01', 'swp1'), cable('leaf-02', 'swp1', 'spine-01', 'swp2', 'yes'),
    cable('gpu-01', 'eth1', 'leaf-01', 'swp9', 'fail'), cable('gpu-01', 'eth2', 'leaf-02', 'swp9', 'no_lldp'), ...extra], changes);

function open(data, more = {}) {
    const page = browser(), stage = new page.Element('div'), seen = { data, picked: [], kinds: [] };
    const lists = page.lists.create({ stage, model: () => seen.data && L.buildModel(seen.data), data: () => seen.data,
        place: name => ({ 'leaf-02': { rack: 'C04', unit: '12' }, 'spine-01': { rack: 'C01', unit: 'U40' } })[name],
        pick: row => seen.picked.push([row.a.device, row.b && row.b.device]), changed: kind => seen.kinds.push(kind), ...more });
    const sheet = lists.element, part = kind => sheet.all(kind);
    return Object.assign(seen, { page, stage, lists, sheet, part, rows: () => sheet.querySelectorAll('tbody tr'),
        cells: () => sheet.querySelectorAll('tbody tr').map(tr => tr.all('td').map(td => td.textContent)),
        chips: () => part('button').filter(b => b.classes.includes('chip')), chip: text => part('button').find(b => b.classes.includes('chip') && b.textContent.startsWith(text)),
        save: () => part('button').find(b => b.textContent.startsWith('CSV')), none: () => sheet.all('div').filter(d => d.classes.includes('none')).map(d => d.textContent).join(''),
        sub: () => sheet.all('span').find(s => s.classes.includes('sub')).textContent });
}

test('the problem list names both ends with their place, the switch first, and a click shows the cable', () => {
    const view = open(fabric());
    assert.equal(view.lists.kind, '');
    assert.equal(view.lists.covered, 0);
    view.lists.toggle('problems');
    assert.deepEqual(view.cells(), [
        ['Missing', 'leaf-02 : swp1', 'C04 · U12', 'UP', 'spine-01 : swp2', 'C01 · U40', 'UP', '', ''],
        ['Unexpected', 'leaf-01 : swp9', '', 'UP', 'gpu-01 : eth1', '', 'UP', '', ''],
    ]);
    // The silence of a server is in no chip either.
    assert.deepEqual(view.chips().map(c => c.textContent), ['Missing 1', 'Unexpected 1']);
    assert.ok(view.lists.covered > 0);
    view.rows()[0].all('button')[0].click();
    assert.deepEqual(view.picked, [['leaf-02', 'spine-01']]);
    assert.deepEqual(view.rows().map(tr => tr.classes.includes('at')), [true, false]);
    view.lists.toggle('problems');
    assert.deepEqual(view.kinds, ['problems', '']);
});

test('what LLDP hears and the map does not draw is a list of its own, and no problem', () => {
    const data = { ...fabric(), notOnMap: ['leaf-02\tswp30\tvisitor one\tGi1/0/7', 'leaf-01\tswp31\t<b>x\t'] };
    const view = open(data);
    view.lists.open('problems');
    assert.equal(view.cells().length, 2);
    assert.deepEqual(view.chips().map(c => c.textContent), ['Missing 1', 'Unexpected 1', 'Not on this map 2']);
    view.chip('Not on this map').click();
    assert.equal(view.part('h2')[0].textContent, 'Not on this map');
    const note = 'Neither the plan nor devices.yaml has this name';
    assert.deepEqual(view.cells(), [['Not on this map', 'leaf-02 : swp30', 'C04 · U12', '', 'visitor one : Gi1/0/7', '', '', '', note],
        ['Not on this map', 'leaf-01 : swp31', '', '', '<b>x', '', '', '', note]]);
    // The switch is shown: the other end is not on the map
    view.rows()[0].all('button')[0].click();
    assert.deepEqual(view.picked, [['leaf-02', null]]);
    view.save().click();
    assert.match(view.page.links[0].download, /^nfa-not-on-this-map-/);
    assert.match(view.page.saved[0], /"Not on this map","leaf-02","swp30","C04","12","","visitor one","Gi1\/0\/7"/);
    // The stranger is unplugged while the list is open: back to the problems
    view.data = fabric();
    view.lists.refresh();
    assert.deepEqual([view.part('h2')[0].textContent, view.cells().length, view.chips().length], ['Wiring problems', 2, 2]);
});

test('a name from the network is written as text, on the page and in the file', () => {
    const view = open(graph([node(0, 'leaf-01'), node(1, '<img src=x onerror=alert(1)>', 'unknown'), node(2, '=HYPERLINK("x")', 'unknown')], [
        cable('leaf-01', 'swp1', '<img src=x onerror=alert(1)>', 'eth0', 'fail'), cable('leaf-01', 'swp2', '=HYPERLINK("x")', 'eth0', 'fail')]));
    view.lists.open('problems');
    assert.deepEqual(view.cells().map(cells => cells[4]), ['<img src=x onerror=alert(1)> : eth0', '=HYPERLINK("x") : eth0']);
    assert.equal(view.sheet.all('img').length, 0);
    assert.doesNotMatch(source, /innerHTML|insertAdjacentHTML|outerHTML/);
    view.save().click();
    assert.match(view.page.saved[0], /"'=HYPERLINK\(""x""\)"/);
});

test('a chip and the filter narrow the list, and the file holds what is listed', () => {
    const view = open(fabric());
    view.lists.open('problems');
    view.chip('Unexpected').focus();
    view.chip('Unexpected').click();
    assert.deepEqual(view.cells().map(cells => cells[0]), ['Unexpected']);
    // The chip that was pressed is drawn anew and still has the keyboard.
    assert.equal(view.page.active, view.chip('Unexpected'));
    assert.equal(view.chip('Unexpected').attributes['aria-pressed'], 'true');
    view.save().click();
    const lines = view.page.saved[0].trim().split('\r\n');
    assert.equal(lines.length, 2);
    assert.match(lines[0], /^"Problem","Device A","Port A","Rack A","Unit A"/);
    assert.match(lines[1], /^"Unexpected","leaf-01","swp9"/);
    assert.match(view.page.links[0].download, /^nfa-wiring-problems-\d{4}-\d{2}-\d{2}_\d{2}-\d{2}\.csv$/);
    view.chip('Unexpected').click();
    const filter = view.part('input')[0];
    filter.value = ' C04 ';
    filter.fire('input');
    assert.deepEqual(view.cells().map(cells => cells[1]), ['leaf-02 : swp1']);
    filter.value = 'nothing-like-it';
    filter.fire('input');
    assert.equal(view.none(), 'Nothing in the list matches the filter.');
    assert.equal(view.save().disabled, true);
});

test('a new scan redraws the open list where the reader is', () => {
    const view = open(fabric());
    view.lists.open('problems');
    const body = view.sheet.all('div').find(d => d.classes.includes('body'));
    body.scrollTop = 40;
    view.rows()[1].all('button')[0].focus();
    view.data = fabric([cable('leaf-01', 'swp5', 'spine-01', 'swp5', 'yes')]);
    view.lists.refresh();
    assert.equal(view.rows().length, 3);
    assert.equal(body.scrollTop, 40);
    assert.equal(view.page.active, view.rows()[2].all('button')[0]);
    // What is typed into the filter stays too.
    const filter = view.part('input')[0];
    filter.value = 'leaf-02';
    filter.focus();
    filter.fire('input');
    view.lists.refresh();
    assert.equal(view.page.active, filter);
    assert.deepEqual(view.cells().map(cells => cells[1]), ['leaf-02 : swp1']);
});

test('the changes of the last scan come first, the longer times on request', () => {
    const event = (at, a, aPort, from, to) => ({ at, a, aPort, b: 'spine-01', bPort: 'swp1', from, to });
    const view = open(fabric([], { since: MADE - 3 * 86400, previous: MADE - 600, events: [
        event(MADE, 'leaf-02', 'swp1', 'ok', 'missing'), event(MADE - 7200, 'leaf-01', 'swp1', 'missing', 'ok'), event(MADE - 2 * 86400, 'leaf-01', 'swp3', '', 'ok')] }));
    view.lists.open('changes');
    assert.deepEqual(view.cells().map(cells => cells.slice(0, 2)), [['Went missing', 'leaf-02 : swp1']]);
    const period = view.part('select')[0];
    assert.equal(period.hidden, false);
    period.value = '86400';
    period.fire('change');
    assert.deepEqual(view.cells().map(cells => cells.slice(0, 2)), [['Went missing', 'leaf-02 : swp1'], ['Returned', 'leaf-01 : swp1']]);
    assert.equal(view.sub(), '');
    period.value = '604800';
    period.fire('change');
    assert.equal(view.rows().length, 3);
    // The record is younger than the week that is asked for.
    assert.equal(view.sub(), 'recorded since ' + T.clock(MADE - 3 * 86400));
    view.lists.open('problems');
    assert.equal(period.hidden, true);
});

test('an empty list says why it is empty', () => {
    const healthy = graph([node(0, 'leaf-01'), node(1, 'spine-01')], [cable('leaf-01', 'swp1', 'spine-01', 'swp1')]);
    const view = open(healthy);
    view.lists.open('problems');
    assert.equal(view.none(), 'No wiring problem in this scan.');
    view.lists.open('changes');
    assert.match(view.none(), /does not say yet what changed/);
    view.data = { ...healthy, changes: { since: MADE, previous: 0, events: [] } };
    view.lists.refresh();
    assert.match(view.none(), /starts with the scan of/);
    view.data = { ...healthy, changes: { since: MADE - 900, previous: MADE - 900, events: [] } };
    view.lists.refresh();
    assert.match(view.none(), /same cabling as the one before it/);
    view.data = null;
    view.lists.refresh();
    assert.equal(view.none(), 'The topology is not loaded yet.');
});

test('a very long list is drawn in part and saved whole', () => {
    const many = Array.from({ length: 450 }, (_, i) => cable('leaf-01', 'swp' + (100 + i), 'spine-01', 'swp' + (100 + i), 'yes'));
    const view = open(fabric(many));
    view.lists.open('problems');
    assert.equal(view.rows().length, 300);
    assert.equal(view.sub(), 'first 300 of 452, all in the CSV');
    view.save().click();
    assert.equal(view.page.saved[0].trim().split('\r\n').length, 453);
});

test('Escape closes the list, and what is typed in it is no shortcut of the page', () => {
    const view = open(fabric()), page = [];
    view.stage.addEventListener('keydown', event => page.push(event.key));
    view.stage.addEventListener('wheel', () => page.push('wheel'));
    view.lists.open('changes');
    const filter = view.part('input')[0];
    filter.fire('keydown', { key: 'n' });
    filter.fire('wheel');
    assert.equal(view.lists.kind, 'changes');
    assert.equal(filter.fire('keydown', { key: 'Escape' }).prevented, true);
    assert.equal(view.lists.kind, '');
    assert.deepEqual(page, []);
    assert.equal(view.sheet.classes.includes('open'), false);
});
