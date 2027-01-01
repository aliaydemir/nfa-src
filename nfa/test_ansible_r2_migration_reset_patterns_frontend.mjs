// Fabric Migration, Selection Patterns: "Reset to defaults" shows the defaults
// only after the server reset them (or when no server copy is in use); a
// refusal is reported and leaves the box and the patterns in force as they are.
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const source = fs.readFileSync(new URL('../html/fabric-migration.html', import.meta.url), 'utf8');
function fragment(start, end) {
    const from = source.indexOf(start);
    assert.notEqual(from, -1, 'not found: ' + start);
    const to = source.indexOf(end, from);
    assert.notEqual(to, -1, 'not found: ' + end);
    return source.slice(from, to);
}
const plain = value => JSON.parse(JSON.stringify(value));
const KEY = 'fabricMigration_rackPatterns';
const CUSTOM = ['^CUSTOM{rack}-'];
const LOCKED = 'Another config edit or Ansible job is running; please retry when it finishes';

// The Selection Patterns modal, opened with `server` as the shared patterns
// and `local` as the legacy per-browser copy. reply: object, or Error to throw.
function modal({server = null, local = null, reply, confirm = true}) {
    const store = local ? {[KEY]: JSON.stringify(local)} : {};
    const alerts = [], confirms = [], posts = [];
    const box = {value: ''};
    const context = vm.createContext({
        $: id => id === 'patterns-text' ? box : {classList: {add() {}, remove() {}}},
        localStorage: {getItem: k => store[k] ?? null, setItem: (k, v) => { store[k] = v; }, removeItem: k => { delete store[k]; }},
        showAlert: (message, title) => alerts.push([title, message]),
        confirmAsync: async (message, title) => { confirms.push(title); return confirm; },
        fetch: async (url, options) => {
            posts.push([url, JSON.parse(options.body)]);
            if (reply instanceof Error) throw reply;
            return {json: async () => reply};
        },
    });
    vm.runInContext(`let serverPatterns = ${JSON.stringify(server)}; const PATTERNS_KEY = ${JSON.stringify(KEY)};`
        + fragment('    const DEFAULT_RACK_PATTERNS = [', '    // Non-numeric tokens additionally')
        + fragment('    function getRackPatterns() {', '    // applyRackFilter() substitutes')
        + fragment('    // ---------- Rack patterns ----------', '    // ---------- Init')
        + `; globalThis.state = {get server() { return serverPatterns; }, get inForce() { return getRackPatterns(); },
                                 defaults: DEFAULT_RACK_PATTERNS};`, context);
    context.openPatternsModal();
    return {context, alerts, confirms, posts, box, store,
        get server() { return plain(context.state.server); }, get inForce() { return plain(context.state.inForce); },
        defaults: plain(context.state.defaults)};
}

