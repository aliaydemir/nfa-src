// row-window.js: a very large table draws only a window of its rows.
//
// Re-ordering a table of about 51,000 port rows took four to six seconds in
// a browser, nearly all of it the layout of the rows; with the rows beyond
// the first 2,000 not drawn it took a fifth of a second. The module keeps
// every row in the page and hides the ones beyond the window with a class of
// its own, so search, filters, sorting and CSV export go on seeing all rows.
//
// The real html/css/row-window.js runs here in node:vm on a small stand-in
// for the DOM: rows with a class list, the three ways a filter hides a row,
// and a MutationObserver whose callback the tests call themselves.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const SOURCE = fs.readFileSync(new URL('../html/css/row-window.js', import.meta.url), 'utf8');

function classList(names) {
    const set = new Set(String(names || '').split(/\s+/).filter(Boolean));
    return {
        contains: name => set.has(name),
        add: name => { set.add(name); },
        remove: name => { set.delete(name); },
        toggle(name, force) {
            const on = force === undefined ? !set.has(name) : Boolean(force);
            if (on) set.add(name); else set.delete(name);
            return on;
        },
        toString: () => [...set].join(' '),
    };
}

// A table row: a filter hides it by the hidden attribute, by display:none in
// its own style, or by the tf-hidden class.
function row(className, name) {
    const classes = classList(className);
    return {
        name, classList: classes, hidden: false, style: { display: '' },
        get className() { return classes.toString(); },
        hasAttribute(attribute) { return attribute === 'style' && this.style.display !== ''; },
    };
}

function element(tag) {
    const listeners = {};
    return {
        tag, children: [], dataset: {}, hidden: false, className: '', id: '', type: '', ownText: '',
        set textContent(value) { this.ownText = String(value); this.children = []; },
        get textContent() { return this.ownText + this.children.map(child => child.textContent).join(''); },
        appendChild(child) { this.children.push(child); return child; },
        addEventListener(type, listener) { listeners[type] = listener; },
        click() { listeners.click(); },
    };
}

// Loads the module into a page that holds `tables`, each {rowClass, rows}.
function page(tables, { readyState = 'complete' } = {}) {
    const observers = [];
    const head = [];
    const listeners = {};
    const built = tables.map(({ rowClass, rows }) => {
        const table = {
            tBodies: [{ rows }],
            getAttribute: name => (name === 'data-row-window' ? rowClass : null),
            insertAdjacentElement(position, bar) { table.position = position; table.bar = bar; },
        };
        return table;
    });
    class MutationObserver {
        constructor(callback) { this.callback = callback; this.taken = 0; observers.push(this); }
        observe(target, options) { this.target = target; this.options = options; }
        takeRecords() { this.taken += 1; return []; }
    }
    const window = {};
    const document = {
        readyState,
        getElementById: id => head.find(node => node.id === id) || null,
        createElement: element,
        head: { appendChild: node => { head.push(node); } },
        // Every table here carries the attribute, one of them without a value.
        querySelectorAll: selector => (selector === 'table[data-row-window]' ? built : []),
        addEventListener(type, listener) { listeners[type] = listener; },
    };
    vm.runInContext(SOURCE, vm.createContext({ window, document, MutationObserver }));
    return { tables: built, observers, head, listeners, api: window.RowWindow };
}

const ports = count => Array.from({ length: count }, (_, index) => row('port-row', 'p' + index));
const drawn = rows => rows.filter(item => !item.classList.contains('rw-hidden')).map(item => item.name);
const buttons = bar => bar.children.filter(child => child.tag === 'button');
const labels = bar => buttons(bar).map(item => item.textContent);

test('a table within the window is left as it is and shows no bar', () => {
    const rows = ports(2000);
    const { tables } = page([{ rowClass: 'port-row', rows }]);
    assert.equal(drawn(rows).length, 2000);
    assert.equal(tables[0].bar.hidden, true);
    assert.equal(tables[0].position, 'afterend');
});

test('a larger table draws its first 2,000 rows and says so under the table', () => {
    const rows = ports(5000);
    const { tables, api } = page([{ rowClass: 'port-row', rows }]);
    assert.deepEqual(drawn(rows), rows.slice(0, 2000).map(item => item.name));
    assert.equal(api.PAGE_ROWS, 2000);
    assert.equal(api.isWindowed(rows[1999]), false);
    assert.equal(api.isWindowed(rows[2000]), true);
    const bar = tables[0].bar;
    assert.equal(bar.hidden, false);
    assert.equal(bar.className, 'rw-bar');
    assert.equal(bar.children[0].textContent, 'Showing the first 2,000 of 5,000 rows.');
    assert.deepEqual(labels(bar), ['Show next 2,000', 'Show all 5,000']);
    assert.equal(bar.children.at(-1).textContent, 'Search, filters, sorting and CSV cover every row.');
});

