'use strict';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { skillUses } = require('../scripts/trace_web/app.js');
test('skill records preserve declared stages and never infer missing usage', () => {
  const fixture = require('./fixtures/traces/skill-flow.json');
  assert.equal(skillUses(fixture, 'skill-coordinator').length, 0);
  assert.deepEqual(skillUses(fixture, 'skill-frontend').map(x => [x.stage,x.result]), [['작업 적용','통과 기록'],['선택','미검증']]);
  const reference = skillUses(fixture, 'skill-verifier')[0];
  assert.equal(reference.stage, '문서 참고');assert.equal(reference.result, '미검증');
  const bad = structuredClone(fixture);
  bad.events.find(e => e.id === 'skill-reference').detail.stage = 'executed';
  assert.equal(skillUses(bad,'skill-verifier')[0].valid,false);
  assert.equal(skillUses(bad,'skill-verifier')[0].result,'미검증');
  bad.events.find(e => e.id === 'skill-selected').detail.result.status = 'pass';
  assert.equal(skillUses(bad,'skill-frontend')[1].valid,false);
});
const { extractBody, displayTime, eventWarnings, filterEvents, collectionWarning, statusText, closeoutLines } = require('../scripts/trace_web/app.js');

test('native bodies preserve literal whitespace and inert HTML', () => {
  const text = '지시\n  <img src=x onerror=alert(1)>\n`command`';
  assert.deepEqual(extractBody({ block: { text }, content: 'other' }, 'instruction'), { text, code: false });
  assert.deepEqual(extractBody({ block: { output: 'a\n b' } }, 'tool_result'), { text: 'a\n b', code: true });
  assert.equal(extractBody({ block: { output: { value: 2 } } }, 'tool_result').text, '{\n  "value": 2\n}');
});
test('tool inputs and manual precedence retain original content', () => {
  assert.equal(extractBody({ input: { cmd: 'echo a\n  echo b', command: 'ignored' } }, 'tool_call').text, 'echo a\n  echo b');
  assert.equal(extractBody({ input: 'literal' }, 'tool_call').text, 'literal');
  assert.equal(extractBody({ content: '', summary: 'summary' }, 'decision').text, '');
  assert.equal(extractBody({ reason: 'why', assigned: 'actor' }, 'assignment').text, 'why');
  assert.equal(extractBody([1, 'a'], 'explanation').text, '[\n  1,\n  "a"\n]');
  assert.equal(extractBody({ evidence: 'source' }, 'verification').structured, true);
});
test('UTC time is explicit and unknown or invalid times are not invented', () => {
  assert.equal(displayTime(null), '시각 미확인');
  assert.equal(displayTime('bad-time'), 'bad-time');
  assert.equal(displayTime('2025-01-02T10:20:30.123+09:00'), '2025-01-02 · UTC · 01:20:30.123');
});
test('warnings preserve partial, retrospective, unresolved decisions and truncation', () => {
  assert.deepEqual(eventWarnings({ completeness: 'partial', detail: { recorded_retrospectively: true, state: 'resolved', block: { text: 'x (truncated)', isError: true } } }), ['사건 범위 partial', '사후 기록', '처리됨(resolved) · 승인/거절 결정 미확인', '도구 오류', '원본 잘림 표식 있음']);
  assert.equal(eventWarnings({ completeness: 'complete', detail: { isError: 'true', truncated: false } }).length, 0);
  assert.match(statusText('completed'), /완료/);
  assert.match(statusText(null), /미확인/);
  assert.match(collectionWarning({ completeness: 'unknown' }, [{ completeness: 'partial' }, { completeness: 'unknown' }]), /1개 부분.*1개 범위 미확인/);
});
test('AND filters preserve API order, unknown actors and reset', () => {
  const bundle = { actors: [{ id: 'a', role: 'backend' }], events: [{ id: 'z', actor_id: 'a', kind: 'instruction' }, { id: 'b', kind: 'instruction' }, { id: 'a', actor_id: 'a', kind: 'tool_call' }] };
  assert.deepEqual(filterEvents(bundle, '백엔드 개발자', 'instruction').map(e => e.id), ['z']);
  assert.deepEqual(filterEvents(bundle, '미확인', '').map(e => e.id), ['b']);
  assert.equal(filterEvents(bundle, '미확인', 'tool_call').length, 0);
  assert.deepEqual(filterEvents(bundle, '', '').map(e => e.id), ['z', 'b', 'a']);
});
test('closeout separates verdict, partial recording, process exit and stale evidence', () => {
  assert.match(closeoutLines(null).join(' '), /미등록.*작업 완료를 뜻하지/);
  const view = { current: true, time: '2026-01-02T00:00:00Z', detail: { status: 'completed', verification: 'pass', summary: '<script>literal</script>', recording_status: 'partial', last_collection_time: null } };
  const lines = closeoutLines(view).join(' ');
  assert.match(lines, /검증: 통과/);
  assert.match(lines, /부분 수집.*전체 수집을 뜻하지/);
  assert.match(lines, /프로세스 종료.*별도로 검증하지/);
  assert.match(lines, /시각 미확인/);
  assert.ok(closeoutLines(view).includes('<script>literal</script>'));
  assert.match(closeoutLines({ ...view, current: false })[0], /판정 재확인 필요/);
});

