/* csv-file.js - a downloaded CSV that opens in columns in the reader's Excel.
 *
 * Excel splits a line at the list separator of its region. Where numbers have
 * a decimal comma that is the semicolon: a file with commas opened with every
 * line in column A. There it also reads 3.30 as a date, 1.234 as a thousand,
 * and the release 5.11.3 as a day in 2003. So a browser whose language writes
 * 1,1 gets semicolons and decimal commas. The mark at the start tells Excel
 * that the text is UTF-8. Rack units, 6-7, are a day in June in every language.
 *
 * A name that a switch or a server chose can begin like a formula. It gets the
 * apostrophe with which Excel keeps a text a text; a number with a sign does not.
 *
 * nfaCSV(text) makes the file from CSV text with commas. The addresses under
 * /monitor-results/export/ are for programs and always have commas.
 */
(function (root) {
    'use strict';

    function field(text) {
        var value = /^"[^]*"$/.test(text) ? text.slice(1, -1).replace(/""/g, '"') : text;
        if (/^-?\d{1,3}(,\d{3})+(\.\d+)?$/.test(value)) return value.replace(/,/g, '').replace('.', ',');
        if (/^-?\d+\.\d+(e[-+]?\d+)?%?$/i.test(value)) return value.replace('.', ',');
        // A no-break space keeps a release (5.11.3) a text
        if (/^\d{1,2}\.\d{1,2}\.\d{1,4}$/.test(value)) return value + '\u00a0';
        return text === value && /;/.test(text) ? '"' + text.replace(/"/g, '""') + '"' : units(text);
    }

    // and rack units (6-7)
    function units(text) { return text.replace(/^"?(\d{1,2}-\d{1,2})"?$/, '$1\u00a0'); }

    function noFormula(text) {
        // Harmless: "-40 °C", "-2.20 (L4)", "+3/−1 lines — + interface swp1", dashes
        return /^"?\s*([=@]|[+-](?!\d[\d\s.,%°A-Za-z\/\u2212-]*"?$|[\d.]+ \(L\d+\)"?$|\d+\/\u2212\d+ lines|-*"?$)[^"])/.test(text)
            ? text.replace(/^"?/, "$&'") : text;
    }

    function cells(csv, separator, change) {
        return csv.replace(/("(?:[^"]|"")*"(?=[,\r\n]|$)|[^,\r\n]*)(,?)/g, function (_, text, comma) {
            return change(noFormula(text)) + (comma && separator);
        });
    }

    // What the page says above its table, in a file that begins with such lines: which
    // switches were not read, and that an Analysis Scope leaves out the others.
    function notes(csv) {
        var lines = [], scope = root.NFALifecycleScope;
        if (csv.charAt(0) !== '#' || !root.document) return '';
        if (scope && !/^# Analysis Scope/m.test(csv)) lines.push('Analysis Scope: ' + scope.label());
        Array.prototype.forEach.call(root.document.querySelectorAll('.coverage-banner'), function (banner) {
            if (banner.getClientRects().length) lines.push(banner.textContent);
        });
        return lines.map(function (line) { return '# ' + line.replace(/\s+/g, ' ').trim() + '\n'; }).join('');
    }

    root.nfaCSV = function (csv) {
        csv = notes(csv) + csv;
        var comma = (1.1).toLocaleString(root.navigator.language).indexOf(',') > 0;
        csv = comma ? cells(csv, ';', field) : cells(csv, ',', units);
        return new root.Blob(['\ufeff', csv], { type: 'text/csv;charset=utf-8' });
    };
})(window);
