// Assets and the dashboard: times of a report that carries no zone, and of a
// report that is no longer current.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const assets = fs.readFileSync(new URL('../html/assets.html', import.meta.url), 'utf8');
const start = fs.readFileSync(new URL('../html/start.html', import.meta.url), 'utf8');

function slice(page, from, to) {
    const begin = page.indexOf(from);
    const end = page.indexOf(to, begin);
    assert.ok(begin > 0 && end > begin, from);
    return page.slice(begin, end);
}

function assetsPage(nowMs) {
    const target = { textContent: '' };
    class FixedDate extends Date {
        constructor(...args) { super(...(args.length ? args : [nowMs])); }
        static now() { return nowMs; }
    }
    const context = {
        Date: FixedDate,
        document: { getElementById: () => target },
        assetText: (value, fallback = '') => (value === undefined || value === null ? fallback : String(value)),
    };
    vm.createContext(context);
    vm.runInContext(
        slice(assets, '    function assetWallClock(text) {', '    function classifyAssetStatus(')
        + slice(assets, '    // Date and time both on the viewer\'s clock', '    // CSV Download Function'),
        context);
    return { context, target };
}

function withZone(zone, run) {
    const before = process.env.TZ;
    process.env.TZ = zone;
    try { return run(); } finally {
        if (before === undefined) delete process.env.TZ; else process.env.TZ = before;
    }
}

const epoch = (...utc) => Date.UTC(...utc) / 1000;

test('Last Seen is shown in the same zone as Last Updated', () => {
    withZone('Europe/Istanbul', () => {
        // The collector (UTC) wrote 21:10:02; the answer is 40 seconds old.
        const page = assetsPage(Date.UTC(2026, 10, 29, 21, 10, 42));
        assert.equal(page.context.setLastUpdated(
            '2026-11-29T21:10:02', 40, epoch(2026, 10, 29, 21, 10, 2)), true);
        assert.equal(page.target.textContent, '2026-11-30 00:10:02');
        assert.equal(page.context.formatAssetLastSeen(
            '2026-11-29_21:10:01', epoch(2026, 10, 29, 21, 10, 1)), '2026-11-30 00:10:01');
        assert.equal(page.context.formatAssetLastSeen('Never', null), 'Never');
        assert.equal(page.context.formatAssetLastSeen('', null), '-');
    });
});

test('a Last Seen from the other side of a DST change keeps its hour', () => {
    withZone('America/New_York', () => {
        // Collector and viewer both in New York. The report is from winter,
        // the device was last seen in summer: 08:00 EDT is 12:00 UTC.
        const page = assetsPage(Date.UTC(2026, 10, 30, 17, 5, 0));
        page.context.setLastUpdated('2026-11-30T12:00:00', 300, epoch(2026, 10, 30, 17, 0, 0));
        assert.equal(page.target.textContent, '2026-11-30 12:00:00');
        assert.equal(page.context.formatAssetLastSeen(
            '2026-07-01 08:00:00', epoch(2026, 6, 1, 12, 0, 0)), '2026-07-01 08:00:00');
        assert.equal(page.context.formatAssetLastSeen(
            '2026-10-31 23:30:00', epoch(2026, 10, 1, 3, 30, 0)), '2026-10-31 23:30:00');
    });
});

test('a viewer clock that runs fast does not move the times', () => {
    withZone('UTC', () => {
        // Ten minutes fast: the age alone would put the report at 12:20.
        const page = assetsPage(Date.UTC(2026, 10, 30, 12, 20, 30));
        page.context.setLastUpdated('2026-11-30T12:10:00', 30, epoch(2026, 10, 30, 12, 10, 0));
        assert.equal(page.target.textContent, '2026-11-30 12:10:00');
        assert.equal(page.context.formatAssetLastSeen(
            '2026-11-30 11:58:07', epoch(2026, 10, 30, 11, 58, 7)), '2026-11-30 11:58:07');
    });
});

