"""Join measured Orca guardian reviews to explicitly selected, closed coordinator turns."""
from datetime import datetime
import hashlib
import json
import os

from draft_coordinator_binding import worker_source
from native_record import (MAX_LINE_BYTES, ResponseSequence, TOKENS, _read_session_snapshot,
                           _source_identity, bounded_json_depth, identifier, reject_constant,
                           timestamp, unique_object)
from preview_turn_usage import TurnPreviews

GUARDIAN = {'subagent': {'other': 'guardian'}}
MAX_REVIEWS = 64


def require(ok):
    if not ok:
        raise ValueError('unverified_approval_usage')


def decode(raw):
    require(raw.endswith(b'\n') and len(raw) <= MAX_LINE_BYTES)
    bounded_json_depth(raw)
    row = json.loads(raw, object_pairs_hook=unique_object, parse_constant=reject_constant)
    require(isinstance(row, dict) and isinstance(row.get('type'), str)
            and isinstance(row.get('payload'), dict))
    return row


def owner(meta):
    pair = (meta['creator_user_id'], meta['creator_account_id'])
    require(all(isinstance(v, str) and 0 < len(v) <= 256 for v in pair))
    return pair


def proof(thread, turn, root, values, responses, start, end):
    require(responses and start and end and start <= end)
    return dict(thread=thread, turn=turn, root=root, start=start, end=end,
                measurements={k: values[k] for k in TOKENS}, responses=responses)


def response_key(record):
    return hashlib.sha256(record['response_id'].encode()).hexdigest()


class ParentTurns(TurnPreviews):
    def __init__(self, session, turns, creator):
        super().__init__(turns)
        self.session, self.creator = session, creator
        self.bounds = {t: [] for t in turns}
        self.seen = set()

    def raw(self, raw, line, end, digest):
        super().raw(raw, line, end, digest)
        if line == 1:
            row = decode(raw)
            meta = row['payload']
            require(row['type'] == 'session_meta' and meta['session_id'] == self.session
                    and owner(meta) == self.creator)

    def retain(self, arrays, line, size, digest):
        if arrays[2]:
            self.seen.add(response_key(arrays[2][-1]['response_record']))
        if arrays[3]:
            boundary = arrays[3][-1]
            turn = boundary['turn_id']
            if turn in self.bounds:
                raw = self.windows[0][0].current_raw
                require(decode(raw)['payload']['root_turn_id'] == turn)
                self.bounds[turn].append(boundary)
        super().retain(arrays, line, size, digest)

    def finish(self, data, info):
        rows = super().finish(data, info)['previews']
        selected = {}
        for row, (window, retained) in zip(rows, self.windows):
            if row['status'] != 'measured':
                continue
            turn = window.turn
            start, end = self.bounds[turn]
            require(start['kind'] == 'task_started' and end['kind'] == 'task_complete')
            responses = []
            for measurement in retained[2]:
                response = measurement['response_record']
                if response['turn_id'] == turn:
                    require(start['time'] and end['time'] and
                            start['time'] <= measurement['time'] <= end['time'])
                    responses.append(response_key(response))
            selected[turn] = proof(self.session, turn, turn, row['measurements'], responses,
                                   start['time'], end['time'])
        return dict(selected=selected)


class ReviewResponses(ResponseSequence):
    def matches(self, p, boundary):
        return (boundary and p['thread_id'] == self.session and
                p['session_id'] == boundary['parent'] and p['turn_id'] == boundary['turn'] and
                p['root_turn_id'] == boundary['root'])


