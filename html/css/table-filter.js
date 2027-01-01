/* table-filter.js - Excel-style per-column header filters for nfa tables.
 * Auto-attaches to any table containing th.sortable, plus table[data-filterable].
 * Hides rows only via the .tf-hidden class so it composes with page-level
 * filters that use row.style.display. Optional data-filter-label displays an
 * alias while data-filter remains the stable selection key. No dependencies.
 */
(function () {
    'use strict';

    var MAX_LIST = 300;          // checkbox entries rendered without a search term
    var NON_DATA_RE = /(detail|details|empty-row|no-data)/i;

    var tableStates = new WeakMap();   // table -> { filters: Map<col, Set<string>> }
    var registry = {};                 // table key -> filters Map (survives re-render)
    var openPopup = null;              // { el, th, table, col }
    var tfSeq = 0;

    function tableKey(table) {
        if (table.id) return 'id:' + table.id;
        if (table.dataset.tfId) return 'tf:' + table.dataset.tfId;
        table.dataset.tfId = String(++tfSeq);
        return 'tf:' + table.dataset.tfId;
    }

    function getState(table) {
        var st = tableStates.get(table);
        if (!st) {
            var key = tableKey(table);
            st = { filters: registry[key] || new Map() };
            registry[key] = st.filters;
            tableStates.set(table, st);
        }
        return st;
    }

    function isDataRow(row, table) {
        if (!row.parentElement || row.parentElement.tagName !== 'TBODY') return false;
        if (NON_DATA_RE.test(row.className)) return false;
        var first = row.cells[0];
        if (first && first.colSpan > 1) {
            var headCells = headerRow(table);
            if (headCells && first.colSpan >= headCells.cells.length - 1) return false;
        }
        return true;
    }

    function headerRow(table) {
        var thead = table.tHead;
        if (!thead || !thead.rows.length) return null;
        return thead.rows[thead.rows.length - 1];
    }

    function cellValue(row, col) {
        var cell = row.cells[col];
        if (!cell) return '';
        // data-filter (optional) provides a human-readable funnel label for
        // cells whose data-sort holds a machine key (severity rank, age). A
        // time of a report (local-time.js) needs none: its text is the label.
        var data = cell.dataset || {};
        var time = data.sort && cell.querySelector('nfa-time');
        var v = time ? time.textContent : data.filter || data.sort || cell.textContent;
        return v.replace(/\s+/g, ' ').trim();
    }

    function dataRows(table) {
        var rows = [];
        var bodies = table.tBodies;
        for (var b = 0; b < bodies.length; b++) {
            var trs = bodies[b].rows;
            for (var i = 0; i < trs.length; i++) {
                if (isDataRow(trs[i], table)) rows.push(trs[i]);
            }
        }
        return rows;
    }

    // Somebody who takes a few ticks away leaves these values out: the others were
    // not chosen one by one, and a value that comes with a refresh is shown.
    function passes(set, value) {
        return set.without ? !set.without.has(value) : set.has(value);
    }

    function applyFilters(table) {
        var st = getState(table);
        var filters = st.filters;
        // Fast path for the common no-filter case: pages that hydrate rows
        // in chunks (BER/optical/flap/PFC) trigger the mutation observer per
        // chunk, and a full-table pass on 60k+ rows per chunk adds seconds.
        // Only skip while no filter has ever hidden a row on this table;
        // clearing the last filter still runs one full pass to unhide.
        if (filters.size === 0 && !st.hadActiveFilters) {
            updateButtons(table);
            return;
        }
        st.hadActiveFilters = filters.size > 0;
        var bodies = table.tBodies;
        for (var b = 0; b < bodies.length; b++) {
            var trs = bodies[b].rows;
            var parentHidden = false;
            for (var i = 0; i < trs.length; i++) {
                var row = trs[i];
                if (!isDataRow(row, table)) {
                    // glue: non-data rows follow visibility of the preceding data
                    // row, but for a note about the whole table
                    if (!row.classList.contains('tf-always')) row.classList.toggle('tf-hidden', parentHidden);
                    continue;
                }
                var hide = false;
                filters.forEach(function (set, col) {
                    if (hide || !set) return;
                    if (!passes(set, cellValue(row, col))) hide = true;
                });
                row.classList.toggle('tf-hidden', hide);
                parentHidden = hide;
            }
        }
        updateButtons(table);
    }

    function updateButtons(table) {
        var st = getState(table);
        var head = headerRow(table);
        if (!head) return;
        for (var i = 0; i < head.cells.length; i++) {
            var btn = head.cells[i].querySelector('.tf-btn');
            if (btn) {
                btn.classList.toggle('tf-active', st.filters.has(i));
            }
        }
    }

    var FUNNEL_SVG = '<svg viewBox="0 0 16 16" width="12" height="12" aria-hidden="true">' +
        '<path fill="currentColor" d="M1.5 2h13a.5.5 0 0 1 .39.812L10 9.05V13.5a.5.5 0 0 1-.276.447' +
        'l-3 1.5A.5.5 0 0 1 6 15V9.05L1.11 2.812A.5.5 0 0 1 1.5 2z"/></svg>';

    function injectButtons(table) {
        var head = headerRow(table);
        if (!head) return;
        for (var i = 0; i < head.cells.length; i++) {
            var th = head.cells[i];
            if (th.querySelector('.tf-btn')) continue;
            if (/^(actions)?$/i.test(th.textContent.trim())) continue;   // nothing to filter by
            var btn = document.createElement('button');
            btn.type = 'button';
            btn.className = 'tf-btn';
            btn.setAttribute('aria-label', 'Filter column');
            btn.title = 'Filter';
            btn.innerHTML = FUNNEL_SVG;
            th.classList.add('tf-th');
            th.appendChild(btn);
        }
        updateButtons(table);
    }

    /* ---------- popup ---------- */

    function closePopup() {
        if (openPopup) {
            openPopup.el.remove();
            openPopup = null;
        }
    }

    function collectOptions(table, col) {
        var rows = dataRows(table);
        var seen = new Map();
        for (var i = 0; i < rows.length; i++) {
            // Keep in-scope options available even when unchecked or offscreen.
            if (rows[i].classList.contains('nfa-lifecycle-hidden')) continue;
            var value = cellValue(rows[i], col);
            var cell = rows[i].cells[col];
            // Opt in to a display label without changing the selection key.
            // This keeps a selected device/port stable when aliases are toggled.
            var label = cell && cell.dataset && cell.dataset.filterLabel;
            label = label ? label.replace(/\s+/g, ' ').trim() : value;
            if (!seen.has(value)) seen.set(value, label || value);
        }
        var labelCounts = new Map();
        seen.forEach(function (label) {
            labelCounts.set(label, (labelCounts.get(label) || 0) + 1);
        });
        var options = [];
        seen.forEach(function (label, value) {
            options.push({ value: value, label: label,
                display: labelCounts.get(label) > 1
                    ? label + ' (' + value + ')' : label });
        });
        options.sort(function (a, b) {
            if (a.value === '') return -1;
            if (b.value === '') return 1;
            return a.label.localeCompare(b.label, undefined, { numeric: true, sensitivity: 'base' }) ||
                a.value.localeCompare(b.value, undefined, { numeric: true, sensitivity: 'base' });
        });
        return options;
    }

    function openFilterPopup(th, table) {
        var col = th.cellIndex;
        if (openPopup && openPopup.th === th) { closePopup(); return; }
        closePopup();

        var st = getState(table);
        var active = st.filters.get(col) || null;   // null => no filter (all)
        var options = collectOptions(table, col);
        var values = options.map(function (option) { return option.value; });

        var popup = document.createElement('div');
        popup.className = 'tf-popup';
        popup.innerHTML =
            '<input type="text" class="tf-search" placeholder="Search...">' +
            '<div class="tf-actions">' +
            '<a href="#" class="tf-select-all">Select all</a>' +
            '<a href="#" class="tf-clear">Clear</a>' +
            '</div>' +
            '<div class="tf-list"></div>';
        document.body.appendChild(popup);

        var searchEl = popup.querySelector('.tf-search');
        var listEl = popup.querySelector('.tf-list');

        function found() {
            var term = searchEl.value.trim().toLowerCase();
            return options.filter(function (option) {
                return !term || option.value.toLowerCase().indexOf(term) !== -1 ||
                    option.label.toLowerCase().indexOf(term) !== -1;
            });
        }

        function renderList() {
            var shown = found();
            var capped = false;
            if (shown.length > MAX_LIST) { shown = shown.slice(0, MAX_LIST); capped = true; }
            var html = '';
            if (!values.length) {
                html = '<div class="tf-note">(no values)</div>';
            } else {
                if (capped) {
                    html += '<div class="tf-note">' + values.length +
                        ' values — type to narrow down</div>';
                }
                for (var i = 0; i < shown.length; i++) {
                    var v = shown[i].value;
                    var label = shown[i].display;
                    var checked = active === null || passes(active, v);
                    html += '<label class="tf-item"><input type="checkbox" value="' +
                        v.replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/</g, '&lt;') +
                        '"' + (checked ? ' checked' : '') + '> <span>' +
                        (v === '' ? '(Blanks)'
                            : label.replace(/&/g, '&amp;').replace(/</g, '&lt;')) +
                        '</span></label>';
                }
            }
            listEl.innerHTML = html;
        }

        function applyFromList() {
            var boxes = listEl.querySelectorAll('input[type=checkbox]');
            var term = searchEl.value.trim();
            // Intersect the persisted set with the values currently in the
            // table: stale members surviving a tbody re-render must not
            // inflate next.size into the everything-selected guard below.
            // An explicitly-empty persisted set stays empty (hide-all).
            var next = active === null
                ? new Set(values)
                : new Set(values.filter(function (v) { return passes(active, v); }));
            boxes.forEach(function (cb) {
                if (cb.checked) next.add(cb.value); else next.delete(cb.value);
            });
            // no-op guard: everything selected and no search restriction => remove filter
            if (!term && next.size >= values.length) {
                st.filters.delete(col);
                active = null;
            } else {
                var out = values.filter(function (v) { return !next.has(v); });
                if (active === null || active.without) {
                    // Of what was left out before, some may not be in the table at this moment
                    next.without = new Set(out.concat(Array.from((active && active.without) || []).filter(function (v) {
                        return values.indexOf(v) < 0;
                    })));
                }
                st.filters.set(col, next);
                active = next;
            }
            applyFilters(table);
        }

        searchEl.addEventListener('input', renderList);
        listEl.addEventListener('change', applyFromList);
        popup.querySelector('.tf-select-all').addEventListener('click', function (e) {
            e.preventDefault();
            // While a search is typed, "all" is what it finds
            var all = searchEl.value.trim() ? found() : null;
            if (all && !all.length) return;
            active = all && new Set(all.map(function (option) { return option.value; }));
            if (active) st.filters.set(col, active); else st.filters.delete(col);
            applyFilters(table);
            renderList();
        });
        popup.querySelector('.tf-clear').addEventListener('click', function (e) {
            e.preventDefault();
            st.filters.set(col, new Set());
            active = st.filters.get(col);
            applyFilters(table);
            renderList();
        });
        popup.addEventListener('click', function (e) { e.stopPropagation(); });

        renderList();

        // position under the header cell, clamped to viewport
        var rect = th.getBoundingClientRect();
        popup.style.top = Math.max(4, Math.min(rect.bottom + 2, window.innerHeight - popup.offsetHeight - 8)) + 'px';
        var left = Math.max(4, Math.min(rect.left, window.innerWidth - popup.offsetWidth - 8));
        popup.style.left = left + 'px';

        openPopup = { el: popup, th: th, table: table, col: col };
        searchEl.focus();
    }

    /* ---------- attach / observe ---------- */

    function attach(table) {
        if (!table || table.dataset.tfAttached === '1') { if (table) injectButtons(table); return; }
        table.dataset.tfAttached = '1';
        getState(table);
        injectButtons(table);
        applyFilters(table);

        // survive tbody/thead re-renders on dynamic pages
        var observer = new MutationObserver(function (muts) {
            for (var i = 0; i < muts.length; i++) {
                if (muts[i].addedNodes.length || muts[i].removedNodes.length) {
                    injectButtons(table);
                    applyFilters(table);
                    return;
                }
            }
        });
        observer.observe(table, { childList: true, subtree: true });
    }

    function scan(root) {
        var tables = (root || document).querySelectorAll('table');
        tables.forEach(function (t) {
            if (t.dataset.tfAttached === '1') return;
            if (t.hasAttribute('data-filterable') || t.querySelector('th.sortable')) attach(t);
        });
    }

    document.addEventListener('click', function (e) {
        var btn = e.target.closest ? e.target.closest('.tf-btn') : null;
        if (btn) {
            e.preventDefault();
            e.stopPropagation();
            var th = btn.closest('th');
            var table = btn.closest('table');
            if (th && table) openFilterPopup(th, table);
            return;
        }
        if (openPopup && !openPopup.el.contains(e.target)) closePopup();
        // It took back the card and left a filtered column: 9 of 790 rows, and no word of it
        var all = e.target.closest ? e.target.closest('.filter-info button') : null;
        if (all && /^\s*show all\s*$/i.test(all.textContent)) {
            document.querySelectorAll('table[data-tf-attached="1"]').forEach(function (table) {
                if (getState(table).filters.size) window.TableFilter.clearAll(table);
            });
        }
    }, true);

    document.addEventListener('keydown', function (e) {
        if (e.key === 'Escape') closePopup();
    });

    // A name copied from a terminal brings a blank along, and the device box (select2)
    // found nothing for it. The filters of the columns never minded.
    document.addEventListener('input', function (e) {
        if (e.inputType === 'insertFromPaste' && e.target.matches && e.target.matches('.select2-search__field')) {
            e.target.value = e.target.value.trim();
        }
    }, true);

    // ── the keyboard ──
    // A row that opens its details by a click opens them with Enter or the space bar as well. Each
    // table has one stop of the Tab key, its first row; the arrows lead from there to the others.
    var OPENS = 'tr[onclick], tr.lldp-clickable, tr.port-row, tr.incident, #rtt tbody > tr[data-device]';

    function shown(row) { return row.getClientRects().length > 0; }

    function setStop(table) {
        var stop = table.querySelector('tr[tabindex="0"]');
        if (stop && shown(stop)) return;
        if (stop) stop.removeAttribute('tabindex');
        for (var b = 0; b < table.tBodies.length; b++) {
            for (var row = table.tBodies[b].rows[0]; row; row = row.nextElementSibling) {
                if (row.matches(OPENS) && shown(row)) { row.tabIndex = 0; return; }
            }
        }
    }

    document.addEventListener('keydown', function (e) {
        if (e.key === 'Tab') {      // rows were filtered, sorted or drawn again since the last one
            document.querySelectorAll('table').forEach(setStop);
            return;
        }
        var row = e.target;         // a link or a button in a row keeps its own keys
        if (e.defaultPrevented || !row.matches || !row.matches(OPENS)) return;
        if (e.key === 'Enter' || e.key === ' ') {
            row.click();
        } else if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
            var next = row;
            do {
                next = e.key === 'ArrowDown' ? next.nextElementSibling : next.previousElementSibling;
            } while (next && !(next.matches(OPENS) && shown(next)));
            if (next) {
                row.removeAttribute('tabindex');
                next.tabIndex = 0;
                next.focus();
            }
        } else {
            return;
        }
        e.preventDefault();
    });

    window.TableFilter = {
        attach: attach,
        refresh: function (table) {
            if (table) { injectButtons(table); applyFilters(table); }
            else scan();
        },
        clearAll: function (table, cols) {   // cols: only these columns
            var st = getState(table);
            if (cols) cols.forEach(function (col) { st.filters.delete(col); });
            else st.filters.clear();
            applyFilters(table);
        },
        isHidden: function (row) { return row.classList.contains('tf-hidden'); }
    };

    function init() {
        scan();
        // late-rendered tables (client-side pages building tables after load)
        var bodyObserver = new MutationObserver(function () { scan(); });
        bodyObserver.observe(document.body, { childList: true, subtree: true });
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', init);
    } else {
        init();
    }
})();