test('the bar shows the next rows, all of them, and the first 2,000 again', () => {
    const rows = ports(5000);
    const { tables } = page([{ rowClass: 'port-row', rows }]);
    const bar = tables[0].bar;

    buttons(bar)[0].click();
    assert.equal(drawn(rows).length, 4000);
    assert.equal(bar.children[0].textContent, 'Showing the first 4,000 of 5,000 rows.');
    // What is left is fewer than a page.
    assert.deepEqual(labels(bar), ['Show next 1,000', 'Show all 5,000']);

    buttons(bar)[0].click();
    assert.equal(drawn(rows).length, 5000);
    assert.equal(bar.children[0].textContent, 'Showing all 5,000 rows.');
    assert.deepEqual(labels(bar), ['Show the first 2,000 only']);

    buttons(bar)[0].click();
    assert.equal(drawn(rows).length, 2000);
    assert.deepEqual(labels(bar), ['Show next 2,000', 'Show all 5,000']);

    buttons(bar)[1].click();
    assert.equal(drawn(rows).length, 5000);
});

test('rows a filter hides are not counted, and what it leaves is drawn wherever it is', () => {
    const rows = ports(5000);
    const { tables, observers } = page([{ rowClass: 'port-row', rows }]);
    // A filter leaves eleven rows, all of them beyond the first 2,000; it
    // hides the others in the three ways the pages and table-filter.js do.
    rows.forEach((item, index) => {
        if (index >= 4000 && index <= 4010) return;
        if (index % 3 === 0) item.hidden = true;
        else if (index % 3 === 1) item.style.display = 'none';
        else item.classList.add('tf-hidden');
    });
    observers[0].callback([]);

    assert.equal(tables[0].bar.hidden, true);
    assert.deepEqual(drawn(rows.slice(4000, 4011)), rows.slice(4000, 4011).map(item => item.name));
    // A row the filter hides is not marked by the window as well.
    assert.equal(rows.filter(item => item.classList.contains('rw-hidden')).length, 0);

    // The filter is cleared: the window is back.
    rows.forEach(item => { item.hidden = false; item.style.display = ''; item.classList.remove('tf-hidden'); });
    observers[0].callback([]);
    assert.deepEqual(drawn(rows), rows.slice(0, 2000).map(item => item.name));
    assert.equal(tables[0].bar.children[0].textContent, 'Showing the first 2,000 of 5,000 rows.');
});

test('a filter that leaves more than a page is windowed over what it leaves', () => {
    const rows = ports(9000);
    const { tables, observers } = page([{ rowClass: 'port-row', rows }]);
    rows.forEach((item, index) => { item.hidden = index % 3 !== 0; });
    observers[0].callback([]);
    const passing = rows.filter(item => !item.hidden);
    assert.equal(passing.length, 3000);
    assert.deepEqual(drawn(passing), passing.slice(0, 2000).map(item => item.name));
    assert.equal(tables[0].bar.children[0].textContent, 'Showing the first 2,000 of 3,000 rows.');
    // The rows the filter hides are not marked by the window, wherever they are.
    assert.equal(rows.filter(item => item.hidden && item.classList.contains('rw-hidden')).length, 0);
});

// Each of the ways a row is hidden counts as a filter on its own: the eleven
// rows it leaves are at the far end of 7,000.
for (const [way, hide] of [
    ['the hidden attribute', item => { item.hidden = true; }],
    ['display:none in the style of the row', item => { item.style.display = 'none'; }],
    ['the tf-hidden class of table-filter.js', item => { item.classList.add('tf-hidden'); }],
    ['the nfa-lifecycle-hidden class of the Analysis Scope', item => { item.classList.add('nfa-lifecycle-hidden'); }],
]) {
    test(`a row hidden by ${way} does not take a place in the window`, () => {
        const rows = ports(7000);
        const { tables, observers } = page([{ rowClass: 'port-row', rows }]);
        rows.forEach((item, index) => { if (index < 6000 || index > 6010) hide(item); });
        observers[0].callback([]);
        assert.deepEqual(
            rows.slice(6000, 6011).map(item => item.classList.contains('rw-hidden')),
            Array(11).fill(false));
        assert.equal(tables[0].bar.hidden, true);
    });
}

