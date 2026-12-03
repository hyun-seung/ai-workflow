"""Explicit local assessment; field checks do not authenticate observations."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import stat
import sys

from workflow_refresh import read_regular, parse, no_links
from work_brief import select

MAX_INPUT = 32768
MAX_EVIDENCE = 65536
MAX_OUTPUT = 49152
SLOTS = ('quality', 'conditions', 'source', 'baseline', 'candidate')


class ExperienceError(ValueError):
    """Fixed public error only."""


def require(ok, code='invalid_input'):
    if not ok:
        raise ExperienceError(code)


def shape(value, keys):
    require(type(value) is dict and set(value) == set(keys))


def text(value):
    require(type(value) is str and 0 < len(value) <= 512 and '\x00' not in value)


def encoded(value, limit):
    raw = (json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True) + '\n').encode('utf-8')
    require(len(raw) <= limit, 'size_limit')
    return raw


def location(value, root, project, directory=False):
    require(type(value) is str and len(value) <= 1024, 'unsafe_path')
    path = Path(value)
    require(path.is_absolute() and str(path) == value and '..' not in path.parts, 'unsafe_path')
    no_links(path)
    require(not path.is_relative_to(root) and not path.is_relative_to(project), 'unsafe_path')
    parent = path if directory else path.parent
    info = parent.stat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() and
            stat.S_IMODE(info.st_mode) == 0o700, 'unsafe_path')
    require(str(path.resolve()) == value, 'unsafe_path')
    return path


def observation(value):
    shape(value, ('id', 'completion', 'scope', 'outcome', 'time_ms', 'tokens'))
    for key in ('id', 'completion', 'scope'):
        if value[key] is not None:
            text(value[key])
    require(value['outcome'] in ('pass', 'fail', 'unknown'))
    for key in ('time_ms', 'tokens'):
        require(value[key] is None or type(value[key]) is int and 0 <= value[key] <= 2**53 - 1)


def _assess(data, *, root, project, allowed_files):
    root, project = Path(root).resolve(strict=True), Path(project).resolve(strict=True)
    encoded(data, MAX_INPUT)
    shape(data, ('schema', 'authorized', 'domain', 'task_type', 'change', 'applicability',
                 'limitations', 'outcome', 'claim', 'confounded', 'evidence'))
    require(type(data['schema']) is int and data['schema'] == 1 and data['authorized'] is True)
    for key in ('domain', 'task_type', 'change', 'applicability', 'limitations'):
        text(data[key])
    require(data['outcome'] in ('helped', 'hurt', 'no_effect', 'inconclusive'))
    require(data['claim'] in ('qualitative', 'time_ms', 'tokens'))
    require(type(data['confounded']) is bool)
    shape(data['evidence'], SLOTS)
    require(type(allowed_files) in (list, tuple) and len(allowed_files) <= 5)
    allowed = {str(location(p, root, project)) for p in allowed_files}
    require(len(allowed) == len(allowed_files))
    values, cache, identities = {}, {}, set()
    import re
    for slot, ref in data['evidence'].items():
        if ref is None:
            values[slot] = None
            continue
        shape(ref, ('path', 'sha256', 'pointer'))
        require(type(ref['path']) is str and ref['path'] in allowed, 'evidence_not_allowed')
        require(type(ref['sha256']) is str and re.fullmatch('[0-9a-f]{64}', ref['sha256']) is not None)
        require(type(ref['pointer']) is str and 0 < len(ref['pointer']) <= 256)
        identity = (ref['path'], ref['pointer'])
        require(identity not in identities, 'duplicate_evidence')
        identities.add(identity)
        if ref['path'] not in cache:
            raw = read_regular(Path(ref['path']), MAX_EVIDENCE, private=True)
            cache[ref['path']] = (hashlib.sha256(raw).hexdigest(), parse(raw))
        sha, source = cache[ref['path']]
        require(sha == ref['sha256'], 'evidence_changed')
        try:
            values[slot] = select(source, ref['pointer'])
        except ValueError:
            raise ExperienceError('invalid_evidence_pointer') from None
    for slot in ('conditions', 'source'):
        if values[slot] is not None:
            shape(values[slot], ('verified',))
            require(type(values[slot]['verified']) is bool)
    if values['quality'] is not None:
        shape(values['quality'], ('status', 'reviewer'))
        require(values['quality']['status'] in ('pass', 'fail', 'unknown'))
        require(values['quality']['reviewer'] in ('self', 'independent', 'user', 'unknown'))
    for slot in ('baseline', 'candidate'):
        if values[slot] is not None:
            observation(values[slot])
    b, c = values['baseline'], values['candidate']
    matched = bool(b and c and b['id'] and c['id'] and b['id'] != c['id'] and
                   b['completion'] and b['completion'] == c['completion'] and
                   b['scope'] and b['scope'] == c['scope'] and
                   b['outcome'] != 'unknown' and c['outcome'] != 'unknown')
    reasons = []
    if any(v is None for v in values.values()):
        reasons.append('missing_evidence')
    if not matched:
        reasons.append('insufficient_comparison')
    if values['quality'] != {'status': 'pass', 'reviewer': 'independent'} and values['quality'] != {'status': 'pass', 'reviewer': 'user'}:
        reasons.append('quality_not_verified')
    for slot in ('conditions', 'source'):
        if values[slot] != {'verified': True}:
            reasons.append(slot + '_not_verified')
    metric = data['claim']
    delta = None
    if metric != 'qualitative':
        if matched and b[metric] is not None and c[metric] is not None:
            delta = c[metric] - b[metric]
        else:
            reasons.append('unmeasured_claim')
    complete = not reasons
    if metric != 'qualitative' and (b is None or b['outcome'] != 'pass'):
        reasons.append('baseline_not_passed')
    if data['confounded']:
        reasons.append('confounded')
    if data['outcome'] != 'helped':
        reasons.append('not_declared_positive')
    if c is None or c['outcome'] != 'pass':
        reasons.append('candidate_not_passed')
    if metric != 'qualitative' and delta is not None and delta >= 0:
        reasons.append('no_measured_reduction')
    result = {'schema': 1, 'declaration': data, 'evidence_complete': complete,
              'positive_candidate_eligible': not reasons, 'reasons': reasons,
              'candidate_minus_baseline': delta, 'automation_allowed': False,
              'authenticity': 'caller_declared_not_authenticated', 'causality': 'not_established'}
    encoded(result, MAX_OUTPUT)
    return result


def assess(data, *, root, project, allowed_files):
    """Read only; allowed_files explicitly authorizes only private summary JSONs."""
    try:
        return _assess(data, root=root, project=project, allowed_files=allowed_files)
    except ExperienceError:
        raise
    except (OSError, ValueError, TypeError, KeyError, RecursionError, OverflowError):
        raise ExperienceError('invalid_private_input') from None


def record(data, *, output, root, project, allowed_files):
    """Reassess then exclusively create once; never load or update a record."""
    try:
        result = assess(data, root=root, project=project, allowed_files=allowed_files)
        path = location(output, Path(root).resolve(strict=True), Path(project).resolve(strict=True))
        require(str(path) not in allowed_files, 'unsafe_path')
        raw = encoded(result, MAX_OUTPUT)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'wb') as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        return result
    except FileExistsError:
        raise ExperienceError('record_exists') from None
    except ExperienceError:
        raise
    except (OSError, ValueError, TypeError):
        raise ExperienceError('record_failed') from None


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ExperienceError('invalid_arguments')


MAX_RECALL_OUTPUT = 16384


def recall(data, *, root, project, allowed_files):
    """Explicit pinned records only; advisory field checks, never authentication."""
    try:
        import re
        root, project = Path(root).resolve(strict=True), Path(project).resolve(strict=True)
        parse(encoded(data, MAX_INPUT))
        shape(data, ('schema', 'authorized', 'query', 'records', 'limit'))
        require(type(data['schema']) is int and data['schema'] == 1 and data['authorized'] is True)
        shape(data['query'], ('domain', 'task_type', 'claim'))
        for key in ('domain', 'task_type'):
            text(data['query'][key])
        require(data['query']['claim'] in ('qualitative', 'time_ms', 'tokens'))
        require(type(data['limit']) is int and 1 <= data['limit'] <= 3)
        require(type(data['records']) is list and 1 <= len(data['records']) <= 10)
        require(type(allowed_files) in (list, tuple) and len(allowed_files) <= 50)
        allowed = {str(location(p, root, project)) for p in allowed_files}
        require(len(allowed) == len(allowed_files))
        seen_paths, seen_content, matches = {}, set(), []
        for ref in data['records']:
            shape(ref, ('path', 'sha256'))
            path = location(ref['path'], root, project)
            require(type(ref['sha256']) is str and
                    re.fullmatch('[0-9a-f]{64}', ref['sha256']) is not None)
            if str(path) in seen_paths:
                require(seen_paths[str(path)] == ref['sha256'], 'record_changed')
                continue
            raw = read_regular(path, MAX_OUTPUT, private=True)
            digest = hashlib.sha256(raw).hexdigest()
            require(digest == ref['sha256'], 'record_changed')
            stored = parse(raw)
            shape(stored, ('schema', 'declaration', 'evidence_complete',
                           'positive_candidate_eligible', 'reasons', 'candidate_minus_baseline',
                           'automation_allowed', 'authenticity', 'causality'))
            declaration = stored['declaration']
            require(type(declaration) is dict and type(declaration.get('evidence')) is dict)
            # Authorize before opening anything named inside a record.
            subset = []
            for evidence in declaration['evidence'].values():
                if evidence is not None:
                    shape(evidence, ('path', 'sha256', 'pointer'))
                    require(type(evidence['path']) is str and evidence['path'] in allowed,
                            'evidence_not_allowed')
                    if evidence['path'] not in subset:
                        subset.append(evidence['path'])
            fresh = assess(declaration, root=root, project=project, allowed_files=subset)
            # JSON bytes distinguish bool/int and reject extra or altered stored fields.
            require(encoded(stored, MAX_OUTPUT) == encoded(fresh, MAX_OUTPUT), 'assessment_changed')
            seen_paths[str(path)] = digest
            if digest in seen_content:
                continue
            seen_content.add(digest)
            if any(declaration[k] != v for k, v in data['query'].items()):
                continue
            item = {k: declaration[k] for k in
                    ('change', 'applicability', 'limitations', 'outcome', 'confounded')}
            item.update({k: fresh[k] for k in ('evidence_complete', 'positive_candidate_eligible',
                                              'reasons', 'candidate_minus_baseline')})
            item['record'] = dict(ref)
            matches.append(item)
        result = dict(schema=1, query=dict(data['query']), matched=len(matches),
                      returned=min(len(matches), data['limit']),
                      omitted=max(0, len(matches) - data['limit']), records=matches[:data['limit']],
                      requires_review=True, automation_allowed=False,
                      authenticity='caller_declared_not_authenticated', causality='not_established')
        encoded(result, MAX_RECALL_OUTPUT)
        return result
    except ExperienceError:
        raise
    except (OSError, ValueError, TypeError, KeyError, RecursionError, OverflowError):
        raise ExperienceError('invalid_private_input') from None


def recall_main(argv):
    try:
        parser = Parser(description=recall.__doc__, allow_abbrev=False)
        for name in ('input', 'root', 'project'):
            parser.add_argument('--' + name, required=True)
        parser.add_argument('--allow', action='append', default=[])
        args = parser.parse_args(argv)
        path = location(args.input, Path(args.root).resolve(strict=True), Path(args.project).resolve(strict=True))
        data = parse(read_regular(path, MAX_INPUT, private=True))
        result = recall(data, root=args.root, project=args.project, allowed_files=args.allow)
        sys.stdout.buffer.write(encoded(result, MAX_RECALL_OUTPUT))
        return 0
    except (ExperienceError, OSError, ValueError, TypeError, RecursionError, OverflowError) as exc:
        code = str(exc) if isinstance(exc, ExperienceError) else 'invalid_private_input'
        print(json.dumps({'error': code}))
        return 2


def main(argv=None):
    actual = sys.argv[1:] if argv is None else argv
    if actual and actual[0] == 'recall':
        return recall_main(actual[1:])
    try:
        parser = Parser(description=__doc__, allow_abbrev=False)
        parser.add_argument('action', choices=('assess', 'record'))
        for name in ('input', 'root', 'project'):
            parser.add_argument('--' + name, required=True)
        parser.add_argument('--allow', action='append', default=[])
        parser.add_argument('--output')
        args = parser.parse_args(argv)
        require((args.action == 'record') == (args.output is not None), 'invalid_arguments')
        path = location(args.input, Path(args.root).resolve(strict=True), Path(args.project).resolve(strict=True))
        data = parse(read_regular(path, MAX_INPUT, private=True))
        kwargs = dict(root=args.root, project=args.project, allowed_files=args.allow)
        result = record(data, output=args.output, **kwargs) if args.action == 'record' else assess(data, **kwargs)
        sys.stdout.buffer.write(encoded(result, MAX_OUTPUT))
        return 0
    except (ExperienceError, OSError, ValueError, TypeError, RecursionError, OverflowError) as exc:
        code = str(exc) if isinstance(exc, ExperienceError) else 'invalid_private_input'
        print(json.dumps({'error': code}))
        return 2


if __name__ == '__main__':
    sys.exit(main())