const { usageFor, usageSummary, tokenText, requestExcerpt, flowGroups, durationText } = require('../scripts/trace_web/app.js');
function measuredActor(id, patch = {}) {
  return { id, request_id: 'request', usage: { status: 'measured', source: 'fixture', scope: 'dispatch', task_attributed: true,
    actor_id: id, request_id: 'request', measurement_key: id,
    measurements: { input_tokens: 100, output_tokens: 30, cached_input_tokens: 80, reasoning_output_tokens: 20, total_tokens: 130 }, ...patch } };
}
test('usage totals require explicit matching dispatch attribution; subsets are not added twice', () => {
  const actors = [measuredActor('coordinator'), measuredActor('worker'), { id: 'unmeasured' }];
  const summary = usageSummary(actors);
  assert.equal(summary.covered, 2); assert.equal(summary.total, 260);
  assert.equal(summary.input, 200); assert.equal(summary.output, 60);
  assert.equal(summary.rows[2].total, null);
  assert.equal(usageFor(measuredActor('other', { actor_id: 'wrong' })).kind, 'reference');
  assert.equal(usageFor(measuredActor('other', { request_id: 'wrong' })).kind, 'reference');
  assert.equal(usageFor(measuredActor('other', { task_attributed: false })).kind, 'reference');
});
test('cumulative and duplicate measurements stay visible as references without task aggregation', () => {
  const cumulative = measuredActor('session', { scope: 'session_cumulative' });
  assert.equal(usageFor(cumulative).total, 130);
  assert.equal(usageSummary([cumulative]).total, null);
  const dup = usageSummary([measuredActor('one', { measurement_key: 'same' }), measuredActor('two', { measurement_key: 'same' })]);
  assert.equal(dup.covered, 0); assert.equal(dup.total, null);
  assert.ok(dup.rows.every(r => /중복/.test(r.label)));
});
test('missing, conflicting and invalid measurements cannot become valid zero or total', () => {
  for (const measurements of [{ input_tokens: 1 }, { input_tokens: -1, output_tokens: 2 },
    { input_tokens: 100, output_tokens: 30, total_tokens: 99 }, { input_tokens: 100, output_tokens: 30, cached_input_tokens: 101 },
    { input_tokens: Number.MAX_SAFE_INTEGER, output_tokens: 1 }]) {
    assert.equal(usageFor(measuredActor('bad', { measurements })).kind, 'unavailable');
  }
  assert.equal(usageSummary([{id:'missing'}]).total, null);
  assert.equal(usageSummary([measuredActor('zero', { measurements: { input_tokens: 0, output_tokens: 0 } })]).total, 0);
  assert.equal(tokenText(null), '—'); assert.equal(tokenText(0), '0');
});
test('request and delegation views only use recorded content and parent relationships', () => {
  const bundle = { requests: [{ title: 'A request' }], actors: [{id:'p'}, {id:'a',parent_id:'p'}, {id:'b',parent_id:'a'}],
    events: [{kind:'user_request',detail:{content:'Original <script>literal</script>'}}, {kind:'decision',detail:{summary:'Recorded plan'}}, {kind:'assignment'}] };
  assert.match(requestExcerpt(bundle).text, /Original <script>/);
  assert.deepEqual(flowGroups(bundle).workers.map(a => a.parent_id), ['p','a']);
  assert.equal(flowGroups(bundle).decisions.length, 1);
  assert.match(requestExcerpt({...bundle,events:[]}).text, /수입되지/);
  assert.equal(durationText({ time:'2026-01-01T00:00:00Z' }), null);
  assert.equal(durationText({execution:{started_at:'2026-01-01T00:00:00Z',finished_at:'2026-01-01T00:01:18Z'}}), '1분 18초');
});
test('clipped native preambles are not presented as task descriptions; raw remains unchanged', () => {
  const {instructionExcerpt} = require('../scripts/trace_web/app.js');
  const event = {kind:'instruction',detail:{block:{text:'You are working inside Orca, a multi-agent IDE.\nsecret-session-metadata\n… (truncated)'}}};
  const before = JSON.stringify(event);
  assert.match(instructionExcerpt(event), /잘렸습니다/);
  assert.doesNotMatch(instructionExcerpt(event), /secret-session/);
  assert.equal(JSON.stringify(event), before);
  assert.equal(instructionExcerpt({kind:'instruction',detail:{content:'Implement the UI'}}), 'Implement the UI');
});
test('canonical roles and fixed colours match workflow and keep task labels separate', () => {
  const { roleCatalog, displayActors } = require('../scripts/trace_web/app.js');
  const workflow = require('../workflow.json');
  assert.deepEqual(Object.keys(roleCatalog).sort(), Object.keys(workflow.roles).sort());
  const bundle = { actors: [{ id:'a',role:'구현·테스트·수정' },{ id:'b',role:'프론트엔드 개발자' }], events: [
    {id:'labels',kind:'assignment',detail:{actor_roles:[{actor_id:'a',role_id:'backend',task_title:'TCP 연결 실험'}]}}] };
  const before = JSON.stringify(bundle), actors = displayActors(bundle);
  assert.equal(actors[0].display_role,'백엔드 개발자');
  assert.equal(actors[0].display_task,'TCP 연결 실험');
  assert.equal(actors[0].role,'구현·테스트·수정');
  assert.equal(actors[1].display_role_id,'frontend');
  assert.deepEqual(displayActors({...bundle,actors:bundle.actors.toReversed()}).map(a=>a.display_role_id),['frontend','backend']);
  assert.equal(roleCatalog.backend.color,'#2e9a77');
  assert.equal(JSON.stringify(bundle),before);
  assert.equal(displayActors({actors:[{id:'x',role:'developer'}],events:[]})[0].display_role,'역할 미분류');
  const conflict = {...bundle,events:[...bundle.events,{id:'conflict',kind:'assignment',detail:{actor_roles:[{actor_id:'a',role_id:'frontend',task_title:'Other'}]}}]};
  assert.equal(displayActors(conflict)[0].display_role_conflict,true);
  assert.equal(displayActors(conflict)[0].display_role_id,null);
});
test('role totals reuse globally deduplicated tasks and preserve missing detail counts', () => {
  const { roleUsage, displayActors } = require('../scripts/trace_web/app.js');
  const bundle={actors:[{...measuredActor('one'),role:'backend'},{...measuredActor('two'),role:'backend'},
    {...measuredActor('three',{measurements:{input_tokens:10,output_tokens:5}}),role:'frontend'},{id:'missing',role:'frontend'}],events:[]};
  const groups=roleUsage(usageSummary(displayActors(bundle)));
  assert.equal(groups[0].total,260);assert.equal(groups[0].cached,160);assert.equal(groups[0].reasoning,40);
  assert.equal(groups[0].uncached,40);assert.equal(groups[1].total,15);assert.equal(groups[1].covered,1);
  assert.equal(groups[1].cached,null);assert.equal(groups[1].reasoning,null);
  const duplicate=roleUsage(usageSummary(displayActors({actors:[{...measuredActor('a',{measurement_key:'same'}),role:'backend'},
    {...measuredActor('b',{measurement_key:'same'}),role:'frontend'}],events:[]})));
  assert.ok(duplicate.every(r=>r.total===null));
});
test('append-only observations split tasks while retaining one actor and missing roles', () => {
  const {usageUnits,actorUsage,displayActors,roleUsage}=require('../scripts/trace_web/app.js');
  const fixture=require('./fixtures/traces/native-usage.json'), u=fixture.dispatch_usage;
  const actors=[{id:'sample-worker',request_id:'sample-request',role:'backend',usage:{status:'unavailable'}},
    {id:'coord',request_id:'sample-request',role:'coordinator'}];
  const second=structuredClone(u);second.task_id='second';second.dispatch_id=second.actor_id='second';second.measurement_key='codex.session:session_example:turn:second';
  const bundle={actors,events:[{id:'usage-one',kind:'usage',actor_id:'sample-worker',request_id:'sample-request',detail:{task_title:'첫 작업',usage:u}},
    {id:'usage-two',kind:'usage',actor_id:'sample-worker',request_id:'sample-request',detail:{task_title:'후속 작업',usage:second}}]};
  const before=JSON.stringify(bundle), displayed=displayActors(bundle), units=usageUnits(bundle,displayed), summary=usageSummary(units);
  assert.equal(units.length,3);assert.equal(summary.covered,2);assert.equal(summary.total,240);
  assert.equal(roleUsage(summary).find(r=>r.key==='backend').total,240);
  assert.equal(actorUsage(summary,displayed[0]).total,240);
  assert.equal(actorUsage(summary,displayed[1]).total,null);
  assert.deepEqual(units.slice(0,2).map(a=>a.display_task),['첫 작업','후속 작업']);
  assert.equal(JSON.stringify(bundle),before);
});
test('physical native usage keys cannot be counted through different sources', () => {
  const one=measuredActor('one',{measurement_key:'codex.session:s:turn:t'});
  const two=measuredActor('two',{source:'different',measurement_key:'codex.session:s:turn:t'});
  assert.equal(usageSummary([one,two]).total,null);
});
test('coordinator turn observations join role totals without fabricated dispatches or counting legacy turn references', () => {
  const {usageUnits,displayActors,roleUsage}=require('../scripts/trace_web/app.js');
  const u=structuredClone(require('./fixtures/traces/native-usage.json').dispatch_usage);
  Object.assign(u,{version:2,scope:'native_turn',role:'coordinator',actor_id:'coord',dispatch_id:null,
    request_binding:'explicit_native_turn',message_sha256:'0'.repeat(64)});
  const bundle={actors:[{id:'coord',request_id:'sample-request',role:'coordinator'}],events:[
    {id:'observed',kind:'usage',actor_id:'coord',detail:{task_title:'결과 취합',usage:u}}]};
  const summary=usageSummary(usageUnits(bundle,displayActors(bundle)));
  assert.equal(summary.total,120);assert.equal(summary.rows[0].label,'조율자 턴 측정');
  assert.equal(roleUsage(summary)[0].key,'coordinator');
  assert.equal(usageFor({...bundle.actors[0],usage:u}).kind,'reference');
  assert.equal(usageFor({...usageUnits(bundle)[0],usage:{...u,dispatch_id:'invented'}}).kind,'reference');
});

