import hashlib
import json
import re
import sqlite3
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from PIL import Image

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / 'app'))
import remote_profile
import send_text
import subject_watch
import zy_upload as upload


class NoteUpload(unittest.TestCase):
    def test_subject_queue_passes_plain_title_to_uploader(self):
        key = ('offline', 'student', remote_profile.PROFILE, 'math-folder')
        title = '一元一次方程的代入检验'
        client = Mock()
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.execute('CREATE TABLE replies(api,user,profile,folder,id,title,body,PRIMARY KEY(api,user,profile,folder,id))')
        db.execute('INSERT INTO replies VALUES (?,?,?,?,?,?,?)', (*key, 'question', title, '解得 x＝5。'))
        subject_watch.init_database(db)
        with (patch.object(send_text, 'OUT_DIR', str(ROOT / '_out')),
              patch.object(send_text, 'do_render', return_value={'pages': [{'png': 'page.png', 'jpg': 'page.jpg'}]}) as render,
              patch.object(upload, 'upload_note_pages', return_value={}) as uploader):
            self.assertTrue(subject_watch.send_pending(client, db, key))
        self.assertIsNone(render.call_args.kwargs['answer_model'])
        self.assertEqual(uploader.call_args.args, (client, [('page.png', 'page.jpg')], '【电脑】' + title))
        self.assertEqual(uploader.call_args.kwargs['parent_id'], key[-1])
        self.assertEqual(uploader.call_args.kwargs['delivery_id'], 'subject-' + subject_watch.digest((*key, 'question')))

    def test_project_receipt_appends_desktop_after_all_text_pages(self):
        pages = [dict(png=f'page-{index}.png', jpg=f'page-{index}.jpg') for index in range(9)]
        client = Mock()
        with (patch.object(send_text, 'do_render', return_value=dict(pages=pages)),
              patch.object(send_text, '_recycle_pages') as recycle,
              patch.object(upload, 'upload_note_pages') as uploader):
            send_text.send_block('修改结果', title='项目回执', client=client, parent='control',
                                 delivery_id='stable', appendix='desktop.png')
        self.assertEqual(uploader.call_args.args, (client, [(page['png'], page['jpg']) for page in pages]
                                                    + [('desktop.png', None)], '【电脑】项目回执'))
        self.assertTrue(uploader.call_args.kwargs['keep_source'])
        self.assertEqual(uploader.call_args.kwargs['delivery_id'], 'stable')
        recycle.assert_called_once_with(pages, False)

    def test_two_distinct_portrait_pages(self):
        objects, requests = {}, {}
        client = Mock()
        client.enc.side_effect = lambda payload: payload
        client.folder_notes.side_effect = lambda parent: [
            row for key, row in requests.items()
            if key.endswith('/Notes/AddOrUpdate') and row['parentId'] == parent]
        client.get_resources.side_effect = lambda fid: requests['/CloudNotes/api/Resources/AddOrUpdate']

        def capture_post(client, path, payload):
            self.assertNotIn(path, requests, '重复写入云端')
            requests[path] = json.loads(payload)
            return 200, '{"code":0}'

        output = ROOT / '_out'
        output.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=output) as tmp:
            paths = [Path(tmp) / (color + '.png') for color in ('red', 'blue')]
            for path in paths:
                Image.new('RGB', (1920, 1080), path.stem).save(path)
            with (patch.object(upload, 'get_user_id', return_value='offline'),
                  patch.object(upload, 'generate_sts_token', return_value=(
                      {'endpoint': 'https://mock.invalid', 'bucket': 'mock'}, 'mock')) as sts,
                  patch.object(upload, 'oss_put', side_effect=lambda sts, key, data, **kw:
                               objects.__setitem__('https://mock.invalid/' + key, data)) as put,
                  patch.object(upload, '_post_raw', side_effect=capture_post),
                  patch.object(upload, '_oss_day', side_effect=['20261130', '20261130']) as day):
                result = upload.upload_note_pages(
                    client, [(paths[0], paths[1]), (paths[1], paths[0])], 'offline', 'folder',
                    progress=lambda msg: None, keep_source=True, delivery_id='offline')

            self.assertEqual(put.call_count, 18)
            sts.assert_called_once()
            self.assertEqual(day.call_count, 1)
            self.assertEqual(result['uploadedObjects'], 18)
            note = requests['/CloudNotes/api/Notes/AddOrUpdate']
            self.assertEqual(note['parentId'], 'folder')
            self.assertEqual(note['fileId'], result['fileId'])
            self.assertEqual(note['fileUrl'], result['fileUrl'])
            self.assertIn('/offline/20261130/', note['fileUrl'])
            rows = requests['/CloudNotes/api/Resources/AddOrUpdate']
            self.assertEqual([row['pageIndex'] for row in rows], [0] * 9 + [1] * 9)
            self.assertEqual(len(objects), 18)
            for index, path in enumerate(paths):
                page = result['pages'][index]
                self.assertEqual(objects[page['screenshot']], path.read_bytes())
                self.assertEqual(objects[page['pageImage']], paths[1 - index].read_bytes())
                subset = rows[index * 9:(index + 1) * 9]
                files = {}
                for row in subset:
                    rel = row['id'].removeprefix(row['pageName'] + '/')
                    prefix = note['fileUrl'] + row['pageName'].rsplit('/', 1)[1] + '/'
                    self.assertEqual(row['ossImageUrl'], prefix + rel.removeprefix('res/image/'))
                    data = objects[row['ossImageUrl']]
                    self.assertEqual(row['md5'], hashlib.md5(data).hexdigest().upper())
                    files[rel] = data
                manifest, = (data for rel, data in files.items() if rel.endswith('_file.bin'))
                self.assertEqual(re.findall(rb'[0-9a-f]{64}', manifest),
                                 [hashlib.sha256(objects[page['pageImage']]).hexdigest().encode()])
                router = files[upload.TEMPLATE_UUID + '/router.bin']
                self.assertCountEqual(
                    re.findall(rb'[0-9a-f]{64}', router),
                    [hashlib.sha256(data).hexdigest().encode() for rel, data in files.items()
                     if rel.endswith(('_file.bin', '_matrix.bin', '_command.bin'))])


if __name__ == '__main__':
    unittest.main()
