"""Small filesystem primitives for recoverable single-sample generation."""

import ctypes
import errno
import fcntl
import json
import os
from pathlib import Path
import time
import tempfile
import base64
import subprocess
import re


def windows_move_noreplace(source, target):
    """Use NTFS native move without REPLACE_EXISTING or COPY_ALLOWED flags."""
    paths = []
    for path in (source, target):
        result = subprocess.run(['wslpath', '-w', str(path.absolute())],
                                capture_output=True, text=True, check=True)
        value = result.stdout.strip()
        if not re.match(r'^[A-Za-z]:\\', value):
            raise OSError(errno.ENOTSUP, 'native publication requires Windows drive paths')
        paths.append("'" + value.replace("'", "''") + "'")
    script = '''$ErrorActionPreference = 'Stop'
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public class NativeMove {
 [DllImport("kernel32.dll", CharSet=CharSet.Unicode, SetLastError=true)]
 public static extern bool MoveFileExW(string source, string target, uint flags);
}
'@
$ok = [NativeMove]::MoveFileExW($source, $target, 0)
if ($ok) { Write-Output 0 } else { Write-Output ([Runtime.InteropServices.Marshal]::GetLastWin32Error()) }
'''
    script = '$source = ' + paths[0] + '\n$target = ' + paths[1] + '\n' + script
    encoded = base64.b64encode(script.encode('utf-16le')).decode('ascii')
    process = subprocess.run([
        '/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe',
        '-NoProfile', '-NonInteractive', '-EncodedCommand', encoded], capture_output=True)
    if process.returncode:
        raise OSError(errno.EIO, f'Windows native move failed: {process.stderr.decode(errors="replace")}')
    try:
        code = int(process.stdout.decode('utf-8-sig').strip())
    except ValueError as exc:
        raise OSError(errno.EIO, 'invalid Windows move result') from exc
    if code:
        mapped = {80: errno.EEXIST, 183: errno.EEXIST, 17: errno.EXDEV,
                  2: errno.ENOENT, 3: errno.ENOENT, 5: errno.EACCES,
                  32: errno.EBUSY, 33: errno.EBUSY}.get(code, errno.EIO)
        raise OSError(mapped, f'MoveFileExW failed (Windows error {code})', str(target))


def save_state(path, state):
    """Replace checkpoint JSON only after the new file is flushed."""
    temporary = path.with_suffix('.tmp')
    with temporary.open('w', encoding='utf-8') as handle:
        json.dump(state, handle, indent=2)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)


def rename_noreplace(source, target):
    """Refuse replacement and cross-filesystem moves; never fall back to copy."""
    if source.stat().st_dev != target.parent.stat().st_dev:
        raise OSError(errno.EXDEV, 'publication requires the same filesystem')
    libc = ctypes.CDLL(None, use_errno=True)
    rename = getattr(libc, 'renameat2', None)
    if rename is None:
        return windows_move_noreplace(source, target)
    rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    rename.restype = ctypes.c_int
    if rename(-100, os.fsencode(source), -100, os.fsencode(target), 1):
        code = ctypes.get_errno()
        if code in (errno.EINVAL, errno.ENOSYS, errno.EOPNOTSUPP):
            return windows_move_noreplace(source, target)
        raise OSError(code, os.strerror(code), str(target))


def probe_publication(root):
    """Check filesystem support before spending time generating a candidate."""
    with tempfile.TemporaryDirectory(prefix='.publish-probe-', dir=root) as folder:
        source, target = Path(folder) / 'source', Path(folder) / 'target'
        source.mkdir()
        target.mkdir()
        try:
            rename_noreplace(source, target)
        except FileExistsError:
            pass
        else:
            raise RuntimeError('filesystem does not enforce no-replace rename')
        target.rmdir()
        rename_noreplace(source, target)


class SampleLock:
    """Hold a kernel lock; process death releases it without deleting a lock file."""

    def __init__(self, path):
        self.path = path

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.handle = self.path.open('a+')
        try:
            fcntl.flock(self.handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.handle.close()
            raise RuntimeError(f'active sample lock: {self.path}')
        self.handle.seek(0)
        self.handle.truncate()
        self.handle.write(json.dumps({'pid': os.getpid(), 'started': time.time()}))
        self.handle.flush()
        return self

    def __exit__(self, *_):
        self.handle.close()
        # Never unlink: another process may already hold this inode open.