test('multi-message turns stay atomic and grouping metadata cannot add tokens', () => {
  const {usageUnits, effectiveBundle}=require('../scripts/trace_web/app.js');
  const u=structuredClone(require('./fixtures/traces/native-usage.json').dispatch_usage);
  Object.assign(u,{version:3,scope:'native_turn',role:'coordinator',actor_id:'coord',dispatch_id:null,
    request_binding:'explicit_native_turn',message_bindings:[{line:4,sha256:'0'.repeat(64)},{line:5,sha256:'1'.repeat(64)}]});
  const bundle={actors:[{id:'coord',request_id:'sample-request',role:'coordinator'}],events:[
    {id:'observed',kind:'usage',actor_id:'coord',detail:{task_title:'결과 취합',usage:u}},
    {id:'group',kind:'usage_group',actor_id:'coord',detail:{measurement_event_ids:['observed']}}],
    usage_groups:[{measurements:{total_tokens:120}}]};
  assert.equal(usageSummary(usageUnits(effectiveBundle(bundle))).total,120);
  assert.equal(usageUnits(bundle).length,1); // one atomic observation; the group adds no measurement
});
test('effective view retains original and revision history without mutating the received bundle', () => {
  const {effectiveBundle}=require('../scripts/trace_web/app.js');
  const original={id:'one',actor_id:'wrong'}, current={id:'one',actor_id:'right'};
  const bundle={events:[original,{id:'revision',kind:'revision'}],effective_events:[current],event_revisions:{one:[{detail:{reason:'corrected'}}]}};
  const before=JSON.stringify(bundle), view=effectiveBundle(bundle);
  assert.deepEqual(view.events,[current]);assert.equal(view.original_events[0],original);
  assert.equal(view.event_revisions.one[0].detail.reason,'corrected');assert.equal(JSON.stringify(bundle),before);
});