def review_turns(stream, child, parent, project, creator, selected, seen):
    meta = decode(stream.readline(MAX_LINE_BYTES + 1))
    m = meta['payload']
    require(meta['type'] == 'session_meta' and m['id'] == child and child != parent
            and m['source'] == GUARDIAN and m['thread_source'] == 'guardian_review'
            and m['cwd'] == str(project) and m['originator'] == 'orca_desktop' and owner(m) == creator)
    if parent not in (m['parent_thread_id'], m['session_id']):
        return []
    require(m['parent_thread_id'] == m['session_id'] == parent)
    sequence = ReviewResponses(child)
    active, previous, completed = None, None, []
    started = set()
    while raw := stream.readline(MAX_LINE_BYTES + 1):
        require(stream.tell() <= 128 * 1024**2)
        row = decode(raw)
        kind, p = row['type'], row['payload']
        require(kind != 'session_meta')
        if kind == 'turn_context':
            require(active and p.get('turn_id') == active['turn'])
        if kind != 'token_usage_record' and not (
                kind == 'event_msg' and p.get('type') in ('task_started', 'task_complete', 'turn_aborted')):
            continue
        time = timestamp(row['timestamp'])
        require(time and (not previous or previous <= time))
        previous = time
        if kind == 'token_usage_record':
            sequence.accept(p, active)
            key = response_key(p)
            require(key not in seen)
            seen.add(key)
            active['responses'].append(key)
            continue
        turn, root = identifier(p['turn_id']), identifier(p['root_turn_id'])
        if p['type'] == 'task_started':
            a = p.get('turn_attribution')
            require(not active and turn != root and turn not in started and isinstance(a, dict)
                    and a.get('turn_trigger') == 'guardian_review' and a.get('turn_id') == turn
                    and a.get('parent_turn_id') == a.get('root_turn_id') == root)
            started.add(turn)
            active = dict(parent=parent, turn=turn, root=root, start=time, responses=[])
            continue
        require(active and (turn, root) == (active['turn'], active['root']))
        if root in selected:
            span = selected[root]
            require(p['type'] == 'task_complete' and span['start'] <= active['start']
                    and time <= span['end'] and active['responses'])
            completed.append(proof(child, turn, root, sequence.previous['turn_token_usage'],
                                   active['responses'], active['start'], time))
        active = None
    require(not active or active['root'] not in selected)
    return completed


def parent_source(state, project, session):
    row = state.execute("""SELECT rollout_path,creator_user_id,creator_account_id FROM threads
        WHERE id=? AND cwd=? AND originator='orca_desktop' AND source='vscode'
        AND attached_thread_parent_id IS NULL""", (identifier(session), str(project))).fetchone()
    require(row)
    return worker_source(row[0]), (row[1], row[2])


def collect(state, project, session, turns, parent, creator):
    require(1 <= len(turns) <= 4 and len({identifier(t) for t in turns}) == len(turns))
    pins = {parent: _source_identity(parent)}
    projection = ParentTurns(session, turns, creator)
    data, observed = _read_session_snapshot(project, parent, session, projection=projection,
        selection=dict(scan_max_bytes=1024**3, accounting_source='token_usage_record'))
    require(observed == pins[parent])
    selected = data['selected']
    records = list(selected.values())
    if selected:
        # Time narrows discovery only. Ownership comes from both native identities
        # and the explicit turn attribution, never from proximity to an approval.
        candidates = set()
        for span in records:
            found = state.execute("""SELECT id,rollout_path FROM threads WHERE cwd=?
                AND originator='orca_desktop' AND thread_source='guardian_review'
                AND creator_user_id=? AND creator_account_id=? AND updated_at>=? AND created_at<=?
                LIMIT ?""", (str(project), *creator, int(datetime.fromisoformat(span['start']).timestamp())-1,
                             int(datetime.fromisoformat(span['end']).timestamp())+1, MAX_REVIEWS+1))
            candidates.update(found)
            require(len(candidates) <= MAX_REVIEWS)
        budget = 128 * 1024**2
        for child, name in candidates:
            path = worker_source(name)
            pins[path] = _source_identity(path)
            budget -= pins[path][2]
            require(budget >= 0)
            with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), 'rb') as stream:
                records.extend(review_turns(stream, identifier(child), session, project, creator,
                                            selected, projection.seen))
    return records, pins
