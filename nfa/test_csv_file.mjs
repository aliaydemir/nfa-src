// csv-file.js: a downloaded CSV opens in columns in the Excel of the reader.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const read = (name) => fs.readFileSync(new URL(`../${name}`, import.meta.url), 'utf8');

function file(language, csv, page) {
    const window = { ...page, navigator: { language }, Blob: class { constructor(parts, options) { this.text = parts.join(''); this.type = options.type; } } };
    vm.runInNewContext(read('html/css/csv-file.js'), { window });
    const blob = window.nfaCSV(csv);
    assert.equal(blob.type, 'text/csv;charset=utf-8');
    assert.equal(blob.text[0], '\ufeff');
    return blob.text.slice(1);
}

test('commas stay where numbers have a decimal point', () => {
    const csv = 'Device,Rx (dBm)\r\n"leaf, 01",1.5\r\n';
    for (const language of ['en-US', 'en-GB', 'ja-JP', 'ar-EG', undefined]) {
        assert.equal(file(language, csv), csv);
        // Rack units are a day in June for every Excel; a port, a date and a range of three digits are none
        assert.equal(file(language, 'R1,6-7,"1-8",swp1-2,2026-12-29,100-200,5.11.3\n'), 'R1,6-7\u00a0,1-8\u00a0,swp1-2,2026-12-29,100-200,5.11.3\n');
    }
});

test('a file that begins with notes has what the page says of its switches', () => {
    // "Rows exported: 54 of 54", of a fabric with 55 switches, 40 of them outside of the scope
    const banner = (textContent, seen) => ({ textContent, getClientRects: () => seen ? [{}] : [] });
    const page = { NFALifecycleScope: { label: () => 'NS' }, document: { querySelectorAll: selector => selector === '.coverage-banner'
        ? [banner('\n  Partial collection:\n  leaf-07 was not read ', true), banner('hidden', false)] : [] } };
    const csv = '# Rows exported: 14 of 14\nDevice\nleaf-01\n', partial = '# Partial collection: leaf-07 was not read\n';
    assert.equal(file('en-US', csv, page), '# Analysis Scope: NS\n' + partial + csv);
    assert.equal(file('en-US', '# Analysis Scope: NS\n' + csv, page), partial + '# Analysis Scope: NS\n' + csv);
    assert.equal(file('en-US', 'Device\nleaf-01\n', page), 'Device\nleaf-01\n');      // a program may read the first line
    assert.equal(file('en-US', csv, { document: { querySelectorAll: () => [] } }), csv);
});

test('a language with a decimal comma gets semicolons and its own numbers', () => {
    for (const language of ['tr-TR', 'tr', 'de-DE', 'fr-FR', 'ru-RU', 'es-ES']) {
        assert.equal(file(language, 'a,b,c\n1,2,3\n'), 'a;b;c\n1;2;3\n');
    }
    const cells = [
        ['3.30', '3,30'], ['"3.30"', '3,30'], ['-1.25', '-1,25'], ['1.2e-12', '1,2e-12'], ['12.5%', '12,5%'],
        ['"51,234"', '51234'], ['"1,234,567.5"', '1234567,5'], ['100', '100'], ['', ''], ['""', '""'],
        // What only looks like a number
        ['10.0.0.1', '10.0.0.1'], ['swp1,2', 'swp1;2'], ['"swp1, swp2"', '"swp1, swp2"'], ['3.30 V', '3.30 V'],
        ["'-1.25", "'-1.25"], ['2026-12-29 14:05', '2026-12-29 14:05'], ['5.11.3', '5.11.3\u00a0'], ['"5.9.1"', '5.9.1\u00a0'], ['6-7', '6-7\u00a0'],
        // The new separator, quotes and line ends inside a cell
        ['# only port=1; vendor=x', '"# only port=1; vendor=x"'], ['"a;b"', '"a;b"'], ['"say ""no"", twice"', '"say ""no"", twice"'],
        ['"two\r\nlines, one cell"', '"two\r\nlines, one cell"'], ['5" pipe; long', '"5"" pipe; long"'],
    ];
    for (const [cell, wanted] of cells) {
        assert.equal(file('tr-TR', `x,${cell},y\r\n${cell},z`), `x;${wanted};y\r\n${wanted};z`, cell);
    }
});

test('a name that begins like a formula stays a text', () => {
    for (const language of ['en-US', 'tr-TR']) {
        const end = language === 'en-US' ? ',' : ';';
        for (const cell of ['=HYPERLINK("http://x")', '@SUM(1)', "-1+cmd|' /C calc'!A0", '+1/HYPERLINK("http://x")', '-2.20 (L4)+A1', '-1 (A1)', '+1-WEBSERVICE(L4)', '+0/HYPERLINK(L7)', '-1-INDIRECT(L2)', '+cmd|x!A1', '-A1', ' =1+1', '\t=1', '- ar.rep = 0', '+1*2']) {
            const quoted = `"${cell.replace(/"/g, '""')}"`;
            assert.equal(file(language, `a,${quoted},b\n`), `a${end}"'${quoted.slice(1)}${end}b\n`, cell);
            if (!/[",]/.test(cell)) assert.equal(file(language, `a,${cell}`), `a${end}'${cell}`, cell);
        }
        // What the pages write themselves
        for (const cell of ['-', '--', '"-"', '-5', '+3', '-40 °C', '-5 dBm', '+1/\u22121 lines', '"+3/\u22121 lines \u2014 + nv set (""x""), y"', '-2.20 (L4)', '-40.00 (L16)',
            '"-7 dBm"', '-1e-15', "'=1", 'a=b', 'swp1-2', ''])
            assert.equal(file(language, `a,${cell},b`), `a${end}${cell}${end}b`, cell);
        assert.equal(file(language, 'x,-5.25,-3.1 dBm'), language === 'en-US' ? 'x,-5.25,-3.1 dBm' : 'x;-5,25;-3.1 dBm');
    }
});

test('every page that makes such a file loads the script', () => {
    const pages = [...fs.readdirSync(new URL('../html', import.meta.url)).map((name) => `html/${name}`),
        ...['main.html', 'v2.html', 'v3.html'].map((name) => `html/topology/${name}`),
        ...fs.readdirSync(new URL('.', import.meta.url)).filter((name) => !name.startsWith('test_')).map((name) => `nfa/${name}`)]
        .filter((name) => /\.(html|py)$/.test(name));
    let users = 0;
    for (const name of pages) {
        const page = read(name);
        assert.doesNotMatch(page, /new Blob\([^)]*text\/csv/, name);
        if (/nfaCSV\(|map-lists\.js|\/css\/bmc\.js/.test(page) && name !== 'nfa/mlag_analysis.py') {
            users += 1;
            assert.match(page, /<script src="\/css\/csv-file\.js\?v=/, name);
        }
    }
    assert.equal(users, 26);
});