function profileFixture() {
  const actor={id:'profile-worker',requested:{model:'requested-model',effort:'low'},observed:{model:'legacy-model',effort:'high'}};
  const usage={id:'usage-profile',kind:'usage',actor_id:actor.id,detail:{usage:{measurement_key:'key-one'}}};
  const unknown={model:null,effort:null,status:'unavailable',source:null};
  const profile={id:'profile-proof',kind:'profile',source:'trace.native-profile.v1',actor_id:actor.id,
    detail:{version:1,usage_event_id:usage.id,measurement_key:'key-one',requested:{...unknown},effective:{...unknown},contexts:[{line:3,model:'actual-model',effort:'medium'}]}};
  return {actor,usage,profile,bundle:{actors:[actor],events:[usage,profile],collections:[]}};
}
test('actual model and effort require interval evidence; legacy and requested fields remain references', () => {
  const {profileFor}=require('../scripts/trace_web/app.js'),f=profileFixture();
  const before=JSON.stringify(f.bundle),p=profileFor(f.bundle,f.actor);
  assert.equal(p.actual.model.text,'actual-model');assert.equal(p.actual.effort.text,'medium');
  assert.equal(p.requested.model.state,'registered');assert.equal(p.effective.model.state,'unavailable');
  assert.equal(p.warnings.length,2);assert.equal(JSON.stringify(f.bundle),before);
  assert.equal(profileFor({...f.bundle,events:[f.usage]},f.actor).actual.model.state,'unavailable');
});
test('task views never borrow the actor request for a different dispatch', () => {
  const {profileFor}=require('../scripts/trace_web/app.js'),f=profileFixture();
  const p=profileFor(f.bundle,{...f.actor,id:f.usage.id,owner_actor_id:f.actor.id,observation_id:f.usage.id});
  assert.equal(p.requested.model.state,'unavailable');assert.equal(p.actual.model.text,'actual-model');
});
test('explicit runtime application, native request and actual context stay distinct', () => {
  const {profileFor}=require('../scripts/trace_web/app.js'),f=profileFixture();
  Object.assign(f.profile.detail.requested,{model:'asked',effort:'low',status:'observed'});
  Object.assign(f.profile.detail.effective,{model:'applied',effort:'high',status:'observed'});
  const p=profileFor(f.bundle,f.actor);
  assert.equal(p.requested.model.text,'asked');assert.equal(p.effective.model.text,'applied');assert.equal(p.actual.model.text,'actual-model');
});
test('different context lines vary; disagreeing evidence for the same line conflicts', () => {
  const {profileFor}=require('../scripts/trace_web/app.js'),f=profileFixture();
  f.profile.detail.contexts.push({line:5,model:'other-model',effort:null});
  let p=profileFor(f.bundle,f.actor);assert.equal(p.actual.model.state,'varies');assert.equal(p.actual.effort.state,'partial');
  const other=structuredClone(f.profile);other.id='conflict';other.detail.contexts[0].model='conflicting-model';f.bundle.events.push(other);
  p=profileFor(f.bundle,f.actor);assert.equal(p.actual.model.state,'conflict');
});
test('an actor with another unobserved usage interval is only partially observed', () => {
  const {profileFor}=require('../scripts/trace_web/app.js'),f=profileFixture();
  f.bundle.events.push({...f.usage,id:'usage-later'});
  const p=profileFor(f.bundle,f.actor);assert.equal(p.actual.model.state,'partial');assert.equal(p.covered,1);assert.equal(p.intervals,2);
});
test('repeated evidence enriches unknown request values without adding tokens or changing actual profile', () => {
  const {profileFor,usageUnits}=require('../scripts/trace_web/app.js'),f=profileFixture();
  const later=structuredClone(f.profile);later.id='enriched';later.detail.requested.model='native-request';later.detail.requested.status='observed';f.bundle.events.push(later);
  const p=profileFor(f.bundle,f.actor);assert.equal(p.requested.model.text,'native-request');assert.equal(p.actual.model.state,'known');
  assert.equal(usageUnits(f.bundle).length,1);
});

