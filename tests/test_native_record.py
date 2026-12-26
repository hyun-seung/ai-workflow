import copy
import hashlib
import json
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import native_record as nr


def event(kind, payload):
    return {'type': kind, 'timestamp': '2026-01-01T00:00:00Z', 'payload': payload}


def context(**changes):
    p = {'model': 'example-model', 'effort': 'low', 'approvals_reviewer': 'auto_review',
         'approval_policy': 'on-request', 'sandbox_policy': {'type': 'workspace-write', 'network_access': False}}
    p.update(changes)
    return event('turn_context', p)


def assigned(task='task_example', dispatch='ctx_example', body='PRIVATE_TASK_BODY'):
    text = (nr.PREAMBLE + '\nYour task ID is: ' + task +
            '\nYour Orca session ID is: orca_session_id:example\n'
            '=== CLI COMMANDS ===\n'
            'orca orchestration send --task-id ' + task + ' --dispatch-id ' + dispatch +
            '\n=== TASK ===\n' + body)
    return event('response_item', {'type': 'message', 'role': 'user',
                                  'content': [{'type': 'input_text', 'text': text}]})


def usage(inputs=100, outputs=20, **changes):
    values = {'input_tokens': inputs, 'output_tokens': outputs, 'cached_input_tokens': 70,
              'reasoning_output_tokens': 5, 'total_tokens': inputs + outputs}
    values.update(changes)
    return event('event_msg', {'type': 'token_count', 'info': {'total_token_usage': values}})


class JsonDepthTests(unittest.TestCase):
    def test_exact_limit_and_mixed_containers_after_escaped_text(self):
        for slashes in (0, 1, 2, 7, 32):
            with self.subTest(slashes=slashes):
                value = '한글' * 1500 + '\\' * slashes + '"' + '{[' * 100 + '\\' * slashes
                text = json.dumps(value, ensure_ascii=False).encode()
                prefix, suffix = b'{"k":[' * 32, b']}' * 32
                raw = prefix + text + suffix
                nr.bounded_json_depth(raw)
                json.loads(raw)
                with self.assertRaisesRegex(ValueError, '^json_depth_limit$'):
                    nr.bounded_json_depth(prefix + text + b',[]' + suffix)

    def test_depth_is_not_the_total_number_of_containers(self):
        nr.bounded_json_depth(b'[' + b'{},' * 500 + b'[]]', maximum=2)
        nr.bounded_json_depth(b'[[0]]', maximum=2)
        with self.assertRaisesRegex(ValueError, '^json_depth_limit$'):
            nr.bounded_json_depth(b'[[{}]]', maximum=2)

    def test_escape_before_ordinary_text_does_not_hide_closing_quote(self):
        raw = b'["' + b'x' * 4096 + b'\\n",{"key":[]}]'
        with self.assertRaisesRegex(ValueError, '^json_depth_limit$'):
            nr.bounded_json_depth(raw, maximum=2)


