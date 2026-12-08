// Login page: the form over the film.
//
// On a wide window the film's loop fills the page and the form docks to the
// right of it (html.film). The form was the grey box of the plain page there:
// a flat grey card on a night of dark blue. Over the film it is now a pane of
// the film's own dark blue that lets the dust through; the plain page, which
// is grey, keeps the grey form.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';

const login = fs.readFileSync(new URL('../html/login.html', import.meta.url), 'utf8');
const wide = login.slice(login.indexOf('@media (min-width: 900px) {'));
const rule = (text, selector) => text.split(selector + ' {')[1].split('}')[0];

test('over the film the form is a pane of dark blue the film shows through', () => {
    const film = rule(wide, 'html.film .login-box');
    const colours = [...film.matchAll(/rgba\((\d+), (\d+), (\d+), (0\.\d+)\)/g)].map(match => match.slice(1).map(Number));
    assert.ok(colours.length >= 4);
    // The two ends of its background
    for (const [red, green, blue, alpha] of colours.slice(0, 2)) {
        assert.ok(blue > red && blue > green && blue < 80, 'dark blue');
        assert.ok(alpha >= 0.6 && alpha < 0.9, 'lets the film through, keeps the text readable');
    }
    // Nothing is laid over the film that the browser has to compute per frame
    assert.doesNotMatch(wide, /backdrop-filter/);
    // The fields are a shade deeper, of the same blue
    const [red, green, blue, alpha] = rule(wide, 'html.film .form-group input[type="password"]')
        .match(/background: rgba\((\d+), (\d+), (\d+), (0\.\d+)\)/).slice(1).map(Number);
    assert.ok(blue > red && blue > green && blue < 40 && alpha < 1);
});

test('the plain page keeps the grey form', () => {
    assert.match(rule(login, '        .login-box'), /background: linear-gradient\(135deg, #2d2d2d 0%, #3a3a3a 100%\);/);
    // The blue form is declared only where the film is: wide, and html.film
    const declared = [...login.matchAll(/html\.film \.(?:login-box|logo-section|form-group|remember-me)/g)];
    assert.ok(declared.length >= 6);
    for (const match of declared) assert.ok(match.index > login.indexOf('@media (min-width: 900px) {'));
    // When the film gives up, html.film goes and the grey form is back
    assert.match(login, /root\.classList\.remove\('film', 'film-on'\);/);
});

test('a field that is typed in keeps its green ring over the film', () => {
    assert.match(wide, /html\.film \.form-group input:focus \{\s*border-color: #76b900;\s*\}/);
    // Declared after the rule that colours the border, with the same weight
    assert.ok(wide.indexOf('html.film .form-group input:focus {') > wide.indexOf('html.film .form-group input[type="password"] {'));
    // An autofilled field is of the pane, not of the grey page
    assert.match(wide, /html\.film input:-webkit-autofill:focus \{\s*-webkit-box-shadow: 0 0 0 1000px #060b1e inset !important;/);
});
