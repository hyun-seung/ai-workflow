#!/usr/bin/env python3
"""Bounded artifact summaries and advisory preparation declarations; no execution."""

import argparse
import json
import math
import os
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


def read_artifact(path):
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
        decoded = raw.decode('utf-8')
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


def serialize(result):
    """Bound every emitted byte; omission metadata survives any list trimming."""
    result = dict(result, output_complete=True, omitted_output_items={})
    for key in ('selections', 'checks', 'findings'):
        if key in result:
            result[key] = list(result[key])
    while True:
        encoded = (json.dumps(result, ensure_ascii=False, allow_nan=False, separators=(',', ':')) + '\n').encode('utf-8')
        if len(encoded) <= MAX_OUTPUT:
            return encoded.decode('utf-8')
        candidates = [k for k in ('selections', 'checks', 'findings') if result.get(k)]
        require(bool(candidates))
        key = max(candidates, key=lambda k: len(json.dumps(result[k], ensure_ascii=False).encode('utf-8')))
        result[key].pop()
        result['output_complete'] = False
        result['omitted_output_items'][key] = result['omitted_output_items'].get(key, 0) + 1


def run(command, path, *, pointers=(), values=False, keys=8, scalar_chars=128, pointer='', prior=None, prior_pointer=''):
    """Public file API: returns bounded JSON text; expected errors are generic ValueError."""
    try:
        require(command in ('inspect', 'plan', 'manifest'))
        require(command == 'inspect' or (not pointers and not values and keys == 8 and scalar_chars == 128))
        require(command == 'manifest' or (pointer == '' and prior is None and prior_pointer == ''))
        require(prior is not None or prior_pointer == '')
        data = read_artifact(path)
        if command == 'inspect':
            result = inspect_artifact(data, pointers, values, keys, scalar_chars)
        elif command == 'plan':
            result = check_plan(data)
        else:
            selected_prior = select(read_artifact(prior), prior_pointer) if prior is not None else None
            # An explicitly selected null prior is invalid, not "no comparison".
            require(prior is None or isinstance(selected_prior, list))
            result = summarize_manifest(select(data, pointer), selected_prior)
        return serialize(result)
    except (OSError, ValueError, TypeError, RecursionError, OverflowError):
        raise ValueError(ERROR) from None


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError(ERROR)


def main(argv=None):
    parser = Parser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest='command', required=True)
    for command in ('inspect', 'plan', 'manifest'):
        sub = commands.add_parser(command, allow_abbrev=False)
        sub.add_argument('path')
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
