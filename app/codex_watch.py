"""把控制文件夹里的每条非【电脑】笔记当作一道普通学科题作答。"""
import remote_profile as RP

import argparse
import contextlib
import hashlib
import json
import msvcrt
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import tempfile
import time

import codex_common as control
import control_commands
import listener_reload
import project_acceptance
import zy_client


OUT = Path(RP.output_dir(str(control.PROJECT / '_out')))
OUTPUT = OUT / 'codex-watch'
KEY = 'api=? AND user=? AND profile=? AND folder=?'
NOTE = KEY + ' AND id=?'


def _columns(db, table):
    return {row[1] for row in db.execute(f'PRAGMA table_info({table})')}


def _create_tables(db):
    columns = 'api TEXT, user TEXT, profile TEXT, folder TEXT'
    keys = 'api,user,profile,folder'
    for table, extra, per_note in (
        ('watched_qa', '', False),
        ('seen', '', True),
        ('project_acknowledged', '', True),
        ('digitize_acknowledged', '', True),
        ('attempts', ', count INTEGER NOT NULL', True),
        ('replies', ', title TEXT, body TEXT, image TEXT', True),
        ('sync_wait', ', since REAL', True),
        ('project_history', ', request TEXT, session TEXT, summary TEXT', True),
        ('project_jobs', ', plan TEXT, target TEXT, task TEXT, started REAL, captured INTEGER DEFAULT 0', True),
    ):
        note = ',id' if per_note else ''
        db.execute(f'CREATE TABLE IF NOT EXISTS {table} ({columns}{", id TEXT" if per_note else ""}'
                   f'{extra}, PRIMARY KEY({keys}{note}))')


def _migrate_legacy(db):
    """旧版 codex-watch 没有 profile 列；保留已见记录，避免升级后重答存量。"""
    present = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if 'seen' not in present or 'profile' in _columns(db, 'seen'):
        return
    legacy = [name for name in ('watched', 'watched_qa', 'seen', 'attempts', 'replies')
              if name in present]
    with db:
        for name in legacy:
            db.execute(f'ALTER TABLE {name} RENAME TO {name}_legacy')
        _create_tables(db)
        if 'watched' in legacy:
            db.execute('INSERT OR IGNORE INTO watched_qa(api,user,profile,folder) '
                       'SELECT api,user,?,folder FROM watched_legacy', (RP.PROFILE,))
        if 'seen' in legacy:
            db.execute('INSERT OR IGNORE INTO seen(api,user,profile,folder,id) '
                       'SELECT api,user,?,folder,id FROM seen_legacy', (RP.PROFILE,))
        if 'attempts' in legacy:
            db.execute('INSERT OR IGNORE INTO attempts(api,user,profile,folder,id,count) '
                       'SELECT api,user,?,folder,id,count FROM attempts_legacy', (RP.PROFILE,))
        if 'replies' in legacy:
            db.execute('INSERT OR IGNORE INTO replies(api,user,profile,folder,id,title,body) '
                       'SELECT api,user,?,folder,id,title,body FROM replies_legacy', (RP.PROFILE,))
        for name in legacy:
            db.execute(f'DROP TABLE {name}_legacy')


def init_database(db):
    db.execute('CREATE TABLE IF NOT EXISTS archive_reports(delivery TEXT PRIMARY KEY,batch TEXT)')
    listener_reload.init(db)
    _migrate_legacy(db)
    _create_tables(db)
    if 'image' not in _columns(db, 'replies'):
        with db:
            db.execute('ALTER TABLE replies ADD COLUMN image TEXT')
    if 'appendix' not in _columns(db, 'replies'):
        with db:
            db.execute('ALTER TABLE replies ADD COLUMN appendix TEXT')


def digest(parts):
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False).encode()).hexdigest()


def acquire_listener_lock(path):
    try:
        handle = path.open('a+b')
    except PermissionError:
        return None
    handle.seek(0)
    try:
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        handle.close()
        return None
    return handle


def audit_path(key, note_id, suffix):
    folder = OUTPUT / 'answers'
    filename = (note_id if re.fullmatch('[A-Za-z0-9_-]{1,120}', note_id)
                and not os.path.isreserved(note_id) else '~' + digest(note_id))
    path = folder / (filename + suffix)
    if path.resolve() != path:
        raise OSError('审计路径指向其他位置')
    folder.mkdir(parents=True, exist_ok=True)
    return path


