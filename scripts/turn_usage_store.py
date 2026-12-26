"""Opt a coordinator into local per-turn accounting, or sync explicit closed turns."""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3

from approval_usage import collect, parent_source, require
from completion_diagnostics import checked_private_path
from draft_coordinator_binding import worker_source
from native_record import PrivateArgumentParser, TOKENS, _source_identity, identifier


def destination(config, session):
    key = hashlib.sha256(identifier(session).encode()).hexdigest()
    return Path(config['directory']) / ('native-turns-' + key + '.sqlite3')


def open_store(config, session, create=False, *, readonly=False):
    path = checked_private_path(destination(config, session), config['project'])
    if create and not path.exists():
        os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    for suffix in ('-journal', '-wal', '-shm'):
        checked_private_path(str(path) + suffix, config['project'])
    db = sqlite3.connect(path.as_uri() + ('?mode=ro' if readonly else '?mode=rw'), uri=True, timeout=1)
    db.execute('PRAGMA trusted_schema=OFF')
    return db


def index():
    path = worker_source(str(Path.home() / '.codex/state_5.sqlite'))
    return sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=1)


def binding(config, session, source, creator):
    # Rotation to another file, identity or project requires a new enrollment.
    return hashlib.sha256(json.dumps([config['project'], session, str(source), creator,
                                     *_source_identity(source)[:2]]).encode()).hexdigest()


