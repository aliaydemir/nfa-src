// Topology v1: Ports, HostName and EndPoint are a choice of the person at
// this browser. They come back the way they were left when the page is
// loaded again; Problems Only is a look of the moment and starts off.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const script = readFileSync(new URL('../html/topology/cyto-app.js', import.meta.url), 'utf8');
const html = readFileSync(new URL('../html/topology/main.html', import.meta.url), 'utf8');
const KEY = 'nfa_topology_v1';

function browserStorage(initial = {}) {
    const values = new Map(Object.entries(initial));
    return {
        values,
        getItem: key => (values.has(key) ? values.get(key) : null),
        setItem: (key, value) => { values.set(key, String(value)); },
        removeItem: key => { values.delete(key); },
    };
}

function element(data) {
    const style = {};
    const self = {
        data: (key, value) => (value === undefined ? data[key] : (data[key] = value, self)),
        style: (key, value) => (value === undefined ? style[key] : (style[key] = value, self)),
    };
    return self;
}

function collection(items) {
    return {
        forEach: fn => items.forEach(fn),
        some: fn => items.some(fn),
        style: (key, value) => items.forEach(item => item.style(key, value)),
    };
}

// One load of the page: a leaf with a server behind it.
function page(storage) {
    const leaf = element({ icon: 'switch' });
    const server = element({ icon: 'server' });
    const cable = element({ is_missing: 'no' });
    cable.source = () => server;
    cable.target = () => leaf;
    leaf.connectedEdges = server.connectedEdges = () => collection([cable]);

    const boxes = {
        togglePorts: { checked: false },
        toggleHostnames: { checked: true },
        toggleEndpoints: { checked: true },
        toggleProblems: { checked: false },
        cy: { getBoundingClientRect: () => ({ left: 0, top: 0 }) },
    };
    const cytoscape = () => ({});
    cytoscape.use = () => {};
    const context = vm.createContext({
        cytoscape, cytoscapeDagre: {}, localStorage: storage, sessionStorage: browserStorage(),
        console: { log: () => {}, warn: () => {}, error: () => {} },
        document: { getElementById: id => boxes[id] || null, addEventListener: () => {} },
        graph: {
            batch: fn => fn(),
            nodes: () => collection([leaf, server]),
            edges: () => collection([cable]),
        },
    });
    vm.runInContext(script, context);
    vm.runInContext('cy = graph', context);
    const run = code => vm.runInContext(code, context);
    return {
        run, boxes,
        shown: () => ({ server: server.style('display') !== 'none', leaf: leaf.style('display') !== 'none' }),
        ports: () => cable.style('text-opacity'),
        names: () => leaf.style('text-opacity'),
    };
}

test('a browser that has not chosen starts with the names and the endpoints, without the ports', () => {
    const first = page(browserStorage());
    first.run('restoreViewToggles()');

    assert.deepEqual([first.boxes.togglePorts.checked, first.boxes.toggleHostnames.checked,
        first.boxes.toggleEndpoints.checked], [false, true, true]);
    assert.deepEqual(first.shown(), { server: true, leaf: true });
    assert.equal(first.ports(), 0);
    assert.equal(first.names(), 1);
});

test('EndPoint, HostName and Ports come back the way they were left', () => {
    const storage = browserStorage();
    const first = page(storage);
    first.run('restoreViewToggles()');
    first.run('toggleEndpoints(false); toggleHostnames(false); togglePorts(true)');
    assert.deepEqual(first.shown(), { server: false, leaf: true });

    const again = page(storage);
    again.run('restoreViewToggles()');

    assert.deepEqual([again.boxes.togglePorts.checked, again.boxes.toggleHostnames.checked,
        again.boxes.toggleEndpoints.checked], [true, false, false]);
    assert.deepEqual(again.shown(), { server: false, leaf: true });
    assert.equal(again.ports(), 1);
    assert.equal(again.names(), 0);

    // ... and turning one back on is remembered the same way
    again.run('toggleEndpoints(true)');
    const third = page(storage);
    third.run('restoreViewToggles()');
    assert.equal(third.boxes.toggleEndpoints.checked, true);
    assert.deepEqual(third.shown(), { server: true, leaf: true });
    assert.equal(third.boxes.toggleHostnames.checked, false);
});

test('Problems Only is not kept', () => {
    const storage = browserStorage();
    const first = page(storage);
    first.run('restoreViewToggles()');
    first.run('toggleProblems(true)');
    assert.deepEqual(first.shown(), { server: false, leaf: false });

    assert.deepEqual(Object.keys(JSON.parse(storage.getItem(KEY))).sort(), ['endpoints', 'hostnames', 'ports']);
    const again = page(storage);
    again.run('restoreViewToggles()');
    assert.equal(again.run('showProblemsOnly'), false);
    assert.deepEqual(again.shown(), { server: true, leaf: true });
});

test('what cannot be read from the browser leaves the page as it starts', () => {
    const unreadable = [
        browserStorage({ [KEY]: '{not json' }),
        browserStorage({ [KEY]: 'null' }),
        browserStorage({ [KEY]: '{"endpoints":"no","hostnames":0,"ports":"yes"}' }),
        { getItem: () => { throw new Error('storage is blocked'); }, setItem: () => { throw new Error('storage is blocked'); } },
    ];
    for (const storage of unreadable) {
        const view = page(storage);
        view.run('restoreViewToggles()');
        assert.deepEqual([view.boxes.togglePorts.checked, view.boxes.toggleHostnames.checked,
            view.boxes.toggleEndpoints.checked], [false, true, true]);
        assert.deepEqual(view.shown(), { server: true, leaf: true });
        view.run('toggleEndpoints(false)');
        assert.deepEqual(view.shown(), { server: false, leaf: true });
    }
});

test('the page restores the choices after its first layout, and the browser does not fill the boxes itself', () => {
    const start = script.slice(script.indexOf('function initCytoscape()'));
    const layout = start.indexOf("setLayout('dagre-tb')");
    const restore = start.indexOf('restoreViewToggles()');
    // Style calls on devices that have no place yet break the fit of the first layout.
    assert.ok(layout > 0 && restore > layout);
    assert.match(start.slice(restore, restore + 400), /if \(!showEndpoints\)[\s\S]*layoutstop[\s\S]*fit:/);

    for (const id of ['togglePorts', 'toggleHostnames', 'toggleEndpoints', 'toggleProblems']) {
        const box = html.match(new RegExp(`<input[^>]*id="${id}"[^>]*>`));
        assert.ok(box, id);
        assert.match(box[0], /autocomplete="off"/, id);
    }
});
