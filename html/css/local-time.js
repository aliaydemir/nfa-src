/* local-time.js - the times of a report on the clock of its viewer.
 *
 * A report is written on the server, in the server's time zone. The start
 * page and the pages that draw their tables themselves show the viewer's, so
 * one and the same run read 16:50 there and 13:50 here. A report marks each
 * of its times (report_time.py):
 *
 *     <nfa-time at="1766757003">2026-12-26 13:50:03</nfa-time>
 *
 * "at" is the epoch; with "short" the clock is shown without the date. An
 * element of its own also covers the rows a page adds later. The text of the
 * server stays when there is no epoch or this script did not load.
 * No dependencies.
 */
(function () {
    'use strict';

    if (!window.customElements || customElements.get('nfa-time')) return;

    function pad(number) {
        return (number < 10 ? '0' : '') + number;
    }

    function localText(epoch, short) {
        var d = new Date(epoch * 1000);
        if (isNaN(d.getTime())) return '';
        var clock = pad(d.getHours()) + ':' + pad(d.getMinutes()) + ':' + pad(d.getSeconds());
        return short ? clock
            : d.getFullYear() + '-' + pad(d.getMonth() + 1) + '-' + pad(d.getDate()) + ' ' + clock;
    }

    customElements.define('nfa-time', class extends HTMLElement {
        connectedCallback() {
            var server = this.textContent;
            var local = localText(parseInt(this.getAttribute('at'), 10), this.hasAttribute('short'));
            // Without a text yet the parser is still at the start of the
            // element: what it adds next would end up behind the local time.
            if (!server || !local || server === local) return;
            // The column filter lists the data-filter of a cell, not its text.
            var cell = this.parentElement;
            if (cell && cell.dataset.filter === server) cell.dataset.filter = local;
            this.textContent = local;
        }
    });
})();
