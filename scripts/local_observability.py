"""Finite, opt-in local trace selection; no source discovery or native collection."""
import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import time

import feedback_exchange as exchange
from trace_store import encoded, ident, private_db
from trace_usage import validate_event

REGISTRY_BYTES = 64 * 1024
MAX_ENTRIES = 32
MAX_ROW_BYTES = 64 * 1024
MAX_SOURCE_ROWS = 2048
MAX_SOURCE_BYTES = 2 * 1024 * 1024
MAX_BATCH_BYTES = 8 * 1024 * 1024
MAX_DB_BYTES = 64 * 1024 * 1024
MAX_OUTPUT_BYTES = 8 * 1024 * 1024
MAX_FEEDBACK_ROWS = 256
MAX_MEASUREMENTS = 1024
MAX_ACTORS = 1024
MAX_JSON_ITEMS = 4096
MAX_DEPTH = 16
SQL_SECONDS = 2
SQL_STEPS = 2_000_000
BATCH_SECONDS = 30
SIDECARS = ('-wal', '-shm', '-journal')


class Rejected(ValueError):
    """Only fixed, non-sensitive error codes cross the CLI boundary."""


def reject(code):
    raise Rejected(code)


def unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            reject('invalid_json')
        result[key] = value
    return result


def decode(raw, limit):
    if len(raw) > limit:
        reject('size_limit')
    # Bound nesting before invoking Python's recursive JSON decoder.
    depth = 0
    quoted = escaped = False
    for char in raw:
        if quoted:
            if escaped:
                escaped = False
            elif char == '\\':
                escaped = True
            elif char == '"':
                quoted = False
        elif char == '"':
            quoted = True
        elif char in '[{':
            depth += 1
            if depth > MAX_DEPTH:
                reject('json_limit')
        elif char in ']}':
            depth -= 1
    value = json.loads(raw, object_pairs_hook=unique,
                       parse_constant=lambda _: reject('invalid_json'))
    stack = [value]
    count = 0
    while stack:
        item = stack.pop()
        count += 1
        if count > MAX_JSON_ITEMS:
            reject('json_limit')
        if isinstance(item, dict):
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)
    return value


def literal_path(value):
    if (not isinstance(value, str) or not 1 <= len(value) <= 4096 or
            not value.startswith('/') or any(c in value for c in '\x00\n\r$~*?[]') or
            '..' in Path(value).parts):
        reject('invalid_path')
    return Path(os.path.abspath(value))


def registry(path):
    path = literal_path(str(path))
    data = decode(exchange.read_private(path, REGISTRY_BYTES).decode('utf-8'), REGISTRY_BYTES)
    exchange.exact(data, 'version enabled key_path output_db entries')
    if type(data['version']) is not int or data['version'] != 1 or type(data['enabled']) is not bool:
        reject('invalid_registry')
    literal_path(data['key_path']); literal_path(data['output_db'])
    entries = data['entries']
    if not isinstance(entries, list) or not 1 <= len(entries) <= MAX_ENTRIES:
        reject('invalid_registry')
    seen = set()
    for entry in entries:
        exchange.exact(entry, 'source_db project_id request_id workflow_commit app verification rework')
        source = literal_path(entry['source_db'])
        ident(entry['project_id']); ident(entry['request_id'])
        if (not isinstance(entry['workflow_commit'], str) or
                not re.fullmatch('[0-9a-f]{40}', entry['workflow_commit']) or
                entry['app'] not in exchange.APPS or entry['verification'] not in exchange.RESULTS or
                entry['rework'] not in exchange.REWORK):
            reject('invalid_registry')
        selection = (source, entry['request_id'])
        logical = (entry['project_id'], entry['request_id'])
        if ('source', *selection) in seen or ('logical', *logical) in seen:
            reject('duplicate_selection')
        seen.update({('source', *selection), ('logical', *logical)})
    return path, data


def path_identity(path):
    if any(p.is_symlink() for p in (path, *path.parents)):
        reject('unsafe_path')
    if path.exists():
        info = path.stat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            reject('unsafe_path')
        return info.st_dev, info.st_ino
    return None


