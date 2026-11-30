// Fabric Editor Markdown preview: a .md file comes from the repository (Git
// Pull, another admin) and may carry raw HTML. The preview must only render an
// allowlist of elements and attributes, and no link or image that the browser
// would request from the NFA server itself with the admin's session.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const page = fs.readFileSync(new URL('../html/fabric-editor.html', import.meta.url), 'utf8');
const block = page.slice(page.indexOf('        function simpleMarkdown('), page.indexOf('        async function saveCurrentFile('));
const PAGE_URL = 'http://nfa.test/fabric-editor.html';
const XHTML = 'http://www.w3.org/1999/xhtml';
const SVG = 'http://www.w3.org/2000/svg';

function load(globals = {}) {
    const context = vm.createContext({ URL, ...globals });
    vm.runInContext(block, context);
    return context;
}

// The few DOM members the sanitizer uses, on a plain tree.
class FakeNode {
    constructor(tagName, attributes = {}, children = [], namespaceURI = XHTML) {
        this.tagName = tagName;
        this.namespaceURI = namespaceURI;
        this.attrs = Object.entries(attributes).map(([name, value]) => ({ name, value }));
        this.parent = null;
        this.children = [];
        children.forEach(child => this.append(child));
    }
    append(child) { child.parent = this; this.children.push(child); }
    get attributes() { return this.attrs.slice(); }
    getAttribute(name) { const found = this.attrs.find(a => a.name === name); return found ? found.value : null; }
    setAttribute(name, value) {
        const found = this.attrs.find(a => a.name === name);
        if (found) found.value = value; else this.attrs.push({ name, value });
    }
    removeAttribute(name) { this.attrs = this.attrs.filter(a => a.name !== name); }
    remove() { this.parent.children = this.parent.children.filter(child => child !== this); this.parent = null; }
    contains(node) { for (let n = node; n; n = n.parent) if (n === this) return true; return false; }
    querySelectorAll() { return this.children.flatMap(child => [child, ...child.querySelectorAll()]); }
    // "TAG[name=value, ...]" with nested children, for comparing whole trees
    describe() {
        const attrs = this.attrs.map(a => a.value === '' ? a.name : a.name + '=' + a.value).join(', ');
        return this.tagName + (attrs ? '[' + attrs + ']' : '') +
            (this.children.length ? '(' + this.children.map(child => child.describe()).join(' ') + ')' : '');
    }
}
const el = (tag, attributes, children, namespace) => new FakeNode(tag, attributes, children, namespace);
const fragment = children => new FakeNode('#fragment', {}, children);

test('links: only external http(s), mailto and in-file anchors are kept', () => {
    const { previewUrlAllowed } = load();
    const allowed = ['https://example.com/a', 'http://10.0.0.9/x.png', '//cdn.example/x', '#usage', 'mailto:noc@example.com'];
    const refused = ['javascript:alert(1)', 'JaVaScRiPt:alert(1)', ' javascript:alert(1)', 'java\tscript:alert(1)',
        'vbscript:x', 'data:text/html,<script>1</script>', '/ansible-api?action=git-reset',
        'ansible-api?action=deploy&host=all', 'docs/setup.md', 'http://nfa.test/ansible-api?action=git-reset',
        'http://NFA.test:8080/x', '//nfa.test/x', 'http://[bad', ''];
    for (const url of allowed) assert.equal(previewUrlAllowed('A', url, PAGE_URL), true, url);
    for (const url of refused) assert.equal(previewUrlAllowed('A', url, PAGE_URL), false, url);
});

// An image on another server is refused as well: the browser requests it when
// the file is opened, and that server can answer with a redirect to this one.
test('images: only inline raster data is kept', () => {
    const { previewUrlAllowed } = load();
    const allowed = ['data:image/png;base64,AAAA', 'DATA:image/JPEG;base64,AAAA'];
    const refused = ['https://example.com/a.png', 'http://10.0.0.9/r', '//cdn.example/x.png',
        '/ansible-api?action=git-reset', 'x', '#x', 'mailto:a@b', 'data:image/svg+xml;base64,AAAA',
        'data:text/html;base64,AAAA', 'http://nfa.test/png/logo.png', 'javascript:alert(1)'];
    for (const url of allowed) assert.equal(previewUrlAllowed('IMG', url, PAGE_URL), true, url);
    for (const url of refused) assert.equal(previewUrlAllowed('IMG', url, PAGE_URL), false, url);
});

