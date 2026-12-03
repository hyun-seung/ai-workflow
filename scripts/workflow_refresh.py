"""Bounded local guidance observations; acknowledgements are caller declarations."""

from contextlib import contextmanager
import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import sys

from lifecycle_io import digest, locked, save
from workflow_version import observe_version, valid_observation

CORE = ('AGENTS.md', 'projects/README.md', 'runtime/routing-brief.md',
        'runtime/global-workflow.md', 'runtime/workflow-refresh.md')
MAX_DOCS, MAX_FILE, MAX_TOTAL, MAX_JSON, MAX_TASKS = 32, 262144, 1048576, 262144, 64


class RefreshError(ValueError):
    """A bounded public error code, never source contents or private arguments."""


    def __init__(self, code, reason=None, hint=None):
        super().__init__(code)
        self.reason, self.hint = reason, hint


def fail(code, reason=None, hint=None):
    raise RefreshError(code, reason, hint)


def state_fail(reason, code="unsafe_state_directory"):
    hints = {
        "missing": "For first setup use check --prepare-state with an existing private parent.",
        "name": "Use the exact leaf name workflow-refresh.",
        "location": "Choose a dedicated location outside both common root and project.",
        "parent": "Use an existing canonical owner-private parent with mode 0700.",
        "mode": "Existing state must have mode 0700; preserve history and inspect its provisioning.",
        "owner": "Use state owned by the current user; preserve existing history.",
        "not_directory": "The selected state location must be a directory.",
        "link": "Use canonical paths without symbolic links.",
        "redirected": "The selected path changed; inspect it before retrying.",
        "dedicated": "Keep only refresh.json and refresh.lock in this dedicated directory.",
        "binding": "Reuse the original root, project and consumer binding; preserve history.",
        "state_file": "Inspect state file type, owner, mode 0600, bounds and format; preserve history.",
        "path": "Inspect the explicit directory path and access permissions.",
    }
    fail(code, reason, hints[reason])


@contextmanager
def state_directory(value, root, project, prepare):
    # Walk from the filesystem root with nofollow descriptors, retaining the chain
    # for bounded name/ancestor identity checks. No cleanup of names on failure.
    dest = Path(value).absolute()
    if dest.name != "workflow-refresh":
        state_fail("name")
    if ".." in dest.parts:
        state_fail("path")
    if dest.is_relative_to(root) or dest.is_relative_to(project):
        state_fail("location")
    fds, edges = [], []
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    def recheck():
        for parent, name, child in edges:
            now = os.stat(name, dir_fd=parent, follow_symlinks=False)
            held = os.fstat(child)
            if (now.st_dev, now.st_ino) != (held.st_dev, held.st_ino):
                state_fail("redirected")
    try:
        fds.append(os.open(dest.anchor, flags))
        for name in dest.parts[1:-1]:
            try:
                child = os.open(name, flags, dir_fd=fds[-1])
            except OSError:
                info = os.stat(name, dir_fd=fds[-1], follow_symlinks=False)
                state_fail("link" if stat.S_ISLNK(info.st_mode) else "parent")
            edges.append((fds[-1], name, child))
            fds.append(child)
        parent = fds[-1]
        try:
            info = os.stat(dest.name, dir_fd=parent, follow_symlinks=False)
        except FileNotFoundError:
            if not prepare:
                state_fail("missing")
            info = os.fstat(parent)
            if info.st_uid != os.getuid():
                state_fail("owner")
            if stat.S_IMODE(info.st_mode) != 0o700:
                state_fail("parent")
            recheck()
            # umask is process-wide: restore immediately, including on failure.
            mask = os.umask(0)
            try:
                os.mkdir(dest.name, 0o700, dir_fd=parent)
            finally:
                os.umask(mask)
            info = os.stat(dest.name, dir_fd=parent, follow_symlinks=False)
        if stat.S_ISLNK(info.st_mode):
            state_fail("link", "unsafe_path")
        if not stat.S_ISDIR(info.st_mode):
            state_fail("not_directory", "invalid_directory")
        if info.st_uid != os.getuid():
            state_fail("owner")
        if stat.S_IMODE(info.st_mode) != 0o700:
            state_fail("mode")
        child = os.open(dest.name, flags, dir_fd=parent)
        fds.append(child)
        held = os.fstat(child)
        if (info.st_dev, info.st_ino) != (held.st_dev, held.st_ino):
            state_fail("redirected")
        edges.append((parent, dest.name, child))
        recheck()
        yield dest, recheck
    except RefreshError:
        raise
    except FileNotFoundError:
        state_fail("parent" if prepare else "missing")
    except OSError:
        state_fail("path")
    finally:
        for fd in reversed(fds):
            os.close(fd)



def identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_.:-]{1,128}', value):
        fail('invalid_identifier')
    return value


def document(value):
    if (not isinstance(value, str) or len(value) > 240 or
            not re.fullmatch(r'[A-Za-z0-9_./-]+\.md', value) or
            str(PurePosixPath(value)) != value or value.startswith('/') or
            any(p in ('', '.', '..', '.git') for p in value.split('/'))):
        fail('invalid_document_path')
    return value


def no_links(path):
    if any(p.is_symlink() for p in (path, *path.parents)):
        fail('unsafe_path')


def directory(value):
    path = Path(value).absolute()
    no_links(path)
    path = path.resolve(strict=True)
    if not path.is_dir():
        fail('invalid_directory')
    return path


def read_regular(path, limit, private=False):
    no_links(path)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            fail('unsafe_file')
        if private and (info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600):
            fail('unsafe_state')
        with os.fdopen(fd, 'rb', closefd=False) as stream:
            raw = stream.read(limit + 1)
        if len(raw) > limit:
            fail('size_limit')
        after = os.fstat(fd)
        if (info.st_size, info.st_mtime_ns, info.st_ctime_ns) != (after.st_size, after.st_mtime_ns, after.st_ctime_ns):
            fail('source_changed_during_read')
        return raw
    finally:
        os.close(fd)


def unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            fail('invalid_json')
        result[key] = value
    return result


def parse(raw):
    if len(raw) > MAX_JSON:
        fail('size_limit')
    # Bound nesting before decoding, respecting quoted strings and escapes.
    depth, quoted, escaped = 0, False, False
    for ch in raw.decode('utf-8'):
        if quoted:
            if escaped:
                escaped = False
            elif ch == '\\':
                escaped = True
            elif ch == '"':
                quoted = False
        elif ch == '"':
            quoted = True
        elif ch in '[{':
            depth += 1
            if depth > 12:
                fail('json_depth_limit')
        elif ch in ']}':
            depth -= 1
    return json.loads(raw, object_pairs_hook=unique,
                      parse_constant=lambda _: fail('invalid_json'))


def observe(root, selection):
    result, total = {}, 0
    for name in selection:
        try:
            source = root / name
            no_links(source)
            size = source.stat().st_size
            if size > MAX_FILE or size + 1 > MAX_TOTAL - total:
                fail('size_limit')
            total += size + 1  # reserve even if the bounded read fails or races
            raw = read_regular(source, size)
            result[name] = {'status': 'readable', 'sha256': hashlib.sha256(raw).hexdigest()}
        except FileNotFoundError:
            result[name] = {'status': 'missing'}
        except (OSError, ValueError):
            result[name] = {'status': 'unreadable'}
    return result


def validate_state(value, binding):
    if (not isinstance(value, dict) or set(value) != {'schema', 'binding', 'tasks'} or
            value['schema'] != 1 or value['binding'] != binding or
            not isinstance(value['tasks'], dict) or len(value['tasks']) > MAX_TASKS):
        state_fail("binding", "invalid_or_foreign_state")
    for task, record in value['tasks'].items():
        identifier(task)
        if not isinstance(record, dict) or set(record) not in ({'selection', 'detected', 'acknowledged'},
                                                     {'selection', 'detected', 'acknowledged', 'release'}):
            fail('invalid_state')
        if 'release' in record and not valid_observation(record['release']):
            fail('invalid_state')
        selected = record['selection']
        if (not isinstance(selected, list) or len(selected) > MAX_DOCS or
                any(document(p) != p for p in selected) or selected != sorted(set(selected)) or
                not set(CORE).issubset(selected)):
            fail('invalid_state')
        detected = record['detected']
        if not isinstance(detected, dict) or set(detected) != set(selected):
            fail('invalid_state')
        for item in detected.values():
            if not isinstance(item, dict) or item.get('status') not in ('readable', 'missing', 'unreadable'):
                fail('invalid_state')
            expected = {'status', 'sha256'} if item['status'] == 'readable' else {'status'}
            if set(item) != expected or ('sha256' in item and not re.fullmatch('[0-9a-f]{64}', str(item['sha256']))):
                fail('invalid_state')
        ack = record['acknowledged']
        if ack is not None and (ack != token(binding, task, detected, record.get('release')) or
                                any(v['status'] != 'readable' for v in detected.values())):
            fail('invalid_state')
    return value


