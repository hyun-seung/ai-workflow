#!/usr/bin/env python3
"""Explicit finite metadata capture for one already closed local Orca/Codex worker."""

import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import selectors
import signal
import stat
import subprocess
import sys
import time

from lifecycle_io import exited
from native_record import (PrivateArgumentParser, identifier, label, inspect_session, write_record, unique_object, bounded_json_depth,
                           reject_constant, ROLE_IDS)
from prepare_handoff import private_destination

MAX_IO = 8 * 1024 * 1024
MAX_DEPTH = 64


def decode(raw):
    bounded_json_depth(raw, MAX_DEPTH)
    return json.loads(raw, object_pairs_hook=unique_object, parse_constant=reject_constant)


def explicit_path(value, directory=False, executable=False):
    path = Path(value)
    if not path.is_absolute() or any(p.is_symlink() for p in (path, *path.parents)):
        raise ValueError('explicit_path_required')
    path = path.resolve(strict=True)
    info = path.stat()
    if (not path.is_dir() if directory else not stat.S_ISREG(info.st_mode)):
        raise ValueError('invalid_explicit_path')
    if executable and not os.access(path, os.X_OK):
        raise ValueError('invalid_executable')
    return path


def canonical_name(value):
    """Reject lexical normalization before any filesystem lookup."""
    value = os.fspath(value)
    path = Path(value)
    if (not path.is_absolute() or str(path) != value or
            any(part in ('.', '..') for part in value.split('/')) or
            value.startswith('//')):
        raise ValueError('unsafe_mapping_path')
    return path


def identity(path, *, link=False, file=False):
    info = path.lstat()
    if link:
        valid = stat.S_ISLNK(info.st_mode) and info.st_uid == os.getuid()
    else:
        valid = stat.S_ISREG(info.st_mode) if file else stat.S_ISDIR(info.st_mode)
    if not valid: raise ValueError('invalid_mapping_identity')
    result = dict(dev=info.st_dev, ino=info.st_ino, uid=info.st_uid, mode=info.st_mode)
    if link or file:
        result.update(size=info.st_size, mtime_ns=info.st_mtime_ns, ctime_ns=info.st_ctime_ns)
    return result


class SessionsBinding:
    """Point-in-time checks for one explicitly declared absolute sessions alias."""
    def __init__(self, home, root):
        self.home = home
        self.root = canonical_name(root)
        self.alias = home / 'sessions'
        self.initial = self.snapshot()

    def snapshot(self):
        # lstat every component: only the exact home/sessions entry may be a link.
        directories = {str(p): identity(p) for base in (self.home, self.root)
                       for p in (*reversed(base.parents), base)}
        if (directories[str(self.home)]['uid'] != os.getuid() or
                directories[str(self.home)]['mode'] & 0o077 or
                directories[str(self.root)]['uid'] != os.getuid()):
            raise ValueError('mapping_owner_or_home_mode')
        alias = identity(self.alias, link=True)
        if alias['uid'] != os.getuid() or os.readlink(self.alias) != str(self.root):
            raise ValueError('sessions_alias_target_mismatch')
        return dict(directories=directories, alias=alias)

    def check(self, official_path):
        if self.snapshot() != self.initial: raise ValueError('sessions_mapping_changed')
        path = canonical_name(official_path)
        # Both official names require the same intact alias -> declared root.
        # relative_to checks components, never a string prefix or discovered root.
        try:
            relative = path.relative_to(self.alias)
        except ValueError:
            relative = path.relative_to(self.root)
        if not relative.parts: raise ValueError('missing_session_file')
        source = self.root / relative
        components = {str(p): identity(p) for p in source.parents
                      if p.is_relative_to(self.root)}
        components[str(source)] = identity(source, file=True)
        if path.resolve(strict=True) != source:
            raise ValueError('sessions_source_mismatch')
        return source, components

    def provenance(self):
        return dict(explicit_sessions_root=True, alias=str(self.alias), sessions_root=str(self.root),
                    home_identity=self.initial['directories'][str(self.home)],
                    root_identity=self.initial['directories'][str(self.root)],
                    alias_identity=self.initial['alias'])


