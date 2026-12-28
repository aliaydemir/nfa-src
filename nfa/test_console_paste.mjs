// Pasting into the Console: once, and without asking for a permission that a
// browser cannot give on a page without https.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const page = fs.readFileSync(new URL('../html/console.html', import.meta.url), 'utf8');
const start = page.indexOf('        term.attachCustomKeyEventHandler(ev => {');
const handlers = page.slice(start, page.indexOf('        term.onData(d => {', start));

function open(navigator) {
  const events = {}, pasted = [];
  let key;
  vm.runInNewContext(handlers, {
    navigator, sess: {},
    term: { attachCustomKeyEventHandler: handler => { key = handler; }, getSelection: () => '' },
    pane: { addEventListener: (name, handler) => { events[name] = handler; } },
    pasteText: (sess, text) => pasted.push(text),
    doPaste: () => pasted.push('clipboard'),
    copyText() {},
  });
  const event = extra => ({ stopped: 0, preventDefault() { this.stopped++; }, stopPropagation() {}, ...extra });
  return { events, pasted, press: extra => key(event({ type: 'keydown', ...extra })), event };
}

const secure = { clipboard: { readText: async () => 'clipboard' } };

test('Ctrl+Shift+V leaves the pasting to the browser, whose event is taken once', () => {
  for (const navigator of [secure, {}]) {
    const view = open(navigator);
    assert.equal(view.press({ ctrlKey: true, shiftKey: true, key: 'V' }), false);
    assert.deepEqual(view.pasted, []);
    const paste = view.event({ clipboardData: { getData: () => 'uptime' } });
    view.events.paste(paste);
    assert.deepEqual([view.pasted, paste.stopped], [['uptime'], 1]);
  }
});

test('a right click pastes where the page may read the clipboard, else the menu of the browser opens', () => {
  for (const [navigator, stopped, pasted] of [[secure, 1, ['clipboard']], [{}, 0, []], [{ clipboard: {} }, 0, []]]) {
    const view = open(navigator);
    const click = view.event({});
    view.events.contextmenu(click);
    assert.deepEqual([click.stopped, view.pasted], [stopped, pasted]);
  }
});

test('no button of the Fabric Editor needs https to copy', () => {
  const editor = fs.readFileSync(new URL('../html/fabric-editor.html', import.meta.url), 'utf8');
  assert.doesNotMatch(editor.replace(/^\s*\/\/.*$/gm, ''), /navigator\.clipboard/);
  assert.match(editor, /onclick="copyCode\(this, /);
});
