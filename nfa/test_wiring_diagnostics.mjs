import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const source = fs.readFileSync(new URL('../html/lldp.html', import.meta.url), 'utf8');
function part(from, to) {
    const start = source.indexOf('function ' + from + '(');
    const stop = source.indexOf(to, start + 1);
    assert.ok(start >= 0 && stop > start);
    return source.slice(start, stop);
}
const {parse, status} = vm.runInNewContext([
    part('normalizedValue', '// ===== Display aliases'),
    part('validTimestampParts', 'function parseLastModifiedHeader('),
    part('determineLLDPStatus', '// ===== Active P2P'),
    part('parseLLDPReportData', 'function parseAndDisplayLLDPData('),
    '({parse:parseLLDPReportData,status:determineLLDPStatus})'
].join('\n'));

const header = 'Created on 2026-12-14 00-00-00\n=== leaf-a ===\n' +
    'Port Status Exp-Nbr Exp-Nbr-Port Act-Nbr Act-Nbr-Port Port-Status\n';
test('completed empty collection is distinct from truncated results', () => {
    assert.equal(parse(header + '# NFA LLDP complete: 0 rows').length, 0);
    assert.throws(() => parse(header), /no port rows/);
    assert.throws(() => parse(header + 'swp1 Pass a p a p UP\n# NFA LLDP complete: 0 rows'), /marker/);
});
test('multiple candidates are diagnostic text, never a device or a usable port', () => {
    for (const side of ['local', 'remote']) {
        const [row] = parse(header + 'swp1 Fail b p Ambiguous ' + side + '=b:p,c:q UP');
        assert.equal(row.actualDevice, null);
        assert.equal(row.actualPort, null);
        assert.equal(status(row).health, 'Ambiguous LLDP neighbors on ' + side + ' port: b:p, c:q');
    }
    const [legacy] = parse(header + 'swp1 Fail b p Ambiguous None UP');
    assert.match(status(legacy).health, /Ambiguous LLDP/);
});