test('the older form without seconds is converted too', () => {
    withZone('Europe/Istanbul', () => {
        const page = assetsPage(Date.UTC(2026, 10, 29, 21, 10, 42));
        assert.equal(page.context.formatAssetLastSeen(
            '2026-11-29 21:10', epoch(2026, 10, 29, 21, 10, 0)), '2026-11-30 00:10');
        // A date alone names no instant.
        assert.equal(page.context.formatAssetLastSeen('2026-11-29', null), '2026-11-29');
    });
});

test('without an instant from the server the collector text is left as it is', () => {
    withZone('Europe/Istanbul', () => {
        const page = assetsPage(Date.UTC(2026, 10, 29, 21, 10, 42));
        assert.equal(page.context.setLastUpdated('2026-11-29T21:10:02', 40), true);
        assert.equal(page.target.textContent, '2026-11-30 00:10:02');
        assert.equal(page.context.formatAssetLastSeen('2026-11-29_21:10:01'), '2026-11-29 21:10:01');
        assert.equal(page.context.formatAssetLastSeen('2026-11-29_21:10:01', 'x'), '2026-11-29 21:10:01');
    });
});

test('a collector time inside the viewer\'s spring-forward hour is valid', () => {
    withZone('America/New_York', () => {
        // 02:30 does not exist in New York on 2027-03-14; it does on the collector.
        const page = assetsPage(Date.UTC(2027, 2, 14, 2, 31, 0));
        assert.equal(page.context.setLastUpdated(
            '2027-03-14T02:30:00', 60, epoch(2027, 2, 14, 2, 30, 0)), true);
        assert.notEqual(page.target.textContent, 'Unavailable');
    });
});

test('a time that exists on no calendar is still refused', () => {
    const page = assetsPage(Date.UTC(2026, 0, 1));
    assert.equal(page.context.setLastUpdated('2026-02-30T10:00:00', 60), false);
    assert.equal(page.target.textContent, 'Unavailable');
    assert.equal(page.context.setLastUpdated('2026-01-01T25:00:00', 60), false);
    assert.equal(page.context.setLastUpdated(null), false);
});

test('the CSV name takes its date from the same clock as its time', () => {
    withZone('Europe/Istanbul', () => {
        const page = assetsPage(0);
        // 01:30 on 1 December in Istanbul is still 30 November in UTC.
        const name = page.context.assetCSVFilename(new Date(Date.UTC(2026, 10, 30, 22, 30, 0)));
        assert.equal(name, 'Asset_Analysis_Report_2026-12-01_01-30.csv');
    });
});

function lastUpdated(state, nowMs) {
    const target = { textContent: '' };
    class FixedDate extends Date {
        constructor(...args) { super(...(args.length ? args : [nowMs])); }
        static now() { return nowMs; }
    }
    const context = { Date: FixedDate, document: { getElementById: () => target } };
    vm.createContext(context);
    vm.runInContext(slice(start, '        function renderLastUpdated(state) {',
        '        function reportCollectionState(doc) {'), context);
    context.renderLastUpdated(state);
    return target.textContent;
}

test('an outdated report keeps its time and says how old it is', () => {
    withZone('UTC', () => {
        const manifest = { completed_at: '2026-11-30T02:10:02+00:00' };
        const now = Date.UTC(2026, 10, 30, 4, 15, 2);
        const text = lastUpdated({ manifestValid: false, manifest, marker: null }, now);
        assert.match(text, /^2026-11-30 02:10:02 — last completed collection, 2 h 5 min old; not current/);
        assert.match(text, /so the cards show N\/A$/);

        const collecting = lastUpdated(
            { manifestValid: false, manifest, marker: { status: 'collecting' } }, now);
        assert.match(collecting, /so the cards show N\/A — collection in progress$/);
        assert.doesNotMatch(collecting, /showing previous report/);
    });
});

test('a current report and a missing one read as before', () => {
    withZone('UTC', () => {
        const manifest = { completed_at: '2026-11-30T02:10:02+00:00' };
        const now = Date.UTC(2026, 10, 30, 2, 15, 0);
        assert.equal(lastUpdated({ manifestValid: true, manifest, marker: null }, now),
            '2026-11-30 02:10:02');
        assert.equal(lastUpdated({ manifestValid: true, manifest, marker: { status: 'collecting' } }, now),
            '2026-11-30 02:10:02 — collection in progress; showing previous report');
        assert.equal(lastUpdated({ manifestValid: false, manifest: null, marker: null }, now), 'N/A');
        assert.equal(lastUpdated({ manifestValid: false, manifest: { completed_at: 'x' }, marker: null }, now), 'N/A');
    });
});

