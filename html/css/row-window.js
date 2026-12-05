/* row-window.js - draws only a window of the rows of a very large table.
 *
 * A browser lays out every row it draws: re-ordering a table of 50,000 port
 * rows took four to six seconds, of which the sort itself was a fraction of a
 * second. A table that names its data rows with
 * data-row-window="<class of a data row>" keeps all of its rows in the page,
 * and this module draws the first PAGE_ROWS of those that pass the filters,
 * in the order they are in. A bar under the table shows the next rows or all.
 *
 * It hides rows only with the rw-hidden class, so it composes with what else
 * hides a row and never reads as a filter: a row passes the filters unless it
 * has the hidden attribute, display:none in its own style, the tf-hidden
 * class of table-filter.js or the nfa-lifecycle-hidden class of the Analysis
 * Scope (lifecycle-scope.js). Search, filters, sorting and CSV export go on
 * working on every row. Rows that are not data rows (a detail row under a
 * port) follow the data row above them. No dependencies.
 */
(function () {
    'use strict';

    var PAGE_ROWS = 2000;
    var HIDDEN_CLASS = 'rw-hidden';
    // The classes other scripts hide a row with: the column filters and the
    // Analysis Scope.
    var FILTER_CLASSES = ['tf-hidden', 'nfa-lifecycle-hidden'];
    // Rows that say the table is empty are never part of the window.
    var PLACEHOLDER_RE = /(empty-row|no-data)/i;
    var STYLE_ID = 'rw-style';

    var states = new WeakMap();   // table -> { rowClass, limit, bar, observer }

    function injectStyle() {
        if (document.getElementById(STYLE_ID)) return;
        var style = document.createElement('style');
        style.id = STYLE_ID;
        style.textContent =
            'tr.' + HIDDEN_CLASS + ' { display: none !important; }\n' +
            '.rw-bar { display: flex; flex-wrap: wrap; align-items: center; gap: 10px;' +
            ' margin: 10px 0; padding: 8px 12px; font-size: 13px; }\n' +
            '.rw-bar[hidden] { display: none; }\n' +
            '.rw-bar .rw-note { opacity: 0.7; }\n' +
            '.rw-bar button { background: transparent; color: inherit; font: inherit;' +
            ' border: 1px solid currentColor; border-radius: 4px; padding: 4px 10px;' +
            ' cursor: pointer; opacity: 0.85; }\n' +
            '.rw-bar button:hover { opacity: 1; }\n';
        document.head.appendChild(style);
    }

    function passesFilters(row) {
        if (row.hidden) return false;
        for (var i = 0; i < FILTER_CLASSES.length; i++) {
            if (row.classList.contains(FILTER_CLASSES[i])) return false;
        }
        // Most rows have no style of their own; asking for one is the slow part.
        return !(row.hasAttribute('style') && row.style.display === 'none');
    }

    function setWindowed(row, windowed) {
        if (row.classList.contains(HIDDEN_CLASS) !== windowed) {
            row.classList.toggle(HIDDEN_CLASS, windowed);
        }
    }

    function count(number) {
        return number.toLocaleString('en-US');
    }

    function button(label, onClick) {
        var el = document.createElement('button');
        el.type = 'button';
        el.textContent = label;
        el.addEventListener('click', onClick);
        return el;
    }

    function updateBar(table, st, matched, shown) {
        var bar = st.bar;
        if (matched <= PAGE_ROWS) {
            bar.hidden = true;
            return;
        }
        var key = matched + '/' + shown + '/' + st.limit;
        bar.hidden = false;
        if (bar.dataset.state === key) return;
        bar.dataset.state = key;
        bar.textContent = '';
        var text = document.createElement('span');
        bar.appendChild(text);
        if (shown < matched) {
            text.textContent = 'Showing the first ' + count(shown) + ' of ' + count(matched) + ' rows.';
            var next = Math.min(PAGE_ROWS, matched - shown);
            bar.appendChild(button('Show next ' + count(next), function () {
                st.limit = shown + next;
                apply(table);
            }));
            bar.appendChild(button('Show all ' + count(matched), function () {
                st.limit = Infinity;
                apply(table);
            }));
            var note = document.createElement('span');
            note.className = 'rw-note';
            note.textContent = 'Search, filters, sorting and CSV cover every row.';
            bar.appendChild(note);
        } else {
            text.textContent = 'Showing all ' + count(matched) + ' rows.';
            bar.appendChild(button('Show the first ' + count(PAGE_ROWS) + ' only', function () {
                st.limit = PAGE_ROWS;
                apply(table);
            }));
        }
    }

    function apply(table) {
        var st = states.get(table);
        if (!st) return;
        var matched = 0;
        var shown = 0;
        var bodies = table.tBodies;
        for (var b = 0; b < bodies.length; b++) {
            var rows = bodies[b].rows;
            var above = false;   // is the data row above this one outside the window?
            for (var i = 0; i < rows.length; i++) {
                var row = rows[i];
                if (row.classList.contains(st.rowClass)) {
                    above = false;
                    if (passesFilters(row)) {
                        matched++;
                        if (matched > st.limit) above = true;
                        else shown++;
                    }
                    setWindowed(row, above);
                } else if (PLACEHOLDER_RE.test(row.className)) {
                    setWindowed(row, false);
                } else {
                    setWindowed(row, above);
                }
            }
        }
        updateBar(table, st, matched, shown);
        // What this pass changed is not a reason for another pass.
        st.observer.takeRecords();
    }

    function attach(table) {
        if (!table || states.has(table)) return;
        var rowClass = (table.getAttribute('data-row-window') || '').trim();
        if (!rowClass) return;
        injectStyle();
        var bar = document.createElement('div');
        bar.className = 'rw-bar';
        bar.hidden = true;
        table.insertAdjacentElement('afterend', bar);
        var st = { rowClass: rowClass, limit: PAGE_ROWS, bar: bar, observer: null };
        st.observer = new MutationObserver(function () { apply(table); });
        states.set(table, st);
        // Rows that arrive, leave or move, and everything a filter does to a row.
        st.observer.observe(table, {
            childList: true, subtree: true,
            attributes: true, attributeFilter: ['style', 'class', 'hidden']
        });
        apply(table);
    }

    function scan() {
        var tables = document.querySelectorAll('table[data-row-window]');
        for (var i = 0; i < tables.length; i++) attach(tables[i]);
    }

    window.RowWindow = {
        PAGE_ROWS: PAGE_ROWS,
        attach: attach,
        refresh: function (table) { if (table) apply(table); else scan(); },
        isWindowed: function (row) { return row.classList.contains(HIDDEN_CLASS); }
    };

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', scan);
    } else {
        scan();
    }
})();