test('observed native defaults remain distinct from unknown and registered actor requests', () => {
  const {profileFor}=require('../scripts/trace_web/app.js'),f=profileFixture();
  f.profile.detail.requested.status='observed';f.profile.detail.effective.status='observed';
  let p=profileFor(f.bundle,f.actor);
  assert.equal(p.requested.model.state,'unspecified');assert.equal(p.requested.model.text,'native 기본값 요청');
  assert.equal(p.effective.model.text,'적용값 미제공');assert.equal(p.actual.model.text,'actual-model');
  const later=structuredClone(f.profile);later.id='contradiction';later.detail.requested.model='explicit-model';f.bundle.events.push(later);
  p=profileFor(f.bundle,f.actor);assert.equal(p.requested.model.state,'conflict');
});

test('logical tasks consume current explicit groups once, retain physical and unmeasured rows, and never add totals', () => {
  const {logicalTasks,effectiveBundle,usageUnits,roleUsage}=require('../scripts/trace_web/app.js');
  const fixture=require('./fixtures/traces/dashboard-flow.json');
  const bundle=effectiveBundle(fixture), before=JSON.stringify(bundle), measured=usageSummary(usageUnits(bundle));
  const tasks=logicalTasks(bundle,measured), grouped=tasks.filter(t=>t.group);
  assert.equal(grouped.length,1);assert.equal(grouped[0].title,'정정된 화면 구현 · 여러 구간의 공백 보존');
  assert.deepEqual(grouped[0].rows.map(r=>r.actor.observation_id),['usage-0','usage-1']);
  assert.equal(tasks.flatMap(t=>t.rows).length,measured.rows.length);
  assert.equal(new Set(tasks.flatMap(t=>t.rows.map(r=>r.actor.id))).size,measured.rows.length);
  assert.ok(tasks.some(t=>t.rows[0].actor.id==='sample-unmeasured'));
  assert.ok(tasks.some(t=>!t.group && t.rows[0].actor.id==='usage-2'));
  const ungrouped={...bundle,usage_groups:[]};
  assert.equal(usageSummary(usageUnits(ungrouped)).total,measured.total);
  assert.deepEqual(roleUsage(usageSummary(usageUnits(ungrouped))),roleUsage(measured));
  assert.equal(measured.total,840);assert.equal(JSON.stringify(bundle),before);
  assert.equal(bundle.original_events.find(e=>e.id==='synthetic-group').detail.title,'최초 가상 제목');
  assert.match(bundle.event_revisions['synthetic-group'][0].detail.reason,/Synthetic/);
});
test('timeline uses only timezone-bearing interval bounds, keeps gaps, overlaps and zero-duration points', () => {
  const {logicalTasks,effectiveBundle,usageUnits,measurementTimeline,instant}=require('../scripts/trace_web/app.js');
  const bundle=effectiveBundle(require('./fixtures/traces/dashboard-flow.json'));
  const view=measurementTimeline(logicalTasks(bundle,usageSummary(usageUnits(bundle))));
  assert.equal(view.rows.filter(r=>r.valid).length,4);
  assert.equal(view.rows.filter(r=>!r.valid).length,5); // three invalid intervals plus two unmeasured actors
  assert.equal(view.rows.filter(r=>r.point).length,1);
  const grouped=view.rows.filter(r=>r.task.group);
  assert.equal(grouped[1].start-grouped[0].end,120000);
  const overlap=view.rows.find(r=>r.row.actor.id==='usage-2');
  assert.ok(overlap.start < grouped[0].end && overlap.end > grouped[0].start);
  assert.equal(view.end-view.start,240000);
  assert.equal(durationText(bundle.requests[0]),null);
  for(const bad of [null,'bad','2026-01-01T00:00:00','2026-02-30T00:00:00Z','2026-01-01T24:00:00Z']) assert.equal(instant(bad),null);
  assert.equal(instant('2026-01-01T09:00:00+09:00'),instant('2026-01-01T00:00:00Z'));
  assert.equal(durationText({execution:{started_at:'2026-01-01T00:00:00',finished_at:'2026-01-01T00:01:00'}}),null);
  assert.deepEqual(measurementTimeline([]),{rows:[],start:null,end:null});
});