def token(binding, task, snapshot, release=None):
    value = {'binding': binding, 'task': task, 'documents': snapshot}
    if release is not None:
        value['release'] = release
    return digest(value)


def _refresh(action, *, root, project, consumer, task, state_dir, documents=None, observation=None,
             version_aware=False, prepare_state=False):
    """check detects only; ack requires the token returned by check after reading.

    None documents reuses a saved task selection; an explicit differing selection
    conflicts. Each state directory belongs to one root/project/consumer binding.
    """
    if action not in ('check', 'ack'):
        fail('invalid_action')
    if not isinstance(prepare_state, bool) or prepare_state and action != "check":
        fail("invalid_action")
    root, project = directory(root), directory(project)
    binding = {'root': str(root), 'project': str(project), 'consumer': identifier(consumer)}
    identifier(task)
    selected = None
    if documents is not None:
        if not isinstance(documents, list) or len(documents) > MAX_DOCS:
            fail('document_limit')
        selected = sorted(set(CORE) | {document(p) for p in documents})
        if len(selected) > MAX_DOCS:
            fail('document_limit')
    with state_directory(state_dir, root, project, prepare_state) as (dest, recheck):
        with os.scandir(dest) as entries:
            if any(e.name not in ("refresh.json", "refresh.lock") for e in entries):
                state_fail("dedicated", "state_directory_not_dedicated")
        path, lock = dest / 'refresh.json', dest / 'refresh.lock'
        for candidate in (path, lock):
            try:
                no_links(candidate)
                if candidate.exists():
                    read_regular(candidate, MAX_JSON, private=True)
            except RefreshError as exc:
                state_fail("state_file", str(exc))
            except OSError:
                state_fail("state_file", "unsafe_state")
        recheck()
        with locked(lock, project):
            if path.exists():
                try:
                    state = validate_state(parse(read_regular(path, MAX_JSON, private=True)), binding)
                except RefreshError as exc:
                    if exc.reason:
                        raise
                    state_fail("state_file", str(exc))
                except (ValueError, OSError):
                    state_fail("state_file", "refresh_failed")
            else:
                state = {'schema': 1, 'binding': binding, 'tasks': {}}
            record = state['tasks'].get(task)
            if record is None:
                if action == 'ack':
                    fail('check_required')
                if len(state['tasks']) >= MAX_TASKS:
                    fail('task_limit')
                selected = selected or sorted(CORE)
            else:
                if selected is not None and selected != record['selection']:
                    fail('selection_conflict')
                selected = record['selection']
            current = observe(root, selected)
            # Existing tasks never acquire retrospective release evidence.
            aware = 'release' in record if record is not None else version_aware
            release = observe_version(root) if aware else None
            current_token = token(binding, task, current, release)
            if action == 'ack':
                if (not isinstance(observation, str) or record is None or
                        observation != token(binding, task, record['detected'], record.get('release')) or
                        observation != current_token):
                    fail('stale_observation')
                if any(v['status'] != 'readable' for v in current.values()):
                    fail('unreadable_documents')
                record['acknowledged'] = current_token
                result = {'status': 'acknowledged', 'observation': current_token}
            else:
                previous = {}
                for saved in state['tasks'].values():
                    if saved['acknowledged'] is not None:
                        previous.update(saved['detected'])
                if record and record['acknowledged'] is not None:
                    previous = record['detected']
                changes = {}
                for name, item in current.items():
                    old = previous.get(name)
                    if item['status'] == 'missing':
                        change = 'deleted' if old and old['status'] == 'readable' else 'missing'
                    elif item['status'] == 'unreadable':
                        change = 'unreadable'
                    else:
                        change = 'new' if old is None else ('unchanged' if old == item else 'changed')
                    changes[name] = change
                frozen = record is not None and record['acknowledged'] is not None
                if not frozen:
                    record = {'selection': selected, 'detected': current, 'acknowledged': None}
                    if aware:
                        record['release'] = release
                    state['tasks'][task] = record
                result = {'status': 'deferred' if frozen and (current != record['detected'] or release != record.get('release')) else
                          ('acknowledged' if frozen else 'read_required'),
                          'first_use': not previous, 'documents': changes,
                          'read_required': [] if frozen else [p for p in selected if changes[p] != 'unchanged'],
                          'observation': token(binding, task, record['detected'], record.get('release')),
                          'current_observation': current_token}
            if aware or version_aware:
                result['release'] = {'applied': record.get('release') if record['acknowledged'] else None,
                                     'current': observe_version(root) if not aware else release,
                                     'publication': 'unverified'}
            encoded = json.dumps(state, sort_keys=True).encode()
            if len(encoded) > MAX_JSON // 2:  # leave room for the atomic writer's indentation
                fail('state_capacity')
            recheck()
            save(path, state, project)
            return result

