"""离线验证六科目录、持久会话、顺序与补发。"""
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
import uuid

ROOT = Path(__file__).resolve().parent
sys.path[:0] = [str(ROOT / 'app'), str(ROOT / 'scripts')]
import remote_profile as RP
import subject_folders
import subject_watch as watch


class SubjectTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        watch.init_database(self.db)
        out = ROOT / '_out'
        out.mkdir(exist_ok=True)
        self.out = Path(self.enterContext(tempfile.TemporaryDirectory(dir=out)))
        self.enterContext(patch.object(watch, 'OUTPUT', self.out))
        self.enterContext(patch.object(watch, 'cli_home', return_value=self.out))
        (self.out / 'config.toml').write_text('model_provider="magpie"\n', encoding='utf-8')
        self.client = Mock(api_base='example', user_name='A')
        self.tasks = {}
        self.client.folder_notes.side_effect = lambda folder: self.tasks.get(folder, [])
        self.original_page_images = watch.control.page_images
        self.pages = self.enterContext(patch.object(watch.control, 'page_images',
            return_value=[Path('first.png'), Path('second.png')]))
        sender = Mock()
        self.send = sender.send_block
        self.enterContext(patch.dict(sys.modules, send_text=sender))
        self.run = self.enterContext(patch.object(watch.subprocess, 'run', side_effect=self.finish))

    def finish(self, args, **kwargs):
        thread = args[-2] if 'resume' in args else str(uuid.uuid4())
        body = getattr(self, 'answer_text', '这是私有的前题解法-' + thread)
        Path(args[args.index('-o')+1]).write_text(body, encoding='utf-8')
        return Mock(returncode=0, stdout=json.dumps(dict(type='thread.started', thread_id=thread)).encode(), stderr=b'')

    def add(self, folder, fid, title, updated='2026-01-01'):
        self.tasks.setdefault(folder, []).append(dict(type=12, fileName=title, fileId=fid, updateTime=updated))

    def poll(self, folder='language'):
        watch.poll_subject(self.client, self.db, '语文' if folder == 'language' else '数学', folder, ['codex'])

    def test_reuse_direct_children_and_refuse_ambiguous_names(self):
        def create(_, name, parent):
            fid = str(uuid.uuid4())
            self.tasks.setdefault(parent, []).append(dict(type=0, fileName=name, fileId=fid))
            return fid
        with patch.object(subject_folders.zy_upload, 'create_folder', side_effect=create) as mock:
            first = subject_folders.provision(self.client, self.db)
            self.assertEqual(subject_folders.provision(self.client, self.db), first)
            self.assertEqual(mock.call_count, 9)
            self.assertEqual(len(first['subjects']), 6)
            self.assertNotIn(first['control'], self.tasks)
            self.assertEqual(json.loads(self.db.execute('SELECT tree FROM subject_folders').fetchone()[0]), first)
            self.tasks['0'].append(dict(type=0, fileName='Codex学科问答', fileId='another'))
            with self.assertRaises(ValueError):
                subject_folders.provision(self.client, self.db)

    def test_materials_are_siblings_of_qa_and_reusable(self):
        self.tasks['0'] = [dict(type=0, fileName='Codex学科问答', fileId='qa')]

        def create(client, name, parent):
            fid = str(uuid.uuid4())
            self.tasks.setdefault(parent, []).append(dict(type=0, fileName=name, fileId=fid))
            return fid

        with patch.object(subject_folders.zy_upload, 'create_folder', side_effect=create) as writer:
            folders = subject_folders.provision_materials(self.client)
            self.assertEqual(subject_folders.provision_materials(self.client), folders)
            self.assertEqual(writer.call_count, 7)
            qa, materials = self.tasks['0']
            self.assertEqual(materials['fileName'], '资料')
            self.assertEqual({row['fileName'] for row in self.tasks[materials['fileId']]}, set(subject_folders.SUBJECTS))
            self.assertNotIn(qa['fileId'], self.tasks)
            self.tasks['0'].append(dict(type=12, fileName='资料', fileId='note'))
            with self.assertRaises(ValueError):
                subject_folders.provision_materials(self.client)
            self.assertEqual(writer.call_count, 7)

    def test_baseline_order_and_explicit_resume_images(self):
        self.add('language', 'old', '存量')
        self.poll()
        self.add('language', 'b', '追问', '2026-01-02')
        self.add('language', 'a', '首题')
        self.add('language', 'r', '【电脑】回执')
        self.poll()
        self.poll()
        self.assertEqual(self.run.call_count, 2)
        first, second = self.run.call_args_list
        self.assertNotIn('resume', first.args[0])
        self.assertIn('resume', second.args[0])
        self.assertEqual(second.args[0][-7:], ['-i','first.png','-i','second.png','--',
            self.db.execute('SELECT session FROM subject_sessions').fetchone()[0], '-'])
        for call, title in [(first, '首题'), (second, '追问')]:
            self.assertEqual(call.args[0][call.args[0].index('-m') + 1], watch.control.QA_MODEL)
            prompt = call.kwargs['input'].decode()
            for phrase in (watch.control.QUESTION_PROMPT, watch.control.RENDER_GUIDE, '语文学科', '上一题', title):
                self.assertIn(phrase, prompt)
            self.assertNotIn('私有的前题解法', prompt)
            self.assertEqual(call.kwargs['env']['PYTHONPATH'], '')
        self.assertEqual([call.kwargs['parent'] for call in self.send.call_args_list], ['language'] * 2)
        self.assertEqual(self.send.call_args.kwargs['name'], '【习题】追问')

    def test_next_day_starts_once_with_only_last_eight_subject_summaries(self):
        self.poll()
        self.poll('math')
        with patch.object(watch, 'session_day', return_value='2026-12-09'):
            self.add('math', 'other', '另一科的题')
            self.poll('math')
            for i in range(10):
                self.add('language', str(i), f'昨日题目{i}')
            self.poll()
        with patch.object(watch, 'session_day', return_value='2026-12-10'):
            self.add('language', 'today', '跨日追问')
            self.poll()
            call = self.run.call_args
            self.assertNotIn('resume', call.args[0])
            prompt = call.kwargs['input'].decode()
            for i in range(10):
                self.assertEqual(f'昨日题目{i}' in prompt, i >= 2)
            self.assertNotIn('另一科的题', prompt)
            thread, day = self.db.execute("SELECT session,session_day FROM subject_sessions WHERE folder='language'").fetchone()
            self.assertEqual(day, '2026-12-10')
            self.add('language', 'again', '当天继续')
            self.poll()
            self.assertEqual(self.run.call_args.args[0][-2], thread)
            self.assertNotIn('昨日题目', self.run.call_args.kwargs['input'].decode())

    def test_review_upload_links_original_and_ignores_generated_receipts(self):
        self.poll('math')
        self.add('math', 'question', '函数练习')
        self.answer_text = ('标题：用导数判断函数单调性\n\n解答正文\n'
                            '归档信息：{"类型":"习题","考点":["导数"],"错因":"符号",'
                            '"错误证据":"第1页：求导时负号遗漏，正确结果是负二。"}')
        self.send.side_effect = [{'fileId': 'reply'}, {'fileId': 'pass1'}, {'fileId': 'pass2'}]
        self.poll('math')
        self.assertEqual(self.send.call_args.kwargs['name'], '【错题·符号】用导数判断函数单调性')
        self.assertEqual(self.send.call_args.args[0], '解答正文')
        self.add('math', 'reply', '【错题·符号】用导数判断函数单调性')
        self.answer_text = '标题：复核导数计算中的符号\n\n正确。\n归档信息：{"重做":"通过"}'
        for number in (1, 2):
            self.add('math', 'work' + str(number), '/重做 question')
            self.poll('math')
        self.assertEqual(self.send.call_args.kwargs['name'], '【习题】复核导数计算中的符号')
        self.assertEqual(self.run.call_count, 3)
        self.assertIn('前 2 页是原题', self.run.call_args.kwargs['input'].decode())
        self.assertEqual(self.db.execute('SELECT count(*) FROM archive_notes WHERE gid=?', ('question',)).fetchone()[0], 6)
        self.assertEqual(self.db.execute('SELECT passes,cause FROM archive_groups').fetchone(), (2, ''))

    def test_review_by_short_code_only_grades_requested_question(self):
        self.poll('math')
        self.add('math', 'exam', '数学试卷')
        evidence = '第1页：移项时没有变号，正确结果是负三。'
        items = [{'题号': number, '错因': '符号', '错误证据': evidence, '页码': [1], '考点': ['移项']}
                 for number in ('1', '2')]
        items.append({'题号': '3', '页码': [2]})
        self.answer_text = '标题：解方程时如何移项变号\n\n解答正文\n归档信息：' + json.dumps({'类型': '试卷', '题目': items})
        self.send.side_effect = [{'fileId': 'reply'}, {'fileId': 'other'}, {'fileId': 'pass1'}, {'fileId': 'pass2'}]
        self.poll('math')
        store = watch.archive.Store(self.db, ('example', 'A', RP.PROFILE))
        code = store.note_code('exam')
        self.assertIn(code, self.send.call_args.args[0])
        self.assertEqual(self.send.call_args.kwargs['name'], '【错题·2道】解方程时如何移项变号')
        self.assertFalse(store.questions('exam')['3']['cause'])
        with self.assertRaises(ValueError):
            store.question(store.find('exam'), '4', create=True)
        for turn, number in enumerate(('1', '2', '2')):
            self.answer_text = '标题：核对移项变号的步骤\n\n核对结果\n归档信息：' + json.dumps({'重做': '通过', '题目': [{'题号': number}]})
            self.add('math', 'work' + str(turn), '/重做 ' + code + ' 2')
            self.poll('math')
            self.assertIn('只核验题号 2', self.run.call_args.kwargs['input'].decode())
            self.assertEqual(store.questions('exam')['2']['passes'], turn)
        self.assertEqual(store.questions('exam')['1']['passes'], 0)
        self.assertEqual(store.find('exam')['kind'], '试卷')
        self.assertEqual(store.find('exam')['cause'], '符号')

    def proxy_failure(self, args, **kwargs):
        event = {'type': 'turn.failed', 'error': {'message': '120-second Proxy Read Timeout window'}}
        return Mock(returncode=1, stdout=json.dumps(event).encode(), stderr=b'')

    def finish_long(self, args, **kwargs):
        result = self.finish(args, **kwargs)
        result.stdout += b'\n{"type":"turn.completed","usage":{"input_tokens":80001}}'
        return result

    def test_proxy_retry_rotates_long_session_only_after_success(self):
        self.poll()
        self.poll('math')
        self.add('language', 'foreign', '另一科私有题')
        self.add('math', 'before', '先前数学题')
        self.poll()
        self.run.side_effect = self.finish_long
        self.poll('math')
        old, size = self.db.execute("SELECT session,input_tokens FROM subject_sessions WHERE folder='math'").fetchone()
        self.assertEqual(size, 80001)
        self.add('math', 'next', '继续求解')
        self.run.side_effect = self.proxy_failure
        self.poll('math')
        self.assertEqual(self.run.call_args.args[0][-2], old)
        self.assertEqual(self.db.execute("SELECT session FROM subject_sessions WHERE folder='math'").fetchone(), (old,))
        watch.init_database(self.db)
        self.run.side_effect = self.finish
        self.poll('math')
        args = self.run.call_args.args[0]
        for option in ('stream_max_retries', 'request_max_retries'):
            self.assertIn('model_providers.magpie.' + option + '=1', args)
        self.assertNotIn('resume', args)
        self.assertEqual(args.count('-i'), 2)
        prompt = self.run.call_args.kwargs['input'].decode()
        self.assertIn('先前数学题', prompt)
        self.assertNotIn('另一科私有题', prompt)
        new, = self.db.execute("SELECT session FROM subject_sessions WHERE folder='math'").fetchone()
        self.assertNotEqual(old, new)
        self.add('math', 'again', '再追问')
        self.poll('math')
        self.assertEqual(self.run.call_args.args[0][-2], new)

    def test_double_timeout_stops_and_redelivers_failure_only(self):
        self.poll()
        self.add('language', 'first', '首题')
        self.run.side_effect = self.finish_long
        self.poll()
        original = self.db.execute('SELECT session FROM subject_sessions').fetchone()
        self.add('language', 'next', '第二题')
        self.run.side_effect = self.proxy_failure
        self.poll()
        self.send.side_effect = [OSError(), {}]
        self.poll()
        self.assertNotIn('resume', self.run.call_args.args[0])
        failure = self.send.call_args
        self.assertIn('120 秒 Proxy Read Timeout', failure.args[0])
        self.assertIn('2/2', failure.args[0])
        self.poll()
        self.assertEqual(failure, self.send.call_args)
        self.assertEqual(self.run.call_count, 3)
        self.assertEqual(self.db.execute('SELECT session FROM subject_sessions').fetchone(), original)

    def test_short_context_retries_same_session_and_keeps_cap_for_other_errors(self):
        self.poll()
        self.add('language', 'first', '首题')
        self.poll()
        original, = self.db.execute('SELECT session FROM subject_sessions').fetchone()
        self.db.execute('UPDATE subject_sessions SET input_tokens=80000')
        self.add('language', 'next', '第二题')
        self.run.side_effect = self.proxy_failure
        self.poll()
        self.run.side_effect = OSError()
        self.poll()
        self.assertEqual(self.run.call_args.args[0][-2], original)
        self.assertIn('2/2', self.send.call_args.args[0])

    def test_legacy_usage_lookup_limited_to_matching_session(self):
        thread = str(uuid.uuid4())
        directory = self.out / 'sessions/2026/12/10'
        directory.mkdir(parents=True)
        record = {'type':'token_usage_record', 'payload':{'usage':{'input_tokens':90001}}}
        (directory / f'rollout-day-{thread}.jsonl').write_text(json.dumps(record), encoding='utf-8')
        self.assertEqual(watch.previous_input_tokens(thread), 90001)
        self.assertIsNone(watch.previous_input_tokens(str(uuid.uuid4())))

    def test_legacy_undated_thread_rotates_without_changing_history(self):
        self.poll()
        self.add('language', 'old', '旧版题目')
        self.poll()
        self.db.execute('ALTER TABLE subject_sessions DROP COLUMN session_day')
        watch.init_database(self.db)
        self.add('language', 'new', '升级后追问')
        self.poll()
        self.assertNotIn('resume', self.run.call_args.args[0])
        self.assertIn('旧版题目', self.run.call_args.kwargs['input'].decode())
        self.assertEqual(self.db.execute('SELECT count(*) FROM subject_history').fetchone(), (2,))

    def test_updated_note_is_answered_once_as_a_new_followup(self):
        self.poll()
        self.add('language', 'same-note', '第一版题目', '2026-01-01T10:00:00')
        self.poll()
        first_session, = self.db.execute('SELECT session FROM subject_sessions').fetchone()
        first_delivery = self.send.call_args.kwargs['delivery_id']

        note = self.tasks['language'][0]
        note.update(fileName='补充条件后的题目', updateTime='2026-01-01T10:05:00')
        self.poll()

        self.assertEqual(self.run.call_count, 2)
        self.assertEqual(self.run.call_args.args[0][-2], first_session)
        self.assertIn('补充条件后的题目', self.run.call_args.kwargs['input'].decode())
        self.assertNotEqual(self.send.call_args.kwargs['delivery_id'], first_delivery)
        self.assertEqual(self.db.execute('SELECT count(*) FROM subject_history').fetchone(), (2,))
        self.assertEqual(self.db.execute("SELECT update_time FROM seen WHERE id='same-note'").fetchone(),
                         ('2026-01-01T10:05:00',))
        update_audit = watch.audit_path(('example', 'A', RP.PROFILE, 'language'), '语文',
                                        watch.revision_id(note, is_update=True), '.md')
        self.assertTrue(update_audit.is_file())

        self.poll()
        self.assertEqual(self.run.call_count, 2)

    def test_updated_note_waits_until_earlier_reply_is_delivered(self):
        self.poll()
        self.add('language', 'same-note', '第一版题目', '2026-01-01T10:00:00')
        self.send.side_effect = [OSError(), {}, {}]
        self.poll()
        self.assertEqual(self.db.execute('SELECT id FROM replies').fetchall(), [('same-note',)])

        self.tasks['language'][0].update(fileName='修改后的题目', updateTime='2026-01-01T10:05:00')
        self.poll()
        self.assertEqual(self.run.call_count, 2)
        self.assertEqual(self.db.execute('SELECT id FROM replies').fetchall(), [])
        self.assertEqual(self.run.call_args.kwargs['input'].decode().split('本题标题：')[-1], '修改后的题目')
        self.assertEqual(self.send.call_args_list[1].kwargs['delivery_id'], 'subject-' + watch.digest(
            ('example', 'A', RP.PROFILE, 'language', 'same-note')))

    def test_migrated_seen_notes_keep_their_baseline_then_track_updates(self):
        old_db = sqlite3.connect(':memory:')
        self.addCleanup(old_db.close)
        old_db.execute('''CREATE TABLE seen (api TEXT,user TEXT,profile TEXT,folder TEXT,id TEXT,
                          PRIMARY KEY(api,user,profile,folder,id))''')
        old_db.execute('''CREATE TABLE watched_qa (api TEXT,user TEXT,profile TEXT,folder TEXT,
                          PRIMARY KEY(api,user,profile,folder))''')
        key = ('example', 'A', RP.PROFILE, 'language')
        old_db.execute('INSERT INTO watched_qa VALUES (?,?,?,?)', key)
        old_db.execute('INSERT INTO seen VALUES (?,?,?,?,?)', (*key, 'existing'))
        watch.init_database(old_db)
        self.add('language', 'existing', '原有笔记', '2026-01-01T10:00:00')

        self.db = old_db
        self.poll()
        self.run.assert_not_called()
        self.assertEqual(old_db.execute("SELECT update_time FROM seen WHERE id='existing'").fetchone(),
                         ('2026-01-01T10:00:00',))

        self.tasks['language'][0]['updateTime'] = '2026-01-01T10:05:00'
        self.poll()
        self.run.assert_called_once()

    def test_project_test_is_separate_from_student_followups(self):
        self.poll()
        self.add('language', 'lesson', '第一题')
        self.poll()
        previous, = self.db.execute('SELECT session FROM subject_sessions').fetchone()
        self.add('language', 'test', '【测试】项目验收-0123456789abcdef')
        self.poll()
        self.assertNotIn('resume', self.run.call_args.args[0])
        self.assertNotIn('私有的前题解法', self.run.call_args.kwargs['input'].decode())
        self.assertEqual(self.db.execute('SELECT id FROM subject_history').fetchall(), [('lesson',)])
        self.add('language', 'followup', '继续上一题')
        self.poll()
        self.assertEqual(self.run.call_args.args[0][-2], previous)

    def test_essay_uses_subject_rubric_and_resumes_for_followup(self):
        for subject, title, criteria in (
            ('语文', '/作文', ('60 分', '内容、表达、发展等级', '800 字')),
            ('英语', '\ufeff／\u200b作文：读后续写', ('应用文默认满分 15 分', '读后续写默认满分 25 分',
                                                 '作文题目附注：读后续写', '改句和范文用英文')),
        ):
            with self.subTest(subject=subject):
                def poll():
                    watch.poll_subject(self.client, self.db, subject, subject, ['codex'])

                poll()
                self.add(subject, 'essay-' + subject, title)
                score = '48/60' if subject == '语文' else '20/25'
                body = f'## 分数\n{score}\n\n## 逐段点评\n首段切题。\n\n## 病句修正\n无明显病句。\n\n## 升格范文\n示例。'
                self.answer_text = f'标题：{subject}作文开篇与衔接批改\n\n{body}'
                poll()
                prompt = self.run.call_args.kwargs['input'].decode()
                for text in ('高考作文评分细则', '逐段点评', '病句修正', '升格范文', '暂不评分', *criteria):
                    self.assertIn(text, prompt)
                self.assertNotIn(watch.control.QUESTION_PROMPT, prompt)
                self.assertEqual(self.run.call_args.args[0][-6:], ['-i', 'first.png', '-i', 'second.png', '--', '-'])
                self.assertEqual(self.send.call_args.args[0], body)
                self.assertEqual(self.send.call_args.kwargs['name'], f'【作文】{subject}作文开篇与衔接批改')
                self.assertEqual(self.send.call_args.kwargs['parent'], subject)
                session, = self.db.execute('SELECT session FROM subject_sessions WHERE folder=?', (subject,)).fetchone()
                self.add(subject, 'after-' + subject, '作文开头怎么改')
                poll()
                self.assertEqual(self.run.call_args.args[0][-2], session)
                self.assertIn(watch.control.QUESTION_PROMPT, self.run.call_args.kwargs['input'].decode())

    def test_essay_only_in_language_folders_and_only_as_command(self):
        for subject in subject_folders.SUBJECTS:
            title = '分析/作文 示例' if subject in ('语文', '英语') else '/作文 示例'
            watch.run_turn(['codex'], self.out, [], title, subject, None, '')
            prompt = self.run.call_args.kwargs['input'].decode()
            self.assertIn(watch.control.QUESTION_PROMPT, prompt)
            self.assertNotIn(watch.ESSAY_PROMPT, prompt)

    def test_essay_retries_missing_title_and_empty_section(self):
        self.poll()
        self.add('language', 'essay', '/作文 材料作文')
        body = '## 分数\n48/60\n## 逐段点评\n开头切题\n## 病句修正\n无明显病句\n## 升格范文\n'
        self.answer_text = body + '示例。'
        self.poll()
        self.answer_text = '标题：材料作文立意与表达批改\n\n' + body
        self.poll()
        self.send.assert_not_called()
        self.answer_text += '示例。'
        self.poll()
        self.poll()
        self.assertEqual(self.run.call_count, 3)
        self.send.assert_called_once()
        self.assertEqual(self.send.call_args.args[0], body + '示例。')

    def test_digitize_in_subject_session_then_resume_questions(self):
        self.poll('math')
        self.add('math', 'before', '上一题')
        self.poll('math')
        session, = self.db.execute('SELECT session FROM subject_sessions').fetchone()
        self.add('math', 'notes', '／笔记电子化 函数图像')
        self.answer_text = '标题：函数图像课堂笔记整理\n\n## 图像与端点\n\n补充讲解。'
        self.poll('math')
        args = self.run.call_args.args[0]
        self.assertEqual(args[-7:], ['-i', 'first.png', '-i', 'second.png', '--', session, '-'])
        prompt = self.run.call_args.kwargs['input'].decode()
        for text in (watch.control.DIGITIZE_PROMPT, watch.control.RENDER_GUIDE, '当前科目：数学', '笔记主题附注：函数图像'):
            self.assertIn(text, prompt)
        self.assertNotIn(watch.control.QUESTION_PROMPT, prompt)
        self.assertEqual(self.send.call_args.kwargs['name'], '【知识笔记】函数图像课堂笔记整理')
        self.add('math', 'after', '解释笔记里的开端点')
        self.poll('math')
        self.assertEqual(self.run.call_args.args[0][-2], session)
        self.assertIn(watch.control.QUESTION_PROMPT, self.run.call_args.kwargs['input'].decode())

    def test_digitize_ack_while_an_earlier_math_note_waits_for_pages(self):
        self.add('math', 'baseline', '/笔记电子化')
        self.poll('math')
        self.send.assert_not_called()
        self.add('math', 'first', '先前的题')
        self.add('math', 'notes', '/笔记电子化', '2026-01-02')
        self.pages.side_effect = watch.control.PagesPending('等待页面截图同步')
        self.poll('math')
        self.poll('math')
        self.send.assert_called_once()
        ack = self.send.call_args.kwargs
        self.assertEqual(ack['parent'], 'math')
        self.assertTrue(ack['name'].startswith('【电脑】'))
        self.run.assert_not_called()
        self.pages.side_effect = None
        self.answer_text = '标题：数学函数图像整理讲义\n\n整理正文。'
        self.poll('math')
        self.assertEqual(self.run.call_count, 2)
        self.assertEqual(self.send.call_count, 3)
        self.assertNotEqual(ack['delivery_id'], self.send.call_args.kwargs['delivery_id'])

    def test_digitize_retries_failed_ack_before_starting(self):
        self.poll('math')
        self.add('math', 'notes', '/笔记电子化')
        self.answer_text = '标题：数学函数图像整理讲义\n\n整理正文。'
        self.send.side_effect = [OSError(), {}, {}]
        self.poll('math')
        self.run.assert_not_called()
        self.poll('math')
        self.assertEqual(self.send.call_args_list[0], self.send.call_args_list[1])
        self.run.assert_called_once()
        self.assertNotEqual(self.send.call_args_list[1].kwargs['delivery_id'], self.send.call_args.kwargs['delivery_id'])

    def test_account_server_and_folder_keys(self):
        identities = [('example', 'A', 'default', 'language'), ('example', 'A', 'default', 'math'),
                      ('example', 'B', 'default', 'language'), ('other', 'A', 'default', 'language')]
        for api, user, profile, folder in identities:
            self.client.api_base, self.client.user_name = api, user
            with patch.object(RP, 'PROFILE', profile):
                self.tasks = {}
                self.poll(folder)
                self.add(folder, 'same', '新题')
                self.poll(folder)
        self.assertEqual(self.db.execute('SELECT count(DISTINCT session) FROM subject_sessions').fetchone(), (4,))
        self.assertTrue(all('resume' not in call.args[0] for call in self.run.call_args_list))
        self.assertEqual(len(list(self.out.rglob('same.md'))), 4)

    def test_bad_session_restarts_with_only_current_subject_audit(self):
        for folder in ('language', 'math'):
            self.poll(folder)
            self.add(folder, 'old', '前题-' + folder)
            self.poll(folder)
        old = self.db.execute("SELECT session FROM subject_sessions WHERE folder='language'").fetchone()[0]
        self.run.side_effect = None
        self.run.return_value = Mock(returncode=1, stdout=b'', stderr=b'No saved session found with ID')
        self.add('language', 'next', '再分析')
        self.poll()
        self.assertIn(old, self.run.call_args.args[0])
        self.run.side_effect = self.finish
        self.poll()
        self.assertNotIn('resume', self.run.call_args.args[0])
        prompt = self.run.call_args.kwargs['input'].decode()
        self.assertIn('前题-language', prompt)
        self.assertIn('私有的前题解法-' + old, prompt)
        self.assertNotIn('前题-math', prompt)
        self.assertNotEqual(old, self.db.execute("SELECT session FROM subject_sessions WHERE folder='language'").fetchone()[0])

    def test_redelivery_uses_same_id_and_never_reasks(self):
        self.poll()
        self.add('language', 'first', '第一题')
        title = '蒹葭伊人形象换角度赏析'
        body = '## 追问\n从叙述角度理解。'
        self.answer_text = f'标题：{title}\n\n{body}'
        self.send.side_effect = [OSError(), {}]
        self.poll()
        self.assertEqual(self.db.execute('SELECT id FROM replies').fetchall(), [('first',)])
        with patch.object(watch.control, 'QA_MODEL', 'another-model'):
            self.poll()
        self.assertEqual(self.db.execute('SELECT id FROM replies').fetchall(), [])
        self.assertEqual(*self.send.call_args_list)
        self.assertIs(self.send.call_args.kwargs['client'], self.client)
        key = ('example', 'A', RP.PROFILE, 'language')
        self.send.assert_called_with(body, title=title, name='【习题】' + title,
            parent='language', client=self.client, model_label='Codex', answer_model=watch.control.QA_MODEL,
            delivery_id='subject-' + watch.digest((*key, 'first')))
        self.assertEqual(self.db.execute('SELECT title,summary FROM subject_history').fetchone(), ('第一题', body))
        self.assertEqual(watch.audit_path(key, '语文', 'first', '.md').read_text(encoding='utf-8'), body)
        self.run.assert_called_once()

    def test_unresponsive_default_model_falls_back_for_one_turn_only(self):
        import subprocess
        self.poll()
        self.add('language', 'slow', '慢题')
        outcomes = [subprocess.TimeoutExpired('codex', 600), None]

        def run(args, **kwargs):
            outcome = outcomes.pop(0) if outcomes else None
            if outcome:
                raise outcome
            return self.finish(args, **kwargs)

        self.run.side_effect = run
        self.poll()
        models = [call.args[0][call.args[0].index('-m') + 1] for call in self.run.call_args_list]
        self.assertEqual(models, ['kedaya-ai/claude-sonnet-5-5', 'kedaya-ai/gpt-6.3-astra'])
        self.assertEqual(self.run.call_args_list[0].kwargs['timeout'], watch.control.QA_FALLBACK_AFTER)
        self.assertEqual(self.run.call_args_list[1].kwargs['timeout'], watch.control.QA_TOTAL_TIMEOUT)
        self.assertEqual(self.send.call_args.kwargs['answer_model'], watch.control.QA_FALLBACK_MODEL)
        self.assertEqual(watch.control.QA_MODEL, 'kedaya-ai/claude-sonnet-5-5')
        self.add('language', 'next', '下一题', '2026-01-02')
        self.poll()
        self.assertEqual(self.run.call_args.args[0][self.run.call_args.args[0].index('-m') + 1],
                         watch.control.QA_MODEL)
        self.assertEqual(self.send.call_args.kwargs['answer_model'], watch.control.QA_MODEL)

    def test_fallback_model_timeout_is_not_retried_inside_the_turn(self):
        import subprocess
        self.poll()
        self.add('language', 'dead', '都不响应')
        self.run.side_effect = subprocess.TimeoutExpired('codex', 1)
        self.poll()
        self.assertEqual(self.run.call_count, 2)
        self.assertFalse(self.send.called)

    def test_failed_first_delivery_does_not_block_second_question(self):
        self.poll()
        self.add('language', 'first', '第一题')
        self.add('language', 'second', '继续上一题', '2026-01-02')
        self.send.side_effect = [OSError(), {}, {}]
        self.poll()
        self.assertEqual(self.run.call_count, 2)
        self.assertIn('resume', self.run.call_args.args[0])
        self.assertEqual([call.kwargs['title'] for call in self.send.call_args_list],
                         ['第一题', '继续上一题'])
        self.assertEqual(self.db.execute('SELECT id FROM replies').fetchall(), [('first',)])
        self.poll()
        self.assertEqual(self.run.call_count, 2)
        self.assertEqual(self.send.call_args_list[0], self.send.call_args_list[2])
        self.assertEqual(self.db.execute('SELECT id FROM replies').fetchall(), [])

    def test_missing_or_invalid_title_uses_original(self):
        self.poll()
        for index, header in enumerate(('', '标题：' + '题' * 25, '标题：函数 $x^2$ 的定义域分析', '标题：**蒹葭意象换角度分析**')):
            original = f'原题{index}'
            self.add('language', str(index), original)
            self.answer_text = (header + '\n\n' if header else '') + '## 解答\n白露点明时节。'
            self.poll()
            self.assertEqual(self.send.call_args.args, ('## 解答\n白露点明时节。',))
            self.assertEqual(self.send.call_args.kwargs['title'], original)
            self.assertEqual(self.send.call_args.kwargs['name'], '【习题】' + original)

    def test_sync_wait_order_and_three_failed_turns(self):
        self.poll()
        self.add('language', 'a', '第一题')
        self.add('language', 'b', '第二题')
        self.pages.side_effect = ValueError('等待截图')
        self.poll()
        self.run.assert_not_called()
        self.assertEqual(self.db.execute('SELECT id FROM attempts').fetchall(), [])
        self.pages.side_effect = None
        self.run.side_effect = OSError()
        self.poll()
        self.poll()
        self.assertEqual(self.db.execute('SELECT id,count FROM attempts').fetchall(), [('a', 2)])
        self.run.side_effect = [OSError(), Mock(returncode=1, stderr=b'', stdout=b'')]
        self.poll()
        self.assertEqual(self.db.execute('SELECT id,count FROM attempts ORDER BY id').fetchall(), [('a', 3), ('b', 1)])
        self.send.assert_called_once()
        self.assertIn('3/3', self.send.call_args.args[0])

    def test_partial_set_of_screenshots_waits_for_second_page(self):
        self.client.get_resources.return_value = [
            dict(pageIndex=0, ossImageUrl='https://test.aliyuncs.com/0/screenshot.png'),
            dict(pageIndex=1, ossImageUrl='https://test.aliyuncs.com/1/header.bin')]
        with self.assertRaisesRegex(ValueError, '未同步'):
            self.original_page_images(self.client, 'question', self.out, require_all=True)

    def test_digitize_passes_all_nine_pages_after_network_retry(self):
        self.poll('math')
        self.add('math', 'notes', '/笔记电子化')
        self.pages.side_effect = ConnectionResetError('offline')
        with self.assertRaises(ConnectionResetError):
            self.poll('math')
        self.assertEqual(self.db.execute('SELECT count(*) FROM attempts').fetchone(), (0,))
        self.pages.side_effect = None
        self.pages.return_value = [Path(f'page-{index}.png') for index in range(9)]
        self.answer_text = '标题：一次函数图像整理笔记\n\n整理后的正文。'
        self.poll('math')
        self.run.assert_called_once()
        args = self.run.call_args.args[0]
        self.assertEqual([args[index + 1] for index, value in enumerate(args) if value == '-i'],
                         [str(path) for path in self.pages.return_value])
        self.assertEqual(self.send.call_args.args, ('整理后的正文。',))
        self.assertEqual(self.send.call_count, 2)

if __name__ == '__main__':
    unittest.main()
