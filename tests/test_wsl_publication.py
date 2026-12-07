"""Small native filesystem tests; all artifacts belong to TemporaryDirectory."""

import multiprocessing
import os
from pathlib import Path
import tempfile
import unittest
import base64
import subprocess
import time

from generation_recovery import rename_noreplace, SampleLock


def compete(source, target, queue):
    try:
        rename_noreplace(Path(source), Path(target))
        queue.put('moved')
    except FileExistsError:
        queue.put('exists')


@unittest.skipUnless(os.environ.get('WSL_PUBLICATION_TEST_ROOT'), 'set WSL_PUBLICATION_TEST_ROOT for native mount tests')
class MountedPublicationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='blendmimic-native-qa-',
                    dir=os.environ['WSL_PUBLICATION_TEST_ROOT'])
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_move_collision_and_missing_parent(self):
        source, target = self.root/'source', self.root/'target'
        source.mkdir()
        data = source/'rgb.png'
        data.write_bytes(b'small mock payload')
        before = data.stat().st_ino
        rename_noreplace(source,target)
        self.assertEqual((target/'rgb.png').stat().st_ino,before)
        source.mkdir()
        (source/'marker').write_text('preserve')
        with self.assertRaises(FileExistsError): rename_noreplace(source,target)
        self.assertEqual((source/'marker').read_text(),'preserve')
        with self.assertRaises(OSError): rename_noreplace(source,self.root/'missing'/'child')
        self.assertTrue(source.exists())

    def test_populated_cross_parent_publication(self):
        source = self.root/'.staging'/'run'/'sample'
        (source/'C001'/'rgb').mkdir(parents=True)
        data = source/'C001'/'rgb'/'0001.png'
        data.write_bytes(b'mock')
        inode = data.stat().st_ino
        rename_noreplace(source,self.root/'S001P001R001A002')
        self.assertEqual((self.root/'S001P001R001A002/C001/rgb/0001.png').stat().st_ino,inode)

    def test_two_processes_cannot_replace_each_other(self):
        ctx = multiprocessing.get_context('spawn')
        queue = ctx.Queue()
        sources = [self.root/'a',self.root/'b']
        for p in sources:
            p.mkdir()
            (p/'marker').write_text(p.name)
        jobs = [ctx.Process(target=compete,args=(str(p),str(self.root/'target'),queue)) for p in sources]
        for p in jobs: p.start()
        for p in jobs:
            p.join(60)
            self.assertEqual(p.exitcode,0)
        self.assertEqual(sorted(queue.get(timeout=5) for _ in jobs),['exists','moved'])
        self.assertEqual(sum(p.exists() for p in sources),1)

    def test_kernel_lock_releases(self):
        path = self.root/'sample.lock'
        with SampleLock(path):
            with self.assertRaises(RuntimeError):
                with SampleLock(path): pass
        with SampleLock(path): pass

    def test_windows_open_handle_denies_move_until_released(self):
        source = self.root/'source'
        source.mkdir()
        locked = source/'locked.bin'
        locked.write_bytes(b'preserve')
        win = subprocess.run(['wslpath','-w',str(locked)],capture_output=True,text=True,check=True).stdout.strip()
        ready = self.root/'ready'
        release = self.root/'release'
        ready_win = subprocess.run(['wslpath','-w',str(ready)],capture_output=True,text=True,check=True).stdout.strip()
        release_win = subprocess.run(['wslpath','-w',str(release)],capture_output=True,text=True,check=True).stdout.strip()
        def quote(value): return "'"+value.replace("'","''")+"'"
        script = "$f=[IO.File]::Open("+quote(win)+",'Open','Read','Read'); try { [IO.File]::WriteAllText("+quote(ready_win)+",'ready'); for($i=0;$i -lt 300 -and -not [IO.File]::Exists("+quote(release_win)+");$i++){Start-Sleep -Milliseconds 100} } finally {$f.Dispose()}"
        process = subprocess.Popen(['/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe',
            '-NoProfile','-NonInteractive','-EncodedCommand',base64.b64encode(script.encode('utf-16le')).decode()],
            stdout=subprocess.PIPE,stderr=subprocess.PIPE)
        try:
            deadline = time.monotonic()+15
            while not ready.exists() and time.monotonic()<deadline: time.sleep(.05)
            self.assertTrue(ready.exists())
            with self.assertRaises(OSError): rename_noreplace(source,self.root/'target')
            self.assertEqual(locked.read_bytes(),b'preserve')
        finally:
            release.write_text('release')
            process.communicate(timeout=20)
        rename_noreplace(source,self.root/'target')


if __name__ == '__main__': unittest.main()