test('the tree keeps allowed markup and loses scripts, handlers, embeds and same-host URLs', () => {
    const { sanitizePreviewTree } = load();
    const root = fragment([
        el('H1', { id: 'runbook' }),
        el('IMG', { src: 'x', onerror: "fetch('/ansible-api?action=git-reset')" }),
        el('P', { style: 'position:fixed', align: 'center' }, [
            el('A', { href: 'javascript:alert(1)', onclick: 'alert(2)', target: '_blank' })]),
        el('P', {}, [el('IMG', { src: '/ansible-api?action=git-reset', alt: 'topology' })]),
        el('SCRIPT'),
        el('IFRAME', { src: 'https://example.com/' }),
        el('FORM', { action: '/ansible-api?action=deploy' }, [el('BUTTON')]),
        el('svg', { onload: 'alert(3)' }, [], SVG),
        el('DETAILS', { open: '', ontoggle: 'alert(4)' }, [el('SUMMARY')]),
        el('UL', {}, [
            el('LI', {}, [el('INPUT', { type: 'checkbox', checked: '' })]),
            el('LI', {}, [el('INPUT', { type: 'text', autofocus: '' })])]),
        el('PRE', {}, [el('CODE', { class: 'language-bash' })]),
        el('CODE', { class: 'modal visible' }),
        el('A', { href: 'https://example.com/doc', title: 't' }),
        el('A', { href: '#runbook', id: 'loading', name: 'loading' }),
        el('IMG', { src: 'https://example.com/b.png', width: '80', srcset: '/ansible-api?action=git-reset 2x' }),
        el('IMG', { src: 'data:image/png;base64,AAAA', alt: 'dot' }),
    ]);

    assert.equal(sanitizePreviewTree(root, PAGE_URL), 12);
    assert.deepEqual(root.children.map(child => child.describe()), [
        'H1[id=runbook]',
        'IMG',
        'P[align=center](A)',
        'P(IMG[alt=topology])',
        'DETAILS[open](SUMMARY)',
        'UL(LI(INPUT[type=checkbox, checked, disabled]) LI)',
        'PRE(CODE[class=language-bash])',
        'CODE',
        'A[href=https://example.com/doc, title=t]',
        'A[href=#runbook]',
        'IMG[width=80]',
        'IMG[src=data:image/png;base64,AAAA, alt=dot]',
    ]);
});

test('markup that is already clean is left untouched and counted as zero', () => {
    const { sanitizePreviewTree } = load();
    const root = fragment([el('P', { align: 'left' }, [el('STRONG')])]);
    assert.equal(sanitizePreviewTree(root, PAGE_URL), 0);
    assert.deepEqual(root.children.map(child => child.describe()), ['P[align=left](STRONG)']);
});

test('an element in the HTML namespace with an allowed name is the only thing that passes', () => {
    const { sanitizePreviewTree } = load();
    // Lower-case tagName: not an HTML element. A node as tagName: a FORM whose child is named "tagName".
    const root = fragment([el('a', { href: 'https://example.com/' }, [], SVG), el('A', {}, [], SVG),
        el('STYLE'), el('TEMPLATE'), el('OBJECT'), el('EMBED'), el('META'), el('BASE'), el('LINK'),
        el('MATH', {}, [], 'http://www.w3.org/1998/Math/MathML'), el(el('INPUT'))]);
    assert.equal(sanitizePreviewTree(root, PAGE_URL), 11);
    assert.deepEqual(root.children, []);
});

// setPreviewHtml: a <template> stand-in whose content is the tree the test prepared.
function previewPage({ content = fragment([]), removed = 0, innerHtmlThrows = false, sanitizerThrows = false } = {}) {
    const assigned = [], appended = [], inserted = [];
    const preview = {
        textContent: 'old', firstChild: 'first-child',
        appendChild: node => appended.push(node),
        insertBefore: (node, before) => inserted.push([node, before]),
    };
    const context = load({
        location: { href: PAGE_URL },
        document: { createElement: tag => tag === 'template'
            ? { content, set innerHTML(html) { if (innerHtmlThrows) throw new Error('parse'); assigned.push(html); } }
            : { tag, className: '', textContent: '' } },
    });
    context.sanitizePreviewTree = (root, pageUrl) => {
        assert.equal(root, content);
        assert.equal(pageUrl, PAGE_URL);
        if (sanitizerThrows) throw new Error('clobbered');
        return removed;
    };
    return { context, preview, assigned, appended, inserted, content };
}