test('log errors count as open issues and look like the Logs page', () => {
    assert.match(start, /'Log Error': logData\.issues\?\.error \?\? logData\.error \?\? 0,/);
    assert.match(start, /<div class="card-value status-warning" id="log-errors">/);
});

test('every page writes a date as the reports do, with midnight as 00', () => {
    // 04:40:14 PM, 12/28/2026 and 2026-12-28 were one and the same scan.
    const midnight = new Date(Date.UTC(2026, 10, 29, 0, 10, 2));
    assert.equal(midnight.toLocaleString('sv-SE', { timeZone: 'UTC' }), '2026-11-29 00:10:02');
    const html = new URL('../html/', import.meta.url), here = new URL('./', import.meta.url);
    const files = [...fs.readdirSync(html).filter(name => name.endsWith('.html')).map(name => new URL(name, html)),
        ...fs.readdirSync(new URL('css/', html)).filter(name => /^(?!.*\.min\.js$|chart\.js$).*\.js$/.test(name)).map(name => new URL('css/' + name, html)),
        ...fs.readdirSync(here).filter(name => /^(?!test_).*\.py$/.test(name)).map(name => new URL(name, here))];
    for (const file of files) {
        const other = fs.readFileSync(file, 'utf8').match(
            /toLocale(?:Date|Time)String\((?!'sv-SE')[^\n]*|toLocaleString\([^)]*(?:options|\{)[^\n]*|(?:[dD]ate(?:\([^\n]*\))?|now|stamp|parsed|generated)\.toLocaleString\((?!'sv-SE')[^\n]*/g);
        assert.equal(other, null, file.pathname);
    }
});

test('a zero that no switch has answered for is N/A on the dashboard', () => {
    const context = {};
    vm.createContext(context);
    vm.runInContext(slice(start, '        function dashboardMetric(',
        '        function normalizeDuplicateMetricKey('), context);
    for (const metric of [context.dashboardMetric, context.duplicateDashboardMetric]) {
        assert.equal(metric({ coverageExpected: 4, coverageCurrent: 0 }, 0), 'N/A');
        assert.equal(metric({ coverageExpected: 4, coverageCurrent: 0 }, 2), 2);
        assert.equal(metric({ coverageExpected: 4, coverageCurrent: 1 }, 0), 0);
        assert.equal(metric({}, 0), 0);
    }
});

test('each card of the duplicates looks at the switches that answered for it', () => {
    const context = {};
    vm.createContext(context);
    vm.runInContext(slice(start, '        function dashboardMetric(',
        '        function normalizeDuplicateMetricKey(') +
        slice(start, '        function summaryJsonNumber(',
            '            const summaryData = summaryJsonBaseState(payload);') + 'return null; }', context);
    const cards = [...start.matchAll(/updateDashboardCard\('dup-[a-z-]+', (duplicateDashboardMetric\(.*\))\);/g)];
    assert.equal(cards.length, 3);
    const shown = (ip, fdb) => {
        context.dupData = context.summaryDataFromDomainJson('duplicate', {
            collection_status: 'partial', coverage_partial: true, confirmed_ip_active: 0, ip_quiesced: 0,
            confirmed_mac_total: 0, coverage_expected: 4, coverage_current: 0, coverage_failures: 4,
            coverage_ip_current: ip, coverage_fdb_current: fdb, coverage_mac_evidence_current: 4,
        });
        return cards.map(card => vm.runInContext(card[1], context));
    };
    assert.deepEqual(shown(4, 4), [0, 0, 0]);  // the MAC mobility list was cut on every switch
    assert.deepEqual(shown(4, 0), [0, 0, 'N/A']);  // no forwarding table, only the lists beside it
    assert.deepEqual(shown(0, 4), ['N/A', 'N/A', 0]);
    assert.deepEqual(shown(undefined, undefined), ['N/A', 'N/A', 'N/A']);  // a summary from before
});