class SelectedReaderTests(unittest.TestCase):
    def setUp(self):
        import test_collect_request_usage
        self.f = test_collect_request_usage.CollectionTests()
        self.f.setUp(); self.addCleanup(self.f.doCleanups)
        self.source = self.f.inputs/'source.jsonl'

    def read(self, **kwargs):
        return nr._SelectedSource().read_coordinator_turn(self.f.project,self.source,'session_example','turn_0',
                                                         kwargs.pop('maximum',1073741824), **kwargs)

    def binding(self, data):
        return dict(schema_version=2, request_id='sample-request', actor_id='sample-coordinator', task_id='one',
            role='coordinator', native_turn_id='turn_0', scope='single_work',
            messages=[dict(line=u['line'],sha256=u['content_sha256']) for u in data['user_lines']])

    def test_large_source_default_refusal_and_selected_oracle(self):
        from native_turn_record import collect_turn
        small = nr.read_session(self.f.project,self.source,'session_example')
        small['user_lines'] = small['user_lines'][:1]
        oracle = collect_turn(small,self.binding(small))
        prefix = (json.dumps(self.f.rows[0])+'\n').encode()
        padding = (json.dumps(event('response_item',dict(role='assistant',content='x'*1048576)))+'\n').encode()
        tail = ''.join(json.dumps(r)+'\n' for r in self.f.rows[1:]).encode()
        with self.source.open('wb') as stream:
            stream.write(prefix)
            for _ in range(129): stream.write(padding)
            stream.write(tail)
        with self.assertRaisesRegex(ValueError,'session_file_limit'):
            nr.read_session(self.f.project,self.source,'session_example')
        data = self.read(); measured = collect_turn(data,self.binding(data))
        self.assertEqual(measured['measurements'],oracle['measurements'])
        self.assertEqual(measured['interval']['start_line'],oracle['interval']['start_line']+129)
        interval = data['source_selection']['interval']
        self.assertEqual(interval['start_byte'],len(prefix)+129*len(padding))
        self.assertEqual(interval['sha256'],hashlib.sha256(tail[:interval['bytes']]).hexdigest())
        self.assertEqual(data['lines'],140)
        self.assertLess(len(json.dumps(data['source_selection'])),20000)

    def test_reader_limits_partial_suffix_and_boundary_consistency(self):
        import copy
        from native_turn_record import collect_turn
        original = copy.deepcopy(self.f.rows)
        for suffix in ([event('event_msg',dict(type='token_count',info=None))],
                       [__import__('test_dispatch_usage').boundary('task_started','turn_0')],
                       [__import__('test_dispatch_usage').boundary('turn_aborted','turn_0')]):
            self.f.rows = original[:6]+suffix+original[6:]; self.f.write_source()
            try:
                data = self.read()
                self.assertNotEqual(collect_turn(data,self.binding(data))['status'],'measured')
            except ValueError: pass
        self.f.rows = original; self.f.write_source()
        for name, limit in [('SELECTED_MAX_LINES',2),('SELECTED_MAX_INTERVAL',1),('SELECTED_MAX_METADATA',1),('MAX_LINE_BYTES',16)]:
            with self.subTest(name=name), patch.object(nr,name,limit):
                with self.assertRaises(ValueError): self.read()
        with self.source.open('ab') as stream: stream.write(b'{"private":')
        with self.assertRaisesRegex(ValueError,'^selected_source_invalid$'): self.read()
        self.f.write_source()
        with self.source.open('ab') as stream: stream.write(b'{"type":"x","payload":{"x":'+b'['*65+b'0'+b']'*65+b'}}\n')
        with self.assertRaises(ValueError): self.read()

    def test_source_read_only_modes_links_writable_and_owner(self):
        import os
        self.f.inputs.chmod(0o755); self.source.chmod(0o644)
        self.read()
        for p in (self.f.inputs,self.source):
            mode=p.stat().st_mode
            p.chmod(mode|0o020)
            with self.assertRaises(ValueError): self.read()
            p.chmod(mode)
        alias=self.source.with_suffix('.link');os.link(self.source,alias)
        with self.assertRaises(ValueError): self.read()
        alias.unlink(); raw=self.source.read_bytes();self.source.unlink();self.source.symlink_to(self.f.inputs/'binding0.json')
        with self.assertRaises(ValueError): self.read()
        self.source.unlink();self.source.write_bytes(raw)
        with patch('draft_coordinator_binding.os.getuid',return_value=os.getuid()+1):
            with self.assertRaises(ValueError): self.read()

    def test_one_scan_cache_and_mutation_during_read(self):
        reader=nr._SelectedSource(); original=nr._read_session_snapshot
        with patch.object(nr,'_read_session_snapshot',wraps=original) as scan:
            reader.read_coordinator_turn(self.f.project,self.source,'session_example','turn_0',1073741824)
            reader.read_coordinator_turn(self.f.project,self.source,'session_example','turn_0',1073741824)
            self.assertEqual(scan.call_count,1)
            with self.assertRaises(ValueError):reader.read_coordinator_turn(self.f.project,self.source,'session_example','turn_1',1073741824)
            self.assertEqual(scan.call_count,1)
        depth=nr.bounded_json_depth; changed=False
        def mutate(raw):
            nonlocal changed
            depth(raw)
            if not changed:
                changed=True
                with self.source.open('ab') as stream:stream.write(b'\n')
        with patch.object(nr,'bounded_json_depth',side_effect=mutate):
            with self.assertRaisesRegex(ValueError,'^selected_source_changed$'):self.read()

    def test_metadata_row_counter_context_and_scan_caps(self):
        import copy
        original=copy.deepcopy(self.f.rows)
        for name, rows in [('contexts', [context()]*8192),
                           ('counters', [__import__('test_dispatch_usage').count((100,20,70,5),(0,0,0,0))]*8192),
                           ('rows', [context()]*8191+[__import__('test_dispatch_usage').count()]*8191),
                           ('messages', [original[3]]*1000)]:
            with self.subTest(name=name):
                self.f.rows=copy.deepcopy(original);self.f.rows[4:4]=rows;self.f.write_source()
                with self.assertRaisesRegex(ValueError,'selected_source_limit'):self.read()
        self.f.rows=original;self.f.write_source()
        original_fstat=nr.os.fstat
        def oversize(fd):
            info=original_fstat(fd)
            return __import__('types').SimpleNamespace(st_mode=info.st_mode,st_size=1073741825)
        with patch.object(nr.os,'fstat',side_effect=oversize):
            with self.assertRaisesRegex(ValueError,'selected_source_limit'):self.read()


