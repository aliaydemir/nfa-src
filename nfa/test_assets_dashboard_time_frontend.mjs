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
        slice(assets, '    // The collector\'s UTC offset in milliseconds', '    function classifyAssetStatus(')
        + slice(assets, '    // Date and time both on the viewer\'s clock', '    // CSV Download Function')
        + '\nglobalThis.offset = () => assetCollectorOffsetMs;', context);
    return { context, target };
}

function withZone(zone, run) {
    const before = process.env.TZ;
    process.env.TZ = zone;
    try { return run(); } finally {
        if (before === undefined) delete process.env.TZ; else process.env.TZ = before;
    }
}

test('Last Seen is shown in the same zone as Last Updated', () => {
    withZone('Europe/Istanbul', () => {
        // The collector (UTC) wrote 21:10:02; the answer is 40 seconds old.
        const now = Date.UTC(2026, 10, 29, 21, 10, 42);
        const page = assetsPage(now);
        assert.equal(page.context.setLastUpdated('2026-11-29T21:10:02', 40), true);
        assert.equal(page.target.textContent, '11/30/2026, 00:10:02');
        assert.equal(page.context.offset(), 0);
        assert.equal(page.context.formatAssetLastSeen('2026-11-29_21:10:01'), '2026-11-30 00:10:01');
        assert.equal(page.context.formatAssetLastSeen('Never'), 'Never');
        assert.equal(page.context.formatAssetLastSeen(''), '-');
    });
});

test('a collector in another zone than UTC is followed too', () => {
    withZone('UTC', () => {
        // Collector wall clock 14:00:00 at UTC+05:30, read 5 minutes later.
        const now = Date.UTC(2026, 5, 1, 8, 35, 0);
        const page = assetsPage(now);
        assert.equal(page.context.setLastUpdated('2026-06-01T14:00:00', 300), true);
        assert.equal(page.context.offset(), 5.5 * 3600 * 1000);
        assert.equal(page.context.formatAssetLastSeen('2026-06-01 13:59:30'), '2026-06-01 08:29:30');
    });
});

test('without an age the collector text is left as it is', () => {
    withZone('Europe/Istanbul', () => {
        const page = assetsPage(Date.UTC(2026, 10, 29, 21, 10, 42));
        assert.equal(page.context.setLastUpdated('2026-11-29T21:10:02'), true);
        assert.equal(page.context.offset(), null);
        assert.equal(page.context.formatAssetLastSeen('2026-11-29_21:10:01'), '2026-11-29 21:10:01');
    });
});

test('a collector time inside the viewer\'s spring-forward hour is valid', () => {
    withZone('America/New_York', () => {
        // 02:30 does not exist in New York on 2027-03-14; it does on the collector.
        const now = Date.UTC(2027, 2, 14, 2, 31, 0);
        const page = assetsPage(now);
        assert.equal(page.context.setLastUpdated('2027-03-14T02:30:00', 60), true);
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
        assert.match(text, /^11\/30\/2026, 02:10:02 AM — last completed collection, 2 h 5 min old; not current/);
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
            '11/30/2026, 02:10:02 AM');
        assert.equal(lastUpdated({ manifestValid: true, manifest, marker: { status: 'collecting' } }, now),
            '11/30/2026, 02:10:02 AM — collection in progress; showing previous report');
        assert.equal(lastUpdated({ manifestValid: false, manifest: null, marker: null }, now), 'N/A');
        assert.equal(lastUpdated({ manifestValid: false, manifest: { completed_at: 'x' }, marker: null }, now), 'N/A');
    });
});

test('log errors count as open issues and look like the Logs page', () => {
    assert.match(start, /'Log Error': logData\.error \|\| 0,/);
    assert.match(start, /<div class="card-value status-warning" id="log-errors">/);
});
