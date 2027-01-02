/*
 * lifecycle-scope.js -- apply the outer-shell Analysis Scope to report pages.
 *
 * Collection remains fabric-wide. This module partitions the already-generated,
 * same-origin report DOM by fabric, plane and lifecycle. Scope lives in sessionStorage, so
 * it is private to the current browser tab and cannot affect other users/tabs.
 */
(function () {
    'use strict';

    if (window.NFALifecycleScope) return;
    if (!supportedPath() || window.NFAAuth?.inCableCheck?.() || window.NFAAuth?.isCable?.() ||
            window.parent?.location?.pathname === '/cable.html') return;

    // The shell injects this file into generated reports. Older shells only
    // expose the lifecycle value in sessionStorage.
    var analysis = window.NFAAnalysisScope || window.parent?.NFAAnalysisScope;
    var STORAGE_KEY = 'nfa_tracking_view';
    var VALID_SCOPES = new Set(['all', 'commissioning', 'handed_over']);
    var HIDDEN_CLASS = 'nfa-lifecycle-hidden';
    var GLOBAL_CLASS = 'nfa-lifecycle-global-only';
    var state = {
        scope: 'all', devices: [], byName: new Map(), selected: new Set(),
        observer: null, timer: null, applying: false, pending: true, failed: false
    };

    function currentScope() {
        if (analysis) {
            var scope = analysis.read();
            return analysis.active(scope) ? scope : 'all';
        }
        if (window.parent && sessionStorage.getItem('nfa_analysis_scope')) {
            throw new Error('The Analysis Scope module is unavailable.');
        }
        var value = sessionStorage.getItem(STORAGE_KEY) || 'all';
        return VALID_SCOPES.has(value) ? value : 'all';
    }

    function supportedPath() {
        var path = location.pathname.toLowerCase();
        return [
            '/lldp.html', '/bgp-analysis.html', '/evpn-mh-analysis.html', '/duplicate-analysis.html',
            '/link-flap-analysis.html', '/optical-analysis.html', '/ber-analysis.html',
            '/pfc-ecn-analysis.html', '/hardware-analysis.html', '/log-analysis.html',
            '/assets.html', '/transceiver.html', '/predictive.html',
            '/routes-analysis.html', '/config-drift-analysis.html', '/fabric-check-analysis.html'
        ].some(function (suffix) { return path.endsWith(suffix); });
    }

    function canonicalText(element) {
        if (!element) return '';
        var explicit = element.matches && element.matches('[data-p2p-orig]')
            ? element : (element.querySelector && element.querySelector('[data-p2p-orig]'));
        if (explicit) return explicit.getAttribute('data-p2p-orig') || '';
        var keyed = element.matches && element.matches('[data-p2p-key]')
            ? element : (element.querySelector && element.querySelector('[data-p2p-key]'));
        if (keyed) return keyed.getAttribute('data-p2p-key') || keyed.textContent || '';
        // lldp.html owns its alias renderer and stores the raw device/port in
        // the cell title while an alias is displayed.
        if (element.getAttribute && element.getAttribute('title')) {
            return element.getAttribute('title');
        }
        return element.getAttribute && (
            element.getAttribute('data-csv-value') || element.getAttribute('data-sort')
        ) || element.textContent || '';
    }

    function normalize(value) {
        return String(value || '').replace(/[▲▼↕]/g, '').replace(/\s+/g, ' ').trim().toLowerCase();
    }

    function deviceColumn(table) {
        if (!table || !table.tHead || !table.tHead.rows.length) return -1;
        var row = table.tHead.rows[table.tHead.rows.length - 1];
        var preferred = [
            'local device', 'device', 'device name', 'switch', 'hostname',
            'owner (local)', 'local on (switch:port)'
        ];
        for (var p = 0; p < preferred.length; p++) {
            for (var i = 0; i < row.cells.length; i++) {
                if (normalize(row.cells[i].textContent) === preferred[p]) return i;
            }
        }
        return -1;
    }

    function hostKey(value) {
        return String(value || '').trim().toLowerCase().replace(/\.$/, '');
    }

    function addKnownNames(value, output) {
        value = String(value || '').trim();
        if (!value) return;
        var pieces = value.split(/[\s,;|/<>]+/);
        pieces.push(value);
        pieces.forEach(function (piece) {
            var candidate = String(piece || '').trim();
            var colon = candidate.indexOf(':');
            if (colon > 0) candidate = candidate.slice(0, colon);
            // Parentheses are legal in the inventory itself. Only strip
            // punctuation from display text when the literal lookup fails.
            var known = state.byName.get(hostKey(candidate));
            if (!known) {
                candidate = candidate.replace(/^['"(]+|['"),]+$/g, '');
                known = state.byName.get(hostKey(candidate));
            }
            if (known) output.add(known);
        });
    }

    var identityKeys = ['devices', 'device', 'deviceKey', 'canonicalDevice', 'parentDeviceKey'];
    function hostsForRow(row, table, column) {
        var hosts = new Set();
        // An unknown canonical name must never fall back to a display alias
        // that happens to be the name of a switch in scope.
        for (var key of identityKeys) {
            if (row.dataset && row.dataset[key]) {
                addKnownNames(row.dataset[key], hosts);
                return hosts;
            }
        }
        var index = column == null ? deviceColumn(table) : column;
        if (index >= 0 && row.cells && row.cells[index]) addKnownNames(canonicalText(row.cells[index]), hosts);
        return hosts;
    }

    function rowHasIdentity(row, index) {
        if (identityKeys.some(function (key) { return row.dataset && row.dataset[key]; })) return true;
        return index >= 0 && row.cells && row.cells[index] && !(row.cells[index].colSpan > 1) &&
            canonicalText(row.cells[index]).trim() !== '';
    }

    function isSelected(hosts) {
        if (state.scope === 'all' || !hosts.size) return true;
        for (var hostname of hosts) {
            if (state.selected.has(hostKey(hostname))) return true;
        }
        return false;
    }

    function filterTables() {
        document.querySelectorAll('table').forEach(function (table) {
            // Retry targets belong to the job, even if the report scope changes.
            if (table.hasAttribute?.('data-nfa-job-results')) return;
            var column = deviceColumn(table);
            var explicit = table.querySelector('tbody tr[data-device], tbody tr[data-devices], ' +
                'tbody tr[data-device-key], tbody tr[data-canonical-device], tbody tr[data-parent-device-key]');
            if (column < 0 && !explicit) {
                // The row that says there is no finding: without this mark it stays hidden.
                table.querySelectorAll(':scope > tbody > tr').forEach(function (row) {
                    if (row.querySelector('.empty') && !row.hasAttribute('data-lifecycle-scoped-row')) {
                        row.setAttribute('data-lifecycle-scoped-row', '0');
                    }
                });
                return;
            }
            table.querySelectorAll(':scope > tbody > tr').forEach(function (row) {
                var hosts = hostsForRow(row, table, column);
                var identified = rowHasIdentity(row, column);
                // A stale/unknown hostname must not leak into a named scope.
                // Rows without a device identity (for example empty-state and
                // threshold rows) are presentation, not monitoring records.
                row.classList.toggle(HIDDEN_CLASS, identified && (hosts.size === 0 || !isSelected(hosts)));
                var classified = identified ? '1' : '0';
                if (row.getAttribute('data-lifecycle-scoped-row') !== classified) {
                    row.setAttribute('data-lifecycle-scoped-row', classified);
                }
            });
        });
    }

    function filterCardsAndOptions() {
        document.querySelectorAll('.anomaly-card').forEach(function (card) {
            // Analyzer pages intentionally emit only a fabric-wide top-N anomaly
            // sample. Filtering that incomplete sample would produce a false
            // scoped count, so hide its whole section and keep the authoritative
            // scoped main table/summary instead.
            var section = card.closest('.dashboard-section');
            if (section) section.classList.add(GLOBAL_CLASS);
        });
        document.querySelectorAll('select option').forEach(function (option) {
            if (!option.value) return;
            var select = option.closest('select');
            var isDeviceSelector = select && /device/i.test((select.id || '') + ' ' + (select.name || ''));
            var hosts = new Set();
            addKnownNames(option.value, hosts);
            if (!hosts.size && !isDeviceSelector) addKnownNames(option.textContent, hosts);
            var excluded = (hosts.size > 0 && !isSelected(hosts)) || (isDeviceSelector && hosts.size === 0);
            // Select2 still lists disabled and hidden options. This frame has a
            // fixed scope until the shell reloads it.
            if (excluded && isDeviceSelector && select.classList.contains('select2-hidden-accessible')) {
                option.remove();
                return;
            }
            if (excluded && !option.hasAttribute('data-lifecycle-option')) {
                option.setAttribute('data-lifecycle-option', '1');
                option.setAttribute('data-lifecycle-hidden-original', option.hidden ? '1' : '0');
                option.setAttribute('data-lifecycle-disabled-original', option.disabled ? '1' : '0');
            }
            if (excluded) {
                option.hidden = true;
                option.disabled = true;
            } else if (option.hasAttribute('data-lifecycle-option')) {
                option.hidden = option.getAttribute('data-lifecycle-hidden-original') === '1';
                option.disabled = option.getAttribute('data-lifecycle-disabled-original') === '1';
                option.removeAttribute('data-lifecycle-option');
                option.removeAttribute('data-lifecycle-hidden-original');
                option.removeAttribute('data-lifecycle-disabled-original');
            }
        });
    }

    function scopedText(element, value) {
        if (!element.hasAttribute('data-lifecycle-original')) {
            element.setAttribute('data-lifecycle-original', element.textContent || '');
        }
        if (element.textContent !== value) element.textContent = value;
    }

    function metricElement(element, value) {
        if (!element) return;
        value = String(value);
        scopedText(element, value);
        markFound(element);
        var card = element.closest && element.closest('[data-metric-value]');
        if (card) {
            if (!card.hasAttribute('data-lifecycle-metric-original')) {
                card.setAttribute('data-lifecycle-metric-original', card.getAttribute('data-metric-value') || '');
            }
            var metricValue = value.replace(/%$/, '');
            if (card.getAttribute('data-metric-value') !== metricValue) {
                card.setAttribute('data-metric-value', metricValue);
            }
        }
    }

    // EVPN-MH: a count of problems has the colour of its card, a zero has not.
    function markFound(element) {
        if (/-es$/.test(element.id || '')) element.classList.toggle('found', element.textContent !== '0');
    }

    function metric(selector, value) {
        metricElement(document.querySelector(selector), value);
    }

    // The part of a card that stands on no other card
    function labelled(selector, name, number, what) {
        var label = document.querySelector(selector);
        if (label) scopedText(label, name + (number ? ' (' + number + ' ' + what + ')' : ''));
    }

    function restoreMetrics() {
        document.querySelectorAll('[data-lifecycle-original]').forEach(function (element) {
            element.textContent = element.getAttribute('data-lifecycle-original');
            element.removeAttribute('data-lifecycle-original');
            markFound(element);
        });
        document.querySelectorAll('[data-lifecycle-metric-original]').forEach(function (element) {
            element.setAttribute('data-metric-value', element.getAttribute('data-lifecycle-metric-original'));
            element.removeAttribute('data-lifecycle-metric-original');
        });
    }

    function scopedRows(selector) {
        return Array.from(document.querySelectorAll(selector)).filter(function (row) {
            return row.getAttribute('data-lifecycle-scoped-row') === '1' &&
                !row.classList.contains(HIDDEN_CLASS);
        });
    }

    function textAt(row, index) {
        return normalize(row && row.cells && row.cells[index] ? row.cells[index].textContent : '');
    }

    function uniqueDevices(rows) {
        var values = new Set();
        rows.forEach(function (row) {
            hostsForRow(row, row.closest('table')).forEach(function (host) {
                if (state.selected.has(hostKey(host))) values.add(hostKey(host));
            });
        });
        return values.size;
    }

    function numberAt(row, index) {
        var text = String(row && row.cells && row.cells[index] ? row.cells[index].textContent : '')
            .replace(/,/g, '').trim();
        var value = Number(text);
        return Number.isFinite(value) ? value : 0;
    }

    function updateLLDP() {
        var counts = { success: 0, failed: 0, warning: 0, 'no info': 0 };
        var total = 0;
        // The Results page renders only the rows of its active card/device
        // filter. Counting those rows made a click on a card rewrite every
        // card, so count the page's complete record set when it offers one.
        var records = typeof window.nfaLLDPScopeRecords === 'function'
            ? window.nfaLLDPScopeRecords() : null;
        if (Array.isArray(records)) {
            records.forEach(function (record) {
                var hosts = new Set();
                addKnownNames(record.device, hosts);
                if (!hosts.size || !isSelected(hosts)) return;
                total++;
                var status = normalize(record.status);
                if (Object.prototype.hasOwnProperty.call(counts, status)) counts[status]++;
            });
        } else {
            // Expanded detail panels are presentation rows, not port records.
            var rows = scopedRows('#lldp-data > tr:not(.lldp-detail-row)');
            rows.forEach(function (row) {
                var status = textAt(row, 7);
                if (Object.prototype.hasOwnProperty.call(counts, status)) counts[status]++;
            });
            total = rows.length;
        }
        metric('#total-connections', total);
        metric('#success-connections', counts.success);
        metric('#failed-connections', counts.failed);
        metric('#warning-connections', counts.warning);
        metric('#no-info-connections', counts['no info']);
    }

    function updateBGP() {
        var rows = scopedRows('#bgp-data > tr');
        var established = 0, problems = 0, healthy = 0;
        rows.forEach(function (row) {
            var stateText = textAt(row, 3);
            var health = textAt(row, 9);
            if (stateText === 'established') established++;
            if (health === 'healthy') healthy++;
            if (health === 'critical' || health === 'warning') problems++;
        });
        metric('#total-devices', uniqueDevices(rows));
        metric('#total-neighbors', rows.length);
        metric('#table-neighbors', rows.length);
        metric('#established-neighbors', established);
        metric('#down-neighbors', problems);
        metric('#health-ratio', rows.length ? (100 * healthy / rows.length).toFixed(1) + '%' : 'N/A');
        // A session may span several address families. Its flap history, EVPN
        // and collection coverage cannot be reconstructed from neighbor rows.
        // The VNIs that reach no other switch have a row for each switch.
        var isolated = scopedRows('#isolated-vnis > table > tbody > tr');
        document.querySelectorAll((isolated.length ? '#evpn .summary-grid' : '#evpn') + ', #total-neighbors-card .metric-sub').forEach(function (section) {
            section.classList.add(GLOBAL_CLASS);
        });
        metric('#isolated-vnis-count', isolated.reduce(function (sum, row) { return sum + Number(row.dataset.vnis); }, 0));
        metric('#bgp-flaps-24h', '—');
        metric('#stale-devices', '—');
        metric('#unknown-devices', '—');
    }

    function updateFlap() {
        var rows = scopedRows('#flap-data > tr');
        // data-status: a port of a switch that did not answer is 'unread', neither of the two
        var count = function (status) { return rows.filter(function (row) { return row.dataset.status === status; }).length; };
        var problematic = count('problematic'), unread = count('unread'), read = rows.length - unread;
        metric('#total-devices', uniqueDevices(rows));
        metric('#total-ports', rows.length);
        metric('#table-ports', rows.length);
        metric('#stable-ports', count('ok'));
        metric('#problematic-ports', problematic);
        labelled('#total-ports-card .metric-label', 'Ports and Bonds', unread, 'not read');
        // Never 100.0% while a port in scope is not stable, as the page
        // itself and the dashboard cap it.
        var share = read ? Number((100 * (read - problematic) / read).toFixed(1)) : null;
        if (share !== null && problematic) share = Math.min(share, 99.9);
        metric('#stability-ratio', share === null ? 'N/A' : share.toFixed(1) + '%');
    }

    function updateGradeReport(tableSelector, unit, statuses) {
        var rows = scopedRows(tableSelector + ' tbody > tr');
        var counts = {};
        statuses.forEach(function (status) { counts[status] = 0; });
        rows.forEach(function (row) {
            var status = String(row.dataset.status || row.dataset.health || '').toLowerCase();
            if (Object.prototype.hasOwnProperty.call(counts, status)) counts[status]++;
        });
        metric('#total-' + unit, rows.length);
        metric('#table-' + unit, rows.length);
        statuses.forEach(function (status) { metric('#' + status + '-' + unit, counts[status]); });
    }

    function updateBER() {
        updateGradeReport('#ber-table', 'ports', ['excellent', 'good', 'warning', 'critical', 'unknown']);
        // The Not Graded card splits its ports under the count: still
        // awaiting a traffic sample, or idle (rows stamped data-idle="1").
        var ungraded = scopedRows('#ber-table tbody > tr').filter(function (row) {
            return String(row.dataset.status || '').toLowerCase() === 'unknown';
        });
        var idle = ungraded.filter(function (row) { return row.dataset.idle === '1'; }).length;
        metric('#awaiting-ports', ungraded.length - idle);
        metric('#idle-ports', idle);
    }

    function updateLogs() {
        var rows = scopedRows('#log-table > tbody > tr[data-device-key]');
        var totals = [0, 0, 0, 0];
        rows.forEach(function (row) {
            for (var i = 0; i < totals.length; i++) totals[i] += numberAt(row, i + 1);
        });
        metric('#total-devices', rows.length);
        metric('#critical-logs', totals[0]);
        metric('#warning-logs', totals[1]);
        metric('#error-logs', totals[2]);
        metric('#info-logs', totals[3]);
    }

    function updateAssets() {
        var rows = scopedRows('#assets-table > tbody > tr');
        var counts = { success: 0, failed: 0, warning: 0, 'no-info': 0 };
        rows.forEach(function (row) {
            var category = row.dataset.statusCategory || 'warning';
            if (Object.prototype.hasOwnProperty.call(counts, category)) counts[category]++;
        });
        metric('#total-devices', rows.length);
        metric('#success-count', counts.success);
        metric('#fail-count', counts.failed);
        metric('#warning-count', counts.warning);
        metric('#no-info-count', counts['no-info']);
    }

    function updatePFC() {
        var rows = scopedRows('#ports > tbody > tr');
        function flag(name) {
            return rows.filter(function (row) { return row.dataset[name] === '1'; }).length;
        }
        metric('#devices-card .metric', uniqueDevices(rows));
        metric('#ports-card .metric', rows.length);
        metric('#exact-card .metric', flag('exact') + '/' + rows.length);
        // data-sort is empty for an unavailable delta, and "0" for a
        // measured but quiet port. Each PFC direction can be measured independently.
        function measured(row, index) {
            return row.dataset.attention === '0' && !!row.cells[index]?.dataset.sort;
        }
        var ecn = rows.filter(function (row) { return measured(row, 4); }).length;
        var rx = rows.filter(function (row) { return measured(row, 7); }).length;
        var tx = rows.filter(function (row) { return measured(row, 9); }).length;
        metric('#ecn-card .metric', ecn ? flag('ecnActive') + '/' + ecn : '—');
        metric('#rx-card .metric', rx ? flag('rxActive') + '/' + rx : '—');
        metric('#tx-card .metric', tx ? flag('txActive') + '/' + tx : '—');
        metric('#loss-card .metric', flag('lossActive'));
        metric('#attention-card .metric', flag('attention'));
    }

    function updateEvpnMh() {
        var rows = scopedRows('#evpn-mh-table > tbody > tr.mh-row');
        function count(predicate) {
            return rows.filter(predicate).length;
        }
        metric('#total-es', rows.length);
        labelled('#total-es-label', 'Local Ethernet Segments', count(function (row) { return row.dataset.status === 'partial_data'; }), 'partial data');
        metric('#table-es', rows.length);
        metric('#healthy-es', count(function (row) { return row.dataset.status === 'healthy'; }));
        metric('#warning-es', count(function (row) { return row.dataset.status === 'warning'; }));
        metric('#critical-es', count(function (row) { return row.dataset.status === 'critical'; }));
        metric('#inactive-es', count(function (row) { return row.dataset.status === 'inactive'; }));
        metric('#bypass-es', count(function (row) { return row.dataset.bypassActive === '1'; }));
        metric('#inconsistent-es', count(function (row) { return row.dataset.inconsistent === '1'; }));
        metric('#orphan-es', count(function (row) { return row.dataset.orphan === '1'; }));
    }

    function updateDuplicate() {
        var ipRows = scopedRows('#ipt > tbody > tr').filter(function (row) {
            return row.dataset.kind !== 'gateway';
        });
        var macRows = scopedRows('#mact > tbody > tr');
        var apipaRows = scopedRows('#apt > tbody > tr');
        var vlans = new Set();
        function trackVlan(row, column) {
            if (row.dataset.vlan) {
                vlans.add(row.dataset.vlan);
                return;
            }
            // Reports retained from previous releases have no structural key.
            var match = (row.cells[column]?.textContent || '').match(/\bvlan\s+(\d+)/i);
            if (match) vlans.add(match[1]);
        }
        ipRows.concat(macRows).forEach(function (row) { trackVlan(row, 1); });
        apipaRows.forEach(function (row) { trackVlan(row, 2); });
        var confirmed = ipRows.filter(function (row) { return row.dataset.kind === 'confirmed'; });
        var values = {
            'active ip duplicates': confirmed.filter(function (row) { return row.dataset.sev === '0'; }).length,
            'quiesced ip duplicates': confirmed.filter(function (row) { return row.dataset.sev === '1' && !row.classList.contains('stale-row'); }).length,
            'claimed now by 2+ macs': ipRows.filter(function (row) { return Number(row.dataset.macCount) >= 2; }).length,
            'single claimant (mobility)': ipRows.filter(function (row) { return Number(row.dataset.macCount) < 2; }).length,
            'confirmed mac conflicts': macRows.filter(function (row) { return row.dataset.kind === 'confirmed'; }).length,
            'mac seen on several switches': macRows.filter(function (row) { return row.dataset.kind === 'fdb-observed'; }).length,
            'mac dad findings': macRows.filter(function (row) { return row.dataset.kind === 'dad'; }).length,
            'active mac mobility': macRows.filter(function (row) {
                return row.dataset.kind === 'mobility' && row.dataset.mobilityActive === 'true';
            }).length,
            'mac mobility signals': macRows.filter(function (row) { return row.dataset.kind === 'mobility'; }).length,
            // Rows contain sightings per switch and VLAN, without the IPs
            // needed to count unique endpoints across the selected switches.
            'apipa (dhcp failed)': apipaRows.length ? '—' : 0,
            'dup-detect off (evpn-mh)': '—',
            'vlans with findings': vlans.size
        };
        document.querySelectorAll('.summary-card').forEach(function (card) {
            var label = normalize(card.querySelector('.metric-label')?.textContent);
            var target = card.querySelector('.metric, .card-value');
            if (Object.prototype.hasOwnProperty.call(values, label)) metricElement(target, values[label]);
            else if (label === 'dup-detect disabled') metricElement(target, '—');
        });
        ['ipt', 'apt'].forEach(function (id) {
            var header = document.getElementById(id)?.closest('.dashboard-section')?.querySelector('.section-header');
            if (header) metricElement(header, header.textContent.split(' — ')[0]);
        });
    }

    function updateTransceiver() {
        if (typeof window.nfaScopeTransceivers === 'function') return;
        var rows = scopedRows('#module-table > tr');
        var models = new Set(), devices = new Set(), firmware = new Map(), modules = new Set();
        rows.forEach(function (row) {
            // Rows are per port; the page stamps each with its physical module,
            // which every breakout sibling of a cage shares. A row without the
            // stamp counts by itself.
            modules.add(row.dataset.module || row);
            devices.add(textAt(row, 0));
            var model = textAt(row, 4), fw = textAt(row, 7);
            if (model) models.add(model);
            if (model && fw) {
                if (!firmware.has(model)) firmware.set(model, new Set());
                firmware.get(model).add(fw);
            }
        });
        metric('#total-modules', modules.size);
        metric('#total-ports', rows.length);
        metric('#unique-models', models.size);
        metric('#devices-count', devices.size);
        var mixed = 0;
        firmware.forEach(function (values) { if (values.size > 1) mixed++; });
        metric('#mixed-fw', mixed);
    }

    function updatePredictive() {
        var report = window.nfaPredictive;
        if (report && (report.unavailable || (report.partial && !report.devices))) {
            document.querySelectorAll('.metric[id^="kpi-"]').forEach(function (el) {
                if (el.textContent !== '—') el.textContent = '—';
            });
            report.updateVisibleCount?.();
            return;
        }
        if (report && report.devices) {
            var totals = {critical: 0, warning: 0, early: 0, physical: 0, congestion: 0, hardware_control: 0, scored: 0};
            var affected = new Set();
            Object.keys(report.devices).forEach(function (name) {
                var hosts = new Set();
                addKnownNames(name, hosts);
                if (!hosts.size || !isSelected(hosts)) return;
                var data = report.devices[name];
                Object.keys(totals).forEach(function (key) { totals[key] += data[key] || 0; });
                if (data.critical || data.warning) affected.add(hosts.values().next().value);
            });
            Object.keys(totals).forEach(function (key) {
                metric('#kpi-' + (key === 'hardware_control' ? 'hardware' : key), totals[key]);
            });
            metric('#kpi-actionable', totals.critical + totals.warning);
            metric('#kpi-devices', affected.size);
            report.updateVisibleCount?.();
            return;
        }
        var rows = scopedRows('#predictive-table > tbody > tr:not(.empty-row)');
        function count(pred) { return rows.filter(pred).length; }
        metric('#kpi-actionable', rows.length);
        metric('#kpi-critical', count(function (r) { return r.dataset.severity === 'CRITICAL'; }));
        metric('#kpi-warning', count(function (r) { return r.dataset.severity === 'WARNING'; }));
        metric('#kpi-early', count(function (r) { return r.dataset.early === '1'; }));
        metric('#kpi-physical', count(function (r) { return r.dataset.family === 'physical'; }));
        metric('#kpi-congestion', count(function (r) { return r.dataset.family === 'congestion'; }));
        metric('#kpi-hardware', count(function (r) { return r.dataset.family === 'hardware_control'; }));
        metric('#kpi-devices', uniqueDevices(rows));
        metric('#kpi-scored', '—');
    }

    // The cards of these reports have no ids: by their labels, as they were at first.
    function cardMetrics(values) {
        document.querySelectorAll('.summary-card').forEach(function (card) {
            var label = card.querySelector('.metric-label');
            var key = normalize(label?.getAttribute('data-lifecycle-original') || label?.textContent);
            if (!Object.prototype.hasOwnProperty.call(values, key)) return;
            var target = card.querySelector('.metric');
            // A check that compared nothing has no result, in no scope.
            var original = target?.getAttribute('data-lifecycle-original') || target?.textContent;
            if (original !== 'N/A') metricElement(target, values[key]);
            if (/ \(fabric-wide\)$/.test(key)) metricElement(label, 'ROUTES (IN SCOPE)');
            // Nothing found in this scope is no red card, whatever the others have.
            if (/^(?:0|(\d+)\/\1)$/.test(String(values[key])) &&
                    (card.classList.contains('card-critical') || card.classList.contains('card-warning'))) {
                card.classList.remove('card-critical', 'card-warning');
                card.classList.add('card-excellent');
            }
        });
    }

    function sum(rows, index) {
        return rows.reduce(function (total, row) { return total + numberAt(row, index); }, 0);
    }

    function updateRoutes() {
        var rows = scopedRows('#rtt > tbody > tr');
        var current = rows.filter(function (row) { return row.dataset.status === 'current'; });
        cardMetrics({
            'routes (fabric-wide)': sum(rows, 3).toLocaleString('en-US'),
            'vrfs on switches, with mgmt': new Set(rows.map(function (row) { return textAt(row, 1); })
                .filter(function (name) { return name && name !== '-'; })).size,
            'devices reporting': uniqueDevices(current) + '/' + uniqueDevices(rows),
            // Those of the last day and the losses that are not over, as the report counts them
            'route anomalies (24h)': scopedRows('#evt > tbody > tr').filter(function (row) { return row.dataset.counted; }).length,
            'bgp routes': sum(rows, 5).toLocaleString('en-US')
        });
    }

    function updateDrift() {
        var events = scopedRows('#evt > tbody > tr');
        var switches = scopedRows('#devt > tbody > tr');
        function changed(seconds) {
            return uniqueDevices(events.filter(function (row) { return Number(row.dataset.age) <= seconds; }));
        }
        cardMetrics({
            'devices tracked': switches.length,
            'devices changed (24h)': changed(86400),
            'devices changed (7d)': changed(604800),
            'drift events (90d)': events.length,
            'missing configs': switches.filter(function (row) { return row.dataset.status === 'missing'; }).length
        });
    }

    function updateFabricCheck() {
        var rows = scopedRows('#fct > tbody > tr');
        function found(check) {
            return rows.filter(function (row) { return row.dataset.check === check; }).length;
        }
        cardMetrics({
            // The page names the findings, not the links and switches it looked at.
            'links checked': '—',
            'devices covered': '—',
            'mtu mismatches': found('mtu-mismatch'),
            'speed mismatches': found('speed-mismatch'),
            'fec mismatches': found('fec-mismatch'),
            'autoneg mismatches': found('autoneg-mismatch'),
            'config ≠ running mtu': found('config-mtu-mismatch'),
            'ports without their vlan': found('vlan-missing'),
            'in maintenance mode': found('maintenance-mode'),
            'configurations disagree': found('not-the-same') + found('used-twice'),
            'not as configured': ['address-missing', 'interface-shut', 'gateway-mac', 'rule-by-hand', 'route-by-hand', 'kernel-setting', 'frr-differs', 'host-elsewhere',
                'mlag-priority', 'arp-suppression', 'other-name', 'file-by-hand', 'not-saved']
                .reduce(function (sum, check) { return sum + found(check); }, 0)
        });
        // "of 82 bridge ports that are up" is the count of the whole fabric
        document.querySelectorAll('.summary-card .metric-sub').forEach(function (note) {
            if (/^of \d/.test(note.textContent)) note.classList.add(GLOBAL_CLASS);
        });
        document.getElementById('mtut')?.closest('.dashboard-section')?.classList.add(GLOBAL_CLASS);
    }

    function updateSummaries() {
        var path = location.pathname.toLowerCase();
        if (path.endsWith('/routes-analysis.html')) return updateRoutes();
        if (path.endsWith('/config-drift-analysis.html')) return updateDrift();
        if (path.endsWith('/fabric-check-analysis.html')) return updateFabricCheck();
        if (path.endsWith('/lldp.html')) return updateLLDP();
        if (path.endsWith('/bgp-analysis.html')) return updateBGP();
        if (path.endsWith('/evpn-mh-analysis.html')) return updateEvpnMh();
        if (path.endsWith('/duplicate-analysis.html')) return updateDuplicate();
        if (path.endsWith('/link-flap-analysis.html')) return updateFlap();
        if (path.endsWith('/optical-analysis.html')) {
            return updateGradeReport(
                '#optical-table', 'ports',
                ['excellent', 'good', 'warning', 'critical', 'down', 'unplugged', 'unknown']
            );
        }
        if (path.endsWith('/ber-analysis.html')) return updateBER();
        if (path.endsWith('/hardware-analysis.html')) {
            return updateGradeReport('#hardware-table', 'devices', ['excellent', 'good', 'warning', 'critical', 'unknown']);
        }
        if (path.endsWith('/log-analysis.html')) return updateLogs();
        if (path.endsWith('/pfc-ecn-analysis.html')) return updatePFC();
        if (path.endsWith('/assets.html')) return updateAssets();
        if (path.endsWith('/transceiver.html')) return updateTransceiver();
        if (path.endsWith('/predictive.html')) return updatePredictive();
    }

    function clearScope() {
        document.querySelectorAll('.' + HIDDEN_CLASS).forEach(function (element) {
            element.classList.remove(HIDDEN_CLASS);
        });
        document.querySelectorAll('.' + GLOBAL_CLASS).forEach(function (element) {
            element.classList.remove(GLOBAL_CLASS);
        });
        document.querySelectorAll('[data-lifecycle-scoped-row]').forEach(function (row) {
            row.removeAttribute('data-lifecycle-scoped-row');
        });
        document.querySelectorAll('select option[data-lifecycle-option]').forEach(function (option) {
            option.hidden = option.getAttribute('data-lifecycle-hidden-original') === '1';
            option.disabled = option.getAttribute('data-lifecycle-disabled-original') === '1';
            option.removeAttribute('data-lifecycle-option');
            option.removeAttribute('data-lifecycle-hidden-original');
            option.removeAttribute('data-lifecycle-disabled-original');
        });
        document.body.classList.remove('nfa-lifecycle-failed');
        document.getElementById('nfa-lifecycle-error')?.remove();
    }

    function isDownloadControl(target) {
        var control = target && target.closest && target.closest('button, a');
        if (!control) return false;
        if (control.id === 'download-csv') return true;
        var onclick = control.getAttribute('onclick') || '';
        return /downloadcsv\s*\(/i.test(onclick) || /download csv/i.test(control.textContent || '');
    }

    function scopedTableForPath() {
        var path = location.pathname.toLowerCase();
        if (path.endsWith('/lldp.html')) return document.querySelector('#lldp-table');
        if (path.endsWith('/bgp-analysis.html')) return document.querySelector('#bgp-table');
        if (path.endsWith('/evpn-mh-analysis.html')) return document.querySelector('#evpn-mh-table');
        if (path.endsWith('/duplicate-analysis.html')) return document.querySelector('#ipt');
        if (path.endsWith('/link-flap-analysis.html')) return document.querySelector('#flap-table');
        if (path.endsWith('/optical-analysis.html')) return document.querySelector('#optical-table');
        if (path.endsWith('/ber-analysis.html')) return document.querySelector('#ber-table');
        if (path.endsWith('/pfc-ecn-analysis.html')) return document.querySelector('#ports');
        if (path.endsWith('/hardware-analysis.html')) return document.querySelector('#hardware-table');
        if (path.endsWith('/log-analysis.html')) return document.querySelector('#log-table');
        if (path.endsWith('/assets.html')) return document.querySelector('#assets-table');
        if (path.endsWith('/transceiver.html')) return document.querySelector('#module-table')?.closest('table');
        if (path.endsWith('/predictive.html')) return document.querySelector('#predictive-table');
        if (path.endsWith('/routes-analysis.html')) return document.querySelector('#rtt');
        if (path.endsWith('/config-drift-analysis.html')) return document.querySelector('#evt');
        if (path.endsWith('/fabric-check-analysis.html')) return document.querySelector('#fct');
        return null;
    }

    function csvEscape(value) {
        value = String(value == null ? '' : value).replace(/\r?\n/g, ' ').trim();
        if (/^[=+\-@\t\r]/.test(value)) value = "'" + value;
        return '"' + value.replace(/"/g, '""') + '"';
    }

    function downloadTransceiverScope(table) {
        if (!table) return;
        var header = typeof window.nfaTransceiverCSVHeaders === 'function'
            ? window.nfaTransceiverCSVHeaders()
            : Array.from(table.querySelectorAll('thead th')).map(function (cell) {
                return normalize(cell.textContent).replace(/\b[a-z]/g, function (letter) { return letter.toUpperCase(); });
            });
        var rows = scopedRows('#module-table > tr').filter(function (row) {
            // A row outside the window of row-window.js passes the filters too.
            var windowed = window.RowWindow && window.RowWindow.isWindowed(row);
            return !row.hidden && !row.classList.contains('tf-hidden') &&
                !row.classList.contains('detail-row') && (windowed || getComputedStyle(row).display !== 'none');
        });
        var lines = [header].concat(rows.map(function (row) {
            if (typeof window.nfaTransceiverFields === 'function') return window.nfaTransceiverFields(row);
            return Array.from(row.cells).map(function (cell) { return canonicalText(cell).trim(); });
        })).map(function (row) { return row.map(csvEscape).join(','); });
        var blob = nfaCSV(lines.join('\n') + '\n');
        var url = URL.createObjectURL(blob);
        var link = document.createElement('a');
        link.href = url;
        var suffix = analysis ? analysis.label(state.scope).replace(/[^a-z0-9_-]+/gi, '_') : state.scope;
        link.download = 'transceiver_inventory_' + suffix + '.csv';
        document.body.appendChild(link);
        link.click();
        link.remove();
        setTimeout(function () { URL.revokeObjectURL(url); }, 1000);
    }

    function prepareScopedCSV(event) {
        if (!isDownloadControl(event.target)) return;
        if (state.pending || state.failed) {
            event.preventDefault();
            event.stopImmediatePropagation();
            return;
        }
        if (state.scope === 'all') return;
        var table = scopedTableForPath();
        // The observer's 40ms debounce may not have classified rows rendered
        // just before this click (chunked renderers); run the same classify
        // pass synchronously so the snapshot below is complete.
        applyNow();
        if (!table || state.failed) {
            event.preventDefault();
            event.stopImmediatePropagation();
            return;
        }
        var path = location.pathname.toLowerCase();
        if (path.endsWith('/transceiver.html')) {
            event.preventDefault();
            event.stopImmediatePropagation();
            downloadTransceiverScope(table);
            return;
        }
        // Duplicate exports IP, MAC and APIPA as one file. Respect the scope
        // on every contributing table for the duration of the native export.
        // A section that is about the whole fabric is hidden, and no part of the file.
        var excluded = Array.from(document.querySelectorAll('tbody tr.' + HIDDEN_CLASS))
            .concat(Array.from(document.querySelectorAll('.' + GLOBAL_CLASS + ' tbody tr')));
        var previous = excluded.map(function (row) {
            return { row: row, display: row.style.display, hidden: row.hidden };
        });
        excluded.forEach(function (row) {
            row.style.display = 'none';
            row.hidden = true;
        });
        // Existing report exporters run synchronously in the same click event.
        // Restore native filter state on the next task.
        setTimeout(function () {
            previous.forEach(function (item) {
                item.row.style.display = item.display;
                item.row.hidden = item.hidden;
            });
        }, 0);
    }

    function failClosed(error) {
        state.failed = true;
        document.body.classList.add('nfa-lifecycle-failed');
        if (!document.getElementById('nfa-lifecycle-error')) {
            var warning = document.createElement('div');
            warning.id = 'nfa-lifecycle-error';
            warning.setAttribute('role', 'alert');
            warning.textContent = 'Analysis Scope could not be verified. Report data is hidden. Refresh the page or reset the scope.';
            document.body.insertBefore(warning, document.body.firstChild);
        }
        console.warn('NFA lifecycle scope was not applied:', error);
    }

    function applyNow() {
        if (state.applying || state.failed) return;
        state.applying = true;
        if (state.observer) state.observer.disconnect();
        try {
            if (state.scope === 'all') {
                clearScope();
                restoreMetrics();
                return;
            }
            filterTables();
            filterCardsAndOptions();
            updateSummaries();
        } catch (error) {
            failClosed(error);
        } finally {
            state.applying = false;
            if (!state.failed && state.observer && document.body) {
                state.observer.observe(document.body, { childList: true, subtree: true });
            }
        }
    }

    function scheduleApply() {
        clearTimeout(state.timer);
        state.timer = setTimeout(applyNow, 40);
    }

    async function legacyDevices() {
        var response = await fetch('/tracking-api.sh?action=status&_=' + Date.now(), {
            cache: 'no-store', headers: { Accept: 'application/json' }
        });
        var payload = await response.json();
        if (!response.ok || payload.success !== true || !Array.isArray(payload.devices)) {
            throw new Error(payload.error || 'tracking response is invalid');
        }
        return payload.devices;
    }

    async function load() {
        try {
            // Keep the predicate and the device list from the same load.
            // Changing the scope in the shell reloads this report.
            state.scope = currentScope();
            if (state.scope === 'all') return applyNow();
            document.body.classList.add('nfa-lifecycle-pending');
            document.body.classList.add('nfa-lifecycle-active');
            var devices = analysis ? await analysis.load(undefined, state.scope) : await legacyDevices();
            state.devices = devices.filter(function (device) { return device && device.hostname; });
            state.byName = new Map(state.devices.map(function (device) {
                var name = String(device.hostname).trim();
                return [hostKey(name), name];
            }));
            state.selected = new Set(state.devices.filter(function (device) {
                return analysis ? analysis.matches(device, state.scope) : device.state === state.scope;
            }).map(function (device) { return hostKey(device.hostname); }));
            window.nfaScopeTransceivers?.(state.selected);
            window.nfaScopeEvpn?.(state.selected);
            if (!state.selected.size) {
                var empty = document.createElement('div');
                empty.id = 'nfa-lifecycle-empty';
                empty.role = 'status';
                empty.textContent = 'No switches match the selected Analysis Scope.';
                document.body.insertBefore(empty, document.body.firstChild);
            }
            applyNow();
            if (state.failed) return;
            state.observer = new MutationObserver(scheduleApply);
            state.observer.observe(document.body, { childList: true, subtree: true });
        } catch (error) {
            failClosed(error);
        } finally {
            state.pending = false;
            document.body.classList.remove('nfa-lifecycle-pending');
            if (document.documentElement) {
                document.documentElement.dataset.nfaScopeReady = '1';
                document.dispatchEvent(new CustomEvent('nfa-scope-ready'));
            }
        }
    }

    var style = document.createElement('style');
    style.textContent =
        '.' + HIDDEN_CLASS + ',.' + GLOBAL_CLASS + '{display:none!important}' +
        '.nfa-lifecycle-pending{visibility:hidden!important}' +
        // Keep new rows from flashing during progressive rendering. Existing
        // rows stay visible while the observer batches hundreds of inserts.
        '.nfa-lifecycle-active :is(#ber-table,#optical-table,#flap-table,#ports,#hardware-table,' +
        '#bgp-table,#evpn-mh-table,#mlag-table,#log-table,#assets-table,#predictive-table,#apt,#ipt,#mact,' +
        '#rtt,#evt,#devt,#fct)' +
        '>tbody>tr:not([data-lifecycle-scoped-row]),' +
        '.nfa-lifecycle-active #module-table>tr:not([data-lifecycle-scoped-row]){visibility:hidden}' +
        '#nfa-lifecycle-empty{margin:14px;padding:12px 14px;border-left:4px solid #76b900}' +
        '#nfa-lifecycle-error{margin:14px;padding:12px 14px;color:#ffcc80;background:#332b20;' +
        'border:1px solid #8a5b19;border-left:4px solid #ff9800;border-radius:4px;font:13px/1.45 sans-serif}' +
        '.nfa-lifecycle-failed>*:not(#nfa-lifecycle-error):not(script):not(style),' +
        '.nfa-lifecycle-failed .dashboard-section,.nfa-lifecycle-failed .table-container{' +
        'display:none!important}';
    document.head.appendChild(style);
    document.addEventListener('click', prepareScopedCSV, true);
    window.NFALifecycleScope = { apply: scheduleApply, applyNow: applyNow, currentScope: currentScope,
        label: function () { return state.scope === 'all' ? 'All Switches' : analysis ? analysis.label(state.scope) : state.scope; } };
    load();
}());