def control_folder(client):
    """定位 Codex学科问答/控制，只接受唯一的同名文件夹。"""
    folder = '0'
    for name in ('Codex学科问答', '控制'):
        matches = [note for note in client.folder_notes(folder)
                   if note.get('fileName') == name and not note.get('wasDeleted')]
        if len(matches) != 1 or str(matches[0].get('type')) != '0':
            raise ValueError(f'请在云端建立并保留唯一的「{name}」目录。')
        child = str(matches[0].get('fileId') or '')
        if child in ('', '0', folder):
            raise ValueError('控制目录 ID 无效。')
        folder = child
    return folder


def run_turn(command, directory, images, title, parsed=None):
    answer = directory / 'answer.md'
    search = parsed is not None and parsed.name == 'search'
    def build_args(model):
        args = [*command, '-a', 'never', '--disable', 'shell_tool', '--disable', 'apps',
                '--disable', 'plugins', '--disable', 'multi_agent',
                '-c', 'mcp_servers.node_repl.enabled=false',
                *(['--search'] if search else []),
                'exec', '-m', model, '-C', str(control.PROJECT), '-s', 'read-only', '--json',
                '-o', str(answer)]
        for image in images:
            args.extend(['-i', str(image)])
        args += ['--', '-']
        return args

    if search:
        prompt = control_commands.SEARCH_PROMPT + '\n\n标题附注：' + parsed.argument
    else:
        topic = control.digitize_topic(title)
        prompt = '\n\n'.join((control.DIGITIZE_PROMPT if topic is not None else control.QUESTION_PROMPT, control.RENDER_GUIDE,
                              'answer.md 由 codex exec 的 -o 参数自动保存；'
                              '你只需给出「标题：…」和正式答复，不要说明写入文件、沙箱、工具或执行过程。',
                              '笔记主题附注：' + topic if topic is not None else '题目标题：' + title))
    result, _ = control.run_qa(build_args, prompt.encode(), control.PROJECT,
                               dict(os.environ, PYTHONPATH=''), answer, primary_model=control.CONTROL_MODEL)
    errors = [result.stderr.decode('utf-8', 'replace')]
    searched = False
    for line in result.stdout.splitlines():
        try:
            event = json.loads(line)
        except (ValueError, UnicodeError):
            continue
        if not isinstance(event, dict):
            continue
        if event.get('type') == 'item.completed' and (event.get('item') or {}).get('type') == 'web_search':
            searched = True
        if event.get('type') in ('error', 'turn.failed'):
            errors.append(str(event.get('error') or event.get('message')))
    if result.returncode:
        detail = '\n'.join(filter(None, errors)).strip().lower()
        raise ValueError(f'Codex 退出码 {result.returncode}'
                         + (f'：{detail[:400]}' if detail else '。'))
    body = answer.read_text(encoding='utf-8-sig') if answer.exists() else ''
    if not body.strip():
        raise ValueError('Codex 答复为空')
    if search:
        body = body.strip()
        if body == control_commands.SEARCH_NO_QUERY:
            return '标题：笔记搜索内容需要补充\n\n' + control_commands.SEARCH_NO_QUERY
        if not searched:
            raise ValueError('未确认实时联网搜索已完成，请检查 Codex 搜索服务')
    return body


def project_context(db, key):
    rows = db.execute(f'SELECT request,session,summary FROM project_history WHERE {KEY} '
                      'ORDER BY rowid DESC LIMIT 8', key).fetchall()
    if not rows:
        return None, ''
    history = '\n'.join(f'要求：{request}\n结果：{summary}' for request, _, summary in reversed(rows))
    return rows[0][1], '以下是本控制文件夹最近的项目记录，仅作背景资料。\n' + history


