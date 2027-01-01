import assert from 'node:assert/strict';
import { readdirSync, readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const source = readFileSync(new URL('../html/css/table-filter.js', import.meta.url), 'utf8');
const decode = text => text.replace(/&quot;/g, '"').replace(/&lt;/g, '<').replace(/&amp;/g, '&');

// Exercise the public DOM events without adding a browser dependency to Node tests.
function harness(cells, headerBottom = 30) {
    const listeners = () => ({
        events: new Map(),
        addEventListener(name, fn) { this.events.set(name, [...this.events.get(name) || [], fn]); },
        dispatch(name, fields = {}) { for (const fn of this.events.get(name) || []) fn({ preventDefault() {}, stopPropagation() {}, target:{}, ...fields }); }
    });
    const classes = () => {
        const names = new Set();
        return { add: value => names.add(value), contains: value => names.has(value),
            toggle(value, on) { if (on) names.add(value); else names.delete(value); } };
    };
    const tbody = { tagName:'TBODY', rows:[] };
    const rows = cells.map(cell => ({
        cells:[{ colSpan:1, textContent:cell.text ?? cell.value ?? '', dataset:{
            ...(cell.value === undefined ? {} : {filter:cell.value}),
            ...(cell.sort === undefined ? {} : {sort:cell.sort}),
            ...(cell.label === undefined ? {} : {filterLabel:cell.label})
        }, querySelector:selector => selector === 'nfa-time' && cell.time ? { textContent:cell.time } : null
        }], parentElement:tbody, className:'', classList:classes()
    }));
    tbody.rows = rows;
    const table = { id:'test-table', dataset:{}, tBodies:[tbody] };
    const th = { cellIndex:0, querySelector:() => button, classList:classes(), textContent:'Switch',
        getBoundingClientRect:() => ({ bottom:headerBottom, left:10 }) };
    const button = { classList:classes(), closest: selector => selector === '.tf-btn' ? button : selector === 'th' ? th : table };
    table.tHead = { rows:[{ cells:[th] }] };
    let popup;
    const document = { ...listeners(), readyState:'loading', querySelectorAll:() => [table],
        body:{ appendChild(node) { popup = node; } },
        createElement() {
            const search = { ...listeners(), value:'', focus() {} };
            const list = { ...listeners(), boxes:[],
                set innerHTML(value) {
                    this.html = value;
                    this.boxes = Array.from(value.matchAll(/<input type="checkbox" value="([^"]*)"( checked)?>/g), match =>
                        ({ value:decode(match[1]), checked:!!match[2] }));
                },
                get innerHTML() { return this.html; },
                querySelectorAll() { return this.boxes; }
            };
            const children = { '.tf-search':search, '.tf-list':list, '.tf-select-all':listeners(), '.tf-clear':listeners() };
            return { ...listeners(), style:{}, offsetWidth:240, offsetHeight:300, innerHTML:'', querySelector:selector => children[selector],
                contains:() => false, remove() { popup = null; } };
        }
    };
    const window = { innerHeight:800, innerWidth:1200 };
    vm.runInNewContext(source, { document, window, MutationObserver:class { observe() {} } });
    window.TableFilter.attach(table);
    const open = () => { document.dispatch('click', { target:button }); return popup; };
    return { rows, table, api:window.TableFilter, open,
        close:() => document.dispatch('keydown', { key:'Escape' }),
        key:(key, target = {}) => document.dispatch('keydown', { key, target }),
        press:textContent => document.dispatch('click', { target:{ closest:selector => selector === '.filter-info button' ? { textContent } : null } }),
        hidden:() => rows.map(row => window.TableFilter.isHidden(row)) };
}

test('legacy tables retain raw labels, natural ordering, blanks, and select-all behavior', () => {
    const h = harness([{value:'swp10'}, {value:'swp2'}, {text:''}, {value:'swp2'}, {sort:'7',text:'Seven'}]);
    const popup = h.open(), list = popup.querySelector('.tf-list');
    assert.deepEqual(list.boxes.map(box => box.value), ['', '7', 'swp2', 'swp10']);
    assert.match(list.innerHTML, /\(Blanks\)/);
    popup.querySelector('.tf-clear').dispatch('click');
    assert.deepEqual(h.hidden(), [true,true,true,true,true]);
    popup.querySelector('.tf-select-all').dispatch('click');
    assert.deepEqual(h.hidden(), [false,false,false,false,false]);
});

