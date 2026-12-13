"""离线归档回归。"""
from datetime import date, timedelta
from pathlib import Path
import sqlite3
import sys
import time
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).parent / 'app'))
import remote_profile as RP
import archive_folders as folders
import archive_index as index
import archive_batches as batches
import archive_commands as commands
import archive_inventory as inventory
import review_queue
import subject_watch
import control_commands


class Cloud:
    api_base = 'offline'
    user_name = 'example'
    token = ''

    def __init__(self):
        self.items = {}
        self.moves = []
        self.add('Codex学科问答', '0', 'root')
        self.add('控制', 'root', 'control')
        self.add('学科', 'root', 'school')
        for name in folders.SUBJECTS:
            self.add(name, 'school', name)

    def add(self, name, parent, fid=None, kind=0):
        fid = fid or str(len(self.items) + 1)
        self.items[fid] = dict(fileName=name, parentId=parent, fileId=fid, type=kind,
                               updateTime='2025-01-01 08:00:00', version=0, fileUrl='url/' + fid)
        return fid

    def folder_notes(self, parent):
        return [row.copy() for row in self.items.values() if row['parentId'] == parent]

    def get_all_notes(self):
        return [row.copy() for row in self.items.values()]

    def movement_verified(self, stamp):
        return True

    def move_if_unchanged(self, stamp, target, operation):
        fid = stamp['fileId']
        row = self.items[fid]
        if stamp != index.snapshot(row):
            return False
        self.moves.append((fid, target))
        row.update(parentId=target, version=row['version'] + 1, updateTime='2026-12-10 12:00:00')
        return True


