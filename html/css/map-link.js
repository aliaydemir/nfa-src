/* map-link.js - from a device in a table to the same device on the map.
 *
 * One small icon for the whole page. It appears beside the device under the
 * pointer and opens Topology v3 there; on a neighbor it opens the link of
 * that row. The tables are not touched: other scripts draw their rows in
 * chunks, rename them (p2p-alias.js) and watch them (table-filter.js).
 * No dependencies.
 */
(function () {
    'use strict';

    var MAP = '/topology/v3.html';
    // Columns that hold one device per row, by their heading ...
    var DEVICE = /^(?:local )?(?:device|switch)(?: name| a)?$/i;
    // ... those that name what is at the other end of its cable ...
    var NEIGHBOR = /^(?:(?:expected|active) )?neighbor(?: device)?$|^device b$/i;
    // ... and the other half of a pair, which no cable needs to join.
    var PEER = /^peer device$/i;
    // Not an address, not a count, not "N/A" or a dash.
    var NAME = /^(?=.*[A-Za-z])[A-Za-z0-9][A-Za-z0-9_.()-]*$/;
    var NO_NAME = /^(?:na|none|unknown|unavailable)$/i;
    var PIN = 'M12 2C8.1 2 5 5.1 5 9c0 5.2 7 13 7 13s7-7.8 7-13c0-3.9-3.1-7-7-7zm0 9.5a2.5 2.5 0 1 1 0-5 2.5 2.5 0 0 1 0 5z';
    var STYLE = '.nfa-map-link{display:inline-flex;align-items:center;justify-content:center;width:22px;height:22px;' +
        'box-sizing:border-box;border:1px solid #555;border-radius:4px;background:#2d2d2d;color:#76b900;vertical-align:middle}' +
        '.nfa-map-link:hover,.nfa-map-link:focus-visible{background:#3a3a3a;border-color:#76b900}' +
        '.nfa-map-link[hidden]{display:none}.nfa-map-link.floating{position:fixed;z-index:60}' +
        '@media print{.nfa-map-link{display:none}}';

    // Cable Check, a session without an account, has no map.
    function allowed() {
        try { if (localStorage.getItem('nfa_role') === 'cable') return false; } catch (e) { /* no storage: the page decides */ }
        try { return window.top.location.pathname !== '/cable.html'; } catch (e) { return true; }
    }

    function href(device, peer) {
        return MAP + '?device=' + encodeURIComponent(device) + (peer ? '&peer=' + encodeURIComponent(peer) : '');
    }

    function firstText(node) {
        for (var child = node.firstChild; child; child = child.nextSibling) {
            var text = child.nodeType === 3 ? child.nodeValue.trim() : child.nodeType === 1 ? firstText(child) : '';
            if (text) return text;
        }
        return '';
    }

    // The device a cell stands for, under the name NFA knows it by: the cell
    // may show its P2P name, or add a badge to it.
    function nameIn(cell) {
        var name = cell.getAttribute('data-map-device');
        if (name === null) {
            var marked = cell.hasAttribute('data-p2p-key') || cell.hasAttribute('data-p2p-orig')
                ? cell : cell.querySelector('[data-p2p-key],[data-p2p-orig]');
            name = marked ? marked.getAttribute('data-p2p-key') || marked.getAttribute('data-p2p-orig')
                : cell.getAttribute('data-filter') || firstText(cell);
        }
        name = String(name || '').trim();
        return NAME.test(name) && !NO_NAME.test(name) ? name : '';
    }

    function headings(table) {
        var rows = table && table.tHead ? table.tHead.rows : [];
        if (!rows.length) return [];
        return Array.prototype.map.call(rows[rows.length - 1].cells, function (th) {
            return th.textContent.replace(/[^A-Za-z0-9/ ]+/g, ' ').replace(/\s+/g, ' ').trim();
        });
    }

    // What the icon of a cell leads to; null where it holds no device.
    function target(cell) {
        var row = cell.parentElement, heads = headings(cell.closest('table'));
        // A row that opens under another one is a single wide cell.
        if (!row || !heads.length || row.cells.length !== heads.length) return null;
        var head = heads[cell.cellIndex], far = NEIGHBOR.test(head);
        if (!far && !DEVICE.test(head) && !PEER.test(head)) return null;
        var name = nameIn(cell);
        if (!name) return null;
        if (far) {
            var own = heads.findIndex(function (text) { return DEVICE.test(text); });
            var near = own < 0 ? '' : nameIn(row.cells[own]);
            if (near && near.toLowerCase() !== name.toLowerCase()) return { device: near, peer: name };
        }
        return { device: name, peer: '' };
    }

    function point(link, to) {
        var label = 'Show ' + to.device + (to.peer ? ' \u2194 ' + to.peer : '') + ' on the map';
        link.href = href(to.device, to.peer);
        link.title = label;
        link.setAttribute('aria-label', label);
        return link;
    }

    // The menu beside the page marks where the reader is.
    function mark() {
        try {
            var shell = window.parent !== window && window.parent.document;
            var entry = shell && shell.querySelector('a.menu-item[href="topology/v3.html"]');
            if (!entry) return;
            shell.querySelectorAll('.menu-item').forEach(function (item) { item.classList.toggle('active', item === entry); });
        } catch (e) { /* shown inside another site */ }
    }

    function open(device, peer) {
        mark();
        window.location.href = href(device, peer);
    }

    function anchor(device, peer) {
        if (!document.getElementById('nfa-map-link-style')) {
            var style = document.createElement('style');
            style.id = 'nfa-map-link-style';
            style.textContent = STYLE;
            document.head.appendChild(style);
        }
        var link = document.createElement('a');
        link.className = 'nfa-map-link';
        link.innerHTML = '<svg viewBox="0 0 24 24" width="14" height="14" aria-hidden="true"><path fill="currentColor" d="' + PIN + '"/></svg>';
        link.addEventListener('click', function (event) {
            // With a key held down the map opens elsewhere, and this page stays.
            if (!event.button && !event.ctrlKey && !event.metaKey && !event.shiftKey && !event.altKey) mark();
        });
        return point(link, { device: device, peer: peer || '' });
    }

    var icon = null, over = null;

    function hide() {
        over = null;
        if (icon) icon.hidden = true;
    }

    function onOver(event) {
        var at = event.target;
        if (!at || !at.closest || (icon && icon.contains(at))) return;
        var cell = at.closest('td');
        if (cell && cell === over) return;
        hide();
        var to = cell && allowed() ? target(cell) : null;
        if (!to) return;
        over = cell;
        if (icon) point(icon, to);
        else {
            icon = anchor(to.device, to.peer);
            icon.classList.add('floating');
            document.body.appendChild(icon);
        }
        // Behind the name; at the end of the cell when the name fills it.
        var box = cell.getBoundingClientRect(), text = document.createRange();
        text.selectNodeContents(cell);
        icon.style.left = Math.max(box.left, Math.min(text.getBoundingClientRect().right + 6, box.right - 24)) + 'px';
        icon.style.top = box.top + box.height / 2 - 11 + 'px';
        icon.hidden = false;
    }

    document.addEventListener('mouseover', onOver);
    document.addEventListener('mouseleave', hide);
    // The icon stands still while a table scrolls under it.
    document.addEventListener('scroll', hide, true);
    window.addEventListener('resize', hide);

    window.NFAMapLink = { allowed: allowed, href: href, open: open, anchor: anchor, target: target };
})();