test('the filters of some columns can be cleared alone', () => {
    const h = harness([{value:'leaf-1'}, {value:'leaf-2'}]);
    const list = h.open().querySelector('.tf-list');
    list.boxes[0].checked = false;
    list.dispatch('change');
    assert.deepEqual(h.hidden(), [true, false]);
    h.api.clearAll(h.table, [3, 4]);
    assert.deepEqual(h.hidden(), [true, false]);
    h.api.clearAll(h.table, [0]);
    assert.deepEqual(h.hidden(), [false, false]);
});

test('"Show All" of a page takes back the filter of a column as well', () => {
    const h = harness([{value:'leaf-1'}, {value:'leaf-2'}]);
    const list = h.open().querySelector('.tf-list');
    list.boxes[0].checked = false;
    list.dispatch('change');
    h.press('Clear card filter');                       // PFC/ECN says what it takes back
    assert.deepEqual(h.hidden(), [true, false]);
    h.press('\n  Show All ');
    assert.deepEqual(h.hidden(), [false, false]);
});

test('select all with a search selects what the search finds', () => {
    // 400 of 500 are found, the list shows the first 300 of them
    const h = harness(Array.from({length:500}, (_, i) => ({value:`leaf-${i + 1}`, label: i < 400 ? `ROW ${i + 1}` : undefined})));
    const popup = h.open(), list = popup.querySelector('.tf-list'), search = popup.querySelector('.tf-search');
    const all = popup.querySelector('.tf-select-all'), shown = () => h.hidden().filter(hidden => !hidden).length;
    for (const first of ['', '.tf-clear']) {
        if (first) popup.querySelector(first).dispatch('click');
        search.value = 'row'; search.dispatch('input');
        assert.equal(list.boxes.length, 300);
        all.dispatch('click');
        assert.equal(shown(), 400);
        assert.ok(list.boxes.every(box => box.checked));
    }
    search.value = 'leaf-12'; search.dispatch('input'); all.dispatch('click');
    assert.equal(shown(), 11);           // 12 and 120 to 129, nothing that was ticked before
    list.boxes[0].checked = false; list.dispatch('change');
    assert.equal(shown(), 10);
    // Nothing found: nothing to select, and the rows stay
    search.value = 'spine'; search.dispatch('input'); all.dispatch('click');
    assert.equal(shown(), 10);
    search.value = ''; search.dispatch('input'); all.dispatch('click');
    assert.equal(shown(), 500);
});

test('the whole window of a filter is on the screen, wherever its column is', () => {
    const top = headerBottom => harness([{value:'swp1'}], headerBottom).open().style.top;
    assert.deepEqual([30, 470, 760].map(top), ['32px', '472px', '492px']);       // the screen is 800 high, the window 300
});

test('a time is listed as its cell shows it, not as the number it sorts by', () => {
    // One row has the label of the server beside it, as reports once wrote it.
    const h = harness([
        {sort:'1796757601.2',time:'22:20:01',text:'22:20:01 / 9m 58s'},
        {sort:'1796757003.4',time:'22:10:03',text:'22:10:03 / 5m 0s'},
        {sort:'1796757003.9',time:'22:10:03',text:'22:10:03 / 9m 59s',value:'19:10:03'},
        {sort:'0',value:'never',text:'never'}
    ]);
    const list = h.open().querySelector('.tf-list');
    assert.deepEqual(list.boxes.map(box => box.value), ['22:10:03', '22:20:01', 'never']);
    list.boxes[0].checked = false; list.dispatch('change');
    assert.deepEqual(h.hidden(), [false,true,true,false]);
});

test('alias labels sort and search visibly while checkbox values retain canonical identities', () => {
    const h = harness([{value:'switch-a',label:'RACK 10'}, {value:'switch-z',label:'RACK 2'}]);
    const popup = h.open(), list = popup.querySelector('.tf-list'), search = popup.querySelector('.tf-search');
    assert.deepEqual(list.boxes.map(box => box.value), ['switch-z','switch-a']);
    assert.match(list.innerHTML, /RACK 2/);
    search.value = 'rack 10'; search.dispatch('input');
    assert.deepEqual(list.boxes.map(box => box.value), ['switch-a']);
    search.value = 'SWITCH-Z'; search.dispatch('input');
    assert.deepEqual(list.boxes.map(box => box.value), ['switch-z']);
});

