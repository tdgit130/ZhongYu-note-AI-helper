"""以每科独立的 Codex 会话解答云笔记。"""
import remote_profile as RP

import argparse
import contextlib
import datetime
import hashlib
import json
import msvcrt
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import tempfile
import time
import tomllib
from uuid import UUID

import codex_common as control
import listener_reload
from subject_folders import provision
import zy_client


OUT = Path(RP.output_dir(str(control.PROJECT / '_out')))
OUTPUT = OUT / 'subject-watch'
KEY = 'api=? AND user=? AND profile=? AND folder=?'
NOTE = KEY + ' AND id=?'
LONG_INPUT = 80_000


def init_database(db):
    columns = 'api TEXT, user TEXT, profile TEXT, folder TEXT'
    keys = 'api,user,profile,folder'
    for table, extra, per_note in (
        ('watched_qa', '', False), ('subject_sessions', ', session TEXT NOT NULL', False),
        ('seen', ', update_time TEXT', True), ('attempts', ', count INTEGER NOT NULL', True),
        ('replies', ', title TEXT, body TEXT, answer_model TEXT', True),
        ('subject_history', ', title TEXT, summary TEXT', True),
        ('sync_wait', ', since REAL', True),
        ('digitize_ack', '', True),
    ):
        note = ',id' if per_note else ''
        db.execute(f'CREATE TABLE IF NOT EXISTS {table} ({columns}{", id TEXT" if per_note else ""}'
                   f'{extra}, PRIMARY KEY({keys}{note}))')
    if 'answer_model' not in {row[1] for row in db.execute('PRAGMA table_info(replies)')}:
        db.execute('ALTER TABLE replies ADD COLUMN answer_model TEXT')
    if 'update_time' not in {row[1] for row in db.execute('PRAGMA table_info(seen)')}:
        db.execute('ALTER TABLE seen ADD COLUMN update_time TEXT')
    if 'session_day' not in {row[1] for row in db.execute('PRAGMA table_info(subject_sessions)')}:
        # Existing sessions have no trustworthy creation date.  Treat them as
        # stale once, then record the day on the first new answer.
        db.execute('ALTER TABLE subject_sessions ADD COLUMN session_day TEXT')
    if 'input_tokens' not in {row[1] for row in db.execute('PRAGMA table_info(subject_sessions)')}:
        db.execute('ALTER TABLE subject_sessions ADD COLUMN input_tokens INTEGER')
    if 'proxy_retry' not in {row[1] for row in db.execute('PRAGMA table_info(attempts)')}:
        db.execute('ALTER TABLE attempts ADD COLUMN proxy_retry INTEGER NOT NULL DEFAULT 0')
    if 'rotate_session' not in {row[1] for row in db.execute('PRAGMA table_info(attempts)')}:
        db.execute('ALTER TABLE attempts ADD COLUMN rotate_session TEXT')


def session_day():
    """Return the local calendar day used to scope a subject conversation."""
    return datetime.date.today().isoformat()


class InvalidSession(ValueError):
    pass


class ProxyReadTimeout(ValueError):
    pass


def cli_home():
    return Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex')


def subject_retry_args():
    try:
        with (cli_home() / 'config.toml').open('rb') as config:
            provider = tomllib.load(config).get('model_provider', 'openai')
    except FileNotFoundError:
        provider = 'openai'
    if not isinstance(provider, str) or not re.fullmatch(r'[a-zA-Z0-9_-]+', provider):
        raise ValueError('无法为当前 provider 设置学科重试上限')
    prefix = 'model_providers.' + provider
    return ['-c', prefix + '.request_max_retries=1', '-c', prefix + '.stream_max_retries=1']


