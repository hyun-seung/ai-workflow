"""Optional strict result admission; content assertions are not source authentication."""
import json
import os
from pathlib import Path
import stat

from native_record import unique_object, reject_constant
from trace_closeout import open_artifact

LIMIT = 65536


def require(condition, code):
    if not condition:
        raise ValueError('result_' + code)


def read_report(path):
    """One bounded no-link descriptor read, retaining the exact parsed value."""
    try:
        with os.fdopen(open_artifact(Path(path)), 'rb') as stream:
            before = os.fstat(stream.fileno())
            require(stat.S_ISREG(before.st_mode) and before.st_size <= LIMIT, 'input_size_or_type')
            raw = stream.read(LIMIT + 1)
            after = os.fstat(stream.fileno())
        require(len(raw) <= LIMIT, 'input_size_or_type')
        require(all(getattr(before, k) == getattr(after, k) for k in
                    ('st_dev', 'st_ino', 'st_size', 'st_mtime_ns', 'st_ctime_ns')), 'input_changed')
        value = json.loads(raw.decode('utf-8'), object_pairs_hook=unique_object, parse_constant=reject_constant)
        stack = [(value, 0)]
        while stack:
            item, depth = stack.pop()
            require(depth <= 24, 'input_depth')
            if isinstance(item, dict): stack.extend((v, depth + 1) for v in item.values())
            elif isinstance(item, list): stack.extend((v, depth + 1) for v in item)
        require(isinstance(value, dict), 'object_required')
        return value
    except (OSError, ValueError, TypeError, RecursionError):
        raise ValueError('result_invalid_or_unavailable_input') from None


def validate_submission(controller, state, receipt, report):
    from development_workflow import exact, text, native, snapshot
    require(state['version'] == 2 and not any(k in state for k in
            ('plan', 'technical_design', 'execution_profiles')), 'unsupported_combination')
    exact(report, 'version verdict basis role receipt_id binding stage_id native source_tool terminal result')
    require(type(report['version']) is int and report['version'] == 1, 'version')
    require(type(report['verdict']) is str and report['verdict'] in ('pass', 'fail', 'unverified'), 'verdict_enum_required')
    text(report['basis'])
    stages = [x for x in state['stages'] if x['id'] == receipt['stage_id']]
    require(len(stages) == 1, 'stage_binding')
    stage = stages[0]
    require(stage['role'] in ('developer', 'reviewer') and report['role'] == stage['role'], 'role_binding')
    native(report['native'])
    require(report['receipt_id'] == receipt['id'] and report['binding'] == state['binding'] == receipt['binding']
            and report['stage_id'] == stage['id'] and report['native'] == stage['native'] == receipt['native']
            and report['source_tool'] == receipt['source_tool'] and report['terminal'] == receipt['terminal'], 'identity_binding')
    r = exact(report['result'], 'outcome self_test snapshot acceptance findings')
    require(r['outcome'] in ('pass', 'changes_requested', 'fail'), 'outcome')
    require(r['self_test'] in ('pass', 'fail', 'not_applicable'), 'self_test')
    require(isinstance(r['acceptance'], dict) and set(r['acceptance']) == set(state['acceptance'])
            and all(type(v) is str and v in ('pass', 'fail', 'unverified') for v in r['acceptance'].values()), 'original_criteria_required')
    require(isinstance(r['findings'], list) and len(r['findings']) <= 128, 'findings')
    for f in r['findings']:
        exact(f, 'ac_id required resolved detail')
        require(f['ac_id'] in state['acceptance'] and type(f['required']) is bool and type(f['resolved']) is bool, 'finding')
        text(f['detail'])
    require(r == receipt['result'], 'receipt_conflict')
    verdict = report['verdict']
    require((verdict == 'pass' and r['outcome'] == 'pass') or
            (verdict == 'fail' and r['outcome'] in ('fail', 'changes_requested')) or
            (verdict == 'unverified' and r['outcome'] == 'changes_requested'), 'outcome_conflict')
    if verdict == 'pass':
        # Developer completion hands pending independent criteria to the reviewer.
        # Preserve their exact values; final review still requires every AC pass.
        acceptance_ready = all(v == 'pass' or (stage['role'] == 'developer' and v == 'unverified')
                               for v in r['acceptance'].values())
        require(report['terminal'] == 'succeeded' and acceptance_ready
                and not any(f['required'] and not f['resolved'] for f in r['findings'])
                and (r['self_test'] == 'pass' if stage['role'] == 'developer' else r['self_test'] != 'fail'), 'pass_conflict')
    require(r['snapshot'] == snapshot(controller.project, state['files']) and
            (stage['role'] != 'reviewer' or r['snapshot'] == stage['snapshot']), 'snapshot_binding')