@contextmanager
def launch_receipt(snapshot, receipt, destination, project):
    """Retain truthful launch provenance; remove only our unchanged failed receipt."""
    write_record(snapshot, receipt, project)
    saved = identity(receipt, file=True)
    try:
        yield saved
    except BaseException:
        try:
            # An output may have been published just before an interruption.
            # Keep its receipt, and never remove a replacement or modified file.
            if not os.path.lexists(destination) and identity(receipt, file=True) == saved:
                receipt.unlink()
        except (OSError, ValueError):
            pass  # Crash/cleanup failure can leave a private orphan; never overwrite it.
        raise


@contextmanager
def deadline(seconds):
    # A single finite call, on the main thread; never leave a timer installed.
    if not 0 < seconds <= 120:
        raise ValueError('invalid_timeout')
    if signal.getitimer(signal.ITIMER_REAL) != (0.0, 0.0):
        raise ValueError('existing_timer_unsupported')
    def expired(*_): raise TimeoutError('capture_timeout')
    previous = signal.signal(signal.SIGALRM, expired)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try: yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


class Process:
    def __init__(self, argv, env=None):
        self.p = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, env=env)
        self.selector = selectors.DefaultSelector()
        self.buffer = bytearray()
        self.total = 0
        for stream in (self.p.stdout, self.p.stderr):
            os.set_blocking(stream.fileno(), False)
            self.selector.register(stream, selectors.EVENT_READ)

    def send(self, value):
        self.p.stdin.write(json.dumps(value, separators=(',', ':')).encode() + b'\n')
        self.p.stdin.flush()

    def read(self):
        while True:
            if b'\n' in self.buffer:
                line, _, rest = self.buffer.partition(b'\n')
                self.buffer = bytearray(rest)
                return bytes(line)
            if not self.selector.get_map():
                if self.buffer:
                    line = bytes(self.buffer); self.buffer.clear(); return line
                raise ValueError('process_closed')
            for key, _ in self.selector.select(.1):
                chunk = os.read(key.fd, 65536)
                if not chunk:
                    self.selector.unregister(key.fileobj); continue
                self.total += len(chunk)
                if self.total > MAX_IO: raise ValueError('process_output_limit')
                if key.fileobj is self.p.stdout: self.buffer.extend(chunk)

    def rpc(self, number):
        while True:
            row = decode(self.read())
            if not isinstance(row, dict): raise ValueError('invalid_rpc')
            if 'id' not in row:
                # Notifications are discarded, never persisted.
                continue
            if type(row['id']) is not int or row['id'] != number or 'error' in row or 'result' not in row:
                raise ValueError('rpc_failed')
            return row['result']

    def close(self):
        # Only this Popen child is signalled/reaped; no global process matching.
        if self.p.poll() is None: self.p.terminate()
        try: self.p.wait(timeout=1)
        except subprocess.TimeoutExpired:
            self.p.kill(); self.p.wait(timeout=1)
        self.selector.close()
        for stream in (self.p.stdin, self.p.stdout, self.p.stderr): stream.close()


