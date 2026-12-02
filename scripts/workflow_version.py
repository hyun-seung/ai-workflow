"""Bounded explicit-checkout release observation; no remote freshness claim."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys

VERSION_PATTERN = r'(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})'
MAX_VERSION = 64


def observe_version(root):
    """Read only explicit root/VERSION. Return codes, never file contents or paths."""
    try:
        root = Path(root).absolute()
        path = root / 'VERSION'
        if any(p.is_symlink() for p in (path, *path.parents)):
            return {'status': 'unreadable'}
        if not root.is_dir():
            return {'status': 'unreadable'}
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or
                    not info.st_mode & 0o444 or info.st_size > MAX_VERSION):
                return {'status': 'unreadable'}
            raw = os.read(fd, MAX_VERSION + 1)
            after = os.fstat(fd)
            if (len(raw) > MAX_VERSION or
                    (info.st_size, info.st_mtime_ns, info.st_ctime_ns) !=
                    (after.st_size, after.st_mtime_ns, after.st_ctime_ns)):
                return {'status': 'unreadable'}
        finally:
            os.close(fd)
        sha = hashlib.sha256(raw).hexdigest()
        value = raw.decode('ascii').removesuffix('\n')
        if not re.fullmatch(VERSION_PATTERN, value):
            return {'status': 'malformed', 'sha256': sha}
        return {'status': 'readable', 'version': value, 'sha256': sha}
    except FileNotFoundError:
        return {'status': 'missing'}
    except UnicodeError:
        return {'status': 'malformed', 'sha256': hashlib.sha256(raw).hexdigest()}
    except (OSError, ValueError, TypeError):
        return {'status': 'unreadable'}


def valid_observation(value):
    if not isinstance(value, dict):
        return False
    status = value.get('status')
    keys = {'readable': {'status', 'version', 'sha256'},
            'malformed': {'status', 'sha256'}, 'missing': {'status'},
            'unreadable': {'status'}}
    return (status in keys and set(value) == keys[status] and
            ('version' not in value or isinstance(value['version'], str) and
             re.fullmatch(VERSION_PATTERN, value['version']) is not None) and
            ('sha256' not in value or isinstance(value['sha256'], str) and
             re.fullmatch('[0-9a-f]{64}', value['sha256']) is not None))


def local_version(*, root, git=False):
    result = {'release': observe_version(root), 'source': 'explicit_local_checkout',
              'publication': 'unverified', 'remote_latest': 'unverified'}
    if git:
        result['git'] = {'status': 'unknown'}
        try:
            def run(*args):
                return subprocess.run(['git', '--no-optional-locks', '-c', 'core.fsmonitor=false',
                                       '-C', str(root), *args],
                                      capture_output=True, timeout=2, check=False)
            top = run('rev-parse', '--show-toplevel')
            if top.returncode == 0 and Path(os.fsdecode(top.stdout).strip()).resolve() == Path(root).resolve():
                head = run('rev-parse', '--verify', 'HEAD')
                revision = head.stdout.decode('ascii').strip()
                dirty = run('diff-index', '--quiet', 'HEAD', '--')
                if head.returncode == 0 and re.fullmatch('[0-9a-f]{40,64}', revision) and dirty.returncode in (0, 1):
                    result['git'] = {'status': 'observed', 'revision': revision,
                                     'tracked_dirty': dirty.returncode == 1,
                                     'untracked': 'unverified'}
        except (OSError, ValueError, UnicodeError, subprocess.TimeoutExpired):
            pass
    return result


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError('invalid_arguments')


def main(argv=None):
    try:
        parser = Parser(description=__doc__)
        parser.add_argument('--root', required=True)
        parser.add_argument('--git', action='store_true')
        args = parser.parse_args(argv)
        result = local_version(**vars(args))
        print(json.dumps(result, sort_keys=True))
        return 0 if result['release']['status'] == 'readable' else 2
    except (OSError, ValueError, TypeError):
        print(json.dumps({'error': 'invalid_arguments'}))
        return 2


if __name__ == '__main__':
    sys.exit(main())