def enable(config, session):
    require(session in config.get('ignored_session_ids', []))
    with closing(index()) as state:
        source, creator = parent_source(state, config['project'], session)
        pin = binding(config, session, source, creator)
    with closing(open_store(config, session, create=True)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        db.execute('CREATE TABLE IF NOT EXISTS enrollment(id INTEGER PRIMARY KEY CHECK(id=1), pin TEXT, enabled INTEGER)')
        db.execute('CREATE TABLE IF NOT EXISTS pending(turn TEXT PRIMARY KEY)')
        db.execute("""CREATE TABLE IF NOT EXISTS usage(thread TEXT, turn TEXT, root TEXT, kind TEXT,
            evidence TEXT, PRIMARY KEY(thread, turn))""")
        db.execute('CREATE TABLE IF NOT EXISTS responses(hash TEXT PRIMARY KEY, thread TEXT, turn TEXT)')
        db.execute('INSERT OR IGNORE INTO enrollment VALUES(1,?,0)', (pin,))
        require(db.execute('UPDATE enrollment SET enabled=1 WHERE pin=?', (pin,)).rowcount == 1)
    return dict(status='enabled')


def enrolled(db, pin):
    return db.execute('SELECT pin,enabled FROM enrollment WHERE id=1').fetchone() == (pin, 1)


def status(config, session, turn):
    """Observe a single persisted turn without opening the Codex index or retrying it."""
    identifier(turn)
    with closing(open_store(config, session, readonly=True)) as db:
        db.execute('BEGIN')
        enabled = db.execute('SELECT enabled FROM enrollment WHERE id=1').fetchone() == (1,)
        pending = db.execute('SELECT 1 FROM pending WHERE turn=?', (turn,)).fetchone() is not None
        has_origin = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='first_save'").fetchone()
        rows = db.execute("""SELECT u.thread,u.turn,u.kind,f.via FROM usage u
            LEFT JOIN first_save f USING(thread,turn) WHERE u.root=?""" if has_origin else
            'SELECT thread,turn,kind,NULL FROM usage WHERE root=?', (turn,))
        origin, reviews = None, {}
        for thread, child, kind, via in rows:
            require(via in (None, 'stop', 'stop_retry', 'sync'))
            via = via or 'unknown'
            if kind == 'coordinator':
                require((thread, child) == (session, turn))
                origin = via
            else:
                require(kind == 'approval_review' and thread != session)
                reviews[via] = reviews.get(via, 0) + 1
        require(origin or not reviews)
        return dict(status='saved' if origin else 'pending' if pending else 'missing',
                    enabled=enabled and session in config.get('ignored_session_ids', []),
                    pending=pending, first_save=origin, review_first_saves=reviews or None)


def save(db, pin, session, turns, records, pins, *, origins):
    roots = {r['root'] for r in records if r['thread'] == session}
    added = 0
    with db:
        db.execute('BEGIN IMMEDIATE')
        require(enrolled(db, pin))
        for root in roots:
            existing = set(db.execute('SELECT thread,turn FROM usage WHERE root=?', (root,)))
            require(existing <= {(r['thread'], r['turn']) for r in records if r['root'] == root})
        for r in records:
            key = r['thread'], r['turn']
            kind = 'coordinator' if key[0] == session else 'approval_review'
            evidence = json.dumps(r, sort_keys=True, separators=(',', ':'))
            expected = r['root'], kind, evidence
            saved = db.execute('SELECT root,kind,evidence FROM usage WHERE thread=? AND turn=?', key).fetchone()
            if saved:
                require(saved == expected)
                hashes = {h for h, in db.execute('SELECT hash FROM responses WHERE thread=? AND turn=?', key)}
                require(hashes == set(r['responses']))
                continue
            db.execute('INSERT INTO usage VALUES(?,?,?,?,?)', (*key, *expected))
            db.executemany('INSERT INTO responses VALUES(?,?,?)', ((h, *key) for h in r['responses']))
            # Only a new measurement has a known origin. Keep legacy replays read-only.
            if not added:
                db.execute("""CREATE TABLE IF NOT EXISTS first_save(
                    thread TEXT, turn TEXT, via TEXT NOT NULL, PRIMARY KEY(thread,turn))""")
            db.execute('INSERT INTO first_save VALUES(?,?,?)', (*key, origins[r['root']]))
            added += 1
        db.executemany('DELETE FROM pending WHERE turn=?', ((t,) for t in roots))
        for path, before in pins.items():
            require(_source_identity(worker_source(str(path))) == before)
    reviews = [r for r in records if r['thread'] != session]
    return dict(status='saved' if len(roots) == len(turns) else 'incomplete',
                added=added, closed_turns=len(roots), review_turns=len(reviews),
                approval_review='measured_subset' if reviews else 'unverified',
                approval_tokens=sum(r['measurements']['total_tokens'] for r in reviews) if reviews else None,
                measured_subtotal={k: sum(r['measurements'][k] for r in records) for k in TOKENS}
                if records else None, full_usage_complete=False)


def sync(config, session, turns, *, stop=None):
    require(session in config.get('ignored_session_ids', []))
    with closing(open_store(config, session)) as db:
        if db.execute('SELECT enabled FROM enrollment WHERE id=1').fetchone() != (1,):
            return dict(status='not_enabled')
        with closing(index()) as state:
            return sync_selected(config, session, turns, stop, db, state)


def sync_selected(config, session, turns, stop, db, state):
    state.execute('BEGIN')
    project = Path(config['project'])
    source, creator = parent_source(state, project, session)
    pin = binding(config, session, source, creator)
    require(enrolled(db, pin))
    if stop:
        require(stop['session_id'] == session and stop['transcript_path'] == str(source)
                and Path(stop['cwd']).resolve() == project)
        # A Stop can precede the final task_complete, or the hook can time out.
        # Persist only its identifier until a later scan verifies the interval.
        with db:
            db.execute('BEGIN IMMEDIATE')
            require(enrolled(db, pin))
            new_stop = db.execute('INSERT OR IGNORE INTO pending VALUES(?)',
                                  (identifier(stop['turn_id']),)).rowcount
        turns = [stop['turn_id']] + [r[0] for r in db.execute(
            'SELECT turn FROM pending WHERE turn<>? ORDER BY rowid LIMIT 3', (stop['turn_id'],))]
        origins = dict.fromkeys(turns, 'stop_retry')
        if new_stop:
            origins[stop['turn_id']] = 'stop'
    else:
        origins = dict.fromkeys(turns, 'sync')
    records, pins = collect(state, project, session, turns, source, creator)
    return save(db, pin, session, turns, records, pins, origins=origins)


def on_stop(config, event):
    session = event['session_id']
    if not destination(config, session).exists():
        return None
    return sync(config, session, [], stop=event)


def main(argv=None):
    from completion_hook import load_config
    parser = PrivateArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('action', choices=['enable', 'disable', 'sync', 'status'])
    parser.add_argument('--config', required=True)
    parser.add_argument('--session-id', required=True)
    parser.add_argument('--turn-id', action='append', default=[])
    args = parser.parse_args(argv)
    try:
        config = load_config(args.config)
        session = args.session_id
        require(bool(args.turn_id) == (args.action in ('sync', 'status')))
        if args.action == 'status':
            require(len(args.turn_id) == 1)
            report = status(config, session, args.turn_id[0])
        elif args.action == 'enable':
            report = enable(config, session)
        elif args.action == 'disable':
            with closing(open_store(config, session)) as db, db:
                db.execute('UPDATE enrollment SET enabled=0')
                db.execute('DELETE FROM pending')
            report = dict(status='disabled')
        else:
            report = sync(config, session, args.turn_id)
    except (ValueError, OSError, sqlite3.Error, KeyError, TypeError, RuntimeError, OverflowError):
        print(json.dumps(dict(status='error', error='turn_usage_failed')))
        return 2
    print(json.dumps(report))
    return int(report['status'] in ('incomplete', 'not_enabled', 'pending', 'missing'))


if __name__ == '__main__':
    raise SystemExit(main())