def paths(registry_path, data):
    """Resolve every selection/collision before any destination creation."""
    protected = [registry_path, literal_path(data['key_path']), literal_path(data['output_db'])]
    sources = list(dict.fromkeys(literal_path(e['source_db']) for e in data['entries']))
    all_paths = protected + sources
    names = set()
    inodes = set()
    for path in all_paths:
        inode = path_identity(path)
        if path in names or inode is not None and inode in inodes:
            reject('path_collision')
        names.add(path)
        if inode is not None:
            inodes.add(inode)
    # SQLite sidecar names must not alias registry/key/another database either.
    sidecars = {Path(str(p) + suffix) for p in all_paths[2:] for suffix in SIDECARS}
    if names & sidecars:
        reject('path_collision')
    exchange.private_file(protected[2])  # Existing private parent; no mkdir/chmod.
    return sources, protected[1], protected[2]


def database_path(path, limit):
    private_db(path, create=False)
    path_identity(path)
    if any(Path(str(path) + suffix).exists() for suffix in SIDECARS):
        reject('database_busy_or_unsupported')
    with path.open('rb') as stream:
        if os.fstat(stream.fileno()).st_size > limit:
            reject('database_limit')
        header = stream.read(100)
    # Only checkpointed rollback-journal SQLite databases. Never open WAL/shm.
    if len(header) != 100 or header[:16] != b'SQLite format 3\x00' or header[18:20] != b'\x01\x01':
        reject('unsupported_database')


@contextmanager
def snapshot(path, kind):
    database_path(path, MAX_DB_BYTES if kind == 'source' else MAX_OUTPUT_BYTES)
    db = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=0.2)
    start = time.monotonic()
    calls = 0

    def progress():
        nonlocal calls
        calls += 1
        return calls * 1000 > SQL_STEPS or time.monotonic() - start > SQL_SECONDS

    try:
        db.set_progress_handler(progress, 1000)
        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, MAX_SOURCE_BYTES)
        db.execute('PRAGMA query_only=ON')
        db.execute('PRAGMA trusted_schema=OFF')
        db.execute('BEGIN')
        version = db.execute('PRAGMA user_version').fetchone()[0]
        schema = list(db.execute('SELECT type,name,tbl_name,sql FROM sqlite_master LIMIT 17'))
        expected = {'records', 'collections'} if kind == 'source' else {'feedback'}
        if (len(schema) > 16 or version != (1 if kind == 'source' else 101) or
                {r[1] for r in schema if r[0] == 'table'} != expected or
                any(r[0] not in ('table', 'index') or r[0] == 'table' and
                    not (r[3] or '').upper().startswith('CREATE TABLE ') for r in schema)):
            reject('unsupported_database')
        columns = {'records': ['kind', 'id', 'request_id', 'body'],
                   'collections': ['id', 'request_id', 'body'], 'feedback': ['request', 'body']}
        for table in expected:
            if [r[1] for r in db.execute('PRAGMA table_info(' + table + ')')] != columns[table]:
                reject('unsupported_database')
        indexes = {r[1] for r in schema if r[0] == 'index'}
        allowed = ({'sqlite_autoindex_records_1', 'sqlite_autoindex_collections_1', 'by_request'}
                   if kind == 'source' else {'sqlite_autoindex_feedback_1'})
        if indexes != allowed:
            reject('unsupported_database')
        definitions = {
            'records': 'CREATE TABLE records(kind TEXT,id TEXT,request_id TEXT,body TEXT,PRIMARY KEY(kind,id))',
            'collections': 'CREATE TABLE collections(id TEXT PRIMARY KEY,request_id TEXT,body TEXT)',
            'by_request': 'CREATE INDEX by_request ON records(request_id,kind)',
            'feedback': 'CREATE TABLE feedback(request TEXT PRIMARY KEY,body TEXT NOT NULL)',
        }
        normalize = lambda value: re.sub(r'\s+', '', value).lower()
        if any(sql is not None and (name not in definitions or normalize(sql) != normalize(definitions[name]))
               for _, name, _, sql in schema):
            reject('unsupported_database')
        if kind == 'source' and [r[2] for r in db.execute('PRAGMA index_info(by_request)')] != ['request_id', 'kind']:
            reject('unsupported_database')
        if time.monotonic() - start > SQL_SECONDS:
            reject('sqlite_limit')
        yield db
    finally:
        db.close()


