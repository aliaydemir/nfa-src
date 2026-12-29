/* csv-file.js - a downloaded CSV that opens in columns in the reader's Excel.
 *
 * Excel splits a line at the list separator of its region. Where numbers have
 * a decimal comma that is the semicolon: a file with commas opened with every
 * line in column A. There it also reads 3.30 as a date, 1.234 as a thousand,
 * and the release 5.11.3 as a day in 2003. So a browser whose language writes
 * 1,1 gets semicolons and decimal commas. The mark at the start tells Excel
 * that the text is UTF-8.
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
        // A no-break space keeps a release (5.11.3) or rack units (6-7) a text
        if (/^\d{1,2}(\.\d{1,2}\.\d{1,4}|-\d{1,2})$/.test(value)) return value + '\u00a0';
        return text === value && /;/.test(text) ? '"' + text.replace(/"/g, '""') + '"' : text;
    }

    function withDecimalComma(csv) {
        return csv.replace(/("(?:[^"]|"")*"(?=[,\r\n]|$)|[^,\r\n]*)(,?)/g, function (_, text, comma) {
            return field(text) + (comma && ';');
        });
    }

    root.nfaCSV = function (csv) {
        var comma = (1.1).toLocaleString(root.navigator.language).indexOf(',') > 0;
        return new root.Blob(['\ufeff', comma ? withDecimalComma(csv) : csv], { type: 'text/csv;charset=utf-8' });
    };
})(window);