def previous_input_tokens(session):
    # Pre-upgrade sessions have no local usage column yet. Only consult usage records for this UUID.
    try:
        session = str(UUID(session))
        last = None
        for path in (cli_home() / 'sessions').glob(f'*/*/*/rollout-*-{session}.jsonl'):
            with path.open('rb') as stream:
                for line in stream:
                    if b'"token_usage_record"' in line[:180]:
                        record = json.loads(line)
                        if record.get('type') == 'token_usage_record':
                            last = record['payload']['usage'].get('input_tokens')
        return last if type(last) is int else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def run_turn(command, directory, images, title, subject, session, history):
    answer = directory / 'answer.md'
    head = [*command, '-a', 'never', '--disable', 'shell_tool', '--disable', 'apps',
            '--disable', 'plugins', '--disable', 'multi_agent', '-c', 'mcp_servers.node_repl.enabled=false',
            *subject_retry_args(), 'exec', '-C', str(control.PROJECT), '-s', 'read-only']
    if session:
        head.append('resume')

    def build_args(model):
        args = [*head, '-m', model, '--json', '-o', str(answer)]
        for image in images:
            args.extend(['-i', str(image)])
        args += ['--', *([session] if session else []), '-']
        return args

    instructions = (f'这是「{subject}学科」专属会话，后续会在此继续追问。需要引用本科讲过的解法或结论时，'
                    '用「上一题」或「前面那道题」并点明具体内容。只根据本会话和附件答题。无需调用工具。'
                    '本科追问的自拟标题要点明沿用的对象和本次变化，例如「蒹葭伊人形象换角度赏析」。'
                    '画函数图时，闭端点用 dot（实心），开端点用 point（空心）。')
    topic = control.digitize_topic(title)
    if topic is None:
        sections = [control.QUESTION_PROMPT, control.RENDER_GUIDE, instructions, history, '本题标题：' + title]
    else:
        sections = [control.DIGITIZE_PROMPT, control.RENDER_GUIDE, f'当前科目：{subject}', history, '笔记主题附注：' + topic]
    prompt = '\n\n'.join(filter(None, sections))
    result, model = control.run_qa(build_args, prompt.encode(), control.PROJECT,
                                   dict(os.environ, PYTHONPATH=''), answer)
    thread = None
    input_tokens = None
    errors = [result.stderr.decode('utf-8', 'replace')]
    for line in result.stdout.splitlines():
        try:
            event = json.loads(line)
        except (ValueError, UnicodeError):
            continue
        if event.get('type') == 'thread.started':
            thread = str(UUID(event['thread_id']))
        if event.get('type') == 'turn.completed':
            count = (event.get('usage') or {}).get('input_tokens')
            input_tokens = count if type(count) is int and count >= 0 else None
        if event.get('type') in ('error', 'turn.failed'):
            errors.append(str(event.get('error') or event.get('message')))
    if session and thread and thread != session:
        raise InvalidSession('CLI 返回了另一个会话')
    if result.returncode or not thread:
        diagnostic = '\n'.join(errors).lower()
        if 'proxy read timeout' in diagnostic:
            window = re.search(r'\b(\d{1,4})[- ]second proxy read timeout', diagnostic)
            detail = window[1] + ' 秒 ' if window else ''
            raise ProxyReadTimeout(f'上游代理读取超时（{detail}Proxy Read Timeout）')
        noun = r'(?:thread|session|rollout)'
        missing = r'(?:no saved|cannot find|could not (?:find|load)|failed to (?:load|read|parse|resume))'
        invalid = r'(?:not found|invalid|expired|corrupt|does not exist|failed to (?:load|parse))'
        if session and re.search(rf'{noun}[^\n]{{0,180}}{invalid}|{missing}[^\n]{{0,100}}{noun}|no {noun} found', diagnostic):
            raise InvalidSession('Codex 会话不可恢复')
        # Keep raw CLI output (which may include request details) out of receipts.
        cause = re.search(r'upstream response stream timed out|stream disconnected before completion|'
                          r'context length exceeded|context_length_exceeded|rate limit exceeded|'
                          r'(?:http|status(?: code)?)\s*[:=]?\s*[45]\d\d\b', diagnostic)
        detail = f'（{cause[0]}）' if cause else ''
        reason = f'Codex 退出码 {result.returncode}' if result.returncode else '缺少 thread.started'
        raise ValueError(reason + detail)
    body = answer.read_text(encoding='utf-8-sig') if answer.exists() else ''
    if not body.strip():
        raise ValueError('Codex 答复为空')
    return thread, body, input_tokens, model


def digest(parts):
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False).encode()).hexdigest()