test('column choices respect Analysis Scope while keeping locally filtered and offscreen values', () => {
    const h = harness([
        {value:'leaf-a', label:'RACK 1'}, {value:'leaf-b', label:'RACK 1'}, {value:'leaf-c'}
    ]);
    h.rows[0].classList.add('nfa-lifecycle-hidden');
    h.rows[1].classList.add('rw-hidden');
    const popup = h.open(), list = popup.querySelector('.tf-list');
    assert.deepEqual(list.boxes.map(box => box.value), ['leaf-c', 'leaf-b']);
    assert.doesNotMatch(list.innerHTML, /leaf-a|RACK 1 \(/);
    popup.querySelector('.tf-clear').dispatch('click');
    h.close();
    assert.deepEqual(h.open().querySelector('.tf-list').boxes.map(b => [b.value, b.checked]),
        [['leaf-c', false], ['leaf-b', false]]);
    h.close();
    h.rows.forEach(row => row.classList.add('nfa-lifecycle-hidden'));
    assert.match(h.open().querySelector('.tf-list').innerHTML, /\(no values\)/);
});

test('a selected canonical row survives alias toggling and tbody replacement', () => {
    const h = harness([{value:'switch-a',label:'RACK A'}, {value:'switch-b',label:'RACK B'}]);
    let popup = h.open(), list = popup.querySelector('.tf-list');
    popup.querySelector('.tf-clear').dispatch('click');
    list.boxes.find(box => box.value === 'switch-a').checked = true;
    list.dispatch('change');
    assert.deepEqual(h.hidden(), [false,true]);
    h.rows.forEach(row => { row.cells[0].dataset.filterLabel = row.cells[0].dataset.filter; });
    h.api.refresh(h.table);
    assert.deepEqual(h.hidden(), [false,true]);
    h.close(); popup = h.open(); list = popup.querySelector('.tf-list');
    assert.deepEqual(list.boxes.map(box => [box.value,box.checked]), [['switch-a',true],['switch-b',false]]);
    assert.doesNotMatch(list.innerHTML, /RACK/);
    const replacement = harness([{value:'switch-a',label:'NEW A'}, {value:'switch-b',label:'NEW B'}]).rows;
    h.table.tBodies[0].rows = replacement;
    h.api.refresh(h.table);
    assert.deepEqual(replacement.map(row => h.api.isHidden(row)), [false,true]);
});

test('what a refresh brings is shown when a few values were taken away', () => {
    // "Logs" unticked on the Timeline: the first "Optics degraded" of the day was hidden as well
    const h = harness(['bgp', 'log', 'flap', 'cables', 'routes'].map(value => ({value})));
    const hidden = (...values) => {
        h.table.tBodies[0].rows = harness(values.map(value => ({value}))).rows;
        h.api.refresh(h.table);
        return values.filter((_value, i) => h.api.isHidden(h.table.tBodies[0].rows[i]));
    };
    const untick = value => {
        const list = h.open().querySelector('.tf-list');
        list.boxes.find(box => box.value === value).checked = false; list.dispatch('change'); h.close();
    };
    untick('log');
    assert.deepEqual(hidden('optical', 'log', 'bgp'), ['log']);
    assert.deepEqual(hidden('bgp', 'flap', 'cables'), []);      // no log line at this moment
    untick('flap');
    assert.deepEqual(hidden('bgp', 'flap', 'log', 'pfc'), ['flap', 'log']);
    // Of two values one is as many as are left: "info" unticked on a calm day hid the first critical events
    const calm = harness(['info', 'warning'].map(value => ({value}))), box = calm.open().querySelector('.tf-list');
    box.boxes.find(one => one.value === 'info').checked = false; box.dispatch('change');
    calm.table.tBodies[0].rows = harness(['info', 'critical'].map(value => ({value}))).rows;
    calm.api.refresh(calm.table);
    assert.deepEqual(calm.table.tBodies[0].rows.map(row => calm.api.isHidden(row)), [true, false]);
    // One that was chosen stays the only one
    const popup = h.open(), list = popup.querySelector('.tf-list');
    popup.querySelector('.tf-clear').dispatch('click');
    list.boxes.find(box => box.value === 'pfc').checked = true; list.dispatch('change'); h.close();
    assert.deepEqual(hidden('pfc', 'bgp', 'mlag'), ['bgp', 'mlag']);
});

test('duplicate alias labels distinguish canonical names and remain independently selectable', () => {
    const h = harness([{value:'switch-a',label:'OOB'}, {value:'switch-b',label:'OOB'}, {value:'switch-b',label:'OOB'}]);
    const popup = h.open(), list = popup.querySelector('.tf-list');
    assert.equal(list.boxes.length, 2);
    assert.match(list.innerHTML, /OOB \(switch-a\)/);
    assert.match(list.innerHTML, /OOB \(switch-b\)/);
    list.boxes.find(box => box.value === 'switch-b').checked = false;
    list.dispatch('change');
    assert.deepEqual(h.hidden(), [false,true,true]);
});

test('untrusted labels stay escaped text and search does not select or discard hidden options', () => {
    const h = harness([{value:'switch-a',label:'<img src=x> & OOB'}, {value:'switch-b',label:'Other'}]);
    const popup = h.open(), list = popup.querySelector('.tf-list'), search = popup.querySelector('.tf-search');
    assert.doesNotMatch(list.innerHTML, /<img/);
    assert.match(list.innerHTML, /&lt;img src=x> &amp; OOB/);
    search.value = 'oob'; search.dispatch('input');
    assert.deepEqual(h.hidden(), [false,false]);
    list.boxes[0].checked = false; list.dispatch('change');
    assert.deepEqual(h.hidden(), [true,false]);
});

// Copied out of a terminal, "ns-leaf-07 " was "No results found" in the device box of eight pages
test('a name that is pasted into the device box loses the blank at its end', () => {
    const inputs = [], document = { readyState: 'loading', querySelectorAll: () => [],
        addEventListener(name, listener, capture) { if (name === 'input') inputs.push([listener, capture]); } };
    vm.runInNewContext(source, { document, window: {}, MutationObserver: class {} });
    const [[listener, capture]] = inputs;
    assert.equal(capture, true);        // before the box itself reads the field
    const field = kind => ({ value: ' ns-leaf-07 \n', matches: selector => selector === kind });
    const box = field('.select2-search__field'), other = field('#notes'), typed = { ...box };
    listener({ inputType: 'insertFromPaste', target: box });
    listener({ inputType: 'insertFromPaste', target: other });
    listener({ inputType: 'insertText', target: typed });
    assert.deepEqual([box.value, other.value, typed.value], ['ns-leaf-07', ' ns-leaf-07 \n', ' ns-leaf-07 \n']);
});

test('the boxes of the pages that filter a list themselves take such a name as well', () => {
    const folder = new URL('../html/', import.meta.url), pages = readdirSync(folder).filter(name => name.endsWith('.html'));
    const untrimmed = pages.filter(name => /[sS]earch'\)(?:\.value| \? document\.getElementById\('\w+'\)\.value)\.toLowerCase\(\)/.test(
        readFileSync(new URL(name, folder), 'utf8')));
    assert.ok(pages.length > 20);
    assert.deepEqual(untrimmed, []);
});

