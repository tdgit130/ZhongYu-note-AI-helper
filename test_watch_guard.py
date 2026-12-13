"""离线验证 Windows 登录启动项、文件锁和守护时序。"""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / 'scripts'))
import install_autostart as startup
import watch_guard as guard


class GuardTests(unittest.TestCase):
    def setUp(self):
        output = ROOT / '_out'
        output.mkdir(exist_ok=True)
        self.scratch = Path(self.enterContext(tempfile.TemporaryDirectory(dir=output)))
        self.enterContext(patch.object(guard.RP, 'base_dir', return_value=str(self.scratch)))

    def test_probe_from_another_process(self):
        lock = self.scratch / 'subject.lock'
        probe = [guard.PYTHON, '-B', '-c', 'import sys, watch_guard as g; '
                 'sys.exit(int(g.is_running(g.Path(sys.argv[1]))))', lock]
        with lock.open('a+b') as handle:
            self.assertTrue(guard.try_lock(handle))
            self.assertEqual(subprocess.run(probe, cwd=guard.GUARD.parent, env=guard.child_env()).returncode, 1)
        self.assertEqual(subprocess.run(probe, cwd=guard.GUARD.parent, env=guard.child_env()).returncode, 0)

    def test_supervision_delays_and_error_retry(self):
        logger = Mock()
        self.assertEqual(guard.SERVICES, {
            'control': ('listener.lock', [ROOT / 'app/codex_watch.py']),
            'subject': ('subject.lock', [ROOT / 'app/subject_watch.py']),
        })
        with (patch.object(guard, 'is_running',
                           side_effect=[True, True, OSError('probe'), False, False, False]),
              patch.object(guard, 'start_listener') as launch,
              patch.object(guard.time, 'sleep', side_effect=[None, None, KeyboardInterrupt]) as sleep):
            with self.assertRaises(KeyboardInterrupt):
                guard.supervise(logger)
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [30]*3)
        self.assertEqual([call.args[1] for call in launch.call_args_list], ['subject', 'control'])
        logger.exception.assert_called_once()

    def test_output_rotates_while_listener_is_writing(self):
        path = self.scratch / 'guard.log'
        with path.open('wb') as handle:
            handle.write(b'x' * (2 * 1024**2))
        child = [guard.PYTHON, '-B', '-c', 'import sys; print("stdout"); print("stderr", file=sys.stderr)']
        def exercise(logger):
            with subprocess.Popen(child, env=guard.child_env(), stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT) as proc:
                guard.forward_output(proc.stdout, logger, 'subject')
        with (patch.object(guard, 'OUTPUT', self.scratch), patch.object(sys, 'argv', ['guard']),
              patch.object(guard, 'supervise', side_effect=exercise)):
            guard.main()
        self.assertEqual(path.with_suffix('.log.1').stat().st_size, 2 * 1024**2)
        text = path.read_text(encoding='utf-8')
        for event in ('守护进程启动', 'subject | stdout', 'subject | stderr'):
            self.assertIn(event, text)
        self.assertTrue(text.endswith('\n'))
        self.assertFalse(guard.is_running(self.scratch / 'guard.lock'))

    def test_idempotent_install_and_uninstall(self):
        with patch.dict(os.environ, APPDATA=str(self.scratch)):
            target = startup.target_path()
            for option in ('--install', '--install', '--uninstall', '--uninstall'):
                with patch.object(sys, 'argv', ['installer', option]):
                    startup.main()
                self.assertEqual(target.exists(), option == '--install')
                if target.exists():
                    self.assertEqual(target.read_bytes(), startup.startup_script())
                    self.assertTrue(target.read_bytes().isascii())
        self.assertEqual(startup.vbs_string('"问 😀"'),
                         '"""" & ChrW(&H95EE) & " " & ChrW(&HD83D) & ChrW(&HDE00) & """"')

    def test_startup_keeps_primary_name_and_arguments(self):
        with patch.dict(os.environ, APPDATA=str(self.scratch)):
            target = startup.target_path()
            self.assertEqual(target.name, 'ZhongYu-Codex-Watch.vbs')
            script = startup.startup_script().decode('ascii')
            self.assertIn('--profile default', script)


if __name__ == '__main__':
    unittest.main()
