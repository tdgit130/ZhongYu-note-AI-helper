"""Coordinate a safe listener restart through the existing guard process."""
import errno
import msvcrt
import os
import uuid


TARGETS = {
    '学科': ('subject',),
    '控制': ('control',),
    '全部': ('control', 'subject'),
}


def init(db):
    db.execute('CREATE TABLE IF NOT EXISTS listener_instances '
               '(role TEXT PRIMARY KEY, instance TEXT, pid INTEGER)')
    db.execute('''CREATE TABLE IF NOT EXISTS listener_reloads (
        api TEXT, user TEXT, profile TEXT, folder TEXT, id TEXT, role TEXT,
        instance TEXT, old_pid INTEGER,
        PRIMARY KEY(api,user,profile,folder,id,role))''')


def register(db, role):
    instance = uuid.uuid4().hex
    with db:
        init(db)
        db.execute('INSERT OR REPLACE INTO listener_instances VALUES (?,?,?)',
                   (role, instance, os.getpid()))
    return instance


def guard_running(directory):
    try:
        handle = (directory / 'guard.lock').open('rb')
    except FileNotFoundError:
        return False
    with handle:
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            if exc.errno == errno.EACCES:
                return True
            raise
    return False


def enqueue(db, identity, target, directory):
    roles = TARGETS.get(target)
    reason = ''
    if not roles:
        reason = '请使用 /重启监听器 学科、/重启监听器 控制 或 /重启监听器 全部。'
    elif not guard_running(directory):
        reason = '此账号的守护进程未持锁，请先在电脑上检查 guard 状态。'
    else:
        current = dict((role, (instance, pid)) for role, instance, pid
                       in db.execute('SELECT * FROM listener_instances'))
        if any(role not in current for role in roles):
            reason = '目标监听器尚未登记，请先在电脑上检查监听器状态。'
    with db:
        db.execute('INSERT INTO seen VALUES (?,?,?,?,?)', identity)
        if reason:
            db.execute('INSERT INTO replies(api,user,profile,folder,id,title,body) '
                       'VALUES (?,?,?,?,?,?,?)',
                       (*identity, '监听器重启未受理', reason))
        else:
            db.executemany('INSERT INTO listener_reloads '
                           'VALUES (?,?,?,?,?,?,?,?)',
                           [(*identity, role, *current[role]) for role in roles])
            db.execute('INSERT INTO replies(api,user,profile,folder,id,title,body) '
                       'VALUES (?,?,?,?,?,?,?)',
                       (*identity, '监听器重启已排队',
                        '本条回执上传成功后，当前巡检轮次结束；guard 将重新拉起目标监听器。'))


def should_exit(db, role, instance, directory):
    if not db.execute('SELECT 1 FROM listener_reloads WHERE role=? AND instance=? LIMIT 1',
                      (role, instance)).fetchone() or not guard_running(directory):
        return False
    return bool(db.execute('SELECT 1 FROM listener_reloads r LEFT JOIN replies q '
                           'USING(api,user,profile,folder,id) '
                           'WHERE r.role=? AND r.instance=? AND q.id IS NULL LIMIT 1',
                           (role, instance)).fetchone())


def finish(db, key):
    jobs = {}
    for fid, role, old, current, changed in db.execute(
            '''SELECT r.id,r.role,r.old_pid,i.pid,i.instance<>r.instance
               FROM listener_reloads r LEFT JOIN listener_instances i USING(role)
               WHERE r.api=? AND r.user=? AND r.profile=? AND r.folder=?
               ORDER BY r.id,r.role''', key):
        jobs.setdefault(fid, []).append((role, old, current, changed))
    for fid, rows in jobs.items():
        if not all(row[3] for row in rows):
            continue
        body = '\n\n'.join(
            f'{role} 已重新取得监听锁，原 PID {old}，新 PID {current}。'
            for role, old, current, _ in rows)
        with db:
            db.execute('INSERT INTO replies(api,user,profile,folder,id,title,body) '
                       'VALUES (?,?,?,?,?,?,?)',
                       (*key, fid + '-done', '监听器已完成重启', body))
            db.execute('DELETE FROM listener_reloads '
                       'WHERE api=? AND user=? AND profile=? AND folder=? AND id=?',
                       (*key, fid))