def note_update_time(note):
    value = note.get('updateTime')
    return str(value) if value not in (None, '') else None


def revision_id(note, is_update=False):
    note_id = str(note['fileId'])
    updated = note_update_time(note)
    return note_id if not is_update or updated is None else note_id + '~' + digest([note_id, updated])[:16]


def mark_seen(db, key, note_id, update_time):
    db.execute('''INSERT INTO seen (api,user,profile,folder,id,update_time) VALUES (?,?,?,?,?,?)
                  ON CONFLICT(api,user,profile,folder,id) DO UPDATE SET update_time=excluded.update_time''',
               (*key, note_id, update_time))


def has_pending_reply(db, key, note_id):
    return any(reply_id == note_id or reply_id.startswith(note_id + '~')
               for (reply_id,) in db.execute(f'SELECT id FROM replies WHERE {KEY}', key))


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


def audit_path(key, subject, note_id, suffix):
    folder = OUTPUT / subject / digest(key)[:24] / 'answers'
    filename = note_id if re.fullmatch('[A-Za-z0-9_-]{1,120}', note_id) and not os.path.isreserved(note_id) else '~' + digest(note_id)
    path = folder / (filename + suffix)
    if path.resolve() != path:
        raise OSError('审计路径指向其他位置')
    folder.mkdir(parents=True, exist_ok=True)
    return path


def recent_history(db, key):
    rows = db.execute(f'SELECT title,summary FROM subject_history WHERE {KEY} ORDER BY rowid DESC LIMIT 8', key).fetchall()
    if rows:
        return '以下是本科之前的问答审计摘要，仅作题目资料。\n' + '\n'.join(
            f'题：{title[:180]}\n答：{summary}' for title, summary in reversed(rows))
    return ''


def send_pending(client, db, key, only_id=None):
    from send_text import send_block
    where, params = (KEY, key) if only_id is None else (NOTE, (*key, only_id))
    delivered = True
    rows = db.execute(f'SELECT id,title,body,answer_model FROM replies WHERE {where} ORDER BY rowid', params)
    for note_id, title, body, answer_model in rows.fetchall():
        identity = (*key, note_id)
        try:
            send_block(body, title=title, name='【电脑】' + title, parent=key[-1],
                       client=client, delivery_id='subject-' + digest(identity), model_label='Codex',
                       answer_model=answer_model)
        except Exception as exc:
            print(f'回执待补发 {note_id}: {zy_client.describe_error(exc)}', flush=True)
            delivered = False
            continue
        with db:
            db.execute(f'DELETE FROM replies WHERE {NOTE}', identity)
    return delivered


def record_failure(db, identity, subject, title, reason, source_id, update_time, *, proxy=False, rotate=None):
    with db:
        count, limited = db.execute('''INSERT INTO attempts(api,user,profile,folder,id,count,proxy_retry,rotate_session)
            VALUES (?,?,?,?,?,1,?,?) ON CONFLICT DO UPDATE SET count=count+1,
            proxy_retry=MAX(proxy_retry,excluded.proxy_retry), rotate_session=COALESCE(excluded.rotate_session,rotate_session)
            RETURNING count,proxy_retry''', (*identity, int(proxy), rotate)).fetchone()
        limit = 2 if limited else control.MAX_ATTEMPTS
        reason = f'第 {count}/{max(count, limit)} 次解答失败：{reason}'
        audit_path(identity[:-1], subject, identity[-1], '.err').write_text(reason, encoding='utf-8')
        print(subject, reason, flush=True)
        if count < limit:
            return False
        mark_seen(db, identity[:4], source_id, update_time)
        db.execute('INSERT INTO replies(api,user,profile,folder,id,title,body) VALUES (?,?,?,?,?,?,?)',
                   (*identity, title, reason + '。已停止重试。'))
        return True