def advance_project_jobs(client, db, key, command):
    rows = db.execute(f'SELECT id,plan,target,task,started,captured FROM project_jobs WHERE {KEY} '
                      'ORDER BY rowid', key).fetchall()
    for note_id, raw_plan, target, task, started, captured in rows:
        identity = (*key, note_id)
        if not captured:
            appendix = None
            warning = ''
            try:
                path = audit_path(key, digest(identity), '.desktop.png')
                control_commands.frame_screenshot(control_commands.desktop_control.capture_screen(), path)
                appendix = str(path)
            except Exception as exc:
                warning = f'\n\n桌面截图失败（{type(exc).__name__}）。'
            with db:
                db.execute(f'UPDATE replies SET appendix=?,body=body||? WHERE {NOTE}',
                           (appendix, warning, *identity))
                db.execute(f'UPDATE project_jobs SET captured=1 WHERE {NOTE}', identity)
        plan = json.loads(raw_plan)
        if not plan:
            request, summary = db.execute(f'SELECT request,summary FROM project_history WHERE {NOTE}',
                                          identity).fetchone()
            try:
                plan = project_acceptance.recover_plan(command, OUTPUT, request, summary)
            except (ValueError, OSError, subprocess.TimeoutExpired):
                plan = None
            if plan:
                with db:
                    db.execute(f'UPDATE project_jobs SET plan=? WHERE {NOTE}',
                               (json.dumps(plan, ensure_ascii=False), *identity))
        if plan == {'mode': 'direct'}:
            report = '本次以执行正文中的实际操作结果为准。'
        elif not plan:
            report = '无法验收。项目执行器未给出有效的学科题和核对标准。'
        else:
            expired = time.time() - started >= 1800
            try:
                review = project_acceptance.advance(client, db, key, note_id, plan, target, task,
                                                    command, OUTPUT, digest, NOTE) if task or not expired else None
            except Exception as exc:
                if not expired:
                    print(f'学科验收待重试 {note_id}: {type(exc).__name__}', flush=True)
                    continue
                review = f'无法确认。读取或复核超时（{type(exc).__name__}）。'
            if review is None and not expired:
                continue
            report = (f'学科：{plan["subject"]}\n\n测试题：{plan["question"]}\n\n预期：{plan["expected"]}\n\n'
                      + (review or '无法确认。30 分钟内未取得学科回执，请检查学科监听器及云端同步。')
                      + '\n\n此结论仅核对当前学科监听器的答题回执。文件、程序及云端操作的结果见执行正文。')
        with db:
            db.execute(f'UPDATE project_history SET summary=summary||? WHERE {NOTE}',
                       ('\n学科验收：' + report[-800:], *identity))
            db.execute(f'UPDATE replies SET body=body||? WHERE {NOTE}',
                       ('\n\n## 学科验收\n\n' + report, *identity))
            body, = db.execute(f'SELECT body FROM replies WHERE {NOTE}', identity).fetchone()
            audit_path(key, note_id, '.md').write_text(body, encoding='utf-8')
            db.execute(f'DELETE FROM project_jobs WHERE {NOTE}', identity)


def send_pending(client, db, key):
    from send_text import send_block
    for note_id, title, body, image, appendix in db.execute(
            f'SELECT id,title,body,image,appendix FROM replies WHERE {KEY} AND id NOT IN '
            f'(SELECT id FROM project_jobs WHERE {KEY}) ORDER BY rowid', (*key, *key)).fetchall():
        identity = (*key, note_id)
        try:
            delivery_id = 'control-' + digest(identity)
            if image:
                from zy_upload import upload_note_page
                path = Path(image).resolve()
                if OUTPUT.resolve() not in path.parents:
                    raise OSError('截图回执路径不在输出目录')
                if not path.is_file():
                    raise OSError('截图回执文件不存在')
                base = title if title.startswith('截屏') else '截屏-' + title
                name = zy_client.safe_name('【电脑】Codex' + base)
                upload_note_page(
                    client, path, name, parent_id=key[-1],
                    progress=lambda *args: None, keep_source=True,
                    delivery_id=delivery_id)
            else:
                extras = {}
                if appendix:
                    path = Path(appendix).resolve()
                    if OUTPUT.resolve() not in path.parents or not path.is_file():
                        raise OSError('项目截图附页不可用')
                    extras['appendix'] = str(path)
                result = send_block(body, title=title, name='【电脑】Codex回复-' + title,
                                    parent=key[-1], client=client,
                                    delivery_id=delivery_id, model_label='Codex', **extras)
                report = db.execute('SELECT batch FROM archive_reports WHERE delivery=?', (delivery_id,)).fetchone()
                if report:
                    import archive_batches
                    import archive_index
                    with archive_index.opened(client) as store:
                        archive_batches.ready(client, store, report[0], result['fileId'])
        except Exception as exc:
            print(f'回执待补发 {note_id}: {zy_client.describe_error(exc)}', flush=True)
            return False
        with db:
            db.execute('DELETE FROM archive_reports WHERE delivery=?', (delivery_id,))
            db.execute(f'DELETE FROM replies WHERE {NOTE}', identity)
    return True