test('millisecond chart points do not assert identical sub-millisecond instants; reversed fractional bounds stay unknown', () => {
  const {measurementInterval,compareInstants}=require('../scripts/trace_web/app.js');
  const row=(a,b)=>({actor:{usage_event:{detail:{usage:{interval:{started_at:a,finished_at:b}}}}}});
  const a='2026-01-01T00:00:00.000001Z',b='2026-01-01T00:00:00.000999Z';
  assert.equal(measurementInterval(row(a,b)).valid,true);
  assert.equal(measurementInterval(row(a,b)).point,true); // position is only millisecond precision
  assert.ok(compareInstants(a,b)<0);
  assert.equal(measurementInterval(row(b,a)).valid,false);
  assert.equal(durationText({execution:{started_at:b,finished_at:a}}),null);
  assert.equal(durationText({execution:{started_at:a,finished_at:b}}),'0초');
  assert.equal(compareInstants(a,'2026-01-01T09:00:00.000001+09:00'),0);
  assert.equal(compareInstants(a,'2026-01-01T00:00:00.0000010Z'),0);
  assert.equal(measurementInterval(row(a,'2026-01-01T00:00:00.001Z')).point,false);
});
test('adjacent segment identity uses member title and individual attributed tokens without group totals', () => {
  const {segmentLabel}=require('../scripts/trace_web/app.js');
  const row={actor:{display_task:'가상 물리 작업 <literal>'},kind:'attributed',total:120};
  assert.equal(segmentLabel(row,1),'구간 2 · 가상 물리 작업 <literal> · 120 tokens');
  assert.equal(segmentLabel({...row,kind:'reference'},0),'구간 1 · 가상 물리 작업 <literal> · — tokens');
});

