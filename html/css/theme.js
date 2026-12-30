// Dark / Light / Auto for the web UI.
//
// The pages are drawn dark, with their colours written into each page. The
// light look is that same drawing turned over: one filter on the top document
// inverts the lightness and turns the hue back, so green stays green. A page
// shown inside the NFA shell is turned over by the shell and only puts its
// pictures back; a page opened on its own turns itself over.
//
// The choice is kept in this browser (localStorage "nfa.theme"); nothing
// stored, or a value that is none of the three, is dark.
//
// And one rule for the numbers on the cards: none of a problem is good news. A
// zero is never drawn in the red or orange of its card, but like an excellent one.
(function () {
    'use strict';
    var KEY = 'nfa.theme';
    var TURN = 'invert(1) hue-rotate(180deg)';
    var PROBLEMS = '.nfa-none:is(.card-critical, .card-warning, .card-down, [class*="sev-"])';
    var system = window.matchMedia ? window.matchMedia('(prefers-color-scheme: light)') : null;

    function valid(value) { return value === 'light' || value === 'auto' ? value : 'dark'; }
    function choice() {
        try { return valid(localStorage.getItem(KEY)); } catch (error) { return 'dark'; }
    }
    function shown() {
        var value = choice();
        return value === 'auto' ? (system && system.matches ? 'light' : 'dark') : value;
    }
    function framed() {
        // A parent of another origin throws; the page then looks after itself.
        try { return window.top !== window && !!window.top.NFATheme; } catch (error) { return false; }
    }
    function apply() {
        var root = document.documentElement;
        root.setAttribute('data-theme', shown());
        if (framed()) root.setAttribute('data-theme-framed', '');
        else root.removeAttribute('data-theme-framed');
        listeners.forEach(function (listener) { listener(choice(), shown()); });
    }
    function set(value) {
        try { localStorage.setItem(KEY, valid(value)); } catch (error) { /* lasts for this page only */ }
        apply();
    }

    var listeners = [];
    var style = document.createElement('style');
    style.id = 'nfa-theme-style';
    style.textContent =
        'html[data-theme="light"]:not([data-theme-framed]):not([data-theme-own]) { filter: ' + TURN + '; }\n' +
        // A page with a light design of its own (<html data-theme-own>) shows
        // that design: on its own it is left alone, inside the shell it turns
        // back what the shell turns over. The filter is on its root, because
        // the background of a page is painted behind its body.
        'html[data-theme="light"][data-theme-framed][data-theme-own] { filter: ' + TURN + '; }\n' +
        // Pictures and video are not part of the drawing: turn them back. The
        // NFA marks are: they are drawn for the dark page and turn with it.
        'html[data-theme="light"]:not([data-theme-own]) img:not([src^="/png/nfa-"]),\n' +
        'html[data-theme="light"]:not([data-theme-own]) video,\n' +
        'html[data-theme="light"]:not([data-theme-own]) .theme-keep { filter: ' + TURN + '; }\n' +
        // The browser draws an empty box white, which the filter makes a black one: every "off" looked on.
        'html[data-theme="light"]:not([data-theme-own]) input:is([type="checkbox"], [type="radio"], [type="file"]) { color-scheme: dark; }\n' +
        PROBLEMS + ' { border-left-color: #76b900 !important; }\n' +
        PROBLEMS + ' :is(.card-value, .metric) { color: #76b900 !important; }\n';
    (document.head || document.documentElement).appendChild(style);

    window.NFATheme = {
        choice: choice,
        shown: shown,
        set: set,
        // Dark -> Light -> Auto -> Dark, for a single button.
        next: function () { set({ dark: 'light', light: 'auto', auto: 'dark' }[choice()]); },
        onChange: function (listener) { listeners.push(listener); listener(choice(), shown()); },
    };
    apply();
    // The other documents of this browser, the pages inside the shell among
    // them, hear of a change through the storage event.
    window.addEventListener('storage', function (event) { if (event.key === KEY || event.key === null) apply(); });
    if (system && system.addEventListener) system.addEventListener('change', apply);

    // Only a plain "0": in "0/55 devices reporting" none is bad news. Pages fill
    // in and change these numbers while they are open.
    document.addEventListener('DOMContentLoaded', function () {
        document.querySelectorAll('.summary-card, .stat-card').forEach(function (card) {
            var number = card.querySelector('.card-value, .metric, .stat-value');
            if (!number) return;
            function mark() { card.classList.toggle('nfa-none', number.textContent.trim() === '0'); }
            mark();
            new MutationObserver(mark).observe(number, { childList: true, characterData: true, subtree: true });
        });
    });
})();