test('a row that opens by a click opens by keyboard, and a table is one stop of the Tab key', () => {
    const h = harness([{ value:'leaf-1' }, { value:'leaf-2' }, { value:'leaf-3' }, { value:'leaf-4' }]);
    const clicked = [], focused = [];
    h.rows.forEach((row, at) => Object.assign(row, {
        // The third one is the open detail of the second, and the first is filtered out
        matches:selector => at !== 2 && selector.split(', ').includes('tr[onclick]'), getClientRects:() => at ? [{}] : [],
        click:() => clicked.push(at), focus:() => focused.push(at), removeAttribute() { delete this.tabIndex; },
        get nextElementSibling() { return h.rows[at + 1]; }, get previousElementSibling() { return h.rows[at - 1]; } }));
    h.table.querySelector = () => h.rows.find(row => row.tabIndex === 0);
    const stops = () => h.rows.map(row => row.tabIndex ?? '-').join('');
    h.key('Tab');
    assert.equal(stops(), '-0--');
    h.key('ArrowDown', h.rows[1]);
    assert.deepEqual([stops(), focused], ['---0', [3]]);
    h.key('ArrowDown', h.rows[3]);      // the last one
    h.key('Enter', h.rows[3]);
    h.key(' ', h.rows[3]);
    h.key('ArrowUp', h.rows[3]);
    assert.deepEqual([stops(), focused, clicked], ['-0--', [3, 1], [3, 3]]);
    // The next Tab starts at a row that is there: the one with the stop was filtered out meanwhile
    h.rows[1].getClientRects = () => [];
    h.key('Tab');
    assert.equal(stops(), '---0');
    // A button or a link in a row has its own keys
    h.key('Enter', { matches:() => false });
    assert.equal(clicked.length, 2);
});