test('a pattern that is no regular expression is not saved', async () => {
    // It was saved without a word, skipped, and listed under "Rack patterns applied"
    const page = modal({server: CUSTOM, reply: {success: true, patterns: ['^R{rack2}-']}});
    page.box.value = '^R{rack2}-\n^A({rack}-';
    await page.context.savePatterns();
    assert.deepEqual(page.posts, []);
    assert.equal(page.alerts.length, 1);
    assert.match(page.alerts[0][1], /^Not saved: \^A\(\{rack\}-\n\nInvalid regular expression/);
    page.box.value = '^R{rack2}-';
    await page.context.savePatterns();
    assert.deepEqual(page.posts, [['/fabric-api.sh?action=save-selection-patterns', {patterns: ['^R{rack2}-'], expected: CUSTOM}]]);
});

test('a list that somebody else changed meanwhile is not overwritten', async () => {
    const theirs = [...CUSTOM, '^THEIRS{rack}-'];
    const page = modal({server: CUSTOM, reply: {success: false, conflict: true, patterns: theirs, error: 'x'}});
    page.box.value += '\n^MINE{rack}-';
    await page.context.savePatterns();
    assert.equal(page.alerts.length, 1);
    assert.match(page.alerts[0][1], /^Not saved: somebody else has changed.*\n\n\^CUSTOM\{rack\}-\n\^THEIRS\{rack\}-\n\nYour text is still in the box/);
    assert.equal(page.box.value, '^CUSTOM{rack}-\n^MINE{rack}-');
    // Save again is a decision then: it goes with the list that the message showed
    await page.context.savePatterns();
    assert.deepEqual(page.posts[1][1].expected, theirs);
});

test('a reset the server refuses is reported and changes nothing', async () => {
    const page = modal({server: CUSTOM, reply: {success: false, locked: true, error: LOCKED}});
    assert.equal(page.box.value, '^CUSTOM{rack}-');
    await page.context.resetPatterns();
    assert.deepEqual(page.confirms, ['Reset Patterns']);
    assert.deepEqual(page.posts, [['/fabric-api.sh?action=save-selection-patterns', {patterns: []}]]);
    assert.deepEqual(page.alerts, [['Error', 'Failed to reset patterns: ' + LOCKED + '\n\nThe shared patterns were not changed.']]);
    assert.equal(page.box.value, '^CUSTOM{rack}-');
    assert.deepEqual(page.server, CUSTOM);
    assert.deepEqual(page.inForce, CUSTOM);
});

test('a refusal without a reason and one with a legacy browser copy are reported the same way', async () => {
    const page = modal({local: ['^LOCAL{rack}-'], reply: {success: false}});
    await page.context.resetPatterns();
    assert.deepEqual(page.alerts, [['Error', 'Failed to reset patterns: unknown\n\nThe shared patterns were not changed.']]);
    // The server answered, so the browser copy is not reset behind its back
    assert.equal(page.box.value, '^LOCAL{rack}-');
    assert.deepEqual(page.inForce, ['^LOCAL{rack}-']);
});

test('a reset the server performed shows the defaults', async () => {
    const page = modal({server: CUSTOM, local: ['^OLD{rack}-'], reply: {success: true, patterns: null}});
    await page.context.resetPatterns();
    assert.deepEqual(page.alerts, []);
    assert.equal(page.server, null);
    assert.equal(page.box.value, page.defaults.join('\n'));
    assert.deepEqual(page.inForce, page.defaults);
    assert.equal(KEY in page.store, false);
});

test('an unreachable server leaves shared patterns in force and says so', async () => {
    const page = modal({server: CUSTOM, reply: new TypeError('Failed to fetch')});
    await page.context.resetPatterns();
    assert.deepEqual(page.alerts, [['Error',
        'Failed to reset patterns (server unreachable): Failed to fetch\n\nThe shared patterns were not changed.']]);
    assert.equal(page.box.value, '^CUSTOM{rack}-');
    assert.deepEqual(page.inForce, CUSTOM);
});

test('without a server copy the per-browser patterns are still reset offline', async () => {
    const page = modal({local: ['^LOCAL{rack}-'], reply: new TypeError('Failed to fetch')});
    assert.equal(page.box.value, '^LOCAL{rack}-');
    await page.context.resetPatterns();
    assert.deepEqual(page.alerts, []);
    assert.equal(KEY in page.store, false);
    assert.equal(page.box.value, page.defaults.join('\n'));
    assert.deepEqual(page.inForce, page.defaults);
});

test('a reset that is not confirmed sends nothing', async () => {
    const page = modal({server: CUSTOM, reply: {success: true, patterns: null}, confirm: false});
    await page.context.resetPatterns();
    assert.deepEqual(page.posts, []);
    assert.equal(page.box.value, '^CUSTOM{rack}-');
});

// The confirmation and the alert above are raised while the Selection
// Patterns modal is open. Every modal shares one stacking level and the alert
// and confirm modals come first in the document, so without a level of their
// own they are painted underneath the modal that raised them.
test('alert and confirm modals are stacked above the other modals and below the loading overlay', () => {
    const css = source.slice(source.indexOf('<style>'), source.indexOf('</style>'));
    const level = selector => {
        const rule = css.match(new RegExp('(?:^|\\})\\s*(?:/\\*[^*]*\\*/\\s*)?' + selector + '\\s*\\{[^}]*?z-index:\\s*(\\d+)'));
        assert.ok(rule, 'no z-index rule for ' + selector);
        return Number(rule[1]);
    };
    const modals = level('\\.modal-overlay'), raised = level('#alert-modal, #confirm-modal'), loading = level('#loading-overlay');
    assert.ok(raised > modals, `alert/confirm at ${raised} do not cover a modal at ${modals}`);
    assert.ok(raised < loading, `alert/confirm at ${raised} cover the loading overlay at ${loading}`);
    const order = ['id="alert-modal"', 'id="confirm-modal"', 'id="plans-modal"', 'id="patterns-modal"'].map(id => source.indexOf(id));
    assert.ok(order.every(at => at !== -1));
    for (const id of ['alert-modal', 'confirm-modal']) {
        assert.match(source, new RegExp(`<div class="modal-overlay" id="${id}"`), id + ' is no longer a .modal-overlay');
    }
});