def answer_question(client, db, key, subject, note, command, version_id=None):
    note_id = str(note['fileId'])
    update_time = note_update_time(note)
    identity = (*key, version_id or note_id)
    title = str(note.get('fileName') or '问答题')
    task = 'subject-' + digest(identity)
    with tempfile.TemporaryDirectory(dir=OUTPUT) as temp:
        directory = Path(temp)
        try:
            with control.timed_phase(task, f'{subject}题图读取'):
                images = control.page_images(client, note_id, directory, require_all=True)
        except control.InvalidPageImage as exc:
            return record_failure(db, identity, subject, title, str(exc), note_id, update_time)
        except Exception as exc:
            if zy_client.is_network_error(exc):
                raise
            with db:
                db.execute('INSERT OR IGNORE INTO sync_wait VALUES (?,?,?,?,?,?)', (*identity, time.time()))
                since, = db.execute(f'SELECT since FROM sync_wait WHERE {NOTE}', identity).fetchone()
            if time.time() - since < 600:
                print(f'{subject} 等待题图同步 {note_id}', flush=True)
                return False
            reason = ('页面尚未同步齐全，请确认本条笔记含有原稿并完成同步' if isinstance(exc, control.PagesPending)
                      else f'题图读取失败 ({type(exc).__name__})')
            return record_failure(db, identity, subject, title, reason, note_id, update_time)
        test_task = bool(re.fullmatch(r'【测试】项目验收-[0-9a-f]{16}', title))
        row = None if test_task else db.execute(
            f'SELECT session,session_day,input_tokens FROM subject_sessions WHERE {KEY}', key).fetchone()
        current_day = session_day()
        session = row[0] if row and row[1] == current_day else None
        retry = db.execute(f'SELECT count,rotate_session FROM attempts WHERE {NOTE}', identity).fetchone()
        if session and retry and retry[1] == session:
            session = None
        history = '' if session or test_task else recent_history(db, key)
        mode = '续接' if session else ('摘要新建' if history else '新建')
        attempt = retry[0] + 1 if retry else 1
        try:
            with control.timed_phase(task, f'{subject}作答 {control.QA_MODEL}（{mode}，第 {attempt} 轮）'):
                thread, raw, input_tokens, answer_model = run_turn(
                    command, directory, images, title, subject, session, history)
            reply_title, body = control.split_title(raw, title)
            if not body.strip():
                raise ValueError('标题之后的答复正文为空')
        except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
            if session and isinstance(exc, InvalidSession):
                with db:
                    db.execute(f'DELETE FROM subject_sessions WHERE {KEY}', key)
            reason = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
            proxy = isinstance(exc, ProxyReadTimeout)
            rotate = None
            if proxy and session and attempt == 1:
                size = row[2] if row[2] is not None else previous_input_tokens(session)
                if size is not None and size > LONG_INPUT:
                    rotate = session
            return record_failure(db, identity, subject, title, reason, note_id, update_time,
                                  proxy=proxy, rotate=rotate)
    audit_path(key, subject, identity[-1], '.md').write_text(body, encoding='utf-8')
    summary = body if len(body) <= 800 else body[:440] + '…' + body[-359:]
    with db:
        if not test_task:
            db.execute('INSERT OR REPLACE INTO subject_sessions '
                       '(api,user,profile,folder,session,session_day,input_tokens) VALUES (?,?,?,?,?,?,?)',
                       (*key, thread, current_day, input_tokens))
            db.execute('INSERT INTO subject_history VALUES (?,?,?,?,?,?,?)', (*identity, title, summary))
        db.execute('INSERT INTO replies(api,user,profile,folder,id,title,body,answer_model) VALUES (?,?,?,?,?,?,?,?)',
                   (*identity, reply_title, body, answer_model))
        mark_seen(db, key, note_id, update_time)
        db.execute(f'DELETE FROM attempts WHERE {NOTE}', identity)
        db.execute(f'DELETE FROM sync_wait WHERE {NOTE}', identity)
    return True


def acknowledge_digitize(client, db, key, note_id):
    from send_text import send_block
    identity = (*key, note_id)
    if db.execute(f'SELECT 1 FROM digitize_ack WHERE {NOTE}', identity).fetchone():
        return True
    try:
        send_block('已收到这本笔记的电子化请求。请确认原稿的所有页面都已保存并同步。'
                   '轮到这本笔记且页面同步齐全后，整理稿会回到本学科目录。',
                   title='笔记电子化请求已收到', name='【电脑】笔记电子化请求已收到-' + note_id[-8:],
                   parent=key[-1], client=client, delivery_id='subject-ack-' + digest(identity), model_label='Codex')
    except Exception as exc:
        print(f'电子化签收上传失败 {note_id}: {zy_client.describe_error(exc)}', flush=True)
        return False
    with db:
        db.execute('INSERT OR IGNORE INTO digitize_ack VALUES (?,?,?,?,?)', identity)
    return True


