"""控制文件夹斜杠指令的离线回归。"""
import datetime
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from PIL import Image, ImageFont

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / 'app'))
import remote_profile
import control_commands


PROJECT_HELPER = r'''
import json
import os
import subprocess
import sys
import time
from pathlib import Path

args = sys.argv[1:]
answer = Path(args[args.index('-o') + 1])
prompt = sys.stdin.buffer.read()
sleep = float(os.environ.get('CONTROL_TEST_SLEEP', '0'))
if sleep:
    time.sleep(sleep)
grandchild = os.environ.get('CONTROL_TEST_GRANDCHILD', '0')
if grandchild != '0':
    child = subprocess.Popen([sys.executable, '-c',
                              'import time; time.sleep(' + grandchild + ')'])
    print(json.dumps({'type': 'test.grandchild', 'pid': child.pid}), flush=True)
event = os.environ.get('CONTROL_TEST_EVENT')
if event:
    print(json.dumps({'type': os.environ.get('CONTROL_TEST_EVENT_TYPE', 'error'),
                      'message': event}), flush=True)
if os.environ.get('CONTROL_TEST_ANSWER', '1') == '1':
    answer.write_text('标题：控制文件夹项目修改回执\n\n完成修改并验证。', encoding='utf-8')
sys.exit(int(os.environ.get('CONTROL_TEST_RETURNCODE', '0')))
'''


class _SharedFile:
    def __init__(self, handle):
        self.handle = handle

    def __enter__(self):
        self.handle.seek(0)
        self.handle.truncate()
        return self.handle

    def __exit__(self, *exc):
        self.handle.flush()
        return False


class ControlCommandTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        (ROOT / '_out').mkdir(exist_ok=True)
        cls._stream_dir = tempfile.TemporaryDirectory(dir=ROOT / '_out')
        base = Path(cls._stream_dir.name)
        cls._streams = [open(base / f'stream-{index}.bin', 'w+b') for index in range(3)]

    @classmethod
    def tearDownClass(cls):
        for handle in cls._streams:
            handle.close()
        cls._stream_dir.cleanup()

    def _patch_streams(self):
        return patch.object(
            control_commands, '_open_project_stream',
            side_effect=[_SharedFile(handle) for handle in self._streams])

    def _read_stream(self, index):
        handle = self._streams[index]
        handle.seek(0)
        return handle.read()

    def setUp(self):
        (ROOT / '_out').mkdir(exist_ok=True)

    def test_parser_requires_leading_slash(self):
        self.assertIsNone(control_commands.parse_command('普通学科题'))
        cases = (
            ('/帮助', 'help', ''),
            ('／项目 修复控制命令', 'project', '修复控制命令'),
            ('/项目修复登录', 'project', '修复登录'),
            ('/截屏 计算器', 'screen', '计算器'),
            ('/点击 20 30', 'click', '20 30'),
            ('/点击 abcd1234 20 30 右键 双击', 'click', 'abcd1234 20 30 右键 双击'),
            ('/按键 ctrl+s', 'key', 'ctrl+s'),
            ('/窗口', 'windows', ''),
        )
        for raw, name, argument in cases:
            with self.subTest(raw=raw):
                parsed = control_commands.parse_command(raw)
                self.assertEqual((parsed.name, parsed.argument), (name, argument))
        self.assertEqual(control_commands.parse_command('/补充一个功能').name, 'project')
        self.assertEqual(control_commands.parse_command('/').name, 'help')
        self.assertEqual(control_commands.parse_command('/重启监听器 学科').name, 'reload')
        self.assertEqual(control_commands.parse_command('/项目 重载控制监听器').argument, '控制')

    def test_help_unknown_and_bad_project_are_text_replies(self):
        with tempfile.TemporaryDirectory(dir=ROOT / '_out') as temp:
            directory = Path(temp)
            help_reply = control_commands.execute(
                control_commands.parse_command('/帮助'),
                codex_command=['codex'], directory=directory)
            self.assertIn('Codex 项目控制', help_reply.body)
            with self.assertRaises(control_commands.CommandError):
                control_commands.execute(
                    control_commands.parse_command('/项目'),
                    codex_command=['codex'], directory=directory)

    def test_project_runs_writable_codex_with_images(self):
        with tempfile.TemporaryDirectory(dir=ROOT / '_out') as temp:
            directory = Path(temp)
            image = directory / 'page-0.png'
            Image.new('RGB', (100, 80), 'white').save(image)
            real_popen = subprocess.Popen
            calls = []

            def recording_popen(command, **kwargs):
                calls.append((command, kwargs))
                return real_popen(command, **kwargs)

            with patch.dict(os.environ, {
                    'CONTROL_TEST_SLEEP': '0',
                    'CONTROL_TEST_GRANDCHILD': '0',
                    'CONTROL_TEST_ANSWER': '1',
                    'CONTROL_TEST_RETURNCODE': '0',
                    'CONTROL_TEST_EVENT': ''}), \
                    self._patch_streams(), \
                    patch.object(control_commands.subprocess, 'Popen',
                                 side_effect=recording_popen):
                _, raw = control_commands.run_project(
                    [sys.executable, '-c', PROJECT_HELPER],
                    '增加项目控制功能', [image], directory)
            self.assertIn('完成修改并验证', raw)
            args, kwargs = calls[0]
            self.assertEqual(args[args.index('-C') + 1], str(ROOT))
            self.assertEqual(args[args.index('-s') + 1], 'workspace-write')
            self.assertEqual(args[args.index('-m') + 1], 'kedaya-ai/gpt-6.3-astra')
            self.assertNotIn('shell_tool', args)
            self.assertEqual(args[args.index('-i') + 1], str(image))
            for stream in ('stdin', 'stdout', 'stderr'):
                handle = kwargs[stream]
                self.assertIsNot(handle, subprocess.PIPE)
                self.assertTrue(hasattr(handle, 'fileno'))
            self.assertEqual(Path(kwargs['cwd']), ROOT)
            self.assertEqual(kwargs['env']['PYTHONPATH'], '')
            prompt = self._read_stream(0).decode('utf-8')
            self.assertIn(control_commands.PROJECT_PROMPT, prompt)
            self.assertIn('增加项目控制功能', prompt)

    def test_primary_workspace_is_passed_to_codex(self):
        with (tempfile.TemporaryDirectory(dir=ROOT / '_out') as temp,
              patch.dict(os.environ, ZY_CONTROL_WORKSPACE_DEFAULT=temp),
              patch.object(control_commands.subprocess, 'Popen') as popen):
            directory = Path(temp)
            (directory / 'answer.md').write_text('模拟回执', encoding='utf-8')
            popen.return_value.wait.return_value = 0
            control_commands.run_project(['codex'], '核对文件', [], directory, session='saved')
            args = popen.call_args.args[0]
            self.assertEqual(args[args.index('--add-dir') + 1], str(directory.resolve()))
            self.assertLess(args.index('--add-dir'), args.index('resume'))
            self.assertEqual(args[args.index('-m') + 1], 'kedaya-ai/gpt-6.3-astra')
            with patch.dict(os.environ, ZY_CONTROL_WORKSPACE_DEFAULT=''):
                self.assertIsNone(control_commands.external_workspace())
            for value in ('.', str(directory.anchor), str(Path.home()), os.environ['LOCALAPPDATA']):
                with patch.dict(os.environ, ZY_CONTROL_WORKSPACE_DEFAULT=value), self.assertRaises(ValueError):
                    control_commands.external_workspace()

    def test_codex_error_detail_supports_error_and_turn_failed(self):
        stdout = (b'{"type":"error","message":"first failure"}\n'
                  b'{"type":"turn.failed","error":"second failure"}\n')
        detail = control_commands._codex_error_detail(stdout, b'stderr line')
        self.assertIn('first failure', detail)
        self.assertIn('second failure', detail)
        self.assertIn('stderr line', detail)

    def test_project_wait_applies_a_one_hour_deadline(self):
        with tempfile.TemporaryDirectory(dir=ROOT / '_out') as temp:
            directory = Path(temp)
            (directory / 'answer.md').write_text('标题：控制文件夹项目修改回执\n\n已完成。', encoding='utf-8')
            with self._patch_streams(), \
                    patch.object(control_commands.subprocess, 'Popen') as popen:
                popen.return_value.wait.return_value = 0
                control_commands.run_project(['codex'], '等待项目执行完成', [], directory)
            self.assertEqual(control_commands.PROJECT_TIMEOUT, 3600)
            popen.return_value.wait.assert_called_once_with(
                timeout=control_commands.PROJECT_TIMEOUT)

    def test_project_grandchild_holding_output_does_not_block(self):
        with tempfile.TemporaryDirectory(dir=ROOT / '_out') as temp:
            directory = Path(temp)
            with patch.dict(os.environ, {
                    'CONTROL_TEST_SLEEP': '0',
                    'CONTROL_TEST_GRANDCHILD': '240',
                    'CONTROL_TEST_EVENT': 'sandbox setup exploded',
                    'CONTROL_TEST_EVENT_TYPE': 'turn.failed',
                    'CONTROL_TEST_ANSWER': '0',
                    'CONTROL_TEST_RETURNCODE': '3'}), \
                    self._patch_streams():
                started = time.monotonic()
                with self.assertRaises(ValueError) as raised:
                    control_commands.run_project(
                        [sys.executable, '-c', PROJECT_HELPER],
                        '孙进程继承输出句柄测试', [], directory)
                elapsed = time.monotonic() - started
            message = str(raised.exception)
            self.assertIn('退出码 3', message)
            self.assertIn('sandbox setup exploded', message)
            self.assertLess(elapsed, 120.0)
            output = self._read_stream(1).decode('utf-8', 'replace')
            pid = None
            for line in output.splitlines():
                try:
                    event = json.loads(line)
                except (ValueError, UnicodeError):
                    continue
                if event.get('type') == 'test.grandchild':
                    pid = event.get('pid')
            self.assertIsNotNone(pid)
            subprocess.run(
                ['taskkill', '/PID', str(pid), '/F'],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def test_screenshot_frame_is_a_full_receipt_page(self):
        with tempfile.TemporaryDirectory(dir=ROOT / '_out') as temp:
            output = Path(temp) / 'screen.png'
            capture = control_commands.desktop_control.Capture(
                Image.new('RGB', (800, 600), '#336699'), '测试窗口', 800, 600)
            with patch.object(control_commands, '_font', return_value=ImageFont.load_default()):
                result = control_commands.frame_screenshot(
                    capture, output, now=datetime.datetime(2026, 12, 3, 12, 0, 0))
            self.assertEqual(result, output)
            with Image.open(output) as image:
                self.assertEqual(image.size, (1920, 1080))

    def test_click_key_and_windows_commands_dispatch(self):
        click = Mock(return_value='已点击')
        with patch.object(control_commands.desktop_control, 'click', click):
            reply = control_commands.execute(
                control_commands.parse_command('/点击 abcd1234 10 20 右键 双击'),
                codex_command=['codex'], directory=ROOT / '_out')
        click.assert_called_once_with(
            10, 20, button='右键', double=True, target='abcd1234')
        self.assertEqual(reply.body, '已点击')

        press = Mock(return_value='已发送按键 ctrl+s。')
        with patch.object(control_commands.desktop_control, 'press_keys', press):
            reply = control_commands.execute(
                control_commands.parse_command('/按键 ctrl+s'),
                codex_command=['codex'], directory=ROOT / '_out')
        press.assert_called_once_with('ctrl+s')
        self.assertEqual(reply.title, '按键回执')

        windows = [control_commands.desktop_control.WindowInfo(123, '示例 | 窗口', 0, 0, 800, 600)]
        with patch.object(control_commands.desktop_control, 'list_windows',
                          return_value=windows):
            reply = control_commands.execute(
                control_commands.parse_command('/窗口'),
                codex_command=['codex'], directory=ROOT / '_out')
        self.assertIn('0000007b', reply.body)
        self.assertIn(r'示例 \| 窗口', reply.body)


if __name__ == '__main__':
    unittest.main()
