"""Bounded execution for local checks. Callers select the executable and environment."""
from contextlib import suppress
import os
import selectors
import signal
import subprocess
import time


def run(argv, cwd, *, env, timeout, max_bytes):
    p = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
    output = {p.stdout: bytearray(), p.stderr: bytearray()}
    selector = selectors.DefaultSelector()
    deadline = time.monotonic() + timeout
    try:
        for stream in output:
            selector.register(stream, selectors.EVENT_READ)
        while selector.get_map():
            if time.monotonic() >= deadline:
                raise ValueError('process_timeout')
            for key, _ in selector.select(min(.05, max(0, deadline - time.monotonic()))):
                chunk = os.read(key.fileobj.fileno(), 65536)
                if chunk:
                    output[key.fileobj].extend(chunk)
                    if sum(map(len, output.values())) > max_bytes:
                        raise ValueError('process_output_limit')
                else:
                    selector.unregister(key.fileobj)
        p.wait(timeout=max(.001, deadline - time.monotonic()))
        return p.returncode, bytes(output[p.stdout]), bytes(output[p.stderr])
    finally:
        # Descendants may hold pipes after the leader exits. An empty group needs no cleanup.
        with suppress(ProcessLookupError):
            os.killpg(p.pid, signal.SIGKILL)
        p.wait()
        selector.close()
        p.stdout.close()
        p.stderr.close()
