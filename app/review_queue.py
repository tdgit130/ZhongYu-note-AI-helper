"""逐题重做，提醒按题号、周期和到期日幂等投递。"""
import remote_profile as RP

from datetime import date, datetime, timedelta
import json
from pathlib import Path
import tempfile
import time

from archive_batches import one
from archive_index import PREFIX, digest, encode, label, new_cycle, snapshot
from archive_inventory import cloud
import codex_common
import zy_upload


def next_day(cycle, today):
    start = datetime.fromisoformat(cycle).date()
    elapsed = (today - start).days
    offset = next((value for value in (1, 3, 7) if value > elapsed), 7 * (elapsed // 7 + 1))
    return (start + timedelta(days=offset)).isoformat()


def reference(store, row):
    return (store.note_code(row['gid']) + ' ' + row.get('number', '')).strip()


def grade(store, row, passed):
    if not row['cause']:
        raise ValueError('该题不在重做队列')
    if not passed:
        store.update_review(row, **new_cycle(row['cause']))
    elif row['passes'] >= 1:
        store.update_review(row, cause='', passes=2, due='', cycle='')
    else:
        store.update_review(row, passes=1, due=next_day(row['cycle'], date.today()))


def update_titles(client, store, gid):
    group = store.members(gid)
    if any(row['absence'] or row['protected'] or row['busy'] or row['hold'] or row['state'] != '已答' for row in group):
        return False
    for row in group:
        if row['role'] != '回执':
            continue
        old = row['title']
        title = PREFIX.sub('', old.removeprefix('【电脑】'))
        name = f'【{label(row)}】' + title
        if name == old:
            continue
        note = one(client, row['actual'], row['fid'])
        if not note or snapshot(note) != json.loads(row['stamp']) or not note.get('fileUrl'):
            return False
        with store.db:
            store.set('rename:' + row['fid'], [row['stamp'], name])
        zy_upload.rename_note(client, row['fid'], name, expected=note)
        result = one(client, row['actual'], row['fid'])
        if not result or result['fileName'] != name or result['fileUrl'] != note['fileUrl']:
            raise ValueError('回执改名后核验失败')
        with store.db:
            store.db.execute('UPDATE archive_notes SET title=?,stamp=? WHERE scope=? AND fid=?',
                             (name, encode(snapshot(result)), store.scope, row['fid']))
            store.set('rename:' + row['fid'], None)
    with store.db:
        if label(store.find(gid)) == label(group[0]):
            store.set('prefix:' + gid, False)
    return True


def remind(client, store, row, folder, output):
    from send_text import send_block
    gid = row['gid']
    group = store.members(gid)
    if row['absence'] or any(member['protected'] or member['actual'] != folder or member['busy'] or member['hold'] for member in group):
        return
    latest = next((member for member in group if member['role'] == '回执'), row)
    title = PREFIX.sub('', latest['title'].removeprefix('【电脑】'))
    number = row.get('number', '')
    with store.db:
        ref = reference(store, row)
    if number:
        title = f'第{number}题 ' + ('、'.join(row.get('points', [])[:2]) or title)
    name = '【重做】' + title
    identity = [store.scope, gid, row['cycle'], row['due']]
    delivery = 'review-' + digest(identity + ([number] if number else []))
    task = f'只重做第 {number} 题' if number else '请独立重做'
    body = (f"原题：{row['title']}\n\n{task}，写出完整演算。笔记及题号 `{ref}`。\n\n"
            f"已连续通过 {row['passes']} 次。在本科新建 `/重做 {ref}` 并上传演算。也可在控制目录提交 `/重做 通过 {ref}` 或 `/重做 未通过 {ref}`。")

    def unchanged():
        current = store.find(gid)
        return current and any(item == row for item in store.reviews(current))

    with tempfile.TemporaryDirectory(dir=output) as temp:
        pages = codex_common.page_images(client, gid, Path(temp), require_all=True)
        if row.get('pages') and max(row['pages']) <= len(pages):
            pages = [pages[page - 1] for page in row['pages']]
        if not unchanged():
            return
        result = send_block(body, title=title, name=name, parent=folder, client=client, delivery_id=delivery,
                            model_label='Codex', appendix=pages)
    with store.db:
        store.register(dict(type=12, fileName=name, fileId=result['fileId']), folder, row['subject'], gid, '提醒')
        if unchanged():
            store.update_review(row, due=next_day(row['cycle'], date.today()))


def maintain(client, store, tree, output):
    if not store.get('folders'):
        return
    if time.time() - store.get('last_check', 0) >= 120:
        cloud(client, store)
        with store.db:
            store.set('last_check', time.time())
    for row in store.rows("role='原题' AND state='已答' AND a.absence IS NULL"):
        try:
            if store.get('prefix:' + row['gid']):
                update_titles(client, store, row['gid'])
            for target in store.reviews(row):
                if target['due'] and target['due'] <= date.today().isoformat():
                    remind(client, store, target, tree['subjects'][row['subject']], output)
        except Exception as exc:
            print(f"{row['subject']} 重做任务待复核或重试 {type(exc).__name__}", flush=True)
