/* The sheet under the drawing that lists the wiring problems and the changes
 * between scans, the same on every topology page. What is listed comes from
 * map-tools.js; this file only shows it. Names are written as text, never as
 * markup: they come from LLDP.
 *
 *   const lists = TopologyMapLists.create({
 *       stage,                      the element the drawing is in
 *       model: () => S.model,       TopologyV2Layout.buildModel(data), or null
 *       data: () => S.data,         topology.js
 *       place: (name) => ({ rack, unit }),
 *       pick: (row) => ...,         show row.a.device (and row.b.device) on the map
 *       changed: (kind) => ...,     'problems', 'changes' or '' after open/close
 *   });
 *   lists.toggle('problems'); lists.refresh(); lists.close();
 *   lists.covered               how much of the drawing's lower edge it hides, in px
 *
 * A page with a panel at the right sets --lists-right on the stage while the
 * panel is open, so that the two stand side by side.
 */
(function (root) {
    'use strict';

    const ROWS = 300;               // drawn at once; the CSV always has them all
    const KINDS = {
        problems: { title: 'Wiring problems', file: 'nfa-wiring-problems' },
        changes: { title: 'Changes', file: 'nfa-topology-changes' },
    };
    const PROBLEM_KINDS = [['missing', 'Missing'], ['unexpected', 'Unexpected'], ['nolldp', 'No LLDP'], ['unreachable', 'Unreachable'], ['stranger', 'Not on this map']];
    const CHANGE_KINDS = [['lost', 'Went missing'], ['unexpected', 'Unexpected'], ['returned', 'Returned'], ['added', 'Added'],
        ['removed', 'Removed'], ['quiet', 'LLDP on/off'], ['flapped', 'Came back']];
    const WINDOWS = [['', 'Last scan'], ['86400', 'Last 24 hours'], ['604800', 'Last 7 days']];
    const TONE = { missing: 'missing', unreachable: 'missing', lost: 'missing', unexpected: 'unexpected', nolldp: 'nolldp',
        quiet: 'nolldp', returned: 'ok', added: 'ok' };

    const CSS = `
        .nfa-lists {
            position: absolute; left: 12px; right: var(--lists-right, 12px); bottom: 12px; max-height: min(46%, 380px); z-index: 14;
            display: none; flex-direction: column; background: rgba(25, 31, 40, .98); color: #e8eaed;
            border: 1px solid #3a4049; border-radius: 8px; box-shadow: 0 10px 30px rgba(0, 0, 0, .45); font-size: 12.5px;
        }
        .nfa-lists.open { display: flex; }
        .nfa-lists header { display: flex; align-items: center; gap: 6px 10px; flex-wrap: wrap; padding: 9px 12px; border-bottom: 1px solid #3a4049; }
        .nfa-lists h2 { font-size: 14px; font-weight: 600; color: #fff; margin: 0; }
        .nfa-lists .sub { color: #a5b0bf; font-size: 12px; }
        .nfa-lists .push { flex: 1; }
        .nfa-lists button, .nfa-lists select, .nfa-lists input {
            background: #272e38; color: #e8eaed; border: 1px solid #3b4552; border-radius: 5px; padding: 4px 9px; font: inherit;
            color-scheme: dark;
        }
        .nfa-lists button { cursor: pointer; }
        .nfa-lists button:hover { border-color: #97c954; }
        .nfa-lists :is(button, select, input):focus-visible { outline: none; border-color: #76b900; }
        .nfa-lists input { width: 150px; }
        .nfa-lists .chip { background: none; border-color: transparent; color: #b6c1ce; padding: 3px 7px; }
        .nfa-lists .chip b { color: #e8eaed; font-weight: 600; }
        .nfa-lists .chip.on { background: #303946; border-color: #4a5667; color: #fff; }
        .nfa-lists .shut { background: none; border-color: transparent; font-size: 18px; line-height: 1; padding: 2px 7px; color: #a5b0bf; }
        .nfa-lists .body { flex: 0 1 auto; min-height: 0; overflow: auto; container-type: inline-size; }
        .nfa-lists table { width: 100%; border-collapse: collapse; }
        .nfa-lists th {
            position: sticky; top: 0; background: #1d242e; color: #a5b0bf; font-weight: 500; text-align: left; padding: 6px 10px; white-space: nowrap;
        }
        .nfa-lists td { padding: 5px 10px; border-top: 1px solid #2c343f; vertical-align: top; }
        .nfa-lists td.name { white-space: nowrap; }
        .nfa-lists td:last-child { min-width: 190px; }
        .nfa-lists td small { color: #a5b0bf; font-size: 11.5px; margin-left: 6px; }
        .nfa-lists tbody tr { cursor: pointer; }
        .nfa-lists tbody tr:hover td { background: #232c38; }
        .nfa-lists tbody tr.at td { background: #2b3848; }
        .nfa-lists td button { background: none; border: 0; padding: 0; font-weight: 600; color: inherit; text-align: left; }
        .nfa-lists td button:focus-visible { outline: 1px solid #76b900; outline-offset: 2px; }
        .nfa-lists .t-missing { color: #ff6b7c; }
        .nfa-lists .t-unexpected { color: #ffd43b; }
        .nfa-lists .t-nolldp { color: #4fc3f7; }
        .nfa-lists .t-ok { color: #9bd438; }
        .nfa-lists .none { padding: 18px 12px; color: #a5b0bf; line-height: 1.5; }
        /* The panel of a device takes a third of a laptop's window: the note says what is wrong */
        @container (max-width: 820px) { .nfa-lists .wide { display: none; } }
        @media (max-width: 700px) { .nfa-lists { left: 6px; right: 6px; bottom: 6px; max-height: 56%; } .nfa-lists .wide { display: none; } }`;

    const el = (tag, attrs, text) => {
        const node = document.createElement(tag);
        Object.keys(attrs || {}).forEach((key) => node.setAttribute(key, attrs[key]));
        if (text != null) node.textContent = text;
        return node;
    };

    const create = ({ stage, model, data, place, pick, changed }) => {
        const T = root.TopologyMapTools;
        if (!document.getElementById('nfa-lists-style')) document.head.appendChild(el('style', { id: 'nfa-lists-style' }, CSS));
        const sheet = el('section', { class: 'nfa-lists', 'aria-label': 'Topology list' });
        const head = el('header'), body = el('div', { class: 'body', tabindex: '-1' });
        const title = el('h2'), sub = el('span', { class: 'sub' }), chips = el('span', { role: 'group', 'aria-label': 'Show only' });
        const period = el('select', { 'aria-label': 'Time looked at' });
        WINDOWS.forEach(([value, label]) => period.appendChild(el('option', { value }, label)));
        const filter = el('input', { type: 'search', placeholder: 'Filter…', 'aria-label': 'Filter the list', autocomplete: 'off', spellcheck: 'false' });
        const save = el('button', { type: 'button', title: 'Download the listed rows for a spreadsheet' }, 'CSV ↓');
        const shut = el('button', { type: 'button', class: 'shut', title: 'Close', 'aria-label': 'Close' }, '×');
        head.append(title, period, chips, el('span', { class: 'push' }), sub, filter, save, shut);
        sheet.append(head, body);
        stage.appendChild(sheet);
        // The page under the sheet turns, drags and zooms on the same events.
        ['pointerdown', 'wheel', 'dblclick', 'contextmenu'].forEach((type) => sheet.addEventListener(type, (event) => event.stopPropagation()));

        let kind = '', only = '', shownRows = [], at = null;
        const both = (row) => [row.a.device, row.a.port, row.b && row.b.device, row.b && row.b.port].filter(Boolean).join('\u0000');
        const words = (row) => [row.label, row.a.device, row.a.port, row.a.rack, row.b && row.b.device, row.b && row.b.port,
            row.b && row.b.rack, row.note].filter(Boolean).join(' ').toLowerCase();

        const collect = () => {
            const graph = model(), source = data();
            if (!graph || !source) return { rows: [], counts: {}, kinds: PROBLEM_KINDS };
            if (kind === 'problems') {
                const rows = T.problems(graph, { placeOf: place, sinceOf: T.sinceIndex(source) });
                // A list of its own under this one: who looks for a problem does not read through the servers of a plan without servers
                const others = T.strangers(source, { placeOf: place });
                if (only === 'stranger' && !others.length) only = '';
                return { rows: only === 'stranger' ? others : rows, counts: { ...T.problemCounts(rows), stranger: others.length },
                         kinds: PROBLEM_KINDS, of: (row) => row.state };
            }
            const seconds = Number(period.value), made = Number(source.generatedEpoch) || 0;
            const endpoint = (name) => !!(graph.nodes.get(name) || {}).endpoint;
            const found = T.changes(source, seconds ? { since: made - seconds, endpoint } : { endpoint });
            return { ...found, found, kinds: CHANGE_KINDS, of: (row) => row.kind };
        };
        const placeText = (end) => [end.rack, end.unit && 'U' + String(end.unit).replace(/^u/i, '')].filter(Boolean).join(' · ');
        const nameCell = (end) => {
            const cell = el('td', { class: 'name' });
            if (!end) return cell;
            cell.append(end.device + (end.port ? ' : ' + end.port : ''));
            return cell;
        };
        const lineOf = (row, tone) => {
            const tr = el('tr'), first = el('td', { class: 'name t-' + tone });
            const go = el('button', { type: 'button', title: 'Show on the map' }, row.label);
            first.appendChild(go);
            tr.appendChild(first);
            if (kind === 'problems') {
                [row.a, row.b].forEach((end) => {
                    tr.appendChild(nameCell(end));
                    tr.appendChild(el('td', { class: 'name wide' }, end ? placeText(end) : ''));
                    tr.appendChild(el('td', { class: 'wide' }, end ? end.status : ''));
                });
                tr.appendChild(el('td', { class: 'name wide' }, row.since ? T.clock(row.since) : ''));
                tr.appendChild(el('td', null, row.note));
            } else {
                tr.append(nameCell(row.a), nameCell(row.b), el('td', { class: 'name' }, T.clock(row.at)), el('td', null, T.changeNote(row)));
            }
            tr.addEventListener('click', () => { at = both(row); mark(); pick(row.state === 'stranger' ? { ...row, b: null } : row); });
            tr.__key = both(row);
            return tr;
        };
        const mark = () => body.querySelectorAll('tbody tr').forEach((tr) => tr.classList.toggle('at', tr.__key === at));
        const emptyText = (got) => {
            if (!data()) return 'The topology is not loaded yet.';
            if (filter.value.trim() || only) return 'Nothing in the list matches the filter.';
            if (kind === 'problems') return 'No wiring problem in this scan.';
            const found = got.found;
            if (!found || !found.recorded) return 'This map does not say yet what changed. The list starts with the next LLDP scan.';
            if (!found.previous) return 'The list starts with the scan of ' + T.clock(found.since) + '. What changes from here on is shown.';
            return Number(period.value) ? 'Nothing changed in this time.' : 'The last scan found the same cabling as the one before it (' + T.clock(found.previous) + ').';
        };
        const render = () => {
            if (!kind) return;
            const got = collect(), top = body.scrollTop;
            // Drawing the list again must not take the keyboard out of it.
            const active = document.activeElement, chipAt = active && chips.contains(active) ? active.__key : '';
            const rowAt = active && body.contains(active) && active.closest('tr') ? active.closest('tr').__key : '';
            title.textContent = only === 'stranger' ? 'Not on this map' : KINDS[kind].title;
            period.hidden = kind !== 'changes';
            chips.textContent = '';
            if (only && !got.counts[only]) only = '';
            got.kinds.filter(([key]) => got.counts[key]).forEach(([key, label]) => {
                const chip = el('button', { type: 'button', class: 'chip' + (only === key ? ' on' : ''), 'aria-pressed': String(only === key) });
                chip.append(label + ' ', el('b', null, got.counts[key].toLocaleString('en-US')));
                chip.__key = key;
                chip.addEventListener('click', () => { only = only === key ? '' : key; render(); });
                chips.appendChild(chip);
                if (chipAt === key) chip.focus({ preventScroll: true });
            });
            const wanted = filter.value.trim().toLowerCase();
            shownRows = got.rows.filter((row) => (!only || got.of(row) === only) && (!wanted || words(row).includes(wanted)));
            const notes = [];
            if (got.found && got.found.recorded && !got.found.complete) notes.push('recorded since ' + T.clock(got.found.since));
            if (got.found && got.found.dropped) notes.push(got.found.dropped.toLocaleString('en-US') + ' more changes in this scan are not listed');
            if (shownRows.length > ROWS) notes.push('first ' + ROWS + ' of ' + shownRows.length.toLocaleString('en-US') + ', all in the CSV');
            sub.textContent = notes.join(' · ');
            save.disabled = !shownRows.length;
            body.textContent = '';
            if (!shownRows.length) { body.appendChild(el('div', { class: 'none' }, emptyText(got))); return; }
            const table = el('table'), names = el('tr'), list = el('tbody');
            (kind === 'problems'
                ? [['Problem'], ['Device A : port'], ['Rack · unit', 1], ['Status', 1], ['Device B : port'], ['Rack · unit', 1], ['Status', 1], ['Since', 1], ['Note']]
                : [['Change'], ['Device A : port'], ['Device B : port'], ['Seen at'], ['Note']])
                .forEach(([label, wide]) => names.appendChild(el('th', wide ? { class: 'wide' } : null, label)));
            shownRows.slice(0, ROWS).forEach((row) => list.appendChild(lineOf(row, TONE[got.of(row)] || 'plain')));
            const top0 = el('thead');
            top0.appendChild(names);
            table.append(top0, list);
            body.appendChild(table);
            body.scrollTop = top;
            mark();
            const back = rowAt && Array.from(list.children).find((tr) => tr.__key === rowAt);
            if (back) back.querySelector('button').focus({ preventScroll: true });
        };
        const close = () => {
            if (!kind) return;
            kind = '';
            sheet.classList.remove('open');
            if (changed) changed('');
        };
        const open = (wanted) => {
            if (!KINDS[wanted]) return;
            if (kind !== wanted) { only = ''; filter.value = ''; at = null; body.scrollTop = 0; }
            kind = wanted;
            sheet.setAttribute('aria-label', KINDS[kind].title);
            sheet.classList.add('open');
            render();
            if (changed) changed(kind);
        };
        period.addEventListener('change', () => { body.scrollTop = 0; render(); });
        filter.addEventListener('input', () => { body.scrollTop = 0; render(); });
        shut.addEventListener('click', close);
        sheet.addEventListener('keydown', (event) => {
            // Letters typed here are not the page's shortcuts.
            event.stopPropagation();
            if (event.key === 'Escape') { event.preventDefault(); close(); }
        });
        save.addEventListener('click', () => {
            const table = kind === 'problems' ? [T.PROBLEM_COLUMNS, T.problemTable(shownRows)] : [T.CHANGE_COLUMNS, T.changeTable(shownRows)];
            const url = URL.createObjectURL(nfaCSV(T.csv(table[0], table[1])));
            const link = el('a', { href: url, download: (only === 'stranger' ? 'nfa-not-on-this-map' : KINDS[kind].file) + '-' + T.clock(Date.now() / 1000).replace(' ', '_').replace(':', '-') + '.csv' });
            document.body.appendChild(link);
            link.click();
            link.remove();
            setTimeout(() => URL.revokeObjectURL(url), 1000);
        });
        return { open, close, toggle: (wanted) => (kind === wanted ? close() : open(wanted)), refresh: render,
            get kind() { return kind; }, get covered() { return kind ? sheet.offsetHeight + 12 : 0; }, element: sheet };
    };

    root.TopologyMapLists = { create, WINDOWS };
})(typeof self !== 'undefined' ? self : this);
