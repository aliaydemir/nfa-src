import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const source = fs.readFileSync(new URL('../html/fabric-migration.html', import.meta.url), 'utf8');
function fragment(start, end) { return source.slice(source.indexOf(start), source.indexOf(end, source.indexOf(start))); }
test('bounce and selected plan are submitted once and stay fixed through confirmation', async () => {
    const submissions = [], saved = [];
    let confirm;
    const checkbox = {checked: true};
    const context = vm.createContext({
        appliedPlan: {id: 'plan-1', changes: {leaf1: {applied: [{name: 'swp1'}]}}},
        $: () => checkbox, planDevices: () => ['leaf1'],
        confirmAsync: () => new Promise(resolve => {confirm = resolve;}),
        devicesWithOldFiles: async () => [], diffedFiles: {}, generatedNow: {},
        clearTerm() {}, termAppend() {}, showLoading() {},
        ansibleApiCall: async (...args) => { submissions.push(args); return {started: true, job_id: 'job-1'}; },
        localStorage: {setItem: (...args) => saved.push(args)}, DEPLOY_JOB_KEY: 'job',
        pollDeployStatus: async (...args) => {assert.equal(args.length, 1); assert.equal(args[0], 'job-1');}
    });
    vm.runInContext(fragment('    async function runDeploy()', '    // ---------- Step 5:'), context);
    const deploying = context.runDeploy();
    context.appliedPlan = {id: 'plan-2', changes: {leaf2: {applied: [{name: 'swp2'}]}}};
    checkbox.checked = false;
    await new Promise(resolve => setImmediate(resolve));
    confirm(true);
    await deploying;
    assert.equal(submissions.length, 1);
    assert.deepEqual(JSON.parse(JSON.stringify(submissions[0])), ['deploy', 'leaf1', {bounce_plan: 'plan-1'}]);
    assert.equal(JSON.parse(saved[0][1]).plan.id, 'plan-1');
});
test('a deploy says that somebody has generated again since the Diff', async () => {
    // The Diff had shown swp2; a colleague changed swp1 of the same switch and pressed Generate: both were sent
    const asked = async (diffedFiles, generatedNow, devices = ['leaf1', 'leaf2']) => {
        let question;
        const context = vm.createContext({ appliedPlan: { id: 'p', changes: {} }, $: () => ({ checked: false }), planDevices: () => devices,
            confirmAsync: async text => { question = text; return false; }, devicesWithOldFiles: async () => [], diffedFiles, generatedNow });
        vm.runInContext(fragment('    async function runDeploy()', '    // ---------- Step 5:'), context);
        await context.runDeploy();
        return question;
    };
    assert.match(await asked({ leaf1: 'aa', leaf2: 'bb' }, { leaf1: 'aa', leaf2: 'cc' }), /\n\nWARNING: generated again since your Diff, with other content: leaf2\. Run Diff to see what is sent\.$/);
    const many = Array.from({ length: 23 }, (_, number) => `leaf${number + 1}`), all = value => Object.fromEntries(many.map(name => [name, value]));
    assert.match(await asked(all('aa'), all('bb'), many), /other content: leaf1, .*leaf10 and 13 more\. Run Diff/);
    for (const [diffed, now] of [[{}, { leaf1: 'aa' }], [{ leaf1: 'aa' }, { leaf1: 'aa' }], [{ leaf1: 'aa' }, {}]]) assert.doesNotMatch(await asked(diffed, now), /generated again/);
});

test('deploy posts the bounce plan together with the host list', async () => {
    const calls = [];
    const context = vm.createContext({URLSearchParams, fetch: async (...args) => {
        calls.push(args); return {json: async () => ({started: true})};
    }});
    vm.runInContext(fragment('    async function ansibleApiCall(', '    async function runGenerate('), context);
    await context.ansibleApiCall('deploy', 'leaf1', {bounce_plan: 'plan-1'});
    assert.equal(calls.length, 1);
    assert.equal(calls[0][1].method, 'POST');
    assert.deepEqual(JSON.parse(calls[0][1].body), {host: 'leaf1', bounce_plan: 'plan-1'});
});

test('Migration retries a JSON 503, keeps the new job and warns on skipped targets', async () => {
    const lines=[], stored=JSON.stringify({job_id:'new',plan:{id:'new-plan'}});
    let calls=0;
    const page=vm.createContext({
        DEPLOY_JOB_KEY:'job',DEPLOY_POLL_INTERVAL:1,DEPLOY_POLL_MAX_ERRORS:3,
        localStorage:{getItem:()=>stored,removeItem:()=>assert.fail('removed a newer job')},
        sleep:async()=>{},termAppendAnsible(){},showLoading(){},
        termAppend:(id,text,cls)=>lines.push([text,cls]),
        fetch:async()=>++calls===1
            ? {status:503,json:async()=>({success:false,error:'Unavailable'})}
            : {status:200,json:async()=>({success:true,done:true,exit_code:0,
                output:'║ DEPLOY SUMMARY: ║\nTOTAL: 1\n✓ Deployed: 0\n⚠ Unreachable: 1\nPLAY RECAP ***'})},
    });
    vm.runInContext(fragment('    function stripAnsi(', '    function termAppendAnsible(')+
                    fragment('    function showDeployCompletion(', '    function resumeDeployJob('),page);
    await page.pollDeployStatus('old',['leaf1']);
    assert.equal(calls,2);
    assert.equal(lines.at(-1)[1],'warn');
    assert.match(lines.at(-1)[0],/Deployed 0\/1.*Unreachable 1/);
    page.showDeployCompletion({success:true,output:'║ DEPLOY SUMMARY: ║\nTOTAL: 2\n✓ Deployed: 2\n'},['leaf1','leaf2']);
    assert.equal(lines.at(-1)[1],'ok');
    page.showDeployCompletion({success:true,output:'║ DEPLOY SUMMARY: ║\nTOTAL: 1\n✓ Deployed: 1\nPLAY RECAP ***\nleaf1 : ok=2 failed=0 unreachable=1'},['leaf1']);
    assert.equal(lines.at(-1)[1],'warn');
});
