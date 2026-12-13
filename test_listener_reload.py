import sqlite3
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

from app import listener_reload


class ReloadTests(unittest.TestCase):
    def test_enqueue_records_roles_and_requires_guard(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.execute('CREATE TABLE seen (api,user,profile,folder,id,PRIMARY KEY(api,user,profile,folder,id))')
        db.execute('CREATE TABLE replies (api,user,profile,folder,id,title,body,PRIMARY KEY(api,user,profile,folder,id))')
        listener_reload.init(db)
        db.executemany('INSERT INTO listener_instances VALUES (?,?,?)',
                       [('control', 'old-control', 10), ('subject', 'old-subject', 11)])
        with tempfile.TemporaryDirectory() as temp, patch.object(listener_reload, 'guard_running', return_value=True):
            key = ('api', 'user', 'default', 'folder')
            listener_reload.enqueue(db, (*key, 'request'), '全部', Path(temp))
        rows = db.execute('SELECT role,instance,old_pid FROM listener_reloads ORDER BY role').fetchall()
        self.assertEqual(rows, [('control', 'old-control', 10), ('subject', 'old-subject', 11)])

    def test_finish_waits_for_new_instances(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.execute('CREATE TABLE replies (api,user,profile,folder,id,title,body,PRIMARY KEY(api,user,profile,folder,id))')
        listener_reload.init(db)
        key = ('api', 'user', 'default', 'folder')
        db.execute('INSERT INTO listener_reloads VALUES (?,?,?,?,?,?,?,?)', (*key, 'request', 'control', 'old', 10))
        db.execute('INSERT OR REPLACE INTO listener_instances VALUES (?,?,?)', ('control', 'new', 20))
        listener_reload.finish(db, key)
        self.assertIn('新 PID 20', db.execute('SELECT body FROM replies').fetchone()[0])


if __name__ == '__main__':
    unittest.main()
