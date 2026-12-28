// The installer downloads Monaco. On a server without internet the Fabric
// Editor was an empty page: its script ended at the first use of the loader.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const page = fs.readFileSync(new URL('../html/fabric-editor.html', import.meta.url), 'utf8');
const begin = page.indexOf('// The installer downloads Monaco'), end = page.indexOf('// Load file tree immediately', begin);
const guide = fs.readFileSync(new URL('../README.md', import.meta.url), 'utf8');

function load(globals) {
    const message = { innerHTML: 'Select a file' };
    const context = { document: { getElementById: id => id === 'no-file-message' ? message : null },
        initMonaco: ready => ready(), Promise, Error, ...globals };
    vm.runInNewContext(`let monacoReady = false, monacoLoadPromise = null;\n${page.slice(begin, end)}\nthis.ensure = ensureMonacoLoaded;`, context);
    return { message, ensure: context.ensure };
}

test('without the editor the page goes on and says what is missing', async () => {
    assert.ok(begin > 0 && end > begin);
    const { message, ensure } = load({});
    assert.match(message.innerHTML, /The editor is missing on this server/);
    assert.match(message.innerHTML, /href="\/guide\.html#readme\/06-dependency-management"/);
    assert.match(guide, /^## \[06\] dependency management$/m);
    await assert.rejects(ensure(), /missing on this server/);
});

test('with the editor nothing changes', async () => {
    const seen = [];
    const { message, ensure } = load({ require: { config: value => seen.push(value.paths.vs) } });
    assert.deepEqual(seen, ['/monaco/vs']);
    assert.equal(message.innerHTML, 'Select a file');
    await ensure();
});
