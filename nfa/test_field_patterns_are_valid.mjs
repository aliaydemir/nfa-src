// A browser reads pattern="..." with the flag v and ignores a rule it cannot compile.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';

const HTML = new URL('../html/', import.meta.url);

test('every pattern of a field is a rule the browser can read', () => {
    let rules = 0;
    for (const page of fs.readdirSync(HTML).filter(name => name.endsWith('.html'))) {
        for (const [, rule] of fs.readFileSync(new URL(page, HTML), 'utf8').matchAll(/<input\b[^>]*?\spattern="([^"]+)"/g)) {
            assert.doesNotThrow(() => new RegExp(`^(?:${rule})$`, 'v'), `${page}: ${rule}`);
            rules++;
        }
    }
    assert.ok(rules >= 2, `${rules} rules found`);
});