test('the preview receives the cleaned nodes and says how many items it left out', () => {
    const page = previewPage({ removed: 1 });
    page.context.setPreviewHtml(page.preview, '<p>hello</p><script>1</script>');

    assert.deepEqual(page.assigned, ['<p>hello</p><script>1</script>']);
    assert.equal(page.preview.textContent, '');
    assert.deepEqual(page.appended, [page.content]);
    assert.equal(page.inserted.length, 1);
    const [note, before] = page.inserted[0];
    assert.equal(before, 'first-child');
    assert.equal(note.tag, 'div');
    assert.equal(note.className, 'markdown-preview-note');
    assert.equal(note.textContent, 'Preview: 1 item(s) in this file are not shown. Scripts, event handlers, ' +
        'embedded content, images that are not embedded in the file, and links that are relative or point at ' +
        'this NFA server are removed from the preview. The file itself is unchanged.');
});

test('no notice when nothing was removed or when the caller asks for none', () => {
    const clean = previewPage({ removed: 0 });
    clean.context.setPreviewHtml(clean.preview, '<p>hello</p>');
    assert.deepEqual(clean.appended, [clean.content]);
    assert.deepEqual(clean.inserted, []);

    const quiet = previewPage({ removed: 3 });
    quiet.context.setPreviewHtml(quiet.preview, '<p>hello</p>', true);
    assert.deepEqual(quiet.appended, [quiet.content]);
    assert.deepEqual(quiet.inserted, []);
});

test('HTML that cannot be checked is not rendered at all', () => {
    for (const failure of [{ sanitizerThrows: true }, { innerHtmlThrows: true }]) {
        const page = previewPage(failure);
        page.context.setPreviewHtml(page.preview, '<form><input name="remove"></form>');
        assert.equal(page.preview.textContent, 'Preview unavailable: this file contains HTML that could not be ' +
            'checked. Use the MD button to switch to the editor view.');
        assert.deepEqual(page.appended, []);
        assert.deepEqual(page.inserted, []);
    }
});

// updateMarkdownPreview: nothing may reach the preview except through setPreviewHtml.
function updatePreview(globals) {
    const calls = [];
    const preview = {
        classList: { contains: name => name === 'visible' },
        set innerHTML(html) { if (html) throw new Error('raw HTML assigned to the preview'); },
        querySelectorAll: () => [],
    };
    const context = load({
        document: { getElementById: id => id === 'markdown-preview' ? preview : null },
        state: { editor: { getValue: () => '# Runbook\n\n<img src=x onerror=alert(1)>' } },
        ...globals,
    });
    context.setPreviewHtml = (...args) => calls.push(args);
    context.updateMarkdownPreview();
    return { calls, preview, context };
}

test('marked output goes through the sanitizer', () => {
    const parsed = [];
    const { calls, preview } = updatePreview({ marked: { parse: text => { parsed.push(text); return 'M'; } } });
    assert.deepEqual(parsed, ['# Runbook\n\n<img src=x onerror=alert(1)>']);
    assert.equal(calls.length, 1);
    assert.equal(calls[0].length, 2);
    assert.equal(calls[0][0], preview);
    assert.equal(calls[0][1], 'M');
});

test('the built-in fallback renderer goes through the sanitizer too, without a notice', () => {
    const { calls, preview, context } = updatePreview({});
    assert.equal(calls.length, 1);
    assert.equal(calls[0][0], preview);
    assert.equal(calls[0][1], context.simpleMarkdown('# Runbook\n\n<img src=x onerror=alert(1)>'));
    assert.match(calls[0][1], /<img src=x onerror=alert\(1\)>/);
    assert.equal(calls[0][2], true);
});

test('the page never assigns rendered Markdown to innerHTML', () => {
    assert.doesNotMatch(page, /preview\.innerHTML\s*=\s*(marked\.parse|simpleMarkdown)\(/);
    assert.doesNotMatch(page, /\.innerHTML\s*=\s*marked\./);
});
