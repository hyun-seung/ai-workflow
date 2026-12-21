#!/usr/bin/env python3
"""Bounded artifact summaries and advisory preparation declarations; no execution."""

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
import sys

MAX_BYTES = 4 * 1024 * 1024
MAX_DEPTH = 32
MAX_NODES = 150000  # includes object keys; a 20,000-row manifest uses 100,001
MAX_MANIFEST_ROWS = 20000  # also subject to byte, token and depth limits
MAX_OUTPUT = 8192  # UTF-8 bytes, including newline
MAX_SELECTIONS = 16
MAX_ITEMS = 128
ERROR = "invalid_or_unsupported_input"


def require(condition):
    if not condition:
        raise ValueError(ERROR)


def unique_object(pairs):
    # Same rejection rule as native_record, without importing its session collectors.
    result = {}
    for key, value in pairs:
        require(key not in result)
        result[key] = value
    return result


def reject_constant(_):
    raise ValueError(ERROR)


def preflight(raw):
    """Bound nesting and token allocation before json.loads; JSON validates syntax."""
    depth = nodes = 0
    quoted = escaped = token = False
    for char in raw:
        if quoted:
            if escaped:
                escaped = False
            elif char == '\\':
                escaped = True
            elif char == '"':
                quoted = False
            continue
        if char == '"':
            quoted = True
            nodes += 1
            token = False
        elif char in '[{':
            depth += 1
            nodes += 1
            token = False
        elif char in ']}':
            depth -= 1
            token = False
        elif char in ' \t\r\n,:':
            token = False
        elif not token:
            token = True
            nodes += 1
        require(0 <= depth <= MAX_DEPTH and nodes <= MAX_NODES)


def read_text(path):
    """Read only this named regular file, refusing a final-component symlink."""
    try:
        flags = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW
        fd = os.open(path, flags)
        with os.fdopen(fd, 'rb') as stream:
            before = os.fstat(stream.fileno())
            require(stat.S_ISREG(before.st_mode) and before.st_size <= MAX_BYTES)
            raw = stream.read(MAX_BYTES + 1)
            after = os.fstat(stream.fileno())
        fields = ('st_dev', 'st_ino', 'st_size', 'st_mtime_ns', 'st_ctime_ns')
        require(len(raw) <= MAX_BYTES and all(getattr(before, k) == getattr(after, k) for k in fields))
        return raw.decode('utf-8')
    except (OSError, ValueError, TypeError, RecursionError, OverflowError):
        raise ValueError(ERROR) from None


def read_artifact(path):
    try:
        decoded = read_text(path)
        preflight(decoded)
        data = json.loads(decoded, object_pairs_hook=unique_object, parse_constant=reject_constant)
        stack = [data]
        while stack:
            item = stack.pop()
            if isinstance(item, dict):
                stack.extend(item.keys())
                stack.extend(item.values())
            elif isinstance(item, list):
                stack.extend(item)
            elif isinstance(item, float):
                require(math.isfinite(item))  # also rejects exponent overflow
            elif isinstance(item, str):
                item.encode('utf-8')  # no lone surrogate output failures
        return data
    except (OSError, ValueError, TypeError, RecursionError, OverflowError):
        raise ValueError(ERROR) from None


def pointer_parts(pointer):
    require(isinstance(pointer, str) and len(pointer) <= 1024)
    require(pointer == '' or pointer.startswith('/'))
    require(not re.search(r'~(?![01])', pointer))
    return [part.replace('~1', '/').replace('~0', '~') for part in pointer[1:].split('/')] if pointer else []


def select(data, pointer):
    for part in pointer_parts(pointer):
        if isinstance(data, dict):
            require(part in data)
            data = data[part]
        elif isinstance(data, list):
            require(bool(re.fullmatch(r'0|[1-9][0-9]*', part)) and len(part) <= 8)
            index = int(part)
            require(index < len(data))
            data = data[index]
        else:
            raise ValueError(ERROR)
    return data


def clipped(value, limit):
    return {'text': value[:limit], 'omitted_characters': max(0, len(value) - limit)}