def record_failure(db, identity, title, reason):
    with db:
        count, = db.execute('''INSERT INTO attempts VALUES (?,?,?,?,?,1) ON CONFLICT DO UPDATE
                               SET count=count+1 RETURNING count''', identity).fetchone()
        reason = f'第 {count}/{control.MAX_ATTEMPTS} 次解答失败：{reason}'
        audit_path(identity[:-1], identity[-1], '.err').write_text(reason, encoding='utf-8')
        print('控制', reason, flush=True)
        if count < control.MAX_ATTEMPTS:
            return False
        db.execute('INSERT INTO seen VALUES (?,?,?,?,?)', identity)
        db.execute('INSERT INTO replies(api,user,profile,folder,id,title,body) '
                   'VALUES (?,?,?,?,?,?,?)',
                   (*identity, title, reason + '。已停止重试。'))
        return True


def answer_question(client, db, key, note, command, parsed=None):
    note_id = str(note['fileId'])
    identity = (*key, note_id)
    title = str(note.get('fileName') or '问答题')
    task = 'control-' + digest(identity)
    with tempfile.TemporaryDirectory(dir=OUTPUT) as temp:
        directory = Path(temp)
        try:
            with control.timed_phase(task, '控制题图读取'):
                images = control.page_images(client, note_id, directory, require_all=True)
        except Exception as exc:
            with db:
                db.execute('INSERT OR IGNORE INTO sync_wait VALUES (?,?,?,?,?,?)',
                           (*identity, time.time()))
                since, = db.execute(f'SELECT since FROM sync_wait WHERE {NOTE}', identity).fetchone()
            if time.time() - since < 600:
                print(f'控制等待题图同步 {note_id}', flush=True)
                return False
            return record_failure(db, identity, title,
                                  f'题图读取失败 ({type(exc).__name__})')
        try:
            with control.timed_phase(task, f'控制作答 {control.CONTROL_MODEL}'):
                raw = run_turn(command, directory, images, title, parsed)
            reply_title, body = control.split_title(raw, title)
            if parsed and parsed.name == 'search' and reply_title == title:
                raise ValueError('搜索回执的自拟标题格式无效')
            if not body.strip():
                raise ValueError('标题之后的答复正文为空')
        except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
            reason = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
            return record_failure(db, identity, title, reason)
    audit_path(key, note_id, '.md').write_text(body, encoding='utf-8')
    with db:
        db.execute('INSERT INTO replies(api,user,profile,folder,id,title,body) '
                   'VALUES (?,?,?,?,?,?,?)',
                   (*identity, reply_title, body))
        db.execute('INSERT INTO seen VALUES (?,?,?,?,?)', identity)
        db.execute(f'DELETE FROM attempts WHERE {NOTE}', identity)
        db.execute(f'DELETE FROM sync_wait WHERE {NOTE}', identity)
    return True


