"""Read-only response accounting for explicit native turns in one Orca session."""
import json

from draft_coordinator_binding import path, worker_source
from native_record import (PrivateArgumentParser, TOKENS, _TurnProjection,
                           _read_session_snapshot, _source_identity, identifier)
from native_turn_record import collect_turn
from trace_usage import RESPONSE_SOURCE, counters, validate_usage


def inspect_selected(data, turn):
    if data['inherited'] or data['assignments']:
        raise ValueError('unsupported_context')
    # The projection contains only the selected interval's user rows. Reuse the
    # collector's routing and baseline checks without issuing an importable record.
    messages = [dict(line=u['line'], sha256=u['content_sha256']) for u in data['user_lines']]
    if not messages:
        return dict(status='unavailable', reason='missing_user_message')
    binding = dict(schema_version=2, role='coordinator', native_turn_id=turn,
                   request_id='preview', actor_id='preview', task_id='preview',
                   scope='single_work', messages=messages)
    usage = collect_turn(data, binding)
    if usage['status'] != 'measured':
        return dict(status='unavailable', reason=usage['issues'][0])
    if usage['source'] != RESPONSE_SOURCE:
        raise ValueError('unexpected_accounting_source')
    validate_usage(usage)
    return dict(status='measured', measurements=usage['measurements'])


class TurnPreviews:
    """Feed bounded turn windows from one validated stream, never combine source snapshots."""
    fields = ('contexts', 'assignments', 'measurements', 'boundaries', 'user_lines')

    def __init__(self, turns):
        self.windows = [(_TurnProjection(dict(turn_id=t, anchors=[])), [[] for _ in self.fields])
                        for t in turns]

    def raw(self, raw, line, end, digest):
        for window, _ in self.windows:
            window.raw(raw, line, end, digest)

    def retain(self, arrays, line, size, digest):
        if arrays[1]:
            # A worker followup may have no assignment header of its own.
            raise ValueError('worker_session')
        if not any(arrays):
            return
        for window, retained in self.windows:
            for source, target in zip(arrays, retained):
                if source:
                    target.append(source[-1].copy())
            window.retain(retained, line, size, digest)
        for source in arrays:
            source.clear()

    def finish(self, data, info):
        rows = []
        for window, retained in self.windows:
            if not window.start or not window.end:
                rows.append(dict(status='unavailable', reason='missing_or_open_turn'))
                continue
            selected = dict(data, **dict(zip(self.fields, retained)))
            selected.update(window.finish(selected, info))
            rows.append(inspect_selected(selected, window.turn))
        return dict(previews=rows)


def preview(project, session_file, session_id, turns):
    project = path(project, directory=True)
    source = worker_source(session_file)
    identifier(session_id)
    if not 1 <= len(turns) <= 4 or len({identifier(t) for t in turns}) != len(turns):
        raise ValueError('invalid_selection')
    before = _source_identity(source)
    data, observed = _read_session_snapshot(project, source, session_id,
        selection=dict(scan_max_bytes=1024 ** 3, accounting_source='token_usage_record'),
        projection=TurnPreviews(turns))
    if before != observed or _source_identity(worker_source(session_file)) != before:
        raise ValueError('source_changed')
    rows = data['previews']
    measured = [row['measurements'] for row in rows if row['status'] == 'measured']
    total = None
    if measured:
        total = {key: sum(m[key] for m in measured) for key in TOKENS}
        counters(total)
    return dict(status='measured' if len(measured) == len(rows) else 'incomplete',
                scope='selected_native_turns_only', accounting_source='token_usage_record',
                turns=rows, measured_subtotal=total, full_usage_complete=False,
                approval_review='unverified', request_attributed=False)


def main(argv=None):
    parser = PrivateArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--project', required=True)
    parser.add_argument('--session-file', required=True)
    parser.add_argument('--session-id', required=True)
    parser.add_argument('--turn-id', action='append', required=True, dest='turns')
    args = parser.parse_args(argv)
    try:
        report = preview(**vars(args))
    except (ValueError, TypeError, KeyError, OSError, RecursionError, RuntimeError):
        print(json.dumps(dict(status='error', error='turn_preview_failed')))
        return 2
    print(json.dumps(report))
    return 0 if report['status'] == 'measured' else 1


if __name__ == '__main__':
    raise SystemExit(main())