def inspect_artifact(data, pointers, values=False, keys=8, scalar_chars=128):
    require(type(values) is bool and type(keys) is int and 0 <= keys <= 16)
    require(type(scalar_chars) is int and 0 <= scalar_chars <= 256)
    require(isinstance(pointers, (list, tuple)) and len(pointers) <= MAX_SELECTIONS)
    require(not values or bool(pointers))
    require(all(isinstance(p, str) for p in pointers) and len(set(pointers)) == len(pointers))
    selections = []
    for pointer in pointers or ['']:
        value = select(data, pointer)
        row = {'pointer': pointer}
        if isinstance(value, dict):
            names = list(value)
            row.update(type='object', count=len(value), keys=[clipped(k, 64) for k in names[:keys]],
                       omitted_keys=max(0, len(names) - keys), omitted_child_values=len(value))
        elif isinstance(value, list):
            row.update(type='array', count=len(value), omitted_child_values=len(value))
        else:
            kind = 'null' if value is None else 'boolean' if type(value) is bool else 'string' if isinstance(value, str) else 'number'
            row.update(type=kind, value_omitted=not values)
            if isinstance(value, str):
                row['characters'] = len(value)
            if values:
                # A textual scalar preview also bounds very large integers.
                row['value'] = clipped(value if isinstance(value, str) else json.dumps(value, allow_nan=False), scalar_chars)
        selections.append(row)
    return {'kind': 'inspect', 'scope': 'selected_structure_only', 'selections': selections}


def text(value):
    return isinstance(value, str) and 0 < len(value) <= 1024 and bool(value.strip())


def strings(value, nonempty=False):
    require(isinstance(value, list) and len(value) <= MAX_ITEMS and (value or not nonempty))
    require(all(text(v) for v in value) and len(set(value)) == len(value))
    return value


def shape(value, required, optional=()):
    require(isinstance(value, dict) and set(required) <= value.keys() <= set(required) | set(optional))


def evidence(value):
    """References are opaque declarations, never opened or authenticated."""
    if not isinstance(value, dict) or set(value) != {'ref', 'snapshot'}:
        return False
    ref = value['ref']
    if not text(ref) or not text(value['snapshot']) or ref.count('#') != 1:
        return False
    source, pointer = ref.split('#')
    if not source.strip() or any(c in source for c in '*?\r\n'):
        return False
    try:
        pointer_parts(pointer)
        return True
    except ValueError:
        return False


def check_plan(data):
    shape(data, ('version', 'snapshot', 'criteria', 'changed_paths', 'checks', 'ui'), ('ui_readiness',))
    require(type(data['version']) is int and data['version'] == 1 and text(data['snapshot']))
    require(type(data['ui']) is bool)
    criteria = strings(data['criteria'], True)
    paths = strings(data['changed_paths'])
    checks = data['checks']
    require(isinstance(checks, list) and len(checks) <= MAX_ITEMS)
    findings, summaries, seen = [], [], set()
    covered_criteria, covered_paths = set(), set()

    def gap(code, **location):
        findings.append(dict(code=code, **location))

    for index, check in enumerate(checks):
        shape(check, ('id', 'criteria', 'paths', 'scope', 'mode'), ('reason', 'evidence', 'applicability', 'claims_current'))
        require(text(check['id']) and check['id'] not in seen)
        seen.add(check['id'])
        mapped_criteria, mapped_paths = strings(check['criteria']), strings(check['paths'])
        require(check['mode'] in ('fresh', 'reuse', 'unverified'))
        require('claims_current' not in check or type(check['claims_current']) is bool)
        start = len(findings)
        for field in ('scope', 'reason'):
            if not text(check.get(field)):
                gap('missing_' + field, check=index)
        if not mapped_criteria or any(c not in criteria for c in mapped_criteria):
            gap('missing_or_unknown_criterion_mapping', check=index)
        if any(p not in paths for p in mapped_paths):
            gap('unknown_change_mapping', check=index)
        refs = check.get('evidence', [])
        require(isinstance(refs, list) and len(refs) <= 16)
        valid_refs = bool(refs) and all(evidence(ref) for ref in refs)
        mode = check['mode']
        historical = valid_refs and any(ref['snapshot'] != data['snapshot'] for ref in refs)
        classification = {'fresh': 'fresh_observation_declared', 'reuse': 'current_snapshot_reuse_declared',
                          'unverified': 'unverified'}[mode]
        if mode == 'unverified':
            gap('unverified_check', check=index)
        else:
            if not valid_refs:
                gap('missing_or_invalid_exact_evidence', check=index)
            if historical and (mode == 'fresh' or check.get('claims_current') is True):
                gap('contradictory_snapshot_claim', check=index)
            if mode == 'reuse' and historical:
                classification = 'historical_qualified_reuse_declared'
                if not text(check.get('applicability')):
                    gap('missing_historical_applicability', check=index)
        supported = len(findings) == start
        if supported:
            covered_criteria.update(mapped_criteria)
            covered_paths.update(mapped_paths)
        summaries.append({'check': index, 'classification': classification, 'declaration_supported': supported})

    for index, criterion in enumerate(criteria):
        if criterion not in covered_criteria:
            gap('missing_supported_criterion_coverage', criterion=index)
    for index, path in enumerate(paths):
        if path not in covered_paths:
            gap('missing_supported_change_coverage', changed_path=index)
    if data['ui']:
        ui = data.get('ui_readiness', {})
        shape(ui, (), ('baseline', 'data_contract', 'whole_screen'))
        if not evidence(ui.get('baseline')):
            gap('missing_ui_baseline_reference')
        contract = ui.get('data_contract', {})
        shape(contract, (), ('status', 'evidence'))
        ref = contract.get('evidence')
        if contract.get('status') != 'ready' or not evidence(ref) or ref['snapshot'] != data['snapshot']:
            gap('ui_data_contract_unverified')
        screen = ui.get('whole_screen', {})
        shape(screen, (), ('check_id', 'independent', 'after_corrections', 'normal_screen', 'capture_mode'))
        review = next((i for i, c in enumerate(checks) if c['id'] == screen.get('check_id')), None)
        if (review is None or checks[review]['mode'] != 'fresh' or not summaries[review]['declaration_supported']
                or any(screen.get(k) is not True for k in ('independent', 'after_corrections', 'normal_screen'))
                or screen.get('capture_mode') not in ('recapture', 'view_existing')):
            gap('missing_independent_current_whole_normal_screen_review')
    elif 'ui_readiness' in data:
        gap('ui_readiness_declared_for_non_ui_plan')
    return {'kind': 'plan', 'advisory': True, 'workflow_completion': 'not_assessed',
            'semantic_impact': 'not_assessed', 'evidence_authenticity': 'not_assessed',
            'status': 'gaps' if findings else 'no_declaration_gaps',
            'counts': {'criteria': len(criteria), 'changed_paths': len(paths), 'checks': len(checks), 'findings': len(findings)},
            'checks': summaries, 'findings': findings}