def json_shape(db, rowid):
    # SQLite parses bounded JSON; excluded free-text values never enter Python.
    if db.execute("SELECT json_valid(body) FROM records WHERE rowid=?", (rowid,)).fetchone()[0] != 1:
        reject('invalid_source_data')
    if db.execute("SELECT json_type(body) FROM records WHERE rowid=?", (rowid,)).fetchone()[0] != 'object':
        reject('invalid_source_data')
    nodes = db.execute('''SELECT parent,key,path FROM records,json_tree(records.body)
                          WHERE records.rowid=? LIMIT ?''', (rowid, MAX_JSON_ITEMS + 1))
    seen = set()
    for count, (parent, key, path) in enumerate(nodes, 1):
        if count > MAX_JSON_ITEMS or path.count('.') + path.count('[') > MAX_DEPTH:
            reject('source_limit')
        if (parent, key) in seen:
            reject('invalid_source_data')
        seen.add((parent, key))


def fields(db, rowid, names):
    sql = ','.join('json_extract(body,?)' for _ in names)
    return db.execute('SELECT ' + sql + ' FROM records WHERE rowid=?',
                      tuple('$.' + name for name in names) + (rowid,)).fetchone()


def extract(db, request_id, budget):
    # SQLite text substr hides a suffix after NUL. Admit only full, bounded
    # text headers before returning them; never validate a truncated identity.
    headers = list(db.execute('''SELECT rowid,
                                       CASE WHEN typeof(kind)='text'
                                            AND length(CAST(kind AS BLOB)) BETWEEN 1 AND 7
                                            AND instr(CAST(kind AS BLOB),x'00')=0 THEN kind END,
                                       CASE WHEN typeof(id)='text'
                                            AND length(CAST(id AS BLOB)) BETWEEN 1 AND 200
                                            AND instr(CAST(id AS BLOB),x'00')=0 THEN id END,
                                       request_id,
                                       typeof(body),length(CAST(body AS BLOB))
                                FROM records INDEXED BY by_request WHERE request_id=? LIMIT ?''',
                             (request_id, MAX_SOURCE_ROWS + 1)))
    if not headers:
        reject('request_unavailable')
    if (len(headers) > MAX_SOURCE_ROWS or any(r[4] != 'text' or r[5] > MAX_ROW_BYTES for r in headers) or
            sum(r[5] for r in headers) > MAX_SOURCE_BYTES):
        reject('source_limit')
    budget[0] += sum(r[5] for r in headers)
    if budget[0] > MAX_BATCH_BYTES:
        reject('batch_limit')
    result = {'requests': [], 'actors': [], 'events': []}
    for rowid, kind, record_id, rid, _, _ in headers:
        ident(record_id)
        if kind not in ('request', 'actor', 'event'):
            reject('invalid_source_data')
        # For unrelated event kinds only inspect the discriminant, never detail.
        if kind == 'event':
            if fields(db, rowid, ['kind'])[0] != 'usage':
                continue
        json_shape(db, rowid)
        bid, brid = fields(db, rowid, ['id', 'request_id'])
        if bid != record_id or (kind != 'request' and brid != request_id):
            reject('invalid_source_data')
        if kind == 'request':
            if bid != request_id or brid not in (None, request_id):
                reject('invalid_source_data')
            result['requests'].append({'id': bid})
        elif kind == 'actor':
            role, model, effort = fields(db, rowid, ['role', 'observed.model', 'observed.effort'])
            if db.execute("SELECT json_type(body,'$.observed') FROM records WHERE rowid=?", (rowid,)).fetchone()[0] not in (None, 'null', 'object'):
                reject('invalid_source_data')
            types = db.execute("""SELECT json_type(body,'$.role'),json_type(body,'$.observed.model'),
                                   json_type(body,'$.observed.effort') FROM records WHERE rowid=?""", (rowid,)).fetchone()
            if any(value not in (None, 'null', 'text') for value in types):
                reject('invalid_source_data')
            if any(v is not None and not isinstance(v, str) for v in (role, model, effort)):
                reject('invalid_source_data')
            result['actors'].append({'id': bid, 'role': role, 'observed': {'model': model, 'effort': effort}})
        else:
            actor, source, source_id, when, detail = fields(db, rowid, ['actor_id', 'source', 'source_id', 'time', 'detail'])
            event = {'id': bid, 'request_id': brid, 'kind': 'usage', 'actor_id': actor,
                     'source': source, 'source_id': source_id, 'time': when,
                     'detail': decode(detail, MAX_ROW_BYTES) if isinstance(detail, str) else None}
            validate_event(event)
            if event['detail']['usage']['actor_id'] != actor:
                reject('invalid_source_data')
            result['events'].append(event)
    if len(result['requests']) != 1:
        reject('request_unavailable')
    if len(result['actors']) > 128 or len(result['events']) > 128:
        reject('source_limit')
    actors = {a['id'] for a in result['actors']}
    if any(e['actor_id'] not in actors for e in result['events']):
        reject('invalid_source_data')
    return result


