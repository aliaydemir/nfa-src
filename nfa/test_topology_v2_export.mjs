// Topology v2: saving the drawing as an SVG file or a PNG picture.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import test from 'node:test';

const require = createRequire(import.meta.url);
const L = require('../html/topology/v2-layout.js');
const page = readFileSync(new URL('../html/topology/v2.html', import.meta.url), 'utf8');
const exportCode = page.slice(page.indexOf('// ---------- export ----------'), page.indexOf('// ---------- tooltip ----------'));

test('a PNG is twice the drawing, but never more than a canvas holds', () => {
    assert.equal(L.exportScale(1600, 900), 2);
    assert.ok(Math.abs(L.exportScale(9000, 3000) - 12000 / 9000) < 1e-9);       // longest side 12000
    const huge = L.exportScale(30000, 20000);
    assert.ok(huge < 0.5 && 30000 * huge * 20000 * huge <= 60e6 + 1);
    assert.equal(L.exportScale(1e6, 1e6), 0.25);                                 // never a postage stamp
    assert.equal(L.exportScale(0, 100), 1);
});

test('the file is named after the day and minute it was saved', () => {
    assert.equal(L.exportName(new Date(2026, 10, 30, 9, 5), 'svg'), 'nfa-topology-2026-11-30_09-05.svg');
    assert.equal(L.exportName(new Date(2027, 0, 2, 23, 59), 'png'), 'nfa-topology-2027-01-02_23-59.png');
});

test('the toolbar offers both exports and they are wired', () => {
    assert.match(page, /<button type="button" id="btn-svg"[^>]*>Export SVG<\/button>/);
    assert.match(page, /<button type="button" id="btn-png"[^>]*>Export PNG<\/button>/);
    assert.match(page, /\$\('btn-svg'\)\.addEventListener\('click', saveSvg\);/);
    assert.match(page, /\$\('btn-png'\)\.addEventListener\('click', savePng\);/);
});

test('the exported file carries its own styles and is a still picture', () => {
    // Every style comes from the element on screen, not from a class the
    // file would need the page for.
    assert.match(exportCode, /getComputedStyle\(from\)/);
    assert.match(exportCode, /\['class', 'tabindex', 'role', 'aria-label', 'id'\]\.forEach\(\(name\) => to\.removeAttribute\(name\)\);/);
    // Solid links and no travelling dots, then the page gets its motion back.
    assert.match(exportCode, /document\.body\.dataset\.motion = 'off';/);
    assert.match(exportCode, /finally \{\s*samples\.forEach\(\(node\) => node\.remove\(\)\);\s*document\.body\.dataset\.motion = motion;/);
    // Invisible helpers and anything hidden on screen stay out of the file.
    assert.match(exportCode, /\['hit', 'halo', 'particle'\]/);
    assert.match(exportCode, /getComputedStyle\(from\)\.display === 'none'/);
    // The whole drawing, not the part the window shows.
    assert.match(exportCode, /copy\.removeAttribute\('transform'\);/);
    assert.match(exportCode, /viewBox: '0 0 ' \+ w \+ ' ' \+ \(h \+ strip\)/);
});

test('the PNG is drawn from a data address and failures are said', () => {
    assert.match(exportCode, /image\.src = 'data:image\/svg\+xml;charset=utf-8,' \+ encodeURIComponent\(out\.text\);/);
    assert.doesNotMatch(exportCode, /image\.src = URL\.createObjectURL/);
    assert.equal((exportCode.match(/The picture could not be made\. Export SVG still works\./g) || []).length, 3);
    assert.match(exportCode, /There is no drawing to export yet\./);
    assert.doesNotMatch(exportCode, /innerHTML/);
});