def refresh(action, **kwargs):
    """Public API; failures contain bounded codes, never caller input."""
    try:
        mask = os.umask(0o077) if kwargs.get("prepare_state") is True else None
        try:
            return _refresh(action, **kwargs)
        finally:
            if mask is not None:
                os.umask(mask)
    except RefreshError:
        raise
    except (OSError, ValueError, TypeError, RecursionError, OverflowError):
        raise RefreshError('refresh_failed') from None


def compact(result):
    """Explicit CLI projection; full API and no-option legacy output are retained."""
    keys = ('status', 'observation', 'release', 'read_required')
    value = {k: result[k] for k in keys if k in result}
    if 'release' in value:
        value['release'] = dict(value['release'])
        for name in ('applied', 'current'):
            item = value['release'][name]
            if item is not None:
                value['release'][name] = {k: v for k, v in item.items() if k != 'sha256'}
    changed = {p: v for p, v in result.get('documents', {}).items() if v != 'unchanged'}
    if changed:
        value['changed'] = changed
    if ('current_observation' in result and
            result['current_observation'] != result['observation']):
        value['current_observation'] = result['current_observation']
    return value


class Parser(argparse.ArgumentParser):
    def error(self, message):
        fail('invalid_arguments')


def main(argv=None):
    args = None
    try:
        parser = Parser(description=__doc__)
        parser.add_argument('action', choices=('check', 'ack'))
        for name in ('root', 'project', 'consumer', 'task', 'state-dir'):
            parser.add_argument('--' + name, required=True)
        parser.add_argument('--document', action='append', dest='documents')
        parser.add_argument('--observation')
        parser.add_argument('--version-aware', action='store_true')
        parser.add_argument('--prepare-state', action='store_true')
        parser.add_argument('--summary', action='store_true')
        args = vars(parser.parse_args(argv))
        summary = args.pop('summary')
        result = refresh(**args)
        if summary:
            result = compact(result)
        print(json.dumps(result, sort_keys=True))
        return 0
    except RefreshError as exc:
        result = {"error": str(exc)}
        if exc.reason:
            result.update(reason=exc.reason, hint=exc.hint)
        if args and args.get("action") == "check" and args.get("version_aware"):
            result["release"] = {"current": observe_version(args["root"]),
                                 "applied": None, "publication": "unverified"}
            if summary:
                result["release"] = compact(result)["release"]
        print(json.dumps(result, sort_keys=True))
    except (OSError, ValueError, TypeError, RecursionError, OverflowError):
        print(json.dumps({'error': 'refresh_failed'}))
    return 2


if __name__ == '__main__':
    sys.exit(main())