def answer_command(client, db, key, note, command):
    note_id = str(note['fileId'])
    identity = (*key, note_id)
    title = str(note.get('fileName') or '')
    parsed = control_commands.parse_command(title)
    project_done = False
    batch = ''
    with tempfile.TemporaryDirectory(dir=OUTPUT) as temp:
        directory = Path(temp)
        images = []
        if parsed.name == 'project':
            try:
                images = control.page_images(
                    client, note_id, directory, require_all=True, allow_empty=True)
            except Exception as exc:
                with db:
                    db.execute('INSERT OR IGNORE INTO sync_wait VALUES (?,?,?,?,?,?)',
                               (*identity, time.time()))
                    since, = db.execute(
                        f'SELECT since FROM sync_wait WHERE {NOTE}', identity).fetchone()
                if time.time() - since < 600:
                    print(f'控制等待指令页面同步 {note_id}', flush=True)
                    return False
                return record_failure(db, identity, '指令格式错误',
                                      f'指令页面读取失败 ({type(exc).__name__})')
        try:
            session, history = project_context(db, key) if parsed.name == 'project' else (None, '')
            if parsed.name == 'study':
                import archive_commands
                import archive_index
                try:
                    with archive_index.opened(client) as store:
                        heading, body, batch = archive_commands.dispatch(
                            client, store, key[-1], note, parsed.argument, command, OUTPUT)
                    reply = control_commands.Reply(heading, body)
                except ValueError as exc:
                    reply = control_commands.Reply('学科笔记操作未执行', str(exc))
            else:
                reply = control_commands.execute(
                    parsed, codex_command=command, directory=directory, images=images,
                    session=session, history=history, client=client)
            project_done = parsed.name == 'project'
        except control_commands.CommandError as exc:
            reply = control_commands.error_reply(exc)
        except control_commands.SandboxLocked as exc:
            reply = control_commands.Reply('项目沙箱账户已锁定', str(exc))
        except (ValueError, OSError, subprocess.TimeoutExpired, zy_client.ZhongYuError) as exc:
            reason = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
            return record_failure(db, identity, '指令执行失败', reason)
        image_path = None
        if reply.image:
            image_path = audit_path(key, note_id, '.png')
            shutil.copyfile(reply.image, image_path)
    if reply.body.strip():
        audit_path(key, note_id, '.md').write_text(reply.body, encoding='utf-8')
    with db:
        if batch:
            db.execute('INSERT INTO archive_reports VALUES(?,?)', ('control-' + digest(identity), batch))
        if project_done:
            db.execute('INSERT INTO project_history VALUES (?,?,?,?,?,?,?,?)',
                       (*identity, title[:600], reply.thread, reply.body[:1200]))
            db.execute('INSERT INTO project_jobs(api,user,profile,folder,id,plan,started) VALUES (?,?,?,?,?,?,?)',
                       (*identity, json.dumps(reply.plan, ensure_ascii=False), time.time()))
        db.execute('INSERT INTO replies(api,user,profile,folder,id,title,body,image) '
                   'VALUES (?,?,?,?,?,?,?,?)',
                   (*identity, reply.title, reply.body, str(image_path) if image_path else None))
        db.execute('INSERT INTO seen VALUES (?,?,?,?,?)', identity)
        db.execute(f'DELETE FROM attempts WHERE {NOTE}', identity)
        db.execute(f'DELETE FROM sync_wait WHERE {NOTE}', identity)
    return True


def acknowledge_project(client, db, key, note_id, parsed):
    from send_text import send_block
    identity = (*key, note_id)
    if db.execute(f'SELECT 1 FROM project_acknowledged WHERE {NOTE}', identity).fetchone():
        return True
    label = ' '.join(parsed.argument.split())[:32] or '项目指令'
    name = zy_client.safe_name(f'【电脑】已收到项目指令-{label}-{note_id[-8:]}')
    try:
        send_block('电脑已收到这条项目指令，已加入执行队列。完成后会在本文件夹另发正式回执。',
                   title='项目指令已签收', name=name, parent=key[-1], client=client,
                   delivery_id='control-ack-' + digest(identity), model_label='Codex')
    except Exception as exc:
        print(f'项目签收待补发 {note_id}: {zy_client.describe_error(exc)}', flush=True)
        return False
    with db:
        db.execute('INSERT OR IGNORE INTO project_acknowledged VALUES (?,?,?,?,?)', identity)
    return True