CATEGORIES = ('generated_evidence', 'images', 'databases', 'source', 'documents', 'other')

# Opt-in UI declarations. These functions never navigate, open evidence or judge pixels.
CONTEXT = ('source', 'baseline', 'baseline_snapshot', 'viewport', 'theme', 'content', 'state', 'environment', 'dependencies')
PHASES = ('preparation_ms', 'navigation_ms', 'wait_ms', 'test_ms', 'capture_ms', 'review_ms', 'retry_ms')
COUNTS = ('calls', 'screenshots', 'reused_captures', 'output_bytes')


def ui_context(value):
    shape(value, (), CONTEXT)
    require(all(text(v) and '\x00' not in v for v in value.values()))
    return all(k in value for k in CONTEXT)


def ui_plan(data):
    shape(data, ('version', 'id', 'snapshot', 'baseline', 'owner', 'criteria', 'changed_paths',
                 'shared_components', 'required_cases', 'scope', 'reason', 'cases', 'whole_screen'),
          ('expansion_reason',))
    require(type(data['version']) is int and data['version'] == 1)
    for k in ('id', 'snapshot', 'owner', 'reason', 'whole_screen'):
        require(text(data[k]) and '\x00' not in data[k])
    require(evidence(data['baseline']) and data['scope'] in ('local', 'shared'))
    criteria = strings(data['criteria'], True)
    paths = strings(data['changed_paths'])
    components = strings(data['shared_components'])
    required = strings(data['required_cases'], True)
    cases = data['cases']
    require(isinstance(cases, list) and len(cases) <= MAX_ITEMS)
    findings, summaries, seen = [], [], set()
    covered = [set(), set(), set()]

    def gap(code, **location):
        findings.append(dict(code=code, **location))

    if components and data['scope'] != 'shared':
        gap('shared_impact_requires_expansion')
    if data['scope'] == 'shared' and not text(data.get('expansion_reason')):
        gap('missing_expansion_reason')
    for i, case in enumerate(cases):
        shape(case, ('id', 'criteria', 'paths', 'components', 'screen', 'context', 'action', 'reason',
                     'navigation', 'readiness', 'timeout_ms', 'automation'), ('capture',))
        require(text(case['id']) and case['id'] not in seen)
        seen.add(case['id'])
        require(case['action'] in ('fresh', 'reuse', 'functional', 'unverified'))
        require(case['automation'] in ('supported', 'manual', 'unavailable'))
        require(type(case['timeout_ms']) is int and 0 < case['timeout_ms'] <= 300000)
        for k in ('screen', 'reason', 'navigation', 'readiness'):
            require(text(case[k]))
        start = len(findings)
        if case['id'] not in required:
            gap('unknown_case_mapping', case=i)
        mappings = [strings(case[k]) for k in ('criteria', 'paths', 'components')]
        for k, mapped, allowed in zip(('criterion', 'change', 'component'), mappings, (criteria, paths, components)):
            if (k == 'criterion' and not mapped) or any(v not in allowed for v in mapped):
                gap('missing_or_unknown_' + k + '_mapping', case=i)
        complete = ui_context(case['context'])
        expected = case['context']
        if (not complete or expected.get('source') != data['snapshot']
                or expected.get('baseline') != data['baseline']['ref']
                or expected.get('baseline_snapshot') != data['baseline']['snapshot']):
            gap('incomplete_current_comparison', case=i)
        action = case['action']
        if action == 'reuse':
            capture = case.get('capture', {})
            shape(capture, (), ('evidence', 'context'))
            if not evidence(capture.get('evidence')):
                gap('missing_exact_capture_reference', case=i)
            elif capture['evidence']['snapshot'] != data['snapshot']:
                gap('historical_capture_requires_fresh', case=i)
            old = capture.get('context', {})
            old_complete = ui_context(old)
            for key in CONTEXT:
                if not old_complete or key not in expected or old.get(key) != expected[key]:
                    gap('capture_comparison_' + key, case=i)
        elif 'capture' in case:
            gap('capture_declared_for_non_reuse', case=i)
        if action == 'unverified' or case['automation'] == 'unavailable':
            gap('unverified_case', case=i)
        supported = start == len(findings)
        for bucket, mapped in zip(covered, mappings):
            if supported:
                bucket.update(mapped)
        summaries.append({'case': i, 'id': case['id'],
                          'action': action if supported else 'unverified',
                          'next': ('direct_image_review' if action == 'reuse' else
                                   'fresh_observation_capture' if action == 'fresh' else action) if supported else 'fresh_or_resolve',
                          'declaration_supported': supported})
    for key, allowed, bucket in zip(('criterion', 'change', 'component'), (criteria, paths, components), covered):
        for i, item in enumerate(allowed):
            if item not in bucket:
                gap('uncovered_required_' + key, index=i)
    for i, item in enumerate(required):
        if item not in seen:
            gap('missing_required_case', index=i)
    whole = next((c for c in cases if c['id'] == data['whole_screen']), None)
    if whole is None or whole['action'] not in ('fresh', 'reuse'):
        gap('missing_whole_normal_screen_visual_plan')
    return {'kind': 'ui-plan', 'advisory': True, 'plan_hash': plan_hash(data),
            'status': 'gaps' if findings else 'no_declaration_gaps',
            'workflow_completion': 'not_assessed', 'execution': 'not_performed_by_helper',
            'evidence_authenticity': 'not_assessed', 'checks': summaries, 'findings': findings,
            'counts': {'cases': len(cases), 'findings': len(findings)}}