test('the window follows the order the rows are in', () => {
    const rows = ports(5000);
    const { observers } = page([{ rowClass: 'port-row', rows }]);
    rows.reverse();                      // a sort moved the rows
    observers[0].callback([]);
    assert.deepEqual(drawn(rows), rows.slice(0, 2000).map(item => item.name));
    assert.equal(rows[0].name, 'p4999');
});

test('a detail row follows the port above it, and a placeholder row is never hidden', () => {
    const rows = ports(2500);
    const shownDetail = row('detail-row', 'detail of p10');
    const hiddenDetail = row('detail-row', 'detail of p2400');
    rows.splice(11, 0, shownDetail);                         // under p10
    rows.splice(rows.findIndex(item => item.name === 'p2400') + 1, 0, hiddenDetail);
    rows.push(row('empty-row', 'empty'));
    page([{ rowClass: 'port-row', rows }]);
    assert.equal(shownDetail.classList.contains('rw-hidden'), false);
    assert.equal(hiddenDetail.classList.contains('rw-hidden'), true);
    assert.equal(rows.at(-1).classList.contains('rw-hidden'), false);
    assert.equal(rows.filter(item => item.classList.contains('port-row')
        && !item.classList.contains('rw-hidden')).length, 2000);
});

test('it watches rows that arrive or move and what a filter does to a row, not its own marks', () => {
    const rows = ports(3000);
    const { observers, tables } = page([{ rowClass: 'port-row', rows }]);
    assert.equal(observers.length, 1);
    assert.equal(observers[0].target, tables[0]);
    // (The object comes from the other realm: compare it as data.)
    assert.deepEqual(JSON.parse(JSON.stringify(observers[0].options)), {
        childList: true, subtree: true,
        attributes: true, attributeFilter: ['style', 'class', 'hidden'],
    });
    // Each pass drops the records of the classes it set itself.
    const before = observers[0].taken;
    assert.ok(before >= 1);
    rows.push(...ports(10));
    observers[0].callback([]);
    assert.equal(observers[0].taken, before + 1);
});

test('rows are hidden by a class and a style rule, never by their own style', () => {
    const rows = ports(2100);
    const { head } = page([{ rowClass: 'port-row', rows }]);
    assert.equal(head.length, 1);
    assert.equal(head[0].id, 'rw-style');
    assert.match(head[0].textContent, /tr\.rw-hidden \{ display: none !important; \}/);
    assert.ok(rows.every(item => item.style.display === '' && item.hidden === false));
    assert.doesNotMatch(SOURCE, /\.style\.display\s*=[^=]/);
});

test('a table that does not ask for a window is left alone, and two tables keep their own', () => {
    const first = ports(2500);
    const second = ports(3000);
    const plain = ports(4000);
    const { tables, head } = page([
        { rowClass: 'port-row', rows: first },
        { rowClass: 'port-row', rows: second },
        { rowClass: '', rows: plain },
    ]);
    assert.equal(drawn(first).length, 2000);
    assert.equal(drawn(second).length, 2000);
    assert.equal(drawn(plain).length, 4000);
    assert.equal(tables[2].bar, undefined);
    assert.equal(head.length, 1);                 // one style for the page

    buttons(tables[0].bar)[1].click();            // "Show all" of the first table
    assert.equal(drawn(first).length, 2500);
    assert.equal(drawn(second).length, 2000);
});

test('the classes it takes for a filter are the ones the other scripts hide rows with', () => {
    const read = path => fs.readFileSync(new URL('../html/' + path, import.meta.url), 'utf8');
    assert.match(SOURCE, /var FILTER_CLASSES = \['tf-hidden', 'nfa-lifecycle-hidden'\];/);
    assert.match(read('css/table-filter.js'), /row\.classList\.toggle\('tf-hidden', hide\)/);
    assert.match(read('lifecycle-scope.js'), /var HIDDEN_CLASS = 'nfa-lifecycle-hidden';/);
});

test('a page that is still loading gets its windows when it has loaded', () => {
    const rows = ports(2500);
    const { listeners, tables } = page([{ rowClass: 'port-row', rows }], { readyState: 'loading' });
    assert.equal(drawn(rows).length, 2500);
    assert.equal(tables[0].bar, undefined);
    listeners.DOMContentLoaded();
    assert.equal(drawn(rows).length, 2000);
});