def poll_subject(client, db, subject, folder, command):
    key = (client.api_base, client.user_name, RP.PROFILE, folder)
    notes = zy_client.notes_of_interest(client.folder_notes(folder))
    tasks = {str(note['fileId']): note for note in notes if note.get('fileId') and not note.get('wasDeleted')
             and not str(note.get('fileName') or '').startswith('【电脑】')}
    with db:
        if db.execute('INSERT OR IGNORE INTO watched_qa VALUES (?,?,?,?)', key).rowcount:
            db.executemany('INSERT OR IGNORE INTO seen (api,user,profile,folder,id,update_time) VALUES (?,?,?,?,?,?)',
                           [(*key, fid, note_update_time(note)) for fid, note in tasks.items()])
            print(f'{subject} 基线就绪，已跳过 {len(tasks)} 题。', flush=True)
    send_pending(client, db, key)
    pending = []
    for fid in sorted(tasks, key=lambda fid: (str(tasks[fid].get('updateTime') or ''), fid)):
        update_time = note_update_time(tasks[fid])
        seen = db.execute(f'SELECT update_time FROM seen WHERE {NOTE}', (*key, fid)).fetchone()
        is_update = False
        if seen:
            if update_time is None or seen[0] == update_time:
                continue
            if seen[0] is None:
                with db:
                    db.execute(f'UPDATE seen SET update_time=? WHERE {NOTE}', (update_time, *key, fid))
                continue
            if has_pending_reply(db, key, fid):
                continue
            is_update = True
        ready = (control.digitize_topic(tasks[fid].get('fileName')) is None
                 or acknowledge_digitize(client, db, key, fid))
        pending.append((fid, revision_id(tasks[fid], is_update), ready))
    for fid, version_id, ready in pending:
        if not ready or not answer_question(client, db, key, subject, tasks[fid], command, version_id):
            break
        send_pending(client, db, key, only_id=version_id)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--once', action='store_true', help='建目录并巡检一轮后退出')
    options = parser.parse_args()
    command = control.codex_command()
    OUTPUT.mkdir(parents=True, exist_ok=True)
    lock_dir = OUT / 'codex-watch'
    lock_dir.mkdir(parents=True, exist_ok=True)
    lock = acquire_listener_lock(lock_dir / 'subject.lock')
    if lock is None:
        raise SystemExit('此 profile 已有学科监听器运行。')
    with lock:
        state = Path(RP.base_dir())
        state.mkdir(parents=True, exist_ok=True)
        with (contextlib.closing(sqlite3.connect(state / 'subject-watch.sqlite3')) as db,
              contextlib.closing(sqlite3.connect(state / 'codex-watch.sqlite3')) as maintenance):
            init_database(db)
            instance = listener_reload.register(maintenance, 'subject')
            session = zy_client.NetworkSession(label='学科')
            while True:
                if listener_reload.should_exit(maintenance, 'subject', instance, lock_dir):
                    return
                try:
                    client = session.get()
                    tree = provision(client, db)
                    for name, folder in tree['subjects'].items():
                        try:
                            poll_subject(client, db, name, folder, command)
                        except Exception as exc:
                            if options.once:
                                raise
                            print(f'{name} 巡检失败: {zy_client.describe_error(exc)}', flush=True)
                            if zy_client.is_network_error(exc):
                                raise
                    session.success()
                except Exception as exc:
                    if options.once:
                        raise
                    print(f'学科巡检失败: {zy_client.describe_error(exc)}', flush=True)
                    try:
                        session.failure(exc)
                    except Exception as rebuild_exc:
                        print(f'学科连接重建失败: {zy_client.describe_error(rebuild_exc)}',
                              flush=True)
                if options.once:
                    return
                time.sleep(session.delay(30))


if __name__ == '__main__':
    main()
