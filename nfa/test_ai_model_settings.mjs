import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const html = fs.readFileSync(new URL('../html/ai.html', import.meta.url), 'utf8');
const settings = html.slice(html.indexOf('// ===================== CONFIG'), html.indexOf('function setStatusText'));
const astra = 'openai/openai/gpt-6.2-astra';
const opus = 'aws/anthropic/bedrock-claude-opus-5-5';

function harness(saved = {provider: 'ollama', model: 'local-model'}) {
    const elements = new Map();
    const requests = [];
    function field(id) {
        if (elements.has(id)) return elements.get(id);
        const markup = html.match(new RegExp('<(\\w+)\\b[^>]*\\bid="' + id + '"[^>]*>'))?.[0];
        assert.ok(markup, 'missing control ' + id);
        const element = {
            markup, id, style: {}, dataset: {input: markup.match(/data-input="([^"]+)"/)?.[1]},
            options: [], value: '', hidden: /\shidden\b/.test(markup),
            replaceChildren(...options) { this.options = options; },
            focus() {},
        };
        elements.set(id, element);
        return element;
    }
    const page = vm.createContext({
        document: {getElementById: field},
        Option: class { constructor(text, value) { this.text = text; this.value = value; } },
        async apiCall(action, body) {
            if (action === 'get-config') return {success: true, ...saved};
            requests.push({action, body});
            if (action === 'save-config') saved = {...saved, ...body};
            return {success: true, reply: 'OK'};
        },
        showToast() {}, toggleSettings() {}, setStatusText() {},
    });
    vm.runInContext(settings, page);
    function choose(id, value) {
        const element = field(id);
        assert.match(element.markup, /^<select\b/);
        if (id !== 'cfgProvider') {
            assert.ok(element.options.some(option => option.value === value), 'missing option ' + value);
        }
        const handler = element.markup.match(/\sonchange="([^"]+)"/)?.[1];
        assert.ok(handler, 'missing change handler on ' + id);
        element.value = value;
        vm.runInContext('(function(){' + handler + '}).call(document.getElementById("' + id + '"))', page);
    }
    const submitted = action => requests.findLast(request => request.action === action).body;
    const visible = id => !field(id).hidden && field(id).style.display !== 'none';
    return {page, field, choose, visible, submitted};
}

test('NVIDIA offers model choices and sends the selected routes through Test and Save', async () => {
    const h = harness();
    await h.page.loadConfig();
    h.choose('cfgProvider', 'nvidia');
    assert.equal(h.field('cfgNvidiaModel').value, astra);
    assert.equal(h.field('cfgNvidiaFallback').value, opus);

    const routes = [
        astra, 'openai/openai/gpt-6.2-sol', 'nvidia/moonshotai/kimi-k3.1-pro',
        'nvidia/deepseek-ai/deepseek-v4.1-flash-1017', 'gcp/google/gemini-4-argon',
        'aws/anthropic/bedrock-claude-sonnet-5-5', opus,
    ];
    const choices = id => Array.from(h.field(id).options, option => option.value);
    assert.deepEqual(choices('cfgNvidiaModel'), [...routes, '__custom__']);
    assert.deepEqual(choices('cfgNvidiaFallback'), ['', ...routes, '__custom__']);
    assert.ok(h.visible('cfgNvidiaModel') && h.visible('cfgNvidiaFallback'));
    assert.ok(!h.visible('cfgModelCloud') && !h.visible('cfgFallbackModel'));

    h.choose('cfgNvidiaModel', opus);
    h.choose('cfgNvidiaFallback', astra);
    await h.page.testConnection();
    assert.equal(h.submitted('test-connection').model, opus);
    await h.page.saveSettings();
    assert.equal(h.submitted('save-config').model, opus);
    assert.equal(h.submitted('save-config').fallback_model, astra);
    assert.equal(h.field('cfgNvidiaModel').value, opus);
    assert.equal(h.field('cfgNvidiaFallback').value, astra);
});

test('saved custom NVIDIA routes round-trip and a disabled fallback stays disabled', async () => {
    const customRoute = 'vendor/site-specific-model';
    const h = harness({provider: 'nvidia', model: customRoute, fallback_model: ''});
    await h.page.loadConfig();
    assert.equal(h.field('cfgNvidiaModel').value, '__custom__');
    assert.equal(h.field('cfgModelCloud').value, customRoute);
    assert.ok(h.visible('cfgModelCloud'));
    assert.equal(h.field('cfgNvidiaFallback').value, '');
    await h.page.saveSettings();
    assert.equal(h.submitted('save-config').model, customRoute);
    assert.equal(h.submitted('save-config').fallback_model, '');

    h.choose('cfgNvidiaFallback', '__custom__');
    assert.ok(h.visible('cfgFallbackModel'));
    h.field('cfgFallbackModel').value = 'vendor/custom-fallback';
    await h.page.saveSettings();
    assert.equal(h.submitted('save-config').fallback_model, 'vendor/custom-fallback');
    assert.equal(h.field('cfgNvidiaFallback').value, '__custom__');
    h.choose('cfgNvidiaFallback', '');
    await h.page.saveSettings();
    assert.equal(h.submitted('save-config').fallback_model, '');
});

test('other cloud providers use free text and Ollama uses its own model field', async () => {
    const h = harness();
    await h.page.loadConfig();
    h.choose('cfgProvider', 'nvidia');
    h.choose('cfgProvider', 'openai');
    assert.ok(!h.visible('cfgNvidiaModel') && !h.visible('cfgNvidiaFallback'));
    assert.ok(h.visible('cfgModelCloud') && h.visible('cfgFallbackModel'));
    h.field('cfgModelCloud').value = 'cloud-model';
    h.field('cfgFallbackModel').value = 'another-cloud-model';
    await h.page.testConnection();
    assert.equal(h.submitted('test-connection').model, 'cloud-model');
    await h.page.saveSettings();
    assert.equal(h.submitted('save-config').fallback_model, 'another-cloud-model');

    h.choose('cfgProvider', 'ollama');
    assert.ok(h.visible('cfgOllamaGroup') && !h.visible('cfgCloudGroup'));
    h.field('cfgModel').value = 'local-model';
    await h.page.testConnection();
    assert.equal(h.submitted('test-connection').model, 'local-model');
});