def destination(path):
    if not path.exists():
        if any(Path(str(path) + suffix).exists() for suffix in SIDECARS):
            reject('unsafe_destination')
        return []
    with snapshot(path, 'feedback') as db:
        headers = list(db.execute('SELECT rowid,length(CAST(body AS BLOB)),typeof(body) FROM feedback LIMIT ?',
                                  (MAX_FEEDBACK_ROWS + 1,)))
        if (len(headers) > MAX_FEEDBACK_ROWS or any(n > MAX_ROW_BYTES or t != 'text' for _, n, t in headers) or
                sum(n for _, n, _ in headers) > MAX_BATCH_BYTES // 2):
            reject('destination_limit')
        bundles = []
        for rowid, _, _ in headers:
            request, body = db.execute('SELECT request,body FROM feedback WHERE rowid=?', (rowid,)).fetchone()
            bundle = decode(body, MAX_ROW_BYTES)
            payload = exchange.validate_bundle(bundle)
            if payload['request'] != request:
                reject('invalid_destination')
            bundles.append(bundle)
        capacity(path, bundles)
        return bundles


def capacity(path, bundles):
    if (len(bundles) > MAX_FEEDBACK_ROWS or
            sum(len(b['payload']['observations']) for b in bundles) > MAX_MEASUREMENTS or
            sum(len(b['payload']['actors']) for b in bundles) > MAX_ACTORS or
            any(len(encoded(b).encode()) > MAX_ROW_BYTES for b in bundles) or
            sum(len(encoded(b).encode()) for b in bundles) > MAX_BATCH_BYTES // 2):
        reject('destination_limit')
    # Conservative space reservation, including B-tree/page overhead; no pruning.
    if path.exists() and path.stat().st_size + 8 * MAX_ROW_BYTES > MAX_OUTPUT_BYTES:
        reject('destination_limit')


def disposition(bundle, existing):
    p = exchange.validate_bundle(bundle)
    duplicate = False
    for old in existing:
        prior = old['payload']
        if prior['namespace'] != p['namespace']:
            reject('key_conflict')
        if prior['request'] == p['request']:
            if encoded(prior) != encoded(p):
                reject('request_conflict')
            duplicate = True
        else:
            for a in prior['observations']:
                for b in p['observations']:
                    try:
                        exchange.reject_overlap(a, b)
                    except ValueError:
                        reject('measurement_conflict')
    return 'duplicate' if duplicate else 'ready'


def coverage(bundles):
    actors = sum(len(b['payload']['actors']) for b in bundles)
    measured = sum(len({o['actor'] for o in b['payload']['observations']}) for b in bundles)
    observations = [o for b in bundles for o in b['payload']['observations']]
    return {'requests': len(bundles), 'actors': actors, 'actors_with_measurements': measured,
            'actors_without_measurements': actors - measured, 'observations': len(observations),
            'measured_total_tokens': sum(o['tokens']['total_tokens'] for o in observations) if observations else None,
            'full_usage_complete': False, 'evidence': 'local-validation-summary-only'}


def run(path, command):
    if command not in ('preview', 'collect'):
        reject('invalid_command')
    registry_path, data = registry(path)
    counts = dict.fromkeys(('selected', 'ready', 'imported', 'duplicate', 'failed', 'unavailable'), 0)
    counts['selected'] = len(data['entries'])
    if not data['enabled']:
        return {'status': 'disabled', 'counts': counts, 'entries': [], 'coverage': None}
    start = time.monotonic()
    sources, keypath, output = paths(registry_path, data)
    key = exchange.read_key(keypath)
    existing = destination(output)
    selected = {}
    budget = [0]
    # One read transaction per named physical source, before any output writes.
    for source in sources:
        indexes = [i for i, e in enumerate(data['entries']) if literal_path(e['source_db']) == source]
        try:
            if not source.exists():
                reject('source_unavailable')
            with snapshot(source, 'source') as db:
                for i in indexes:
                    entry = data['entries'][i]
                    try:
                        if time.monotonic() - start > BATCH_SECONDS:
                            reject('batch_limit')
                        source_data = extract(db, entry['request_id'], budget)
                        bundle = exchange.make_bundle(source_data, key, entry['workflow_commit'], entry['app'],
                                                      entry['verification'], entry['rework'], project_id=entry['project_id'])
                        selected[i] = bundle
                    except (ValueError, TypeError, KeyError, sqlite3.Error, OverflowError, RecursionError) as exc:
                        selected[i] = exc.args[0] if isinstance(exc, Rejected) else 'invalid_source_data'
        except (OSError, ValueError, sqlite3.Error) as exc:
            code = exc.args[0] if isinstance(exc, Rejected) else 'invalid_source_database'
            for i in indexes:
                selected[i] = code
    results = []
    for i in range(len(data['entries'])):
        bundle = selected[i]
        try:
            if isinstance(bundle, str):
                reject(bundle)
            if time.monotonic() - start > BATCH_SECONDS:
                reject('batch_limit')
            if command == 'collect':
                paths(registry_path, data)
                existing = destination(output)
            state = disposition(bundle, existing)
            if state == 'ready':
                capacity(output, existing + [bundle])
            if command == 'collect':
                outcome = exchange.merge(output, bundle)
                state = 'imported' if outcome['imported'] else 'duplicate'
            if state != 'duplicate':
                existing.append(bundle)
            results.append({'index': i, 'status': state})
            counts[state] += 1
        except (OSError, ValueError, TypeError, KeyError, sqlite3.Error, OverflowError, RecursionError) as exc:
            code = exc.args[0] if isinstance(exc, Rejected) else 'collection_failed'
            state = 'unavailable' if code in ('request_unavailable', 'source_unavailable') else 'failed'
            results.append({'index': i, 'status': state, 'code': code})
            counts[state] += 1
    return {'status': 'partial' if counts['failed'] + counts['unavailable'] else 'ok', 'counts': counts,
            'entries': results, 'coverage_scope': 'projected_destination' if command == 'preview' else 'destination',
            'coverage': coverage(existing)}


class Parser(argparse.ArgumentParser):
    def error(self, message):
        reject('invalid_arguments')


def main(argv=None):
    try:
        parser = Parser(description=__doc__)
        parser.add_argument('command', choices=('preview', 'collect'))
        parser.add_argument('--registry', required=True)
        args = parser.parse_args(argv)
        result = run(args.registry, args.command)
        print(encoded(result))
        return 2 if result['status'] == 'partial' else 0
    except (OSError, ValueError, TypeError, KeyError, sqlite3.Error, OverflowError, RecursionError):
        print(encoded({'status': 'invalid', 'code': 'invalid_input_or_destination'}))
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