test('coverage distinguishes imported actors, atomic observations and explicit groups without certifying collection', () => {
  const {usageCoverage,coverageCounts,coverageReason,effectiveBundle,usageUnits,logicalTasks,roleUsage}=require('../scripts/trace_web/app.js');
  const bundle=effectiveBundle(require('./fixtures/traces/usage-coverage.json'));
  const before=JSON.stringify(bundle), summary=usageSummary(usageUnits(bundle)), c=usageCoverage(bundle,summary);
  assert.equal(summary.total,840); assert.equal(c.registeredActors,bundle.actors.length);
  assert.equal(c.physicalObservations,10); assert.equal(c.explicitGroups,1);
  assert.equal(c.measured,7); assert.equal(c.excluded,3); assert.equal(c.unavailable,4);
  assert.equal(c.requestCollectionComplete,false);
  assert.equal(c.ungroupedObservations,8);
  assert.match(coverageReason(summary.rows.find(r=>r.actor.id==='missing-reason')),/<script>literal<\/script>/);
  assert.equal(coverageReason(summary.rows.find(r=>r.actor.id==='conflicting')),'합계 불일치 · 유효한 측정값 미확인 · 요청 합계에 더하지 않음');
  assert.ok(summary.rows.filter(r=>r.actor.id.startsWith('duplicate')).every(r=>/중복/.test(coverageReason(r))));
  assert.equal(roleUsage(summary).reduce((n,r)=>n+(r.total??0),0),840);
  assert.deepEqual(coverageCounts(summary.rows),{measured:7,excluded:3,unavailable:4});
  const ungrouped={...bundle,usage_groups:[]};
  assert.equal(usageCoverage(ungrouped,summary).explicitGroups,0);
  assert.equal(usageSummary(usageUnits(ungrouped)).total,840);
  assert.equal(logicalTasks(bundle,summary).flatMap(t=>t.rows).length,summary.rows.length);
  assert.equal(JSON.stringify(bundle),before);
});
test('empty and fully measured imports both leave request completeness unconfirmed; role mismatch remains ungrouped',()=>{
  const {usageCoverage,usageUnits,logicalTasks,effectiveBundle}=require('../scripts/trace_web/app.js');
  assert.deepEqual(usageCoverage({actors:[],events:[]},usageSummary([])),{registeredActors:0,physicalObservations:0,explicitGroups:0,ungroupedObservations:0,measured:0,excluded:0,unavailable:0,requestCollectionComplete:false});
  const a=measuredActor('root'), b={actors:[a],events:[]};
  assert.equal(usageCoverage(b,usageSummary(usageUnits(b))).requestCollectionComplete,false);
  const f=effectiveBundle(require('./fixtures/traces/dashboard-flow.json'));
  f.usage_groups[0].role='backend';
  assert.equal(logicalTasks(f,usageSummary(usageUnits(f))).filter(t=>t.group).length,0);
  assert.equal(usageSummary(usageUnits(f)).total,840);
});

test('coverage requires validated numeric values rather than empty objects or explicit event presence',()=>{
  const {usageCoverage,usageUnits}=require('../scripts/trace_web/app.js');
  const check=usage=>{const b={actors:[{id:'a',request_id:'request',usage}],events:[]};const s=usageSummary(usageUnits(b));return {s,c:usageCoverage(b,s)}};
  for(const usage of [{status:'unavailable',measurements:{}},{status:'unavailable',tokens:{}},
    {status:'measured',measurements:{note:'missing numbers'}},
    measuredActor('a',{measurements:{input_tokens:10,output_tokens:2,total_tokens:99}}).usage,
    measuredActor('a',{measurements:{input_tokens:-1,output_tokens:2}}).usage]) {
    const {s,c}=check(usage);assert.equal(c.physicalObservations,0);assert.equal(c.ungroupedObservations,0);
    assert.equal(c.registeredActors,1);assert.equal(c.unavailable,1);assert.equal(c.excluded,0);assert.equal(s.total,null);
  }
  const b={actors:[{id:'a',request_id:'request'}],events:[{id:'empty-event',kind:'usage',actor_id:'a',detail:{usage:{status:'unavailable',measurements:{}}}}]};
  const c=usageCoverage(b,usageSummary(usageUnits(b)));assert.equal(c.physicalObservations,0);assert.equal(c.unavailable,1);
});
test('valid zero, tokens alias, partial references, cumulative and duplicate values are numeric records without promotion',()=>{
  const {usageCoverage}=require('../scripts/trace_web/app.js');
  const a=measuredActor('zero',{measurements:{input_tokens:0,output_tokens:0}});
  const alias=measuredActor('alias');delete alias.usage.measurements;alias.usage.tokens={input_tokens:0,output_tokens:0};
  const actors=[a,alias,measuredActor('partial',{status:'partial'}),measuredActor('cumulative',{scope:'session_cumulative'}),
    measuredActor('d1',{measurement_key:'same'}),measuredActor('d2',{measurement_key:'same'})];
  const s=usageSummary(actors),c=usageCoverage({actors,events:[]},s);
  assert.equal(c.physicalObservations,6);assert.equal(c.ungroupedObservations,6);assert.equal(c.measured,2);assert.equal(c.excluded,4);assert.equal(c.unavailable,0);assert.equal(s.total,0);
});
test('multiple events and explicit groups count valid members only while retaining invalid status rows',()=>{
  const {usageCoverage,usageUnits,logicalTasks}=require('../scripts/trace_web/app.js');
  const events=['one','two','invalid'].map(id=>({id,kind:'usage',actor_id:'owner',detail:{usage:{...measuredActor('native-'+id).usage,role:'frontend',...(id==='invalid'?{measurements:{}}:{})}}}));
  const b={actors:[{id:'owner',request_id:'request'}],events,usage_groups:[{event_id:'group',actor_id:'owner',role:'frontend',measurement_event_ids:['one','invalid']}]};
  const s=usageSummary(usageUnits(b)),c=usageCoverage(b,s);
  assert.equal(c.registeredActors,1);assert.equal(c.physicalObservations,2);assert.equal(c.ungroupedObservations,1);assert.equal(c.explicitGroups,1);assert.equal(c.unavailable,1);assert.equal(s.total,260);
  assert.equal(logicalTasks(b,s).flatMap(t=>t.rows).length,3);
  b.usage_groups[0].measurement_event_ids=['invalid'];const invalidGroup=usageCoverage(b,s);
  assert.equal(invalidGroup.explicitGroups,1);assert.equal(invalidGroup.ungroupedObservations,2);
  b.usage_groups=[];assert.equal(usageCoverage(b,s).ungroupedObservations,2);
});
test('conflicting total reason clearly stays unavailable rather than reference/excluded',()=>{
  const {coverageReason,coverageCounts}=require('../scripts/trace_web/app.js');
  const row=usageSummary([measuredActor('bad',{measurements:{input_tokens:10,output_tokens:2,total_tokens:99}})]).rows[0];
  assert.equal(row.kind,'unavailable');assert.deepEqual(coverageCounts([row]),{measured:0,excluded:0,unavailable:1});
  assert.equal(coverageReason(row),'합계 불일치 · 유효한 측정값 미확인 · 요청 합계에 더하지 않음');assert.doesNotMatch(coverageReason(row),/집계 제외|참고값/);
});

