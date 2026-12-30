// What cannot work says so at once: Ask-AI without a provider, and Slack
// switched on without a webhook.
//
// Ask-AI showed "llama3.2 on ollama" where nobody had chosen anything, and
// the first question ended in "Connection refused". Setup saved Slack without
// a webhook with a green "Saved", and no alert ever left.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const read = name => readFileSync(new URL('../html/' + name, import.meta.url), 'utf8');
const ai = read('ai.html'), setup = read('setup.html');
const between = (text, from, to) => text.slice(text.indexOf(from), text.indexOf(to, text.indexOf(from)));

function chat(answers) {
    const elements = {}, asked = [], toasts = [];
    const field = id => (elements[id] ||= { value: '', dataset: {}, style: {}, options: [], hidden: true, textContent: '',
        replaceChildren() {}, focus() {}, setAttribute() {}, remove() {} });
    const page = vm.createContext({
        document: { getElementById: field }, Option: class {}, AbortController, showToast: text => toasts.push(text), toggleSettings() {},
        isStreaming: false, isAnalysisRunning: false, requestGeneration: 0, attachLogsActive: false, analysisRequestController: null,
        MAX_CHAT_MESSAGE_CHARS: 1000, chatRequestController: null,
        buildHistoryPayload() { throw new Error('the question goes out'); },
        async apiCall(action) { asked.push(action); return { success: true, provider: 'ollama', model: 'llama3.2', set_up: answers.length > 1 ? answers.shift() : answers[0] }; },
    });
    vm.runInContext(between(ai, '// ===================== CONFIG', 'function setStatusText')
        + between(ai, 'async function sendMessage() {', '    // Conversation history (PRIOR turns only)')
        + '    buildHistoryPayload(); }\n', page);
    return { page, field, asked, toasts };
}

test('Ask-AI says that no provider is set up, and keeps the question', async () => {
    const { page, field, asked, toasts } = chat([false]);
    await page.loadConfig();
    assert.equal(field('noProvider').hidden, false);
    assert.equal(field('providerBadge').textContent, 'No AI provider');
    field('chatInput').value = 'Which switches are down?';
    // Typed, tested and not saved yet: many providers show a key only once
    field('cfgProvider').value = 'claude';
    field('cfgApiKey').value = 'typed';
    await page.sendMessage();
    assert.deepEqual([field('cfgProvider').value, field('cfgApiKey').value], ['claude', 'typed']);
    assert.deepEqual([toasts, field('chatInput').value], [['No AI provider is set up yet'], 'Which switches are down?']);
    assert.deepEqual(asked, ['get-config', 'get-config']);
    assert.match(ai, /<div class="context-bar" id="noProvider" hidden>/);
    assert.match(ai, /\.context-bar\[hidden\] \{ display: none; \}/);          // its own display would win over "hidden"
    assert.match(ai, /onclick="toggleSettings\(\)">Open settings</);
});

test('a question goes out as soon as there is one, and always with a provider', async () => {
    for (const answers of [[true], [undefined], [false, true]]) {
        const { page, field, toasts } = chat([...answers]);
        await page.loadConfig();
        field('chatInput').value = 'Hello';
        await assert.rejects(page.sendMessage(), /the question goes out/);
        assert.equal(field('noProvider').hidden, true);
        assert.equal(field('providerBadge').textContent, 'llama3.2 on ollama');
        assert.deepEqual(toasts, []);
    }
});

test('Setup saves Slack without a webhook, and does not call it done', async () => {
    const save = async (slack, webhook, master = true, server = 'https://nfa.example') => {
        const said = [], fields = { 'nf-slack': { checked: slack }, 'nf-webhook': { value: webhook }, 'nf-save': {},
            'nf-enabled': { checked: master }, 'nf-server': { value: server } };
        const page = vm.createContext({
            document: { getElementById: id => fields[id] || null }, setStatus: (id, text, kind) => said.push([text, kind]),
            fetch: async () => ({ json: async () => ({ success: true, revision: 'r2' }) }),
            notificationsReady: true, notifRevision: 'r1', notifEditVersion: 1, notifOpSeq: 0, notifDirty: true,
        });
        vm.runInContext(between(setup, 'function nfChk(id)', 'async function loadNotifications')
            + between(setup, 'function nfPayload(){', 'async function testAlert(){'), page);
        await page.saveNotifications();
        assert.equal(page.notifDirty, false);
        return said.at(-1);
    };
    assert.deepEqual(await save(true, '  '), ['Saved, but no alert can be sent: Slack is on, but has no webhook.', 'err']);
    assert.deepEqual(await save(true, 'https://hooks.slack.com/services/x'), ['Saved notifications.yaml \u2713', 'ok']);
    assert.deepEqual(await save(false, ''), ['Saved notifications.yaml \u2713', 'ok']);
    // The test message arrived, and no alert ever did
    assert.deepEqual(await save(true, 'https://hooks.slack.com/services/x', false), ['Saved. No alert is sent as long as Notifications (master) is off.', 'info']);
    assert.deepEqual(await save(false, 'https://hooks.slack.com/services/x'), ['Saved. No alert is sent as long as Slack is not enabled.', 'info']);
    assert.deepEqual(await save(false, 'https://hooks.slack.com/services/x', false), ['Saved notifications.yaml \u2713', 'ok']);
    assert.deepEqual(await save(true, 'https://hooks.slack.com/services/x', true, ' '), ['Saved. Without a Server URL the alerts have no link to NFA.', 'info']);
});
