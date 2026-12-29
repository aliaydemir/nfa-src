import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const html = fs.readFileSync(new URL('../html/ai.html', import.meta.url), 'utf8');
const settings = html.slice(html.indexOf('// ===================== CONFIG'), html.indexOf('function setStatusText'));
const astra = 'openai/openai/gpt-6.2-astra';
const opus = 'aws/anthropic/bedrock-claude-opus-5-5';

function harness(saved = {provider: 'ollama', model: 'local-model'}, probe = {}) {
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
            return {success: true, reply: 'OK', ...probe};
        },
        showToast() {}, toggleSettings() {},
        setStatusText(el, message, color) { el.textContent = message; el.statusColor = color; },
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

test('loading a disabled NVIDIA search and saving an unrelated preference keeps it off', async () => {
    const h = harness({provider: 'nvidia', model: astra, fallback_model: '', search_model: ''});
    await h.page.loadConfig();
    assert.equal(h.field('cfgSearchModel').value, '');
    h.field('cfgProxyUrl').value = 'http://proxy.example';
    await h.page.saveSettings();
    assert.equal(h.submitted('save-config').search_model, '');
});

test('switching to Ollama clears NVIDIA model routes in both test and save', async () => {
    const h = harness({provider: 'nvidia', model: astra, fallback_model: opus, search_model: 'old/search'});
    await h.page.loadConfig();
    h.choose('cfgProvider', 'ollama');
    h.field('cfgModel').value = 'local-model';
    await h.page.testConnection();
    await h.page.saveSettings();
    for (const action of ['test-connection', 'save-config']) {
        assert.equal(h.submitted(action).model, 'local-model');
        assert.equal(h.submitted(action).fallback_model, '');
        assert.equal(h.submitted(action).search_model, '');
    }
});

test('connection test checks current secondary choices and displays individual failures', async () => {
    const h = harness({provider: 'nvidia', model: astra, search_model: ''}, {
        fallback: {model: opus, ok: false, error: 'model unavailable'},
        search: {model: 'test/search', ok: true},
    });
    await h.page.loadConfig();
    h.choose('cfgNvidiaFallback', opus);
    h.field('cfgSearchModel').value = 'test/search';
    await h.page.testConnection();
    const sent = h.submitted('test-connection');
    assert.equal(sent.fallback_model, opus);
    assert.equal(sent.search_model, 'test/search');
    assert.match(h.field('testResult').textContent, /Fallback .*model unavailable/);
    assert.match(h.field('testResult').textContent, /Search .*OK/);
    assert.notEqual(h.field('testResult').statusColor, '#4caf50');
});

test('List asks the provider in the form, and a click takes the model', async () => {
    const asked = [];
    const answers = [{success: true, models: ['claude-sonnet-5-6', 'claude-haiku-5-5']}, {success: false, models: [], error: 'HTTP 401: bad key'}];
    const h = harness();
    h.page.document.createElement = () => ({style: {}, setAttribute() {}});
    h.page.apiCall = async (action, body) => {
        if (action === 'get-config') return {success: true, provider: 'ollama', model: 'local-model'};
        asked.push([action, {...body}]);
        return answers.shift();
    };
    vm.runInContext(html.slice(html.indexOf('function setStatusText'), html.indexOf('function toggleSettings()')), h.page);
    await h.page.loadConfig();
    assert.equal(h.visible('btnCloudModels'), false);
    for (const [provider, listed] of [['openai', true], ['claude', true], ['gemini', true], ['nvidia', false], ['custom', false]]) {
        h.choose('cfgProvider', provider);
        assert.equal(h.visible('btnCloudModels'), listed, provider);
    }
    h.choose('cfgProvider', 'claude');
    assert.equal(h.field('cfgModelCloud').value, 'claude-sonnet-5-6');
    h.field('cfgApiKey').value = 'typed';
    const list = h.field('cloudModelList');
    list.replaceChildren = (...children) => { list.children = children; };
    list.appendChild = child => list.children.push(child);
    // Another provider is chosen before the answer: these are not its models
    const answer = h.page.apiCall;
    let arrives;
    h.page.apiCall = () => new Promise(resolve => { arrives = () => resolve({success: true, models: ['gpt-6.2-sol']}); });
    h.choose('cfgProvider', 'openai');
    const late = h.page.fetchModels('cfgModelCloud', 'cloudModelList');
    h.choose('cfgProvider', 'claude');
    arrives();
    await late;
    assert.deepEqual(list.children, []);
    h.page.apiCall = answer;
    h.field('cfgApiKey').value = 'typed';
    await h.page.fetchModels('cfgModelCloud', 'cloudModelList');
    assert.equal(asked[0][0], 'list-models');
    assert.deepEqual([asked[0][1].provider, asked[0][1].api_url, asked[0][1].api_key], ['claude', 'https://api.anthropic.com/v1', 'typed']);
    assert.deepEqual(list.children.map(choice => choice.textContent), ['claude-sonnet-5-6', 'claude-haiku-5-5']);
    list.children[1].onclick();
    assert.equal(h.field('cfgModelCloud').value, 'claude-haiku-5-5');
    await h.page.fetchModels('cfgModelCloud', 'cloudModelList');
    assert.equal(list.children[0].textContent, 'HTTP 401: bad key');
    assert.match(html, /\.btn\[hidden\] \{ display: none; \}/);
    assert.match(html, /onclick="fetchModels\('cfgModel', 'ollamaModelList'\)"/);
});

test('a provider starts with a model that it offers today', () => {
    const h = harness();
    for (const [provider, model] of [['gemini', 'gemini-3.8-flash'], ['claude', 'claude-sonnet-5-6'], ['openai', 'gpt-6.2-sol']]) {
        h.choose('cfgProvider', provider);
        assert.equal(h.field('cfgModelCloud').value, model);
    }
});