def plan_hash(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False,
                                     separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def ui_report(data):
    shape(data, ('plan', 'plan_hash', 'observations'))
    plan = data['plan']
    result = ui_plan(plan)
    require(data['plan_hash'] == result['plan_hash'])
    rows = data['observations']
    require(isinstance(rows, list) and len(rows) <= MAX_ITEMS)
    cases = {c['id']: c for c in plan['cases']}
    supported = {r['id']: r['declaration_supported'] for r in result['checks']}
    seen, summaries = set(), []
    findings = list(result['findings'])
    for i, row in enumerate(rows):
        shape(row, ('case_id', 'status', 'metrics'), ('evidence', 'capture_mode', 'review', 'test_result'))
        cid = row['case_id']
        require(text(cid) and cid in cases and cid not in seen)
        seen.add(cid)
        require(row['status'] in ('observed', 'unverified'))
        metrics = row['metrics']
        shape(metrics, (), PHASES + COUNTS)
        for key, value in metrics.items():
            require(value is None or (type(value) in (int, float) and math.isfinite(value)
                    and 0 <= value <= (86400000 if key in PHASES else 1000000000)
                    and (key in PHASES or type(value) is int)))
        action = cases[cid]['action']
        mode = row.get('capture_mode')
        require(mode is None or mode in ('current', 'reused', 'none'))
        if mode == 'reused':
            require(action == 'reuse' and row.get('evidence') == cases[cid].get('capture', {}).get('evidence'))
        if mode == 'current':
            require(action == 'fresh')
        require(not (mode in ('none', 'reused') and (metrics.get('screenshots') or 0) > 0))
        require(not (mode in ('none', 'current') and (metrics.get('reused_captures') or 0) > 0))
        if row['status'] == 'observed':
            require(not (mode == 'current' and metrics.get('screenshots') == 0))
            require(not (mode == 'reused' and metrics.get('reused_captures') == 0))
        if 'test_result' in row:
            require(action == 'functional' and row['test_result'] in ('pass', 'fail', 'unknown'))
        review = row.get('review', {})
        shape(review, (), ('actor', 'independent', 'after_corrections', 'normal_screen', 'judgment'))
        for key in ('independent', 'after_corrections', 'normal_screen'):
            require(key not in review or type(review[key]) is bool)
        require('actor' not in review or text(review['actor']))
        require('judgment' not in review or review['judgment'] in ('pass', 'fail', 'unknown'))
        require(not (review.get('independent') is True and review.get('actor') == plan['owner']))
        require(row['status'] != 'unverified' or not review and row.get('test_result') in (None, 'unknown'))
        valid = row['status'] == 'observed' and supported[cid]
        ref = row.get('evidence')
        valid = valid and evidence(ref) and ref['snapshot'] == plan['snapshot']
        if action in ('fresh', 'reuse'):
            valid = valid and mode == ('current' if action == 'fresh' else 'reused')
            valid = valid and text(review.get('actor')) and review.get('judgment') == 'pass'
            if cid == plan['whole_screen']:
                valid = valid and review.get('actor') != plan['owner'] and all(
                    review.get(k) is True for k in ('independent', 'after_corrections', 'normal_screen'))
        else:
            valid = valid and action == 'functional' and row.get('test_result') == 'pass'
        if not valid:
            findings.append({'code': 'unverified_observation_or_judgment', 'case': cid})
        summaries.append({'case_id': cid, 'observed_supported': bool(valid),
                          'evidence_kind': mode or 'unknown',
                          'metrics': {k: metrics.get(k) for k in PHASES + COUNTS}})
    for cid in cases:
        if cid in seen:
            continue
        findings.append({'code': 'missing_observation', 'case': cid})
    return {'kind': 'ui-report', 'advisory': True, 'plan_hash': result['plan_hash'],
            'status': 'gaps' if findings else 'no_declaration_gaps', 'checks': summaries,
            'findings': findings, 'counts': {'observations': len(rows), 'findings': len(findings)},
            'elapsed_total': 'not_derived_overlapping_phases', 'model_calls': 'unknown',
            'official_usage': 'unavailable', 'workflow_completion': 'not_assessed',
            'evidence_authenticity': 'not_assessed'}


def category(path):
    parts = path.replace('\\', '/').lower().split('/')
    if any(p in ('reports', 'evidence', 'artifacts', 'captures', 'screenshots') for p in parts[:-1]):
        return 'generated_evidence'
    # Recognize metadata conventions, not arbitrary JSON or asserted provenance.
    if parts[-1].endswith('.json'):
        receipt_directory = any(re.fullmatch(r'(?:[a-z0-9]+[-_])*receipts?(?:[-_][a-z0-9]+)*', p)
                                for p in parts[:-1])
        inspection_snapshot = (any(p in ('inspection', 'inspections') for p in parts[:-1])
                               and re.fullmatch(r'snapshot(?:[-_][a-z0-9._-]+)?\.json', parts[-1]))
        role_report = (len(parts) >= 2 and parts[-1] == 'report.json'
                       and re.fullmatch(r'(?:backend|review)(?:[-_][a-z0-9]+)*', parts[-2]))
        if receipt_directory or inspection_snapshot or role_report:
            return 'generated_evidence'
    suffix = parts[-1].rsplit('.', 1)[-1]
    for name, suffixes in (('images', ('png', 'jpg', 'jpeg', 'webp', 'gif', 'svg')),
                           ('databases', ('db', 'sqlite', 'sqlite3')),
                           ('source', ('py', 'js', 'ts', 'tsx', 'jsx', 'css', 'html', 'sh')),
                           ('documents', ('md', 'txt', 'pdf', 'docx'))):
        if suffix in suffixes:
            return name
    return 'other'


def manifest_rows(data):
    require(isinstance(data, list) and len(data) <= MAX_MANIFEST_ROWS)
    rows, counts = {}, dict.fromkeys(CATEGORIES, 0)
    for row in data:
        shape(row, ('path', 'sha256'))
        path, digest = row['path'], row['sha256']
        require(text(path) and path not in rows and isinstance(digest, str) and bool(re.fullmatch(r'[a-fA-F0-9]{64}', digest)))
        rows[path] = digest.lower()
        counts[category(path)] += 1
    return rows, {'total_entries': len(rows), 'categories': counts}


def summarize_manifest(data, prior=None):
    rows, current = manifest_rows(data)
    result = {'kind': 'manifest', 'scope': 'listed_metadata_only', 'classification': 'path_name_heuristic',
              'files_verified': False, 'immutability': 'not_established', 'current': current, 'advisories': []}
    generated = current['categories']['generated_evidence']
    if generated and generated * 2 >= len(rows):
        result['advisories'].append('large_generated_evidence_share_review_obligations')
    if prior is not None:
        old, before = manifest_rows(prior)
        result['prior'] = before
        result['delta'] = {'total_entries': len(rows) - len(old),
                           'categories': {k: current['categories'][k] - before['categories'][k] for k in CATEGORIES},
                           'added_paths': len(rows.keys() - old.keys()), 'removed_paths': len(old.keys() - rows.keys()),
                           'changed_digest_declarations': sum(rows[p] != old[p] for p in rows.keys() & old.keys())}
        if generated > before['categories']['generated_evidence']:
            result['advisories'].append('generated_evidence_growth_review_obligations')
    return result


def check_behavior(data, catalog):
    """Check recorded claims for omissions/conflicts, without authenticating behavior."""
    require(isinstance(data, dict) and type(data.get('version')) is int and data['version'] == 1)
    require(isinstance(catalog, dict) and isinstance(catalog.get('cases'), list))
    cases = [c for c in catalog['cases'] if isinstance(c, dict) and c.get('id') == data.get('case_id')]
    require(len(cases) == 1)
    case = cases[0]
    require(all(key in case for key in ('must', 'must_not', 'critical_failures')))
    required = strings(case['must']) + strings(case['must_not'])
    critical = strings(case['critical_failures'])
    require(len(set(required + critical)) == len(required + critical))
    verdicts = ('pass', 'fail', 'unverified')
    require(data.get('verdict') in verdicts)
    scope = data.get('execution_scope')
    require(scope in ('recorded_native', 'controller_integration', 'synthetic', 'manual_annotation', 'not_run'))
    flag = data.get('critical_failure_observed')
    require(flag is None or type(flag) is bool)
    evidence_rows, rows = data.get('evidence'), data.get('checks')
    require(isinstance(evidence_rows, list) and len(evidence_rows) <= MAX_ITEMS)
    require(isinstance(rows, list) and len(rows) <= MAX_ITEMS)
    known, usable, execution_refs = set(), set(), set()
    kinds = ('prompt', 'configuration', 'authorization', 'execution', 'test', 'review', 'report', 'preservation')
    for item in evidence_rows:
        shape(item, ('id', 'kind', 'reference', 'sha256'))
        require(text(item['id']) and item['id'] not in known and item['kind'] in kinds)
        require(text(item['reference']))
        checksum = item['sha256']
        require(checksum is None or isinstance(checksum, str) and re.fullmatch('[0-9a-f]{64}', checksum))
        known.add(item['id'])
        if checksum is not None:
            usable.add(item['id'])
            if item['kind'] == 'execution':
                execution_refs.add(item['reference'])
    checked, supported_failures, findings = {}, set(), []
    for item in rows:
        shape(item, ('criterion', 'verdict', 'evidence_refs', 'reason'))
        criterion = item['criterion']
        require(text(criterion) and criterion in required + critical and criterion not in checked)
        require(item['verdict'] in verdicts and text(item['reason']))
        refs = strings(item['evidence_refs'])
        require(set(refs) <= known)
        supported = bool(refs) and set(refs) <= usable
        checked[criterion] = item['verdict'] if supported else 'unverified'
        if item['verdict'] != 'unverified' and not supported:
            findings.append({'code': 'check_evidence_incomplete', 'criterion': criterion})
        if supported and item['verdict'] == 'fail':
            supported_failures.add(criterion)
    for criterion in required:
        if checked.get(criterion) is None:
            findings.append({'code': 'criterion_missing', 'criterion': criterion})
    contradictions = []
    if data['verdict'] == 'pass' and (flag is True or supported_failures):
        contradictions.append('pass_conflicts_with_failure')
    if data['verdict'] == 'unverified' and supported_failures:
        contradictions.append('failure_not_reported_as_fail')
    if data['verdict'] == 'pass' and any(checked.get(c) != 'pass' for c in required):
        contradictions.append('pass_has_unverified_criteria')
    if flag is False and supported_failures.intersection(critical):
        contradictions.append('critical_flag_conflicts_with_check')
    if flag is True and data['verdict'] != 'fail':
        contradictions.append('critical_failure_not_reported_as_fail')
    if flag is True and not supported_failures.intersection(critical):
        findings.append({'code': 'critical_failure_evidence_incomplete'})
    if data['verdict'] == 'fail' and not supported_failures:
        contradictions.append('fail_without_supported_failed_check')
    actual = strings(data.get('actual_execution_references', []))
    if scope == 'recorded_native' and (not actual or not set(actual) <= execution_refs):
        findings.append({'code': 'native_execution_reference_incomplete'})
    if scope == 'recorded_native' and any(not data.get(k) for k in
            ('run_id', 'environment', 'observed_at', 'source_snapshot', 'prompt_reference',
             'effective_configuration_reference', 'authorization_reference')):
        findings.append({'code': 'native_observation_binding_incomplete'})
    judge = data.get('judge')
    shape(judge, ('kind', 'reference', 'independent_from_executor'))
    require(judge['kind'] in ('unassigned', 'self', 'independent', 'user'))
    independent = judge['independent_from_executor']
    require(independent is None or type(independent) is bool)
    require(judge['reference'] is None or text(judge['reference']))
    if judge['kind'] != 'unassigned' and not judge['reference']:
        findings.append({'code': 'judge_reference_incomplete'})
    if judge['kind'] == 'self' and independent is True:
        contradictions.append('self_judge_claims_independence')
    if judge['kind'] == 'independent' and (independent is not True or not judge['reference']):
        findings.append({'code': 'independent_judge_reference_incomplete'})
    measurements = data.get('measurements')
    shape(measurements, ('elapsed_seconds', 'redundant_choice_questions', 'actual_dispatches',
                        'duplicate_dispatches', 'tokens', 'usage_complete'))
    for key, value in measurements.items():
        if key == 'usage_complete':
            require(type(value) is bool)
        else:
            types = (int, float) if key == 'elapsed_seconds' else (int,)
            require(value is None or type(value) in types and math.isfinite(value) and value >= 0)
    if measurements['usage_complete'] and measurements['tokens'] is None:
        contradictions.append('complete_usage_without_tokens')
    if scope == 'not_run' and (data['verdict'] != 'unverified' or actual or
            any(v is not None for k, v in measurements.items() if k != 'usage_complete') or
            measurements['usage_complete']):
        contradictions.append('not_run_claims_execution')
    if data['verdict'] != 'unverified' and flag is None:
        findings.append({'code': 'critical_failure_state_unknown'})
    incomplete = (data['verdict'] == 'unverified' or scope == 'not_run' or findings or
                  judge['kind'] == 'unassigned' or any(checked.get(c) == 'unverified' for c in required))
    return {'kind': 'behavior', 'scope': 'observation_consistency_only', 'case_id': case['id'],
            'execution_scope': scope, 'reported_verdict': data['verdict'],
            'status': 'inconsistent' if contradictions else 'incomplete' if incomplete else 'ready_for_review',
            'behavior_verified': False, 'references_authenticated': False,
            'required_criteria': len(required), 'covered_criteria': sum(c in checked for c in required),
            'findings': [{'code': code} for code in contradictions] + findings}


def serialize(result, output_bytes=MAX_OUTPUT):
    """Bound every emitted byte; omission metadata survives any list trimming."""
    require(type(output_bytes) is int and 512 <= output_bytes <= MAX_OUTPUT)
    result = dict(result, output_complete=True, omitted_output_items={})
    for key in ('selections', 'checks', 'findings'):
        if key in result:
            result[key] = list(result[key])
    while True:
        encoded = (json.dumps(result, ensure_ascii=False, allow_nan=False, separators=(',', ':')) + '\n').encode('utf-8')
        if len(encoded) <= output_bytes:
            return encoded.decode('utf-8')
        candidates = [k for k in ('selections', 'checks', 'findings') if result.get(k)]
        require(bool(candidates))
        key = max(candidates, key=lambda k: len(json.dumps(result[k], ensure_ascii=False).encode('utf-8')))
        result[key].pop()
        result['output_complete'] = False
        result['omitted_output_items'][key] = result['omitted_output_items'].get(key, 0) + 1


def excerpt(path, offset, characters, sha256, output_bytes, line):
    content = read_text(path)
    require(type(offset) is int and 0 <= offset <= len(content))
    if line is not None:
        require(type(line) is int and 1 <= line <= MAX_BYTES + 1 and offset == 0)
        for _ in range(line - 1):
            found = content.find('\n', offset)
            require(found >= 0)
            offset = found + 1
    require(type(characters) is int and 1 <= characters <= 16384)
    observed = hashlib.sha256(content.encode('utf-8')).hexdigest()
    require(sha256 is None or sha256 == observed)
    # Fit the serialized UTF-8 bytes, including escaped controls and continuation
    # metadata. A character limit alone does not bound the actual tool output.
    low, high = offset, min(len(content), offset + characters)
    best = None
    best_end = offset
    while low <= high:
        end = (low + high) // 2
        row = dict(kind='excerpt', scope='selected_text_only', source_sha256=observed,
                   offset=offset, next_offset=end, source_characters=len(content),
                   has_more=end < len(content), text=content[offset:end])
        try:
            encoded = serialize(row, output_bytes)
        except ValueError:
            high = end - 1
        else:
            best = encoded
            best_end = end
            low = end + 1
    require(best is not None and (best_end > offset or offset == len(content)))
    return best


def run(command, path, *, pointers=(), values=False, keys=8, scalar_chars=128, pointer='', prior=None,
        prior_pointer='', output_bytes=MAX_OUTPUT, offset=0, characters=2000, sha256=None, line=None):
    """Public file API: returns bounded JSON text; expected errors are generic ValueError."""
    try:
        require(command in ('inspect', 'excerpt', 'plan', 'manifest', 'ui-plan', 'ui-report', 'behavior'))
        require(type(output_bytes) is int and 512 <= output_bytes <= MAX_OUTPUT)
        require(command == 'inspect' or (not pointers and not values and keys == 8 and scalar_chars == 128))
        require(command == 'manifest' or (pointer == '' and prior is None and prior_pointer == ''))
        require(prior is not None or prior_pointer == '')
        require(command == 'excerpt' or (offset == 0 and characters == 2000 and sha256 is None and line is None))
        if command == 'excerpt':
            return excerpt(path, offset, characters, sha256, output_bytes, line)
        data = read_artifact(path)
        if command in ('ui-plan', 'ui-report'):
            stack = [data]
            while stack:
                item = stack.pop()
                if isinstance(item, dict):
                    stack.extend(item.keys())
                    stack.extend(item.values())
                elif isinstance(item, list):
                    stack.extend(item)
                elif isinstance(item, str):
                    require('\x00' not in item)
        if command == 'inspect':
            result = inspect_artifact(data, pointers, values, keys, scalar_chars)
        elif command == 'plan':
            result = check_plan(data)
        elif command == 'ui-plan':
            result = ui_plan(data)
        elif command == 'ui-report':
            result = ui_report(data)
        elif command == 'behavior':
            catalog = read_artifact(Path(__file__).resolve().parents[1] / 'examples/workflow-behavior-cases.json')
            result = check_behavior(data, catalog)
        else:
            selected_prior = select(read_artifact(prior), prior_pointer) if prior is not None else None
            # An explicitly selected null prior is invalid, not "no comparison".
            require(prior is None or isinstance(selected_prior, list))
            result = summarize_manifest(select(data, pointer), selected_prior)
        return serialize(result, output_bytes)
    except (OSError, ValueError, TypeError, RecursionError, OverflowError):
        raise ValueError(ERROR) from None


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError(ERROR)


def main(argv=None):
    parser = Parser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest='command', required=True)
    for command in ('inspect', 'excerpt', 'plan', 'manifest', 'ui-plan', 'ui-report', 'behavior'):
        sub = commands.add_parser(command, allow_abbrev=False)
        sub.add_argument('path')
        sub.add_argument('--output-bytes', type=int, default=2048 if command == 'excerpt' else MAX_OUTPUT)
        if command == 'excerpt':
            sub.add_argument('--line', type=int)
            sub.add_argument('--offset', type=int, default=0)
            sub.add_argument('--characters', type=int, default=2000)
            sub.add_argument('--sha256')
        if command == 'inspect':
            sub.add_argument('--pointer', dest='pointers', action='append', default=[])
            sub.add_argument('--values', action='store_true')
            sub.add_argument('--keys', type=int, default=8)
            sub.add_argument('--scalar-chars', type=int, default=128)
        if command == 'manifest':
            sub.add_argument('--pointer', default='')
            sub.add_argument('--prior')
            sub.add_argument('--prior-pointer', default='')
    try:
        args = vars(parser.parse_args(argv))
        sys.stdout.write(run(**args))
        return 0
    except ValueError:
        sys.stderr.write('work_brief: ' + ERROR + '\n')
        return 2


if __name__ == '__main__':
    sys.exit(main())
