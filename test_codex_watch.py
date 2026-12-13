"""控制文件夹纯问答监听器的离线回归。"""
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from PIL import Image

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / 'app'))
import remote_profile as RP
import codex_watch as watch
import control_commands
import zy_upload


class CodexWatchTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        watch.init_database(self.db)
        out = ROOT / '_out'
        out.mkdir(exist_ok=True)
        self.out = Path(self.enterContext(tempfile.TemporaryDirectory(dir=out)))
        self.enterContext(patch.object(watch, 'OUTPUT', self.out))
        self.client = Mock(api_base='example', user_name='A')
        self.tasks = []
        self.client.folder_notes.side_effect = lambda folder: list(self.tasks)
        self.pages = self.enterContext(patch.object(
            watch.control, 'page_images', return_value=[Path('page-0.png')]))
        sender = Mock()
        self.send = sender.send_block
        self.enterContext(patch.dict(sys.modules, send_text=sender))
        self.answer_text = '## 完整解答\n这是分步骤的正文。'
        self.events = b''
        self.run = self.enterContext(patch.object(
            watch.subprocess, 'run', side_effect=self.finish))

    def finish(self, args, **kwargs):
        Path(args[args.index('-o') + 1]).write_text(self.answer_text, encoding='utf-8')
        return Mock(returncode=0, stdout=self.events, stderr=b'')

    def add(self, note_id, title, updated='2026-01-01', kind=12, **extra):
        self.tasks.append(dict(type=kind, fileName=title, fileId=note_id,
                               updateTime=updated, **extra))

    def poll(self):
        watch.poll_control(self.client, self.db, 'control-folder', ['codex'])

    def prompt(self, call):
        return call.kwargs['input'].decode()

    def test_every_non_command_note_is_a_question(self):
        self.add('old', '存量题')
        self.poll()
        self.assertEqual(self.run.call_count, 0)
        self.add('q', '英语定语从句 that 和 which 的区别是什么', updated='2026-01-03')
        self.add('reply', '【电脑】Codex回复-旧回执', updated='2026-01-09')
        self.add('folder', '控制', updated='2026-01-09', kind=0)
        self.add('deleted', '已删除题', updated='2026-01-09', wasDeleted=True)
        self.poll()
        self.assertEqual(self.run.call_count, 1)
        for call in self.run.call_args_list:
            prompt = self.prompt(call)
            self.assertEqual(call.args[0][call.args[0].index('-m') + 1], 'kedaya-ai/gpt-6.3-astra')
            self.assertEqual(call.kwargs['timeout'], watch.control.QA_TOTAL_TIMEOUT)
            self.assertIn(watch.control.QUESTION_PROMPT, prompt)
            self.assertIn(watch.control.RENDER_GUIDE, prompt)
        self.assertEqual(self.send.call_count, 1)
        for call in self.send.call_args_list:
            self.assertEqual(call.kwargs['parent'], 'control-folder')
            self.assertTrue(call.kwargs['name'].startswith('【电脑】Codex回复-'))
            self.assertNotIn('无法识别', call.args[0])

    @patch.object(watch.control, 'QA_FALLBACK_MODEL', 'alternate-model')
    def test_control_question_falls_back_when_default_model_is_silent(self):
        import subprocess
        self.poll()
        self.add('slow', '很慢的题', updated='2026-01-03')
        outcomes = [subprocess.TimeoutExpired('codex', 600), None]

        def run(args, **kwargs):
            outcome = outcomes.pop(0) if outcomes else None
            if outcome:
                raise outcome
            return self.finish(args, **kwargs)

        self.run.side_effect = run
        self.poll()
        models = [call.args[0][call.args[0].index('-m') + 1] for call in self.run.call_args_list]
        self.assertEqual(models, [watch.control.CONTROL_MODEL, watch.control.QA_FALLBACK_MODEL])
        self.assertEqual(self.send.call_count, 1)
        self.assertEqual(watch.control.QA_MODEL, 'kedaya-ai/claude-sonnet-5-5')
        self.add('next', '下一题', updated='2026-01-04')
        self.poll()
        args = self.run.call_args.args[0]
        self.assertEqual(args[args.index('-m') + 1], 'kedaya-ai/gpt-6.3-astra')

    def test_help_commands_do_not_call_codex(self):
        self.add('old', '存量题')
        self.poll()
        self.add('help', '/' + '帮助')
        self.add('short-help', '/')
        self.poll()
        self.assertFalse(self.run.called)
        self.assertEqual(self.send.call_count, 2)
        self.assertIn('Codex 项目控制', self.send.call_args_list[0].args[0])
        self.assertIn('Codex 项目控制', self.send.call_args_list[1].args[0])

    def test_misdirected_essay_does_not_start_project(self):
        self.poll()
        self.add('essay', '／作文：读后续写')
        self.poll()
        self.poll()
        self.pages.assert_not_called()
        self.run.assert_not_called()
        self.send.assert_called_once()
        self.assertIn('学科 → 语文', self.send.call_args.args[0])
        self.assertIn('学科 → 英语', self.send.call_args.args[0])

    def test_digitize_reads_all_pages_and_redelivers_read_only_receipt(self):
        self.poll()
        self.add('notes', '/笔记电子化')
        self.pages.side_effect = watch.control.PagesPending('等待第二页')
        self.poll()
        self.run.assert_not_called()
        self.assertEqual(self.send.call_count, 1)
        self.assertIn('所有页面都已保存并同步', self.send.call_args.args[0])
        self.assertTrue(self.send.call_args.kwargs['name'].startswith('【电脑】笔记电子化请求已收到-'))
        self.assertEqual(self.send.call_args.kwargs['parent'], 'control-folder')
        self.pages.side_effect = None
        self.pages.return_value = [Path('one.png'), Path('two.png')]
        title = '牛顿运动定律课堂笔记'
        body = '## 受力分析\n\n```figure\narrow 0 0 2 0 | F\n```'
        self.answer_text = f'标题：{title}\n\n{body}'
        self.send.side_effect = [OSError(), {}]
        self.poll()
        self.poll()
        self.run.assert_called_once()
        args = self.run.call_args.args[0]
        self.assertEqual(args[args.index('-s') + 1], 'read-only')
        self.assertEqual(args[-6:], ['-i', 'one.png', '-i', 'two.png', '--', '-'])
        self.assertIn(watch.control.DIGITIZE_PROMPT, self.prompt(self.run.call_args))
        self.assertNotIn(watch.control.QUESTION_PROMPT, self.prompt(self.run.call_args))
        self.assertTrue(self.pages.call_args.kwargs['require_all'])
        self.assertEqual(*self.send.call_args_list[1:])
        self.assertEqual(self.send.call_args.args, (body,))
        self.assertEqual(self.send.call_args.kwargs['name'], '【电脑】Codex回复-' + title)

    def test_search_waits_for_all_pages_then_redelivers_sources(self):
        self.poll()
        self.add('lookup', '／搜索 查出处')
        self.pages.side_effect = watch.control.PagesPending('等待第二页')
        self.poll()
        self.run.assert_not_called()
        self.pages.side_effect = None
        self.pages.return_value = [Path('one.png'), Path('two.png')]
        self.events = b'{"type":"item.completed","item":{"type":"web_search"}}'
        title = '互联网保留域名标准出处'
        body = '来源：RFC Editor https://www.rfc-editor.org/rfc/rfc2606'
        self.answer_text = f'\r\n\r\n标题：{title}\n\n{body}'
        self.send.side_effect = [OSError(), {}]
        self.poll()
        self.poll()
        self.run.assert_called_once()
        args = self.run.call_args.args[0]
        self.assertLess(args.index('--search'), args.index('exec'))
        self.assertEqual(args[args.index('-s') + 1], 'read-only')
        self.assertEqual(args[-6:], ['-i', 'one.png', '-i', 'two.png', '--', '-'])
        self.assertTrue(self.pages.call_args.kwargs['require_all'])
        self.assertIn('标题附注：查出处', self.prompt(self.run.call_args))
        self.assertEqual(*self.send.call_args_list)
        self.assertEqual(self.send.call_args.args, (body,))
        self.assertEqual(self.send.call_args.kwargs['name'], '【电脑】Codex回复-' + title)
        self.assertEqual(self.send.call_args.kwargs['parent'], 'control-folder')

    def test_search_requires_completed_web_lookup(self):
        self.poll()
        self.add('lookup', '/搜索')
        self.events = b'{"type":"item.started","item":{"type":"web_search"}}'
        self.answer_text = '标题：互联网保留域名标准出处\n\n未检索的正文'
        for _ in range(watch.control.MAX_ATTEMPTS):
            self.poll()
        self.send.assert_called_once()
        self.assertIn('未确认实时联网搜索', self.send.call_args.args[0])
        self.assertNotIn('未检索的正文', self.send.call_args.args[0])

    def test_search_on_unreadable_page_asks_for_new_note(self):
        self.poll()
        self.add('blank', '/搜索')
        self.answer_text = control_commands.SEARCH_NO_QUERY
        self.poll()
        self.send.assert_called_once()
        self.assertEqual(self.send.call_args.args, (control_commands.SEARCH_NO_QUERY,))

    def test_app_launch_is_not_replayed_on_receipt_retry(self):
        self.poll()
        self.add('app', '/项目 打开程序 记事本')
        self.send.side_effect = [OSError(), {}]
        with patch.object(control_commands.subprocess, 'Popen', return_value=Mock(pid=123)) as launch:
            self.poll()
            self.poll()
        launch.assert_called_once()
        self.assertEqual(launch.call_args.args[0], [str(Path(control_commands.os.environ['SystemRoot']) / 'System32/notepad.exe')])
        self.assertIn('123', self.send.call_args.args[0])
        self.assertEqual(*self.send.call_args_list)
        self.pages.assert_not_called()

    def test_materials_from_control_reads_back_all_folders(self):
        from subject_folders import SUBJECTS
        self.poll()
        self.add('dirs', '/项目 建立六科资料目录')
        tree = {'0': [], 'materials': [], 'control-folder': self.tasks}
        self.client.folder_notes.side_effect = lambda fid: list(tree[fid])

        def create(client, name, parent):
            fid = 'materials' if parent == '0' else name
            tree[parent].append(dict(type=0, fileId=fid, fileName=name))
            return fid

        with patch.object(zy_upload, 'create_folder', side_effect=create) as make:
            self.poll()
        self.assertEqual(make.call_count, 7)
        for subject in SUBJECTS:
            self.assertIn(subject, self.send.call_args.args[0])
        self.assertEqual(self.client.folder_notes.call_args.args, ('materials',))
        self.run.assert_not_called()

    def test_archive_preserves_content_and_requires_readback(self):
        import subject_folders
        note = dict(type='12', fileId='n1', fileName='讲义 一', fileUrl='existing-url', parentId='source')
        self.client.get_all_notes.return_value = [note]
        tree = {'0': [dict(type=0, fileId='materials', fileName='资料')],
                'materials': [dict(type=0, fileId='math', fileName='数学')], 'math': []}
        self.client.folder_notes.side_effect = tree.__getitem__
        self.client.enc.side_effect = lambda value: value
        with patch.object(zy_upload, '_post_raw', return_value=(200, '{"code":0}')) as post:
            with self.assertRaisesRegex(ValueError, '不匹配'):
                subject_folders.archive_note(self.client, '数学', 'n1', '别的标题')
            post.assert_not_called()
            with self.assertRaisesRegex(ValueError, '未能在目标目录核对'):
                subject_folders.archive_note(self.client, '数学', 'n1', '讲义 一')
            self.assertEqual(json.loads(post.call_args.args[2]), dict(note, parentId='math'))
            note['parentId'] = 'math'
            tree['math'].append(note)
            self.assertEqual(subject_folders.archive_note(self.client, '数学', 'n1', '讲义 一'), 'math')
            post.assert_called_once()

    def test_direct_result_skips_subject_acceptance(self):
        self.poll()
        self.add('p', '/项目 写入文件')
        raw = '标题：文件写入操作核对回执\n\n已读回文件。\n验收：无需学科题'
        with (patch.object(control_commands, 'run_project', return_value=('session', raw)),
              patch.object(control_commands.desktop_control, 'capture_screen', side_effect=OSError()),
              patch.object(watch.project_acceptance, 'advance') as advance):
            self.poll()
        advance.assert_not_called()
        self.assertIn('已读回文件', self.send.call_args.args[0])

    def test_digitize_ack_retries_before_processing(self):
        self.poll()
        self.add('notes', '/笔记电子化')
        self.answer_text = '标题：牛顿运动定律课堂笔记\n\n整理稿正文。'
        self.send.side_effect = [OSError(), {}, {}]

        self.poll()
        self.run.assert_not_called()
        self.assertEqual(self.send.call_count, 1)

        self.poll()
        self.run.assert_called_once()
        self.assertEqual(self.send.call_count, 3)
        self.assertEqual(self.send.call_args_list[0].kwargs['delivery_id'],
                         self.send.call_args_list[1].kwargs['delivery_id'])
        self.assertNotEqual(self.send.call_args_list[1].kwargs['delivery_id'],
                            self.send.call_args_list[2].kwargs['delivery_id'])
        self.assertEqual(self.send.call_args.kwargs['name'], '【电脑】Codex回复-牛顿运动定律课堂笔记')

    def test_reload_subject_after_ack_and_report_new_instance_once(self):
        reload = watch.listener_reload
        old = reload.register(self.db, 'subject')
        self.poll()
        self.add('restart', '/项目 重启学科监听器')
        self.send.side_effect = [OSError(), {}, {}]
        with patch.object(reload, 'guard_running', return_value=True):
            self.poll()
            self.assertFalse(reload.should_exit(self.db, 'subject', old, self.out))
            self.poll()
            self.assertTrue(reload.should_exit(self.db, 'subject', old, self.out))
            new = reload.register(self.db, 'subject')
            self.assertFalse(reload.should_exit(self.db, 'subject', new, self.out))
            self.poll()
            self.poll()
        self.pages.assert_not_called()
        self.run.assert_not_called()
        self.assertEqual(self.send.call_count, 3)
        self.assertEqual(self.send.call_args_list[0], self.send.call_args_list[1])
        self.assertEqual(self.send.call_args.kwargs['title'], '监听器已完成重启')

    def test_locked_sandbox_does_not_launch_project(self):
        self.poll()
        self.add('blocked', '/项目 整理说明')
        with (patch.object(control_commands, 'sandbox_locked', return_value=True),
              patch.object(control_commands.subprocess, 'Popen') as start):
            self.poll()
            self.poll()
            start.assert_not_called()
        self.assertEqual(self.send.call_args.kwargs['title'], '项目沙箱账户已锁定')

    def test_project_receipt_and_followup(self):
        self.add('old', '存量题')
        self.poll()
        plan = dict(subject='数学', question='求 1+1。', expected='答案为 2。')
        raw = ('标题：控制文件夹项目修改回执\n\n已完成修改并验证。\n验收：'
               + json.dumps(plan, ensure_ascii=False))
        self.add('project', '/' + '项目 增加控制命令')
        capture = control_commands.desktop_control.Capture(Image.new('RGB', (32, 18)), '模拟屏幕', 32, 18)
        with (patch.object(control_commands, 'run_project', return_value=('thread1', raw)) as runner,
              patch.object(control_commands.desktop_control, 'capture_screen', return_value=capture) as shot,
              patch.object(watch.project_acceptance, 'advance', side_effect=[None, '通过，结果为 2。', None])):
            self.poll()
            self.send.assert_called_once()
            self.assertTrue(self.send.call_args.kwargs['name'].startswith('【电脑】已收到项目指令-增加控制命令'))
            ack_id = self.send.call_args.kwargs['delivery_id']
            self.send.reset_mock()
            self.assertEqual(runner.call_args.args[2], [Path('page-0.png')])
            self.send.side_effect = [OSError(), {}]
            self.poll()
            self.poll()
            runner.assert_called_once()
            shot.assert_called_once()
            self.assertEqual(*self.send.call_args_list)
            self.assertNotEqual(ack_id, self.send.call_args.kwargs['delivery_id'])
            self.assertIn('通过，结果为 2', self.send.call_args.args[0])
            self.assertTrue(Path(self.send.call_args.kwargs['appendix']).is_file())
            self.send.side_effect = None
            self.add('next', '/接着上一次改')
            self.poll()
            self.assertEqual(runner.call_args.kwargs['session'], 'thread1')
            self.assertIn('通过，结果为 2', runner.call_args.kwargs['history'])
            self.assertEqual(watch.project_context(self.db, ('example', 'B', RP.PROFILE, 'control-folder')), (None, ''))

    def test_ack_before_execution_and_deduplicated_while_waiting(self):
        self.add('baseline', '/项目 旧笔记')
        self.poll()
        self.send.assert_not_called()
        self.add('new', '／项目 新要求')
        self.send.side_effect = [OSError(), {}]
        with patch.object(watch, 'answer_command', return_value=False) as execute:
            self.poll()
            execute.assert_not_called()
            self.poll()
            execute.assert_called_once()
            self.poll()
            self.assertEqual(*self.send.call_args_list)
            self.assertEqual(self.send.call_args.kwargs['parent'], 'control-folder')

    def test_review_reads_only_matching_subject_receipt(self):
        key = ('example', 'A', RP.PROFILE, 'control-folder')
        identity = (*key, 'project')
        plan = dict(subject='数学', question='求 1+1。', expected='2')
        name = '【测试】项目验收-' + watch.digest(identity)[:16]
        self.db.execute('INSERT INTO project_jobs(api,user,profile,folder,id) VALUES (?,?,?,?,?)', identity)
        self.send.return_value = dict(fileId='q1', fileName=name)
        advance = watch.project_acceptance.advance
        tail = (['codex'], self.out, watch.digest, watch.NOTE)
        with (patch.object(watch.project_acceptance, 'subject_folder', return_value='math'),
              patch.object(watch.project_acceptance, 'subject_ready', return_value=True),
              patch.object(zy_upload, 'get_user_id', return_value='offline'),
              patch.object(watch.project_acceptance, 'check_pages', return_value='通过，2。') as check):
            self.assertIsNone(advance(self.client, self.db, key, 'project', plan, None, None, *tail))
            self.assertEqual(self.send.call_args.kwargs['parent'], 'math')
            self.assertTrue(self.send.call_args.kwargs['subject_test'])
            self.add('q1', name)
            self.add('other', '【电脑】Codex回复-相似题目')
            self.assertIsNone(advance(self.client, self.db, key, 'project', plan, 'math', 'q1', *tail))
            check.assert_not_called()
            reply_id = zy_upload.delivery_file_id(zy_upload.delivery_digest('offline', 'subject-' + watch.digest((*key[:3], 'math', 'q1'))))
            for reply_name in ('【电脑】两数相加', '【电脑】Codex回复-两数相加'):
                with self.subTest(reply_name=reply_name):
                    self.add(reply_id, reply_name)
                    report = advance(self.client, self.db, key, 'project', plan, 'math', 'q1', *tail)
                    self.assertIn('通过，2。', report)
                    self.assertEqual(self.pages.call_args.args[1], reply_id)
                    self.assertEqual(check.call_args.args[-1], reply_name)
                    self.tasks.pop()

    def test_screenshot_command_uploads_image_receipt(self):
        self.add('old', '存量题')
        self.poll()
        capture = control_commands.desktop_control.Capture(
            Image.new('RGB', (320, 180), 'white'), '测试窗口', 320, 180)
        uploader = Mock(return_value={'fileId': 'shot'})
        with (patch.object(control_commands.desktop_control, 'capture_screen',
                           return_value=capture),
              patch.object(zy_upload, 'upload_note_page', uploader)):
            self.add('screen', '/' + '截屏')
            self.poll()
        self.assertFalse(self.run.called)
        uploader.assert_called_once()
        self.assertTrue(uploader.call_args.args[2].startswith('【电脑】Codex截屏-'))
        image_arg = uploader.call_args.args[1]
        self.assertTrue(Path(image_arg).is_file())
        with Image.open(image_arg) as image:
            self.assertEqual(image.size, (1920, 1080))
        self.assertFalse(self.send.called)
        self.assertEqual(self.db.execute('SELECT count(*) FROM replies').fetchone(), (0,))

    def test_click_command_sends_text_receipt(self):
        self.add('old', '存量题')
        self.poll()
        with patch.object(control_commands.desktop_control, 'click',
                          return_value='已在屏幕坐标 (20, 30) 执行单击。') as click:
            self.add('click', '/' + '点击 20 30')
            self.poll()
        self.assertFalse(self.run.called)
        click.assert_called_once_with(20, 30, button='left', double=False, target='')
        self.assertEqual(self.send.call_args.kwargs['title'], '点击回执')
        self.assertIn('(20, 30)', self.send.call_args.args[0])

    def test_first_poll_baselines_then_answers_in_update_order(self):
        self.add('old', '存量', updated='2025-12-31')
        self.poll()
        self.run.assert_not_called()
        self.assertEqual(self.db.execute('SELECT id FROM seen').fetchall(), [('old',)])
        self.assertEqual(self.db.execute('SELECT count(*) FROM watched_qa').fetchone(), (1,))
        self.add('b', '第二题', updated='2026-01-02')
        self.add('a', '第一题', updated='2026-01-01')
        self.poll()
        self.assertEqual(self.run.call_count, 2)
        prompts = [self.prompt(call) for call in self.run.call_args_list]
        self.assertIn('题目标题：第一题', prompts[0])
        self.assertIn('题目标题：第二题', prompts[1])
        for call in self.run.call_args_list:
            self.assertNotIn('resume', call.args[0])
        self.poll()
        self.assertEqual(self.run.call_count, 2)

    def test_existing_reply_table_gains_image_column(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.execute('''CREATE TABLE replies(
            api TEXT, user TEXT, profile TEXT, folder TEXT, id TEXT,
            title TEXT, body TEXT, PRIMARY KEY(api,user,profile,folder,id))''')
        watch.init_database(db)
        columns = {row[1] for row in db.execute('PRAGMA table_info(replies)')}
        self.assertIn('image', columns)

    def test_self_title_and_fallback(self):
        self.add('old', '存量')
        self.poll()
        self.answer_text = '标题：定语从句关系词选择辨析\n\n## 解答\n先看先行词。'
        self.add('named', '原题-英语定语从句')
        self.poll()
        self.assertEqual(self.send.call_args.kwargs['title'], '定语从句关系词选择辨析')
        self.assertEqual(self.send.call_args.kwargs['name'],
                         '【电脑】Codex回复-定语从句关系词选择辨析')
        self.assertEqual(self.send.call_args.args[0], '## 解答\n先看先行词。')
        invalid = ('', '标题：' + '题' * 25,
                   '标题：函数 $x^2$ 的定义域分析',
                   '标题：**蒹葭意象换角度分析**')
        for index, header in enumerate(invalid):
            with self.subTest(header=header):
                original = f'原题{index}'
                self.answer_text = (header + '\n\n' if header else '') + '## 解答\n正文。'
                self.add(str(index), original)
                self.poll()
                self.assertEqual(self.send.call_args.kwargs['title'], original)
                self.assertEqual(self.send.call_args.kwargs['name'],
                                 '【电脑】Codex回复-' + original)
                self.assertEqual(self.send.call_args.args[0], '## 解答\n正文。')

    def test_redelivery_keeps_same_id_and_never_reasks(self):
        self.add('old', '存量')
        self.poll()
        self.answer_text = '标题：定语从句关系词选择辨析\n\n## 解答\n完整正文。'
        self.add('first', '英语定语从句')
        self.send.side_effect = [OSError(), {}]
        self.poll()
        self.assertEqual(self.run.call_count, 1)
        self.assertEqual(self.db.execute('SELECT id FROM replies').fetchall(), [('first',)])
        first_delivery = self.send.call_args.kwargs['delivery_id']
        self.poll()
        self.assertEqual(self.run.call_count, 1)
        self.assertEqual(self.db.execute('SELECT count(*) FROM replies').fetchone(), (0,))
        self.assertEqual(self.send.call_count, 2)
        self.assertEqual(*self.send.call_args_list)
        self.assertEqual(self.send.call_args.kwargs['delivery_id'], first_delivery)
        key = ('example', 'A', RP.PROFILE, 'control-folder')
        self.assertEqual(first_delivery,
                         'control-' + watch.digest((*key, 'first')))

    def test_receipt_uses_codex_label_and_control_folder(self):
        self.add('old', '存量')
        self.poll()
        self.answer_text = '标题：定语从句关系词选择辨析\n\n## 解答\n完整正文。'
        self.add('first', '英语定语从句')
        self.poll()
        self.assertIs(self.send.call_args.kwargs['client'], self.client)
        self.assertEqual(self.send.call_args.kwargs['parent'], 'control-folder')
        self.assertEqual(self.send.call_args.kwargs['model_label'], 'Codex')
        self.assertEqual(self.send.call_args.kwargs['title'],
                         '定语从句关系词选择辨析')

    def test_three_attempts_then_stop_and_audit(self):
        self.add('old', '存量')
        self.poll()
        self.run.side_effect = OSError()
        self.add('bad', '故障题')
        self.poll()
        self.poll()
        self.assertEqual(self.db.execute('SELECT id,count FROM attempts').fetchall(), [('bad', 2)])
        self.poll()
        self.assertEqual(self.db.execute('SELECT id,count FROM attempts').fetchall(), [('bad', 3)])
        self.assertEqual(self.run.call_count, 3)
        self.assertEqual(self.send.call_count, 1)
        self.assertIn('3/3', self.send.call_args.args[0])
        self.assertIn('已停止重试', self.send.call_args.args[0])
        self.assertTrue((self.out / 'answers' / 'bad.err').is_file())
        key = ('example', 'A', RP.PROFILE, 'control-folder')
        self.assertEqual((self.out / 'answers' / 'bad.md').exists(), False)
        self.assertEqual(self.db.execute('SELECT id FROM seen').fetchall(),
                         [('old',), ('bad',)])
        self.assertEqual(watch.audit_path(key, 'bad', '.err').name, 'bad.err')


if __name__ == '__main__':
    unittest.main()