test('legacy original and worker followups union without losing or doubling original', () => {
  const {usageUnits,usageSummary}=require('../scripts/trace_web/app.js');
  const values=(i,o)=>({input_tokens:i,output_tokens:o,cached_input_tokens:null,reasoning_output_tokens:null,total_tokens:i+o});
  const original={version:1,status:'measured',scope:'dispatch',task_attributed:true,request_id:'r',role:'backend',task_id:'task',dispatch_id:'dispatch',actor_id:'dispatch',session_id:'s',source:'codex.token_count.cumulative_delta.v1',measurement_key:'codex.session:s:turn:first',measurements:values(100,20),issues:[],interval:{native_turn_id:'first',start_line:2,assignment_line:4,end_line:6,started_at:null,finished_at:null},baseline:{line:null,time:null,values:{input_tokens:0,output_tokens:0,cached_input_tokens:0,reasoning_output_tokens:0,total_tokens:0},method:'zero_reconciled_with_first_usage'},final:{line:5,time:null,values:values(100,20)},increments:[{line:5,time:null,values:values(100,20)}],request_binding:'explicit'};
  const provenance={assignment:{line:4,context_line:3,orca_session_id:'native',task_id:'task',dispatch_id:'dispatch'},message_sha256:'a'.repeat(64),operation_id:'operation',registered_actor_id:'owner',project:'/synthetic',source_path:'/synthetic/source',operation_binding:{request_id:'r',task_id:'task',dispatch_id:'dispatch',run_id:'run',plan:{agent:'codex',project:'/synthetic',usage_collection:{actor_id:'owner',role:'backend'}}}};
  const follow=(turn,start,base,final)=>({...structuredClone(original),version:4,scope:'worker_followup',request_binding:'explicit_worker_followup',measurement_key:`codex.session:s:turn:${turn}`,interval:{native_turn_id:turn,start_line:start,binding_line:start+2,end_line:start+4,started_at:null,finished_at:null},baseline:{line:start-2,time:null,values:values(...base),method:'prior_turn_counter'},final:{line:start+3,time:null,values:values(...final)},measurements:values(final[0]-base[0],final[1]-base[1]),increments:[{line:start+3,time:null,values:values(final[0]-base[0],final[1]-base[1])}],message_bindings:[{line:start+2,sha256:'b'.repeat(64)}],assignment_provenance:provenance});
  const actor={id:'owner',request_id:'r',role:'backend',usage:original};
  const event=u=>({id:u.measurement_key,actor_id:'owner',kind:'usage',detail:{usage:u,task_title:'work'}});
  const bundle={actors:[actor],events:[event(follow('later',7,[100,20],[160,30]))]};
  assert.equal(usageSummary(usageUnits(bundle,[actor])).total,190);
  bundle.events.push(event(follow('second',12,[160,30],[190,40])));
  assert.equal(usageSummary(usageUnits(bundle,[actor])).total,230);
  bundle.events.push(event(original));
  assert.equal(usageSummary(usageUnits(bundle,[actor])).total,230);
  const bad=structuredClone(bundle);bad.actors[0].usage.measurements.total_tokens=999;
  assert.equal(usageSummary(usageUnits(bad,bad.actors)).total,110);
});
