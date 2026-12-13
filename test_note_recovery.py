import base64
import sqlite3
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / 'app'))
import remote_profile as RP
import codex_watch
import zy_client
import zy_upload


class Recovery(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        codex_watch.init_database(self.db)
        self.client = zy_client.ZhongYuClient('https://mock.invalid', 'offline')
        self.cache = self.enterContext(patch.object(zy_client, 'save_cached_token'))
        self.login = self.enterContext(patch.object(self.client, 'login', side_effect=self.renew))

    def renew(self):
        self.client.token = 'renewed'

    def test_expiring_get(self):
        self.client.token = 'stub.' + base64.urlsafe_b64encode(b'{"exp":1}').decode() + '.'
        with patch.object(self.client, '_request', return_value=(200, 'ok')) as get:
            self.assertEqual(self.client._authed_get('https://mock.invalid'), 'ok')
        self.assertEqual(get.call_args.kwargs['headers']['Authorization'], 'Bearer renewed')
        self.cache.assert_called_once()

    def test_sts_rejected_twice(self):
        with patch.object(self.client, '_request', return_value=(401, 'expired')) as request:
            with self.assertRaises(zy_client.ZhongYuError):
                zy_upload.generate_sts_token(self.client, 'user')
        self.assertEqual(request.call_count, 2)
        self.login.assert_called_once()

    def test_server_error_not_replayed(self):
        request = Mock(return_value=(503, 'unavailable'))
        self.assertEqual(self.client.authenticated(request)[0], 503)
        request.assert_called_once()
        self.login.assert_not_called()

    def test_pending_reply_keeps_identity_until_delivery(self):
        key = (self.client.api_base, self.client.user_name, RP.PROFILE, 'folder')
        self.db.execute('INSERT INTO replies(api,user,profile,folder,id,title,body) '
                        'VALUES (?,?,?,?,?,?,?)',
                        (*key, 'note', '自拟标题', '完整正文'))
        self.db.commit()
        sender = Mock()
        sender.send_block.side_effect = [OSError('offline'), {}]
        with patch.dict(sys.modules, send_text=sender):
            self.assertFalse(codex_watch.send_pending(self.client, self.db, key))
            self.assertEqual(self.db.execute('SELECT id FROM replies').fetchall(), [('note',)])
            self.assertTrue(codex_watch.send_pending(self.client, self.db, key))
        self.assertEqual(self.db.execute('SELECT count(*) FROM replies').fetchone(), (0,))
        first, second = sender.send_block.call_args_list
        self.assertEqual(first, second)
        self.assertEqual(first.kwargs['delivery_id'],
                         'control-' + codex_watch.digest((*key, 'note')))
        self.assertEqual(first.kwargs['title'], '自拟标题')
        self.assertEqual(first.args[0], '完整正文')
        self.assertEqual(first.kwargs['model_label'], 'Codex')

    def test_saved_reply_is_delivered_before_new_work(self):
        key = (self.client.api_base, self.client.user_name, RP.PROFILE, 'folder')
        self.db.execute('INSERT INTO replies(api,user,profile,folder,id,title,body) '
                        'VALUES (?,?,?,?,?,?,?)',
                        (*key, 'note', '待补发', '保留正文'))
        self.db.commit()
        sender = Mock()
        with (patch.object(self.client, 'folder_notes', return_value=[]),
              patch.dict(sys.modules, send_text=sender)):
            codex_watch.poll_control(self.client, self.db, 'folder', ['codex'])
        sender.send_block.assert_called_once()
        self.assertEqual(self.db.execute('SELECT count(*) FROM replies').fetchone(), (0,))


if __name__ == '__main__':
    unittest.main()