def acknowledge_digitize(client, db, key, note_id):
    from send_text import send_block
    identity = (*key, note_id)
    if db.execute(f'SELECT 1 FROM digitize_acknowledged WHERE {NOTE}', identity).fetchone():
        return True
    try:
        send_block('已收到这本笔记的电子化请求。请确认原稿的所有页面都已保存并同步。'
                   '页面同步齐全且轮到这条请求后，整理稿会回到本控制文件夹。',
                   title='笔记电子化请求已收到',
                   name='【电脑】笔记电子化请求已收到-' + note_id[-8:],
                   parent=key[-1], client=client,
                   delivery_id='control-digitize-ack-' + digest(identity), model_label='Codex')
    except Exception as exc:
        print(f'电子化签收待补发 {note_id}: {zy_client.describe_error(exc)}', flush=True)
        return False
    with db:
        db.execute('INSERT OR IGNORE INTO digitize_acknowledged VALUES (?,?,?,?,?)', identity)
    return True


def poll_control(client, db, folder, command):
    key = (client.api_base, client.user_name, RP.PROFILE, folder)
    notes = zy_client.notes_of_interest(client.folder_notes(folder))
    tasks = {str(note['fileId']): note for note in notes
             if note.get('fileId') and not note.get('wasDeleted')
             and not str(note.get('fileName') or '').startswith('【电脑】')}
    with db:
        if db.execute('INSERT OR IGNORE INTO watched_qa VALUES (?,?,?,?)', key).rowcount:
            db.executemany('INSERT OR IGNORE INTO seen VALUES (?,?,?,?,?)',
                           [(*key, fid) for fid in tasks])
            print(f'控制基线就绪，已跳过 {len(tasks)} 题。', flush=True)
    pending = []
    listener_reload.finish(db, key)
    for fid in sorted(tasks, key=lambda fid: (str(tasks[fid].get('updateTime') or ''), fid)):
        if db.execute(f'SELECT 1 FROM seen WHERE {NOTE}', (*key, fid)).fetchone():
            continue
        parsed = control_commands.parse_command(tasks[fid].get('fileName'))
        if parsed and parsed.name == 'reload':
            listener_reload.enqueue(db, (*key, fid), parsed.argument, OUTPUT)
            continue
        if parsed and parsed.name == 'project':
            ack_ready = acknowledge_project(client, db, key, fid, parsed)
        elif parsed and parsed.name == 'digitize':
            ack_ready = acknowledge_digitize(client, db, key, fid)
        else:
            ack_ready = True
        pending.append((fid, parsed, ack_ready))
    advance_project_jobs(client, db, key, command)
    if not send_pending(client, db, key):
        return
    for fid, parsed, ack_ready in pending:
        if not ack_ready:
            break
        if parsed and parsed.name not in ('digitize', 'search'):
            if (parsed.name == 'project' and
                    db.execute(f'SELECT 1 FROM project_jobs WHERE {KEY}', key).fetchone()):
                continue
            handled = answer_command(client, db, key, tasks[fid], command)
            if handled and parsed.name == 'project':
                advance_project_jobs(client, db, key, command)
        else:
            handled = answer_question(client, db, key, tasks[fid], command, parsed)
        if not handled or not send_pending(client, db, key):
            break


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--once', action='store_true', help='建立基线并巡检一轮后退出')
    options = parser.parse_args()
    command = control.codex_command()
    OUTPUT.mkdir(parents=True, exist_ok=True)
    lock = acquire_listener_lock(OUTPUT / 'listener.lock')
    if lock is None:
        raise SystemExit('此 profile 已有控制问答监听器运行。')
    with lock:
        state = Path(RP.base_dir())
        state.mkdir(parents=True, exist_ok=True)
        with contextlib.closing(sqlite3.connect(state / 'codex-watch.sqlite3')) as db:
            init_database(db)
            instance = listener_reload.register(db, 'control')
            session = zy_client.NetworkSession(label='控制')
            folder = None
            while True:
                if listener_reload.should_exit(db, 'control', instance, OUTPUT):
                    return
                try:
                    client = session.get()
                    if folder is None:
                        folder = control_folder(client)
                    poll_control(client, db, folder, command)
                    session.success()
                except Exception as exc:
                    if options.once:
                        raise
                    print(f'控制巡检或回传失败: {zy_client.describe_error(exc)}', flush=True)
                    try:
                        session.failure(exc)
                    except Exception as rebuild_exc:
                        print(f'控制连接重建失败: {zy_client.describe_error(rebuild_exc)}',
                              flush=True)
                if options.once:
                    return
                time.sleep(session.delay(10, cap=60))


if __name__ == '__main__':
    main()
