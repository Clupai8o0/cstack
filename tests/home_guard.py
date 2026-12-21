"""Also loaded as sitecustomize in hook processes, including the Codex adapter's children."""
import os
import importlib.util
import pwd
import subprocess
import sys


def install(root, scratch, script=None):
    real = pwd.getpwuid(os.getuid()).pw_dir
    homes = {os.path.realpath(real), os.path.realpath(os.environ.get('HOME', real))}
    scratch = os.path.realpath(scratch)
    root = os.path.realpath(root)
    cache = sys.pycache_prefix and os.path.realpath(sys.pycache_prefix)
    source_cache = script and importlib.util.cache_from_source(script)
    script_dir = script and os.path.dirname(os.path.realpath(script))   # its sibling modules sit here

    def guard(event, args):
        if not active:
            return
        if event == 'open':
            write = args[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND)
            paths = args[:1]
        elif event in ('os.listdir', 'os.scandir'):
            write, paths = False, args[:1]
        elif event in ('os.mkdir', 'os.remove', 'os.rmdir', 'os.chmod', 'os.chown', 'os.truncate',
                       'os.utime', 'os.rename', 'os.link', 'os.symlink'):
            write = True
            paths = args[1:2] if event in ('os.link', 'os.symlink') else args[:2] if event == 'os.rename' else args[:1]
        else:
            return
        for item in paths:
            if not isinstance(item, (str, bytes)) or os.fsdecode(item).startswith('<'):
                continue                               # `<unknown>`, `<string>`: a traceback's stand-in, not a file
            path = os.path.realpath(os.fsdecode(item))
            if path == scratch or path.startswith(scratch + os.sep):
                continue
            if not write and (path == root or path.startswith(root + os.sep) or path in (script, source_cache)):
                continue
            if not write and script_dir and (path == script_dir or path.startswith(script_dir + os.sep)):
                continue                               # the script under test may import a sibling
            if not write and cache and path.startswith(cache + os.sep) and path.endswith('.pyc'):
                continue
            if any(path == h or path.startswith(h + os.sep) for h in homes):
                # A hook may swallow exceptions, so record the violation for the parent test too.
                with open(os.path.join(scratch, 'violation'), 'a') as log:
                    log.write(f'{event} {path}\n')
                raise PermissionError('access to real home during hook test')
    active = [True]
    sys.addaudithook(guard)
    return active


if __name__ == 'sitecustomize':
    scratch = os.environ['HOME']
    install(os.environ['TEST_ROOT'], scratch)
    # These hooks intentionally look up the account home even with HOME overridden.
    lookup = pwd.getpwuid

    def isolated_user(uid):
        fields = list(lookup(uid))
        fields[5] = scratch
        return pwd.struct_passwd(fields)

    pwd.getpwuid = isolated_user

    # Detached Python workers (alerts, resets and quota probes) bypass PATH. Replace
    # them with a synchronous no-op, and route absolute app paths to our stubs too.
    class IsolatedProcess(subprocess.Popen):
        def __init__(self, args, *rest, **kwargs):
            if isinstance(args, (tuple, list)):
                stub = os.path.join(scratch, 'bin', os.path.basename(args[0]))
                if os.path.isfile(stub):
                    args = [stub, *args[1:]]
                elif kwargs.get('start_new_session'):
                    args = ['/usr/bin/true']
            super().__init__(args, *rest, **kwargs)
            if kwargs.get('start_new_session'):
                self.wait(timeout=2)

    subprocess.Popen = IsolatedProcess