class Archive(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        subject_watch.init_database(self.db)
        self.store = index.Store(self.db, ('offline', 'example', RP.PROFILE))
        self.client = Cloud()
        self.create = self.enterContext(patch.object(folders, 'ensure_child', wraps=folders.ensure_child))
        self.upload = self.enterContext(patch('zy_upload.create_folder', side_effect=Cloud.add))

    def test_directories(self):
        result = folders.verify(self.client, self.store, True)
        self.assertEqual(len(result), 33)
        self.assertEqual([path for path in result if path.endswith('/作文')], ['资料/语文/作文', '资料/英语/作文'])
        self.assertEqual(folders.verify(self.client, self.store, True), result)
        self.assertEqual(self.upload.call_count, 33)
        self.client.add('数学', result['资料'])
        with self.assertRaises(ValueError):
            folders.verify(self.client, self.store, True)
        self.assertEqual(self.upload.call_count, 33)

    def test_collision(self):
        self.client.add('资料', '0', 'file', 12)
        with self.assertRaises(ValueError):
            folders.verify(self.client, self.store, True)
        self.upload.assert_not_called()

    def test_readback(self):
        self.upload.side_effect = lambda client, name, parent: 'lost' if name == '作文' else client.add(name, parent)
        with self.assertRaises(ValueError):
            folders.verify(self.client, self.store, True)
        self.assertIsNone(self.store.get('folders'))

    def prepare(self, groups=1):
        folders.verify(self.client, self.store, True)
        inventory.scan(self.client, self.store, 'control')
        with self.db:
            for number in range(groups):
                gid = 'q' + str(number)
                for role, fid in [('原题', gid), ('回执', 'r' + str(number))]:
                    self.client.add(role, '数学', fid, 12)
                    self.store.register(self.client.items[fid], '数学', '数学', gid, role, '习题', ['导数'], '已答')

    def preview(self, original=''):
        batch, body = batches.preview(self.client, self.store, 'control', '数学', original)
        fid = self.client.add('【电脑】测试报告', 'control', batch, 12)
        batches.ready(self.client, self.store, batch, fid)
        return batch, body

    def confirm(self, batch):
        return batches.confirm(self.client, self.store, 'control', batch, index.instant())

    def test_short_code_round_trip_and_long_id_compatibility(self):
        self.prepare()
        with patch.object(batches.secrets, 'randbelow', return_value=1234):
            batch, report = self.preview()
        self.assertIn('/归档 确认 2234', report)
        self.assertNotIn(batch, report)
        self.assertEqual(batches.resolve_batch(self.store, '2234'), batch)
        result = self.confirm('2234')
        self.assertIn('/归档 撤销 2234', result)
        self.assertEqual(result, self.confirm(batch))
        with patch.object(batches.secrets, 'randbelow', side_effect=[1234, 3456]):
            undo, reverse = self.preview('2234')
        self.assertIn('/归档 确认 4456', reverse)
        self.assertEqual(self.store.get('batch:' + undo)['original'], batch)
        self.assertEqual(self.confirm('4456'), self.confirm(undo))
        self.assertEqual(len(self.client.moves), 4)
        batches.unlock(self.store)

    def test_short_code_scope_expiry_and_exact_match(self):
        self.prepare()
        batch, _ = self.preview()
        with self.db:
            code = batches.reserve_code(self.store, batch)
        self.assertRegex(code, r'^[1-9][0-9]{3}$')
        other = index.Store(self.db, ('offline', 'another', RP.PROFILE))
        with self.assertRaises(ValueError):
            batches.resolve_batch(other, code)
        for invalid in (code[:-1], '0' + code, batch[-4:]):
            if invalid != code:
                with self.assertRaises(ValueError):
                    self.confirm(invalid)
        with patch.object(time, 'time', return_value=time.time() + 86401):
            with self.assertRaisesRegex(ValueError, '已失效'):
                self.confirm(code)
        self.assertFalse(self.client.moves)

    def test_trial_undo_no_reanswer(self):
        self.prepare(3)
        batch, report = self.preview()
        self.assertIn('整组候补', report)
        self.assertEqual(len(self.store.get('batch:' + batch)['items']), 4)
        self.assertEqual(self.confirm(batch), self.confirm(batch))
        self.assertEqual(len(self.client.moves), 4)
        self.assertIn('等待首批', self.preview()[1])
        with self.assertRaises(ValueError):
            batches.unlock(self.store)
        undo, _ = self.preview(batch)
        self.confirm(undo)
        self.assertEqual(len(self.client.moves), 8)
        self.assertEqual(self.db.execute('SELECT id,update_time FROM seen ORDER BY id').fetchall(),
                         [('q0', '2026-12-10 12:00:00'), ('q1', '2026-12-10 12:00:00')])
        batches.unlock(self.store)
        self.assertTrue(self.store.get('open'))
        self.assertIn('撤销暂缓', self.preview()[1])

    def test_seven_days_and_pending(self):
        self.prepare()
        for age, expected in [(6, 0), (7, 2)]:
            with self.db:
                self.store.change('q0', learned=(date.today() - timedelta(days=age)).isoformat())
            batch, _ = self.preview()
            self.assertEqual(len(self.store.get('batch:' + batch)['items']), expected)
        for state in ['待补发', '正在答题', '答题失败', '待复核']:
            with self.db:
                self.store.change('q0', state=state)
            self.assertIn(state, self.preview()[1])

    def test_unknown_capability(self):
        self.prepare()
        self.client.move_if_unchanged = None
        batch, report = self.preview()
        self.assertIn('仅预览', report)
        with self.assertRaises(ValueError):
            self.confirm(batch)
        self.assertFalse(self.client.moves)

    def test_recent_snapshot_is_scoped_to_one_preview(self):
        self.prepare(5)
        self.client.get_resources = lambda fid: [dict(fileId=fid, md5='page', pageIndex=0, resourceType=2)]
        with self.db:
            for number in range(5):
                self.store.change('q' + str(number), learned=date.today().isoformat())
            self.store.protect('r3', '外部移动')
        current = {row['fid']: row for row in self.store.rows()}
        current.pop('r2')
        with self.db:
            self.store.change('q1', topics='["已修正"]')
        with self.assertRaises(ValueError):
            batches.preview(self.client, self.store, 'control', '全部', recent_snapshot=current)
        batch, body = batches.preview(self.client, self.store, 'control', '全部', exclusive=True, recent_snapshot=current)
        self.assertIn('本次存量整理', body)
        self.assertIn('外部移动', body)
        self.assertIn('近七天学习', body)
        self.assertEqual({item['row']['fid'] for item in self.store.get('batch:' + batch)['items']},
                         {'q0', 'r0', 'q4', 'r4'})
        with self.assertRaises(ValueError):
            self.confirm(batch)
        regular, _ = self.preview()
        self.assertEqual(self.store.get('batch:' + regular)['items'], [])
        self.assertFalse(self.client.moves)

    def test_version_change_skips_group(self):
        self.prepare(2)
        batch, _ = self.preview()
        self.client.items['r0']['version'] += 1
        result = self.confirm(batch)
        self.assertIn('跳过', result)
        self.assertEqual({fid for fid, _ in self.client.moves}, {'q1', 'r1'})

    def test_full_inventory_includes_only_exact_reviewed_rows(self):
        self.prepare()
        self.client.add('旧回执', '数学', 'old', 12)
        self.client.items['old']['version'] = 4
        self.client.get_resources = lambda fid: [dict(fileId=fid, md5='page', pageIndex=0, resourceType=2)]
        with self.db:
            self.store.set('open', True)
            self.store.register(self.client.items['old'], '数学', '数学', 'old', '未关联回执', '习题', [], '关联待复核')
        current = {row['fid']: row for row in self.store.rows()}
        def prepare_inventory(rows):
            return batches.preview(self.client, self.store, 'control', '全部', exclusive=True,
                                   recent_snapshot=rows, inventory_only=True)
        with self.assertRaises(ValueError):
            prepare_inventory({'old': current['old']})
        self.assertIn('关联待复核', self.preview()[1])
        batch, body = prepare_inventory(current)
        self.assertIn('版本 4', body)
        self.assertEqual(len(self.store.get('batch:' + batch)['items']), 3)
        with self.assertRaises(ValueError):
            self.confirm(batch)
        self.client.add('【电脑】预览', 'control', batch, 12)
        batches.ready(self.client, self.store, batch, batch)
        self.client.items['old']['version'] = 5
        with patch('zy_upload.move_note', side_effect=lambda client, note, target: client.move_if_unchanged(index.snapshot(note), target, '')):
            self.assertIn('跳过', self.confirm(batch))
        self.assertEqual(self.client.items['old']['parentId'], '数学')
        self.assertEqual(len(self.client.moves), 2)
        inventory.cloud(self.client, self.store)
        with self.db:
            self.store.protect('old', '外部移动')
        with self.assertRaises(ValueError):
            prepare_inventory({'old': self.store.find('old')})

    def test_transient_read_does_not_repeat_move(self):
        self.prepare()
        batch, _ = self.preview()
        original = self.client.folder_notes
        failures = [True]
        def intermittent(parent):
            if self.client.moves and failures:
                failures.pop()
                raise batches.zy_client.ZhongYuError('读取失败')
            return original(parent)
        with patch.object(self.client, 'folder_notes', side_effect=intermittent), patch.object(time, 'sleep'):
            self.assertIn('已完成', self.confirm(batch))
        self.assertFalse(failures)
        self.assertEqual(len(self.client.moves), 2)

    def test_report_change_and_expiry(self):
        self.prepare()
        batch, _ = self.preview()
        self.client.items[batch]['version'] += 1
        with self.assertRaises(ValueError):
            self.confirm(batch)
        with patch.object(time, 'time', return_value=time.time() + 86401):
            with self.assertRaisesRegex(ValueError, '已失效'):
                self.confirm(batch)
        self.assertFalse(self.client.moves)

    def test_protect_even_after_return(self):
        self.prepare()
        for target in ['elsewhere', '数学']:
            self.client.items['q0']['parentId'] = target
            inventory.sync(self.store, inventory.cloud(self.client))
        self.assertIn('外部移动', self.preview()[1])
        commands.dispatch(self.client, self.store, 'control', {'fileId':'unlock'}, '归档 解除保护 q0', None, None)
        self.assertFalse(self.store.find('q0')['protected'])
        self.assertFalse(self.client.moves)

    def test_interrupted_batch(self):
        self.prepare(3)
        batch, _ = self.preview()
        original = self.client.move_if_unchanged
        def interrupt(*args):
            if len(self.client.moves) == 2:
                raise TimeoutError()
            return original(*args)
        self.client.move_if_unchanged = interrupt
        result = self.confirm(batch)
        self.assertIn('待核对', result)
        self.assertIn('未移动', result)
        self.assertEqual(result, self.confirm(batch))
        self.assertEqual(len(self.client.moves), 2)

    def test_review_dates_and_grade(self):
        self.prepare()
        first = date.today()
        for elapsed, due in [(0, 1), (1, 3), (3, 7), (6, 7), (7, 14), (25, 28)]:
            self.assertEqual(review_queue.next_day(first.isoformat(), first + timedelta(days=elapsed)),
                             (first + timedelta(days=due)).isoformat())
        def issue(fid, text):
            return commands.dispatch(self.client, self.store, 'control', {'fileId': fid}, text, None, None)
        issue('a', '错题 r0 符号')
        self.assertIn('待重做', self.preview()[1])
        issue('b', '重做 通过 q0')
        issue('b', '重做 通过 q0')
        self.assertEqual(self.store.find('r0')['passes'], 1)
        issue('c', '重做 未通过 q0')
        self.assertEqual(self.store.find('q0')['passes'], 0)
        issue('d', '重做 通过 q0')
        issue('e', '重做 通过 q0')
        self.assertEqual(self.store.find('q0')['cause'], '')
        self.assertEqual(self.store.find('q0')['due'], '')

    def test_metadata(self):
        self.prepare()
        for raw in ('正文\n归档信息：非法内容', '正文\n归档信息：[]'):
            self.assertEqual(index.split_meta(raw), ('正文', {}))
        self.assertEqual(index.classify('数学', '习题', {'类型': '作文'})[0], '习题')
        for has_images, evidence, cause in [(False, '第1页：把负号写成了正号，正确应为负', ''),
                                            (True, '', ''), (True, '第1页：把负号写成了正号，正确应为负', '符号')]:
            with self.db:
                self.store.answer(self.client.items['q0'], '数学', '数学', 'q0', '导数',
                                  {'类型': '习题', '错因': '符号', '错误证据': evidence}, has_images)
            self.assertEqual(self.store.find('q0')['cause'], cause)

    def test_optional_cause_and_independent_grades(self):
        self.prepare()
        with self.db:
            code = self.store.note_code('q0')
        self.assertRegex(code, r'^\d{4}$')
        def issue(text):
            with self.db:
                return commands.change(self.store, text.split())
        self.assertIn('错因待定', issue(f'错题 {code} 2'))
        issue('错题 r0 4.1 公式')
        self.assertEqual(self.store.find('q0')['cause'], '2道')
        self.assertIn(f'{code} 4.1', issue('重做 列表'))
        with self.assertRaises(ValueError):
            issue('重做 通过 q0')
        for invalid in ('错题 q0 0', '错题 q0 2 其他', '取消错题 q0 8', '重做 通过 q0 2 4'):
            with self.assertRaises(ValueError):
                issue(invalid)
        issue(f'重做 通过 {code} 2')
        issue('错题 q0 2 符号')
        self.assertEqual(self.store.questions('q0')['2']['passes'], 1)
        issue('重做 通过 r0 2')
        self.assertEqual(self.store.questions('q0')['2']['passes'], 2)
        self.assertEqual(self.store.find('q0')['cause'], '公式')
        self.assertIn('待重做', self.preview()[1])
        self.client.items['q0'].update(isRecycleBin=True, parentId='-1')
        inventory.cloud(self.client, self.store)
        self.assertNotIn(code, issue('重做 列表'))
        with self.assertRaises(ValueError):
            issue('取消错题 r0 4.1')
        self.client.items['q0'].update(isRecycleBin=False, parentId='数学')
        inventory.cloud(self.client, self.store)
        self.assertIn(f'{code} 4.1', issue('重做 列表'))
        issue(f'取消错题 {code} 4.1')
        self.assertFalse(self.store.find('q0')['cause'])

    def test_wrong_analysis_requires_matching_evidence(self):
        self.prepare()
        output = Path(__file__).parent / '_out'
        output.mkdir(exist_ok=True)
        def issue(request, number):
            return commands.dispatch(self.client, self.store, 'control', {'fileId': request},
                                     '错题 q0 ' + number, ['codex'], output)[1]
        evidence = '第1页：移项漏掉负号，正确结果是负二。'
        with (patch('codex_common.page_images', return_value=['page.png']),
              patch('project_acceptance.read_only_turn') as analyze):
            analyze.return_value = index.encode({'题号': '2', '错因': '符号', '错误证据': evidence})
            self.assertIn('错因待定', issue('first', '3'))
            self.assertIn(evidence, issue('second', '2'))
            self.assertIn(evidence, issue('second', '2'))
            self.assertEqual(analyze.call_count, 2)
            analyze.side_effect = ValueError('offline')
            self.assertIn('错因待定', issue('third', '4'))
        self.assertEqual(self.store.questions('q0')['2']['cause'], '符号')
        self.assertEqual(self.store.questions('q0')['4']['due'], (date.today() + timedelta(days=1)).isoformat())

    def test_numbered_reminders_use_distinct_pages_and_delivery_ids(self):
        self.prepare()
        tree = {'subjects': {'数学': '数学'}}
        with self.db:
            for number in ('2', '3'):
                commands.change(self.store, ['错题', 'q0', number])
            items = self.store.questions('q0')
            for number, item in items.items():
                item.update(pages=[int(number)], cycle=date.today().isoformat(), due=date.today().isoformat())
            self.store.save_questions('q0', items)
            self.store.set('prefix:q0', False)
        sender = Mock()
        sender.send_block.side_effect = [{'fileId': 'first'}, {'fileId': 'second'}]
        output = Path(__file__).parent / '_out'
        output.mkdir(exist_ok=True)
        with (patch.dict(sys.modules, send_text=sender), patch('codex_common.page_images', return_value=['a','b','c'])):
            review_queue.maintain(self.client, self.store, tree, output)
            self.assertEqual(sender.send_block.call_count, 2)
            review_queue.maintain(self.client, self.store, tree, output)
        first, second = sender.send_block.call_args_list
        self.assertNotEqual(first.kwargs['delivery_id'], second.kwargs['delivery_id'])
        self.assertEqual(first.kwargs['appendix'], ['b'])
        self.assertEqual(second.kwargs['appendix'], ['c'])

    def test_control_routes(self):
        for title in ('/归档 确认 A1', '／错题 q 抄错', '/取消错题 q', '/重做 通过 q', '/归档 无效'):
            self.assertEqual(control_commands.parse_command(title).name, 'study')

    def test_remind_retry_and_title(self):
        self.prepare()
        tree = {'subjects': {'数学': '数学'}}
        with self.db:
            self.store.wrong('q0', '公式')
            self.store.change('q0', due=date.today().isoformat())
        sender = Mock()
        sender.send_block.side_effect = [OSError(), {'fileId': 'reminder'}]
        def rename(client, fid, title, expected):
            self.assertEqual(expected, client.items[fid])
            client.items[fid]['fileName'] = title
        output = Path(__file__).parent / '_out'
        output.mkdir(exist_ok=True)
        with (patch.dict(sys.modules, send_text=sender), patch('zy_upload.rename_note', side_effect=rename),
              patch('codex_common.page_images', return_value=['page.png'])):
            for _ in range(3):
                review_queue.maintain(self.client, self.store, tree, output)
            self.assertEqual(self.client.items['q0']['fileName'], '原题')
            self.assertEqual(self.client.items['r0']['fileName'], '【错题·公式】回执')
            self.assertEqual(sender.send_block.call_count, 2)
            self.assertEqual(*sender.send_block.call_args_list)
            self.assertEqual(sender.send_block.call_args.kwargs['name'], '【重做】回执')
            self.assertTrue(self.store.suppress({'fileId': 'reminder'}))
            with self.db:
                for _ in range(2):
                    review_queue.grade(self.store, self.store.find('q0'), True)
            review_queue.maintain(self.client, self.store, tree, output)
            self.assertEqual(self.client.items['r0']['fileName'], '【习题】回执')

    def test_inventory_no_write_and_recovery(self):
        self.prepare()
        materials = self.store.get('folders')['资料/数学']
        self.client.add('练习', materials, 'old', 12)
        inventory.scan(self.client, self.store, 'control')
        inventory.scan(self.client, self.store, 'control')
        self.assertEqual(len(self.store.rows()), 3)
        self.assertEqual(self.store.find('old')['state'], '仅登记')
        self.assertFalse(self.client.moves)
        batch, _ = self.preview()
        plan = self.store.get('batch:' + batch)
        plan['state'] = '执行中'
        with self.db:
            self.store.set('batch:' + batch, plan)
            self.store.change('q0', busy=batch)
            self.db.execute('INSERT INTO archive_operations VALUES(?,?,?,?,?,?,?)',
                            (self.store.scope, batch, 'q0', '待核对', '', '', ''))
        self.assertIn('实见位置为原目录', self.confirm(batch))
        self.assertFalse(self.client.moves)
        self.assertTrue(self.store.find('q0')['protected'])

    def test_undo_after_external_edit(self):
        self.prepare()
        batch, _ = self.preview()
        self.confirm(batch)
        self.client.items['q0']['version'] += 1
        undo, report = self.preview(batch)
        self.assertIn('禁止撤销', report)
        with self.assertRaises(ValueError):
            self.confirm(undo)
        self.assertEqual(len(self.client.moves), 2)

    def test_isolation(self):
        self.prepare()
        other = index.Store(self.db, ('offline', 'another', RP.PROFILE))
        self.assertIsNone(other.get('folders'))
        self.assertEqual(other.rows(), [])
        self.assertIsNone(other.find('q0'))

    def test_recycle_and_restore_preserve_learning(self):
        self.prepare()
        with self.db:
            self.store.wrong('q0', '符号')
        before = self.store.find('q0')
        self.client.items['q0']['isRecycleBin'] = True
        self.client.items['r0']['wasDeleted'] = '1'
        _, body, _ = commands.dispatch(self.client, self.store, 'control', {'fileId': 'status'},
                                       '归档 索引状态', None, None)
        self.assertIn('| 数学 | 0 | 0 | 2 |', body)
        self.assertNotIn('q0', inventory.report(self.store))
        self.assertNotIn('q0', self.preview()[1])
        self.assertNotIn('q0', commands.change(self.store, ['重做', '列表']))
        _, body, _ = commands.dispatch(self.client, self.store, 'control', {'fileId': 'deletions'},
                                       '归档 删除记录', None, None)
        self.assertIn('`r0` | `q0` | 已删除', body)
        self.client.items['q0'].update(isRecycleBin=False, updateTime='2026-12-13 10:30:00', version=2)
        self.client.items['r0']['wasDeleted'] = '0'
        inventory.cloud(self.client, self.store)
        after = self.store.find('q0')
        self.assertFalse(after['absence'])
        for field in ['gid', 'state', 'cause', 'due', 'learned', 'topics']:
            self.assertEqual(before[field], after[field])
        self.assertEqual(self.db.execute('SELECT id,update_time FROM seen').fetchall(), [('q0', '2026-12-13 10:30:00')])
        self.assertIn('q0', commands.change(self.store, ['重做', '列表']))

    def test_missing_requires_consecutive_days(self):
        self.prepare()
        del self.client.items['r0']
        start = date.today()
        for offset in (0, 0, 1, 3, 4, 5, 6, 7, 8, 9, 10):
            inventory.cloud(self.client, self.store, today=start + timedelta(days=offset))
            self.assertEqual(index.historical(self.store.find('r0')), offset == 10)
            if offset == 0:
                self.assertIn('疑似删除', self.preview()[1])
                self.assertIn('| 合计 | 1 | 1 | 0 |', inventory.index_status(self.store))
        self.assertIn('问答关联不全', self.preview()[1])
        self.assertFalse(self.client.moves)

    def test_incomplete_cloud_never_advances(self):
        self.prepare()
        for missing in ('r0', '数学'):
            rows = [row for row in self.client.get_all_notes() if row['fileId'] != missing]
            with patch.object(self.client, 'get_all_notes', return_value=rows), self.assertRaises(ValueError):
                inventory.cloud(self.client, self.store)
        self.assertFalse(self.store.find('r0')['absence'])
        del self.client.items['r0']
        with patch.object(self.client, 'folder_notes', side_effect=TimeoutError), self.assertRaises(TimeoutError):
            inventory.cloud(self.client, self.store)
        self.assertFalse(self.store.find('r0')['absence'])

    def test_manual_protection_survives_deletion(self):
        self.prepare()
        self.client.items['q0']['parentId'] = 'other'
        inventory.cloud(self.client, self.store)
        self.client.items['q0']['isRecycleBin'] = True
        inventory.cloud(self.client, self.store)
        self.client.items['q0'].update(isRecycleBin=False, parentId='数学')
        inventory.cloud(self.client, self.store)
        self.assertEqual(self.store.find('q0')['protected'], '外部移动')
        self.assertIn('外部移动', self.preview()[1])

    def test_deleted_reminder_not_reissued(self):
        self.prepare()
        self.client.add('【重做】导数', '数学', 'old', 12)
        with self.db:
            self.store.register(self.client.items['old'], '数学', '数学', 'q0', '提醒')
            self.store.wrong('q0', '公式')
            self.store.set('prefix:q0', False)
        self.client.items['old']['isRecycleBin'] = True
        tree = {'subjects': {'数学': '数学'}}
        sender = Mock()
        sender.send_block.return_value = {'fileId': 'next'}
        with patch.dict(sys.modules, send_text=sender), patch('codex_common.page_images', return_value=[]):
            review_queue.maintain(self.client, self.store, tree, None)
            sender.send_block.assert_not_called()
            with self.db:
                self.store.change('q0', due=date.today().isoformat())
            for _ in range(2):
                review_queue.maintain(self.client, self.store, tree, None)
            sender.send_block.assert_called_once()
        self.assertEqual(self.store.find('q0')['cause'], '公式')

    def test_deleted_member_skips_frozen_group(self):
        self.prepare()
        batch, _ = self.preview()
        self.client.items['r0']['isRecycleBin'] = 'true'
        self.assertIn('跳过', self.confirm(batch))
        self.assertFalse(self.client.moves)
        self.assertIn('问答关联不全', self.preview()[1])
        self.assertNotIn('`r0`', self.preview()[1])

    def test_exclusive_move_and_undo(self):
        self.prepare()
        self.client.get_resources = lambda fid: [dict(fileId=fid, md5='page-content', pageIndex=0, resourceType=2)]
        def move(client, note, target):
            self.assertTrue(client.move_if_unchanged(index.snapshot(note), target, None))
        with patch('zy_upload.move_note', side_effect=move):
            _, report, batch = commands.dispatch(self.client, self.store, 'control', {'fileId': 'req'},
                                                  '归档 预览 数学 独占', None, None)
            self.client.add('【电脑】试运行预览', 'control', batch, 12)
            batches.ready(self.client, self.store, batch, batch)
            self.assertIn('独占整理', report)
            self.assertNotIn('独占整理', self.preview()[1])
            self.assertIn('成功', self.confirm(batch))
            undo, _ = self.preview(batch)
            self.assertIn('成功', self.confirm(undo))
            self.assertEqual(len(self.client.moves), 4)
            self.assertEqual(self.client.items['q0']['parentId'], '数学')


if __name__ == '__main__':
    unittest.main()