def capture(*, project, request_id, role, task_id, dispatch_id, provider_session,
            codex_binary, codex_home, orca_cli, output, timeout=60, sessions_root=None):
    for value in (request_id, task_id, dispatch_id, provider_session): identifier(value)
    if role not in ROLE_IDS: raise ValueError('invalid_role')
    project = explicit_path(project, directory=True)
    home = explicit_path(codex_home, directory=True)
    codex = explicit_path(codex_binary, executable=True)
    orca = explicit_path(orca_cli, executable=True)
    if home.stat().st_uid != os.getuid() or home.stat().st_mode & 0o077:
        raise ValueError('codex_home_not_private')
    binding = SessionsBinding(home, sessions_root) if sessions_root is not None else None
    if not Path(output).is_absolute(): raise ValueError('explicit_output_required')
    destination = private_destination(output, project)
    receipt = private_destination(str(destination) + '.worker.json', project)
    if os.path.lexists(destination) or os.path.lexists(receipt): raise ValueError('output_exists')
    with deadline(timeout):
        worker = Process([str(orca), 'orchestration', 'worker-show', '--dispatch', dispatch_id,
                          '--full', '--environment', 'local', '--json'])
        try:
            raw = bytearray()
            while True:
                try: raw.extend(worker.read() + b'\n')
                except ValueError as error:
                    if str(error) == 'process_closed': break
                    raise
            if worker.p.wait(timeout=1): raise ValueError('worker_show_failed')
            snapshot = decode(raw)
        finally: worker.close()
        exited(snapshot, task_id, dispatch_id)
        env = dict(os.environ, CODEX_HOME=str(home))
        process = Process([str(codex), 'app-server', '--listen', 'stdio://'], env)
        try:
            process.send(dict(id=0, method='initialize', params=dict(capabilities=None, clientInfo=dict(
                name='ai_workflow_capture', title=None, version='1.0.0'))))
            init = process.rpc(0)
            if not isinstance(init, dict) or init.get('codexHome') != str(home):
                raise ValueError('codex_home_mismatch')
            process.send(dict(method='initialized'))
            process.send(dict(id=1, method='thread/read', params=dict(threadId=provider_session, includeTurns=False)))
            response = process.rpc(1)
            thread = response.get('thread') if isinstance(response, dict) else None
            if (not isinstance(thread, dict) or thread.get('id') != provider_session or
                thread.get('cwd') != str(project) or thread.get('source') != 'vscode' or
                thread.get('originator') != 'orca_desktop' or not isinstance(thread.get('path'), str)):
                raise ValueError('thread_identity_mismatch')
            if binding:
                source, source_identity = binding.check(thread['path'])
            else:
                source = explicit_path(thread['path'])
                if not source.is_relative_to(home): raise ValueError('source_outside_selected_home')
        finally: process.close()
        dispatch = snapshot['result']['dispatch']
        worker = snapshot['result']['worker']
        launch = worker['startOptions']['launch']
        profiles = {}
        for stage in ('requested', 'effective'):
            if stage not in launch: continue
            profile = {key: launch[stage][key] for key in ('agent', 'model', 'effort')}
            if profile['agent'] != 'codex' or any(value is not None and label(value) is None
                                                 for value in profile.values()):
                raise ValueError('invalid_launch_profile')
            profiles[stage] = profile
        minimal_snapshot = dict(ok=True, result=dict(
            dispatch={key: dispatch[key] for key in ('id', 'taskId', 'processIncarnation')},
            worker=dict(dispatchId=worker['dispatchId'], startOptions=dict(launch=profiles))))
        # Keep only the selected metadata, at the exact path hashed by the parser.
        with launch_receipt(minimal_snapshot, receipt, destination, project) as receipt_identity:
            if binding and binding.check(thread['path']) != (source, source_identity):
                raise ValueError('sessions_source_changed')
            record = inspect_session(project, source, provider_session, task_id, dispatch_id,
                                     worker_snapshot=receipt, request_id=request_id, role=role)
            record['capture'] = dict(method='thread/read', includeTurns=False,
                worker_exit='confirmed', worker_show_sha256=hashlib.sha256(raw).hexdigest(),
                thread_id=provider_session, metadata_profile_is_turn_telemetry=False)
            if binding:
                if binding.check(thread['path']) != (source, source_identity):
                    raise ValueError('sessions_source_changed')
                record['capture']['source_mapping'] = binding.provenance()
            if identity(receipt, file=True) != receipt_identity:
                raise ValueError('launch_receipt_changed')
            write_record(record, destination, project)
    return record


def main(argv=None):
    parser = PrivateArgumentParser(description=__doc__, allow_abbrev=False)
    for name in ('project', 'request-id', 'role', 'task-id', 'dispatch-id', 'provider-session',
                 'codex-binary', 'codex-home', 'orca-cli', 'output'):
        parser.add_argument('--' + name, required=True)
    parser.add_argument('--timeout', type=float, default=60)
    parser.add_argument('--sessions-root')
    args = parser.parse_args(argv)
    try:
        record = capture(**vars(args))
    except (OSError, ValueError, TypeError, KeyError, RecursionError, subprocess.SubprocessError):
        print('capture_native_usage: capture unavailable or invalid input', file=sys.stderr)
        return 2
    print(json.dumps(dict(status=record['dispatch_usage']['status'], verification=record['verification']['status'])))
    return 0


if __name__ == '__main__': raise SystemExit(main())