class WorkerResponseFixture:
    """Small fictional full-source fixture shared by worker custody tests."""
    def __init__(self, root):
        from test_dispatch_usage import boundary, count
        self.root = Path(root).resolve()
        self.project = self.root / 'project'; self.project.mkdir(exist_ok=True)
        self.private = self.root / 'private'; self.private.mkdir(mode=0o700, exist_ok=True)
        self.source = self.root / 'session.jsonl'
        self.snapshot = self.private / 'worker.json'
        self.snapshot.write_text(json.dumps(dict(ok=True, result=dict(
            dispatch=dict(id='ctx_example', taskId='task_example', processIncarnation='structured:example'),
            worker=dict(dispatchId='ctx_example', startOptions=dict(launch=dict(
                requested=dict(agent='codex', model=None, effort=None))))))))
        self.snapshot.chmod(0o600)
        self.operation = dict(state='bound', request_id='sample-request', task_id='task_example',
            dispatch_id='ctx_example', run_id='run_example', plan=dict(project=str(self.project),
            agent='codex', usage_collection=dict(role='backend', actor_id='sample-worker', task_title='Synthetic usage')))
        self.evidence = dict(operation_id='example', operation=self.operation, root_actor_id='sample-coordinator')
        self.rows = [event('session_meta', dict(id='session_example', cwd=str(self.project), source='vscode', originator='orca_desktop')),
            boundary('task_started'), context(), assigned(), count((999,99,0,0)),
            self.response('one', 'turn_one', (100,20,70,5), (100,20,70,5)), boundary('task_complete'),
            boundary('task_started','turn_two'), context(),
            event('response_item',dict(role='user',content=[dict(type='input_text',text='Synthetic later work')],
                internal_chat_message_metadata_passthrough=dict(turn_id='turn_two'))),
            self.response('two','turn_two',(50,10,20,2),(150,30,90,7)), boundary('task_complete','turn_two')]
        self.save()

    @staticmethod
    def response(rid, turn, usage, total):
        def values(v):
            i,o,c,r=v
            return dict(input_tokens=i,output_tokens=o,cached_input_tokens=c,reasoning_output_tokens=r,
                        total_tokens=i+o,cache_write_input_tokens=0)
        return event('token_usage_record',dict(thread_id='session_example',session_id='session_example',
            turn_id=turn,root_turn_id=turn,response_id=rid,usage=values(usage),turn_token_usage=values(usage),
            thread_token_usage=values(total)))

    def save(self):
        self.source.write_text(''.join(json.dumps(r)+'\n' for r in self.rows))
        self.source.chmod(0o644)

    def args(self, followup=False):
        import native_record as nr
        args = dict(project=str(self.project), session_file=str(self.source), session_id='session_example',
            task_id='task_example',dispatch_id='ctx_example',request_id='sample-request',role='backend',
            worker_snapshot=str(self.snapshot),accounting_source='token_usage_record',operation_evidence=self.evidence)
        if followup:
            data=nr.read_session(self.project,self.source,'session_example')
            a=data['assignments'][0]; users=data['user_lines']
            args['followup_binding']=dict(schema_version=1,kind='worker_followup',scope='single_work',
                operation_id='example',request_id='sample-request',task_id='task_example',dispatch_id='ctx_example',
                run_id='run_example',actor_id='sample-worker',role='backend',project=str(self.project),
                source_path=str(self.source),session_id='session_example',native_turn_id='turn_two',
                assignment=dict(line=a['line'],sha256=users[0]['content_sha256']),
                messages=[dict(line=users[1]['line'],sha256=users[1]['content_sha256'])])
        else:
            args['selected_interval']=dict(native_turn_id='turn_one',start_line=2,assignment_line=4,end_line=7)
        return args

    def record(self, followup=False):
        import native_record as nr
        return nr.inspect_session(**self.args(followup))


class WorkerResponseTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.f=WorkerResponseFixture(self.tmp.name)

    def test_explicit_original_and_followup(self):
        for later,version,total in [(False,5,120),(True,6,60)]:
            with self.subTest(later=later):
                record=self.f.record(later); u=record['dispatch_usage']
                self.assertEqual((u['version'],u['status'],u['measurements']['total_tokens']),(version,'measured',total))
                self.assertEqual(u['worker_snapshot_evidence'],record['worker_snapshot_evidence'])
                self.assertEqual(u['assignment_provenance']['registered_actor_id'],'sample-worker')
                self.assertEqual(record.get('usage',{}).get('status','unavailable'),'unavailable')

    def test_original_legacy_last_usage_unavailable_is_retained(self):
        self.f.rows[4]['payload']['info']['last_token_usage']=None; self.f.save()
        args=self.f.args(); [args.pop(k) for k in ('accounting_source','operation_evidence','worker_snapshot')]
        import native_record as nr
        self.assertEqual(nr.inspect_session(**args)['dispatch_usage']['issues'],['last_usage_unavailable'])

    def test_explicit_cli_original_and_followup(self):
        for later in (False,True):
            args=self.f.args(later); argv=[]
            for key,value in args.items():
                if isinstance(value,dict):
                    path=self.f.private/(key+'.json');path.write_text(json.dumps(value));value=str(path)
                argv += ['--'+key.replace('_','-'),value]
            output=self.f.private/('followup.json' if later else 'original.json')
            result=subprocess.run([sys.executable,nr.__file__,*argv,'--output',str(output)],capture_output=True,text=True,timeout=10)
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertEqual(json.loads(output.read_text())['dispatch_usage']['version'],6 if later else 5)

    def test_response_counter_identity_chronology_and_origin_refusals(self):
        original=copy.deepcopy(self.f.rows)
        for kind in ('bool','negative','unsafe','sum','subset','cache-write','detail','cumulative','identity','duplicate','time','boundary','inherited','routing','open','aborted'):
            self.f.rows=copy.deepcopy(original);p=self.f.rows[5]['payload']
            if kind=='bool':p['usage']['input_tokens']=True
            elif kind=='negative':p['usage']['output_tokens']=-1
            elif kind=='unsafe':p['usage']['total_tokens']=2**53
            elif kind=='sum':p['usage']['total_tokens']+=1
            elif kind=='subset':p['usage']['reasoning_output_tokens']=21
            elif kind=='cache-write':p['usage']['cache_write_input_tokens']=31
            elif kind=='detail':p['turn_token_usage']['cached_input_tokens']-=1
            elif kind=='cumulative':p['thread_token_usage']['input_tokens']+=1;p['thread_token_usage']['total_tokens']+=1
            elif kind=='identity':p['session_id']='foreign'
            elif kind=='duplicate':self.f.rows.insert(6,copy.deepcopy(self.f.rows[5]))
            elif kind=='time':self.f.rows[5]['timestamp']=None
            elif kind=='boundary':self.f.rows[1]['timestamp']=None
            elif kind=='inherited':self.f.rows[0]['payload']['forked_from_id']='foreign'
            elif kind=='routing':self.f.rows.insert(4,event('response_item',dict(role='user',content=[])))
            elif kind=='open':self.f.rows=self.f.rows[:6]
            else:self.f.rows[6]['payload']['type']='turn_aborted'
            self.f.save()
            with self.subTest(kind=kind),self.assertRaises(ValueError):self.f.record()

    def test_snapshot_private_input_identity_and_json_refusals(self):
        raw=self.f.snapshot.read_bytes()
        for kind in ('identity','agent','nonprivate','duplicate','nonfinite','deep','hardlink','symlink'):
            self.f.snapshot.unlink(missing_ok=True);self.f.snapshot.write_bytes(raw);self.f.snapshot.chmod(0o600)
            if kind in ('identity','agent'):
                row=json.loads(raw)
                if kind=='identity':row['result']['dispatch']['processIncarnation']='structured:foreign'
                else:row['result']['worker']['startOptions']['launch']['requested']['agent']='foreign'
                self.f.snapshot.write_text(json.dumps(row))
            elif kind=='nonprivate':self.f.snapshot.chmod(0o644)
            elif kind=='duplicate':self.f.snapshot.write_text('{"ok":true,"ok":true}')
            elif kind=='nonfinite':self.f.snapshot.write_text('{"ok":NaN}')
            elif kind=='deep':self.f.snapshot.write_text('['*66+'0'+']'*66)
            elif kind=='hardlink':
                import os
                os.link(self.f.snapshot,self.f.private/'hardlink')
            elif kind=='symlink':
                real=self.f.private/'real';self.f.snapshot.rename(real);self.f.snapshot.symlink_to(real)
            with self.subTest(kind=kind),self.assertRaises((ValueError,OSError)):self.f.record()

    def test_new_cli_argument_errors_keep_values_private(self):
        secret='PRIVATE_WORKER_ARGUMENT'
        base=[sys.executable,nr.__file__]
        for option in ('--accounting-source','--accounting-source='+secret,'--accounting-sour'):
            argv=[option] if '=' in option else [option,secret]
            result=subprocess.run(base+argv,capture_output=True,text=True,timeout=10)
            self.assertEqual(result.returncode,2);self.assertEqual(result.stderr,'Invalid command arguments.\n')
            self.assertNotIn(secret,result.stderr)


class NativeRecordTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.project = self.root / 'project'
        self.project.mkdir()
        self.source = self.root / 'session.jsonl'
        self.output = self.root / 'private' / 'metadata.json'
        self.meta = event('session_meta', {'id': 'session_example', 'cwd': str(self.project),
                                         'originator': 'orca_desktop', 'source': 'vscode', 'cli_version': '0.0.0'})
        self.rows = [self.meta, context(), assigned(), usage()]
        self.save()

    def save(self):
        self.source.write_text(''.join(json.dumps(r) + '\n' for r in self.rows), encoding='utf-8')

    def inspect(self, **changes):
        args = dict(project=self.project, session_file=self.source, session_id='session_example',
                    task_id='task_example', dispatch_id='ctx_example', expected={'reviewer': 'auto_review'})
        args.update(changes)
        return nr.inspect_session(**args)

    def cli(self, *extra):
        return subprocess.run([sys.executable, str(Path(nr.__file__)), '--project', str(self.project),
                               '--session-file', str(self.source), '--session-id', 'session_example',
                               '--task-id', 'task_example', '--dispatch-id', 'ctx_example',
                               '--output', str(self.output), *extra], text=True, capture_output=True, timeout=10)

    def test_metadata_binding_and_source_hash(self):
        result = self.inspect()
        self.assertEqual(result['binding']['line'], 3)
        self.assertEqual(result['verification']['status'], 'pass')
        self.assertEqual(result['source']['sha256'], hashlib.sha256(self.source.read_bytes()).hexdigest())
        self.assertEqual(result['observed_contexts'][0]['values']['model'], 'example-model')
        self.assertFalse(result['live_state_verified'])
        self.assertFalse(result['task_acceptance_evaluated'])

    def test_explicit_null_parser_marker_retains_provenance_only(self):
        normal = nr.read_session(self.project, self.source, 'session_example')['measurements'][0]
        self.assertNotIn('explicit_info_null', normal)
        for payload, marked in [(dict(type='token_count', info=None), True),
                                (dict(type='token_count'), False),
                                (dict(type='token_count', info={}), False)]:
            self.rows[3] = event('event_msg', payload); self.save()
            sample = nr.read_session(self.project, self.source, 'session_example')['measurements'][0]
            self.assertEqual(sample.get('explicit_info_null', False), marked)
            self.assertEqual(sample['line'], 4)
            self.assertEqual(sample['time'], normal['time'])
            self.assertIsNone(sample['values'])
            self.assertNotIn('payload', sample)

    def test_cli_leading_null_and_hidden_increment(self):
        from test_dispatch_usage import boundary, count
        self.rows = [self.meta, boundary('task_started'), context(), assigned(),
                     event('event_msg', dict(type='token_count', info=None)), count(), boundary('task_complete')]
        self.save()
        run = self.cli(); self.assertEqual(run.returncode, 0, run.stderr)
        value = json.loads(self.output.read_text())['dispatch_usage']
        self.assertEqual(value['status'], 'measured')
        self.assertEqual(value['measurements']['total_tokens'], 120)
        self.output = self.output.with_name('negative.json')
        self.rows[5] = count((200, 40, 140, 10), (100, 20, 70, 5)); self.save()
        run = self.cli(); self.assertEqual(run.returncode, 0, run.stderr)
        value = json.loads(self.output.read_text())['dispatch_usage']
        self.assertEqual(value['issues'], ['counter_increment_mismatch'])
        self.assertEqual(value['measurements'], {})

    def test_modern_generated_prose_is_not_a_command(self):
        text = self.rows[2]['payload']['content'][0]['text']
        text = text.replace('=== CLI COMMANDS ===', '# Add --files-modified only with real values; do not pass --task-id and --dispatch-id here.\n=== CLI COMMANDS ===')
        text = text.replace('orca orchestration send', 'orca orchestration send --from orca_session_id:example --type worker_done --body "<three sentences>"')
        self.rows[2]['payload']['content'][0]['text'] = text
        self.save()
        self.assertEqual(self.inspect()['binding']['dispatch_id'], 'ctx_example')

    def test_conflicting_commands_duplicate_and_truncated_headers(self):
        original = self.rows[2]['payload']['content'][0]['text']
        for extra in ('orca orchestration send --task-id task_example --dispatch-id other',
                      'orca orchestration send --from wrong --task-id task_example --dispatch-id ctx_example',
                      'Your task ID is: task_example', 'Your Orca session ID is: bad value',
                      'orca orchestration send --task-id task_example --dispatch-id'):
            self.rows[2]['payload']['content'][0]['text'] = original.replace('=== TASK ===', extra + '\n=== TASK ===')
            self.save()
            with self.subTest(extra=extra), self.assertRaises(ValueError): self.inspect()

    def command_payload(self, command):
        payload = assigned()['payload']
        text = payload['content'][0]['text']
        payload['content'][0]['text'] = text.replace(
            'orca orchestration send --task-id task_example --dispatch-id ctx_example', command)
        return payload

    def test_command_option_values_never_bind_assignment(self):
        legacy = 'orca orchestration send --task-id task_example --dispatch-id ctx_example'
        self.assertEqual(nr.assignment(self.command_payload(legacy))['dispatch_id'], 'ctx_example')
        for option in ('--body', '--subject', '--report-path', '--files-modified'):
            # A flag-shaped value neither creates nor duplicates a task option.
            command = legacy + ' ' + option + ' "--task-id"'
            with self.subTest(option=option):
                self.assertEqual(nr.assignment(self.command_payload(command))['task_id'], 'task_example')
        for option, value in (('--body', 'text'), ('--subject', 'subject'), ('--type', 'worker_done'),
                              ('--outcome', 'succeeded'), ('--files-modified', 'fixture.py'),
                              ('--report-path', '/example/private/report.json')):
            for suffix in (option, option + ' ' + value + ' ' + option + ' ' + value):
                with self.subTest(suffix=suffix), self.assertRaises(ValueError):
                    nr.assignment(self.command_payload(legacy + ' ' + suffix))
        for command in (
                'orca orchestration send --body "--task-id" task_example --dispatch-id ctx_example',
                'orca orchestration send --subject "--dispatch-id" ctx_example --task-id task_example',
                legacy + ' --body', legacy + ' --body "text" --body "again"',
                legacy + ' --subject', legacy + ' --unknown value', legacy + ' positional',
                legacy + ' --type unsupported', legacy + ' --outcome unknown',
                legacy + ' --body "unterminated', legacy + ' --task-id task_example'):
            with self.subTest(command=command), self.assertRaises(ValueError):
                nr.assignment(self.command_payload(command))

    def test_modern_generated_commands_consume_all_supported_values(self):
        commands = '\n'.join((
            'orca orchestration ask --from orca_session_id:example --question "--task-id"',
            'orca orchestration send --from orca_session_id:example --type escalation '
            '--subject "Blocked: fixture" --body "--dispatch-id" --task-id task_example --dispatch-id ctx_example',
            'orca orchestration send --from orca_session_id:example --type worker_done '
            '--subject "Fixture done" --body "--task-id" --task-id task_example --dispatch-id ctx_example '
            '--outcome succeeded --files-modified fictional.py --report-path /example/private/report.json',
            'orca orchestration task-update --from orca_session_id:example --note "--from"'))
        self.assertEqual(nr.assignment(self.command_payload(commands))['orca_session_id'], 'orca_session_id:example')
        for broken in (' --note', ' --from wrong', ' --unsupported value'):
            with self.subTest(broken=broken), self.assertRaises(ValueError):
                nr.assignment(self.command_payload(commands + broken))

    def test_actual_cli_argument_errors_are_private_and_help_remains_useful(self):
        before = self.source.read_bytes()
        for extra in (('--role', '/fictional/private/SECRET_CANARY'),
                      ('--unknown', '/fictional/private/SECRET_CANARY'),
                      ('--session-f', '/fictional/private/SECRET_CANARY'), ('--worker-snapshot',)):
            with self.subTest(extra=extra):
                result = self.cli(*extra)
                self.assertEqual(result.returncode, 2)
                self.assertEqual(result.stderr, 'Invalid command arguments.\n')
                self.assertEqual(result.stdout, '')
                self.assertFalse(self.output.exists())
        result = subprocess.run([sys.executable, nr.__file__, '--project', '/fictional/private/SECRET_CANARY'],
                                capture_output=True, text=True, timeout=5)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stderr, 'Invalid command arguments.\n')
        result = self.cli('--help')
        self.assertEqual(result.returncode, 0)
        self.assertIn('--session-file', result.stdout)
        self.assertEqual(result.stderr, '')
        self.assertEqual(self.source.read_bytes(), before)

    def test_rejects_wrong_identity_and_project(self):
        for change in ({'session_id': 'different'}, {'task_id': 'different'}, {'dispatch_id': 'different'},
                       {'project': self.root}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.inspect(**change)

    def test_excludes_guardian_and_other_origins(self):
        for source, origin in (({'subagent': {'other': 'guardian'}}, 'orca_desktop'),
                               ('cli', 'orca_desktop'), ('vscode', 'other')):
            self.rows[0]['payload'].update(source=source, originator=origin)
            self.save()
            with self.subTest(source=source), self.assertRaisesRegex(ValueError, 'not_supported'):
                self.inspect()

    def test_reference_in_task_body_is_not_assignment(self):
        self.rows[2] = assigned('task_other', 'ctx_other', body='Your task ID is: task_example\n--dispatch-id ctx_example')
        self.save()
        with self.assertRaisesRegex(ValueError, 'missing_or_ambiguous'):
            self.inspect()

    def test_quoted_preamble_not_a_real_assignment(self):
        self.rows[2]['payload']['content'][0]['text'] = 'Quoted example:\n' + self.rows[2]['payload']['content'][0]['text']
        self.save()
        with self.assertRaises(ValueError):
            self.inspect()

    def test_ambiguous_header_or_duplicate_assignment_rejected(self):
        original = copy.deepcopy(self.rows)
        self.rows[2]['payload']['content'][0]['text'] = self.rows[2]['payload']['content'][0]['text'].replace(
            '=== TASK ===', '--dispatch-id ctx_other\n=== TASK ===')
        self.save()
        with self.assertRaises(ValueError):
            self.inspect()
        self.rows = original + [context(), assigned()]
        self.save()
        with self.assertRaises(ValueError):
            self.inspect()

    def test_raw_body_tools_and_hidden_reasoning_are_not_saved(self):
        self.rows.extend([event('response_item', {'type': 'reasoning', 'summary': 'PRIVATE_REASONING'}),
                          event('response_item', {'role': 'assistant', 'channel': 'analysis',
                                                 'content': [{'type': 'text', 'text': 'PRIVATE_ANALYSIS'}]}),
                          event('response_item', {'type': 'function_call_output', 'output': 'PRIVATE_TOOL_OUTPUT'})])
        self.rows[1]['payload']['extra_secret'] = 'PRIVATE_CONTEXT_EXTRA'
        self.rows[-1]['payload']['credentials'] = 'PRIVATE_CREDENTIAL'
        self.save()
        text = json.dumps(self.inspect())
        self.assertNotIn('PRIVATE_', text)

    def test_all_contexts_checked_when_mode_changes(self):
        self.rows.extend([context(approvals_reviewer='user'), usage(200, 30)])
        self.save()
        result = self.inspect()
        self.assertEqual(len(result['observed_contexts']), 2)
        self.assertEqual(result['verification']['checks']['reviewer']['status'], 'fail')

    def test_missing_expected_field_is_unverified(self):
        del self.rows[1]['payload']['approvals_reviewer']
        self.save()
        self.assertEqual(self.inspect()['verification']['status'], 'unverified')

    def test_no_expectations_is_not_a_verification_pass(self):
        self.assertEqual(self.inspect(expected={})['verification']['status'], 'not_requested')

    def test_unknown_nested_policy_and_network_not_inferred(self):
        self.rows[1] = context(approval_policy={'granular': {}}, sandbox_policy={'type': 'workspace-write'})
        self.save()
        result = self.inspect(expected={'approval_policy': 'on-request'})
        self.assertEqual(result['verification']['status'], 'unverified')
        self.assertIsNone(result['observed_contexts'][0]['values']['network_access'])

    def test_cumulative_usage_uses_last_snapshot_once(self):
        self.rows.extend([usage(), usage(200, 40), usage(200, 40)])
        self.save()
        value = self.inspect()['usage']
        self.assertEqual(value['tokens']['total_tokens'], 240)
        self.assertEqual(value['status'], 'measured')
        self.assertEqual(value['scope'], 'session_cumulative')
        self.assertFalse(value['task_attributed'])

    def test_later_assignment_does_not_change_earlier_profile_or_usage(self):
        self.rows.extend([context(model='another-model', approvals_reviewer='user'),
                          assigned('task_second', 'ctx_second'), usage(300, 50)])
        self.save()
        first = self.inspect()
        second = self.inspect(task_id='task_second', dispatch_id='ctx_second', expected={'reviewer': 'user'})
        self.assertEqual(first['verification']['status'], 'pass')
        self.assertEqual(first['usage']['tokens']['total_tokens'], 120)
        self.assertEqual(second['usage']['tokens']['total_tokens'], 350)
        self.assertEqual(first['usage']['measurement_key'], second['usage']['measurement_key'])
        self.assertFalse(second['usage']['task_attributed'])
        self.assertEqual(second['observed_contexts'][0]['values']['model'], 'another-model')

    def test_missing_followup_context_rejects_both_attributions(self):
        self.rows.extend([assigned('task_second', 'ctx_second'), usage(300, 50)])
        self.save()
        for args in ({}, {'task_id': 'task_second', 'dispatch_id': 'ctx_second'}):
            with self.subTest(args=args), self.assertRaisesRegex(ValueError, 'boundary_unknown'):
                self.inspect(**args)

    def test_missing_or_empty_usage_is_not_zero(self):
        variants = [None, {}, {'total_token_usage': {}}, {'total_token_usage': {'input_tokens': None}}]
        for info in variants:
            self.rows[3]['payload']['info'] = info
            self.save()
            result = self.inspect()['usage']
            self.assertEqual(result['status'], 'unavailable')
            self.assertIsNone(result['tokens']['total_tokens'])

    def test_no_usage_event(self):
        self.rows.pop()
        self.save()
        self.assertEqual(self.inspect()['usage']['status'], 'unavailable')

    def test_invalid_token_values_mark_unavailable(self):
        for change in ({'input_tokens': True}, {'input_tokens': -1}, {'input_tokens': '100'},
                       {'cached_input_tokens': 101}, {'reasoning_output_tokens': 21}, {'total_tokens': 999}):
            self.rows[3] = usage(**change)
            self.save()
            with self.subTest(change=change):
                self.assertEqual(self.inspect()['usage']['status'], 'unavailable')

    def test_decreasing_usage_and_late_missing_measurement_are_partial(self):
        self.rows.extend([usage(80, 15), event('event_msg', {'type': 'token_count', 'info': None})])
        self.save()
        value = self.inspect()['usage']
        self.assertEqual(value['status'], 'partial')
        self.assertIn('non_monotonic_session_usage', value['issues'])

    def test_optional_token_fields_missing_and_exact_total_derived(self):
        self.rows[3]['payload']['info']['total_token_usage'] = {'input_tokens': 100, 'output_tokens': 20}
        self.save()
        value = self.inspect()['usage']
        self.assertEqual(value['status'], 'measured')
        self.assertEqual(value['tokens']['total_tokens'], 120)
        self.assertIsNone(value['tokens']['cached_input_tokens'])

    def test_json_errors_do_not_echo_private_content(self):
        for raw in ('{"PRIVATE_MALFORMED":', '{"type":"a","type":"b","payload":{}}',
                    '{"type":"x","payload":{"n":NaN}}', '[]'):
            self.source.write_text(raw)
            result = self.cli()
            self.assertEqual(result.returncode, 2)
            self.assertNotIn('PRIVATE_', result.stderr)
            self.assertFalse(self.output.parent.exists())

    def test_file_and_line_limits_fail_without_output(self):
        for limit in ('MAX_BYTES', 'MAX_LINE_BYTES'):
            with patch.object(nr, limit, 8), self.assertRaisesRegex(ValueError, 'limit'):
                self.inspect()

    def test_read_changes_are_detected(self):
        original = nr.observed
        def modify(payload):
            with self.source.open('a') as f:
                f.write('\n')
            return original(payload)
        with patch.object(nr, 'observed', modify), self.assertRaisesRegex(ValueError, 'changed_during_read'):
            self.inspect()

    def test_private_record_permissions_and_no_overwrite(self):
        record = self.inspect()
        path = nr.write_record(record, self.output, self.project)
        original = path.read_bytes()
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(path.parent.stat().st_mode), 0o700)
        with self.assertRaises(FileExistsError):
            nr.write_record(record, self.output, self.project)
        self.assertEqual(path.read_bytes(), original)

    def test_public_git_and_symlink_outputs_rejected(self):
        gitdir = self.root / 'gitrepo'
        gitdir.mkdir(); (gitdir / '.git').mkdir()
        public = self.root / 'public'; public.mkdir(mode=0o755)
        private = self.root / 'safe'; private.mkdir(mode=0o700)
        alias = self.root / 'alias'; alias.symlink_to(private, target_is_directory=True)
        for out in (self.project / 'out.json', gitdir / 'out' / 'out.json', public / 'out.json', alias / 'out.json'):
            with self.subTest(output=out), self.assertRaises(ValueError):
                nr.write_record(self.inspect(), out, self.project)
            self.assertFalse(out.exists())

    def test_cli_success_and_failure_codes_preserve_mismatch_record(self):
        result = self.cli('--expect-reviewer', 'user')
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(json.loads(self.output.read_text())['verification']['status'], 'fail')
        self.output.unlink()
        result = self.cli('--expect-reviewer', 'auto_review', '--expect-model', 'example-model')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)['verification'], 'pass')
        self.assertNotIn('input_tokens', result.stdout)

    def test_cli_unknown_and_bad_input_codes(self):
        self.rows[1]['payload'].pop('approvals_reviewer'); self.save()
        result = self.cli('--expect-reviewer', 'auto_review')
        self.assertEqual(result.returncode, 1)
        self.output.unlink()
        self.rows[0]['payload']['id'] = 'wrong'; self.save()
        result = self.cli()
        self.assertEqual(result.returncode, 2)
        self.assertFalse(self.output.exists())

    def test_cli_request_context_collects_dispatch_usage_separately(self):
        self.rows.insert(1,event('event_msg',{'type':'task_started','turn_id':'native_one'}))
        self.rows[-1]['payload']['info']['last_token_usage']=dict(self.rows[-1]['payload']['info']['total_token_usage'])
        self.rows.append(event('event_msg',{'type':'task_complete','turn_id':'native_one'}));self.save()
        result=self.cli('--request-id','request_example','--role','backend')
        self.assertEqual(result.returncode,0,result.stderr)
        saved=json.loads(self.output.read_text())
        self.assertTrue(saved['dispatch_usage']['task_attributed'])
        self.assertEqual(saved['dispatch_usage']['measurements']['total_tokens'],120)
        self.assertFalse(saved['usage']['task_attributed'])
        self.assertNotIn('input_tokens',result.stdout)

    def test_duplicate_meta_and_missing_context_rejected(self):
        original = copy.deepcopy(self.rows)
        for rows in ([self.meta] + original, [self.meta, assigned(), usage()]):
            self.rows = rows; self.save()
            with self.assertRaises(ValueError):
                self.inspect()

    def snapshot(self, model=None, effort=None):
        value = {'ok': True, 'result': {
            'dispatch': {'id': 'ctx_example', 'taskId': 'task_example', 'processIncarnation': 'structured:example'},
            'worker': {'dispatchId': 'ctx_example', 'startOptions': {'launch': {'requested': {
                'agent': 'codex', 'model': model, 'effort': effort}}}}}}
        path = self.root / 'worker.json'
        path.write_text(json.dumps(value))
        return path

    def test_expectations_are_not_fabricated_launch_settings(self):
        result = self.inspect(expected={'model': 'example-model'})
        self.assertEqual(result['expected']['model'], 'example-model')
        self.assertIsNone(result['requested']['model'])
        self.assertEqual(result['requested']['status'], 'unavailable')

    def test_native_defaults_differ_from_unknown_launch(self):
        result = self.inspect(worker_snapshot=self.snapshot())
        self.assertEqual(result['requested']['status'], 'observed')
        self.assertIsNone(result['requested']['model'])
        self.assertEqual(result['observed_contexts'][0]['values']['model'], 'example-model')

    def test_runtime_effective_profile_is_separate_from_requested_and_context(self):
        path=self.snapshot('requested-model','low');snapshot=json.loads(path.read_text())
        snapshot['result']['worker']['startOptions']['launch']['effective']=dict(agent='codex',model='runtime-model',effort='medium')
        path.write_text(json.dumps(snapshot));result=self.inspect(worker_snapshot=path)
        self.assertEqual(result['requested']['model'],'requested-model')
        self.assertEqual(result['launch_effective']['model'],'runtime-model')
        self.assertEqual(result['launch_effective']['effort'],'medium')
        self.assertEqual(result['launch_effective']['source']['kind'],'orca.worker-show.launch.effective')
        self.assertEqual(result['observed_contexts'][0]['values']['model'],'example-model')

    def test_absent_effective_stage_does_not_copy_requested_or_actual(self):
        result=self.inspect(worker_snapshot=self.snapshot('example-model','low'))
        self.assertEqual(result['launch_effective'],dict(model=None,effort=None,status='unavailable',source=None))

    def test_native_model_mismatch_is_checked_separately(self):
        result = self.inspect(worker_snapshot=self.snapshot('other-model', 'low'))
        self.assertEqual(result['verification']['checks']['launch_model']['status'], 'fail')
        self.assertEqual(result['verification']['checks']['launch_effort']['status'], 'pass')
        self.assertEqual(result['verification']['status'], 'fail')

    def test_snapshot_must_match_dispatch_task_and_orca_session(self):
        for field in ('id', 'taskId', 'processIncarnation'):
            path = self.snapshot()
            value = json.loads(path.read_text())
            value['result']['dispatch'][field] = 'different'
            path.write_text(json.dumps(value))
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, 'mismatched_launch'):
                self.inspect(worker_snapshot=path)


if __name__ == '__main__':
    unittest.main()
