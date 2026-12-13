"""冻结清单、确认、逐本日志及反向批次。独占模式仅作用于用户指定的批次。"""
import remote_profile as RP

from collections import defaultdict
from datetime import date, datetime
import json
import secrets
import time

import archive_folders as folders
from archive_index import digest, encode, historical, snapshot
from archive_inventory import cloud, display
import zy_client
import zy_upload


def reserve_code(store, batch):
    if not store.get('batch:' + batch):
        raise ValueError('批次不存在')
    for attempt in range(32):
        minimum = 1000 if attempt < 24 else 10000
        code = str(minimum + secrets.randbelow(9 * minimum))
        store.db.execute('INSERT OR IGNORE INTO archive_batch_codes VALUES(?,?,?)', (store.scope, batch, code))
        row = store.db.execute('SELECT code FROM archive_batch_codes WHERE scope=? AND batch=?',
                               (store.scope, batch)).fetchone()
        if row:
            return row[0]
    raise ValueError('暂时无法分配批次短号，请重新预览')


def resolve_batch(store, value):
    if not value.isdecimal():
        return value
    row = store.db.execute('SELECT batch FROM archive_batch_codes WHERE scope=? AND code=?',
                           (store.scope, value)).fetchone()
    if not row:
        raise ValueError('批次短号不存在，请核对预览报告')
    return row[0]


def read_cloud(reader, *args):
    for delay in (2, 6, None):
        try:
            return reader(*args)
        except zy_client.ZhongYuError:
            if delay is None:
                raise
            time.sleep(delay)


def resource_fingerprint(client, fid):
    resources = [row for row in read_cloud(client.get_resources, fid) if folders.active(row)]
    if not resources or any(str(row.get('fileId')) != fid or not row.get('md5') for row in resources):
        raise ValueError('笔记资源校验信息不完整')
    return digest(sorted((str(row.get('pageIndex')), str(row.get('resourceType')), str(row['md5']))
                         for row in resources))


def blocked(group, sources, today, *, recent_snapshot=None, inventory_only=False):
    if any(row['absence'] for row in group):
        return '疑似删除，暂停归档'
    standalone = (inventory_only and len(group) == 1 and group[0]['role'] == '未关联回执'
                  and group[0]['state'] == '关联待复核' and group[0]['fid'] == group[0]['gid'])
    for row in group:
        if row['protected'] or row['hold']:
            return row['protected'] or row['hold']
        if row['busy'] or row['cause']:
            return '处理中' if row['busy'] else '待重做'
        if row['state'] != '已答' and not standalone:
            return row['state']
        if row['kind'] not in folders.kinds(row['subject']):
            return '分类待复核'
        if row['expected'] != row['actual'] or row['actual'] != sources[row['subject']]:
            return '不在学科目录'
        try:
            learned = datetime.fromisoformat(row['learned']).date()
        except ValueError:
            return '学习时间待核对'
        if learned > today:
            return '学习时间待核对'
        if (today - learned).days < 7 and (not recent_snapshot or recent_snapshot.get(row['fid']) != row):
            return '近七天学习'
    if not standalone and not {'原题', '回执'} <= {row['role'] for row in group}:
        return '问答关联不全'
    return ''


def checked(client, store, stamp, exclusive, *, listed_stamp=None):
    if stamp['type'] != '12' or not all(stamp.values()) or not stamp['version'].isdigit():
        return '缺少文件版本或内容地址'
    if exclusive:
        if stamp['version'] != '0' and store.get('verified:' + stamp['fileId']) != stamp and listed_stamp != encode(stamp):
            return '历史版本未确认，仅预览'
        return ''
    if not callable(getattr(client, 'move_if_unchanged', None)) or not callable(getattr(client, 'movement_verified', None)):
        return '云端未验证移动历史和条件写入，仅预览'
    if client.movement_verified(stamp) is not True:
        return '移动历史不明'
    return ''


def tree(client, store, control):
    sources = folders.sources(client, control)
    targets = folders.verify(client, store)
    if (targets != store.get('folders') or sources != store.get('sources')
            or set(sources.values()) & set(targets.values())):
        raise ValueError('学科或资料目录改变，请核对目录 ID')
    return sources, targets


def last_operation(store, fid):
    return store.db.execute('SELECT batch,status,before,after FROM archive_operations WHERE scope=? AND fid=? '
                            "AND status<>'跳过' ORDER BY rowid DESC LIMIT 1", (store.scope, fid)).fetchone()


def still_current(store, row, note):
    if not note or row['stamp'] != encode(snapshot(note)) or row != store.find(row['fid']):
        return False
    return True


def preview(client, store, control, subject, original='', *, exclusive=False, recent_snapshot=None, inventory_only=False):
    if inventory_only and (not recent_snapshot or subject != '全部' or not store.get('open')):
        raise ValueError('全量整理需要已开放批量的六科存量清单')
    if recent_snapshot and (original or not exclusive):
        raise ValueError('存量整理仅适用于本次独占归档预览')
    if original:
        original = resolve_batch(store, original)
    sources, targets = read_cloud(tree, client, store, control)
    if subject not in (*sources, '全部'):
        raise ValueError('预览须指定六科之一或全部')
    notes = read_cloud(cloud, client, store)
    if inventory_only:
        active_ids = {fid for fid, note in notes.items() if str(note['parentId']) in sources.values()}
        if active_ids != set(recent_snapshot) or any(not still_current(store, row, notes[fid])
                                                    for fid, row in recent_snapshot.items()):
            raise ValueError('六科目录内容或本地索引已变化，请重新核对全部文件')
    paths = {value: '学科/' + key for key, value in sources.items()}
    paths.update({value: key for key, value in targets.items()})
    reverse = {}
    if original:
        previous = store.get('batch:' + original)
        if not previous or previous['original'] or previous['control'] != control:
            raise ValueError('找不到对应归档批次')
        exclusive = previous['exclusive']
        for item in reversed(previous['items']):
            fid = item['row']['fid']
            last = last_operation(store, fid)
            if last and last[:2] == (original, '成功'):
                reverse[fid] = (json.loads(last[2])['parentId'], last[3])
        if not reverse:
            raise ValueError('没有可撤销的成功记录')
    grouped = defaultdict(list)
    rows = [store.find(fid) for fid in reverse] if original else store.rows()
    for row in rows:
        if not row:
            raise ValueError('撤销索引缺失')
        if inventory_only and row['fid'] not in recent_snapshot:
            continue
        if original or (not historical(row) and row['role'] != '资料' and subject in (row['subject'], '全部')):
            grouped[row['gid']].append(row)
    batch = ('U' if original else 'A') + secrets.token_hex(5).upper()
    items, lines = [], ['| 标题与文件 ID | 原位置 → 目标 | 考点和状态 | 处理 |', '|---|---|---|---|']
    for gid, group in grouped.items():
        reason = '' if original else blocked(group, sources, date.today(), recent_snapshot=recent_snapshot,
                                             inventory_only=inventory_only)
        if inventory_only and len(store.members(gid)) != len(group):
            reason = '题组成员不全'
        candidates = []
        for row in group:
            fid = row['fid']
            path = f"资料/{row['subject']}/{row['kind']}"
            target = reverse[fid][0] if original else targets.get(path, '')
            if original and (row['absence'] or row['protected'] or row['busy'] or reverse[fid][1] != row['stamp']
                             or target != sources[row['subject']] or row['hold']):
                reason = '归档后发生变动，禁止撤销'
            if not reason and (not target or not still_current(store, row, notes.get(fid))):
                reason = '位置或版本变化'
            scope = {'listed_stamp': row['stamp']} if inventory_only else {}
            if not reason:
                reason = checked(client, store, json.loads(row['stamp']), exclusive, **scope)
            signature = ''
            if not reason and exclusive:
                try:
                    signature = resource_fingerprint(client, fid)
                    if original and store.get('content:' + fid) != signature:
                        reason = '归档后内容已改变'
                except ValueError as exc:
                    reason = str(exc)
            candidates.append(dict(row=row, target=target, signature=signature, **scope))
        if not reason and not original and not store.get('open'):
            if store.get('trial'):
                reason = '等待首批归档和撤销验收'
            elif len(items) + len(group) > 5:
                reason = '首批额度不足，整组候补'
        if not reason:
            items.extend(candidates)
        for item in candidates:
            row = item['row']
            before = paths.get(row['actual'], row['actual'] or '位置不明')
            after = paths.get(item['target'], '待定')
            topics = display('、'.join(json.loads(row['topics'])) or '考点待复核')
            version = f" · 版本 {json.loads(row['stamp'])['version']}" if inventory_only else ''
            lines.append(f"| {display(row['title'])} `{display(row['fid'])}`{version} | {display(before)} → {after} | "
                         f"{topics} · {row['state']} | {reason or '拟移动'} · {row['learned'][:10]} |")
    if inventory_only and {item['row']['fid'] for item in items} != set(recent_snapshot):
        raise ValueError('存量清单无法完整归档，请复核保护、题组和版本')
    plan = dict(items=items, control=control, original=original, state='待投递', batch=batch,
                checksum=digest([items, exclusive, original]), expires=time.time() + 86400, exclusive=exclusive)
    with store.db:
        store.set('batch:' + batch, plan)
        code = reserve_code(store, batch)
    until = datetime.fromtimestamp(plan['expires']).strftime('%Y-%m-%d %H:%M:%S')
    action = '撤销' if original else '归档'
    heading = f'{action}批次 `{code}`，拟移动 {len(items)} 本，有效至 {until}。'
    if inventory_only:
        heading += ('\n\n本批包含六科目录中全部现有笔记，包括近七天笔记和验收笔记。未关联回执按单本归档，保留关联待复核标记。'
                    '云端无法追溯全部移动历史。请逐项核对，确认即认可表内文件的现有位置和版本。若有手动移动过的文件，请勿确认。')
    elif recent_snapshot:
        heading += '\n\n本次存量整理包含近七天的笔记，仅限下表标明「拟移动」的完整题组。日常保留期仍为七天。'
    if exclusive:
        heading += '\n\n**独占整理**　云端不能拒绝并发覆盖。确认前请完成同步，在结果送达前不要编辑或移动相关笔记。无法保证时请勿确认。'
    elif not callable(getattr(client, 'move_if_unchanged', None)):
        heading += '\n\n当前云端无法拒绝旧版本写入，仅生成报告。'
    instruction = f'确认整批请新建 `/归档 确认 {code}`。' if items else '无可执行项目。'
    return batch, heading + '\n\n' + instruction + '\n\n' + '\n'.join(lines)


def ready(client, store, batch, fid):
    plan = store.get('batch:' + batch)
    if plan['state'] != '待投递':
        return
    report = one(client, plan['control'], fid)
    if not report or not report['fileName'].startswith('【电脑】'):
        raise ValueError('报告尚未读回')
    plan.update(report=snapshot(report), state='待确认', sent=time.time())
    with store.db:
        store.set('batch:' + batch, plan)


def one(client, folder, fid):
    matches = [note for note in read_cloud(folders.children, client, folder) if str(note.get('fileId')) == fid]
    if len(matches) > 1:
        raise ValueError('笔记 ID 重复')
    return matches[0] if matches else None


def summary(store, plan):
    with store.db:
        code = reserve_code(store, plan['batch'])
    rows = {fid: (status, detail) for fid, status, detail in store.db.execute(
        'SELECT fid,status,detail FROM archive_operations WHERE scope=? AND batch=?', (store.scope, plan['batch']))}
    lines = [f"批次 `{code}` · {plan['state']}"]
    if plan.get('failure'):
        lines.append('停止原因 ' + display(plan['failure']))
    for item in plan['items']:
        row = item['row']
        status, detail = rows.get(row['fid'], ('未移动', ''))
        lines.append(f"- {status} `{display(row['fid'])}` {display(row['title'])} · "
                     f"{display(row['actual'])} → {display(item['target'])} {detail}")
    if not plan['original'] and any(status == '成功' for status, _ in rows.values()):
        lines.append(f'\n撤销预览请新建 `/归档 撤销 {code}`')
    return '\n'.join(lines)


def interrupted(client, store, plan):
    batch = plan['batch']
    notes = cloud(client)
    with store.db:
        for item in plan['items']:
            row = item['row']
            fid = row['fid']
            last = last_operation(store, fid)
            if not last or last[:2] != (batch, '待核对'):
                continue
            current = notes.get(fid, {}).get('parentId')
            location = '目标目录' if current == item['target'] else ('原目录' if current == row['actual'] else '其他或未知')
            store.db.execute('UPDATE archive_operations SET detail=? WHERE scope=? AND batch=? AND fid=?',
                             (f'实见位置为{location}，已冻结待核实，禁止重发', store.scope, batch, fid))
            store.protect(fid, '中断待核对')
        for row in store.rows('busy=?', batch):
            store.change(row['gid'], busy='')
        plan['state'] = '已中止'
        store.set('batch:' + batch, plan)


def write_one(client, store, plan, item, note):
    row, target = item['row'], item['target']
    fid, batch = row['fid'], plan['batch']
    identity = (store.scope, batch, fid)
    stamp = snapshot(note)
    with store.db:
        store.db.execute('INSERT INTO archive_operations VALUES(?,?,?,?,?,?,?)',
                         (*identity, '待核对', encode(stamp), '', '写入结果未确认，禁止重发'))
    if plan['exclusive']:
        if resource_fingerprint(client, fid) != item['signature']:
            raise ValueError('资源已变更')
        latest = one(client, row['actual'], fid)
        if not latest or snapshot(latest) != stamp or one(client, target, fid) or time.time() >= plan['expires']:
            raise ValueError('写入前位置或版本不符')
        zy_upload.move_note(client, latest, target)
    elif client.move_if_unchanged(stamp.copy(), target, digest(identity)) is not True:
        raise ValueError('云端未确认条件移动')
    result = one(client, target, fid)
    if not result or one(client, row['actual'], fid) is not None:
        raise ValueError('移动后位置不符')
    after = snapshot(result)
    if plan['exclusive'] and (int(after['version']) != int(stamp['version']) + 1
                              or resource_fingerprint(client, fid) != item['signature']):
        raise ValueError('写入后资源或版本变化异常')
    if (any(after[field] != stamp[field] for field in ('fileId', 'type', 'fileName', 'fileUrl'))
            or after['parentId'] != target or not after['updateTime'] or not after['version']):
        raise ValueError('移动后内容或版本异常')
    with store.db:
        store.db.execute("UPDATE archive_operations SET status='成功',after=?,detail='' WHERE scope=? AND batch=? AND fid=?",
                         (encode(after), *identity))
        store.db.execute('UPDATE archive_notes SET actual=?,expected=?,stamp=? WHERE scope=? AND fid=?',
                         (target, target, encode(after), store.scope, fid))
        store.set('verified:' + fid, after)
        store.set('content:' + fid, item['signature'])
        if plan['original']:
            store.change(row['gid'], hold='撤销暂缓')
            if row['role'] in ('原题', '演算'):
                store.db.execute('INSERT OR REPLACE INTO seen(api,user,profile,folder,id,update_time) VALUES(?,?,?,?,?,?)',
                                 (*store.key, target, fid, after['updateTime']))


def confirm(client, store, control, batch, created):
    batch = resolve_batch(store, batch)
    key = 'batch:' + batch
    plan = store.get(key)
    if not plan or plan['control'] != control or not plan['items']:
        raise ValueError('无有效归档清单')
    if plan['state'] == '执行中':
        interrupted(client, store, plan)
    if plan['state'] in ('已完成', '已中止'):
        return summary(store, plan)
    if (plan['state'] != '待确认' or plan['expires'] <= time.time()
            or plan['checksum'] != digest([plan['items'], plan['exclusive'], plan['original']])
            or not created or datetime.fromisoformat(str(created)).timestamp() < int(plan['sent'])):
        raise ValueError('批次未送达、已失效或确认时间不符')
    report = one(client, control, plan['report']['fileId'])
    if not report or snapshot(report) != plan['report']:
        raise ValueError('报告已变动')
    sources, targets = read_cloud(tree, client, store, control)
    grouped = defaultdict(list)
    for item in plan['items']:
        grouped[item['row']['gid']].append(item)
    with store.db:
        store.db.execute('BEGIN IMMEDIATE')
        if store.get(key) != plan:
            raise ValueError('批次状态变化')
        if not plan['original'] and not store.get('open') and (store.get('trial') or len(plan['items']) > 5):
            raise ValueError('首批限额或验收限制')
        plan['state'] = '执行中'
        store.set(key, plan)
    for gid, group in grouped.items():
        try:
            with store.db:
                store.db.execute('BEGIN IMMEDIATE')
                if any(store.find(item['row']['fid']) != item['row'] for item in group):
                    raise ValueError('本地状态已变化')
                if not plan['original'] and len(store.members(gid)) != len(group):
                    raise ValueError('题组成员变化')
                store.change(gid, busy=batch)
            for item in group:
                row = item['row']
                current = one(client, row['actual'], row['fid'])
                if (not current or encode(snapshot(current)) != row['stamp'] or
                        checked(client, store, snapshot(current), plan['exclusive'], listed_stamp=item.get('listed_stamp'))):
                    raise ValueError('预检不符')
                if plan['exclusive'] and resource_fingerprint(client, row['fid']) != item['signature']:
                    raise ValueError('题组资源已改变')
                if plan['original']:
                    last = last_operation(store, row['fid'])
                    if not last or last[:2] != (plan['original'], '成功') or last[3] != row['stamp']:
                        raise ValueError('撤销依据已变化')
                elif item['target'] != targets[f"资料/{row['subject']}/{row['kind']}"] or row['actual'] != sources[row['subject']]:
                    raise ValueError('目录不符')
        except ValueError as exc:
            with store.db:
                for item in group:
                    row = item['row']
                    store.db.execute('INSERT INTO archive_operations VALUES(?,?,?,?,?,?,?)',
                                     (store.scope, batch, row['fid'], '跳过', row['stamp'], '', str(exc)))
                if store.find(gid) and store.find(gid)['busy'] == batch:
                    store.change(gid, busy='')
            continue
        except Exception as exc:
            with store.db:
                store.change(gid, busy='')
            plan['state'] = '已中止'
            plan['failure'] = '预检失败 ' + type(exc).__name__
            break
        try:
            for item in group:
                row = item['row']
                current = one(client, row['actual'], row['fid'])
                if (time.time() >= plan['expires'] or not current or encode(snapshot(current)) != row['stamp']
                        or checked(client, store, snapshot(current), plan['exclusive'], listed_stamp=item.get('listed_stamp'))):
                    raise ValueError('即时核验不符或已过期')
                if not plan['original'] and not store.get('open'):
                    with store.db:
                        store.set('trial', batch)
                write_one(client, store, plan, item, current)
        except Exception as exc:
            plan['state'] = '已中止'
            plan['failure'] = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
            break
        finally:
            with store.db:
                pending = store.db.execute("SELECT 1 FROM archive_operations WHERE scope=? AND batch=? AND status='待核对'",
                                           (store.scope, batch)).fetchone()
                if not pending:
                    store.change(gid, busy='')
    else:
        plan['state'] = '已完成'
    with store.db:
        store.set(key, plan)
    if plan['state'] == '已中止':
        interrupted(client, store, plan)
    return summary(store, plan)


def unlock(store):
    trial = store.get('trial')
    if not trial:
        raise ValueError('尚未完成首批试运行')
    records = store.db.execute('SELECT fid,status FROM archive_operations WHERE scope=? AND batch=?', (store.scope, trial)).fetchall()
    if not any(status == '成功' for _, status in records):
        raise ValueError('没有归档成功记录')
    for fid, status in records:
        last = last_operation(store, fid)
        if status != '跳过' and (status != '成功' or not last or last[1] != '成功'
                                 or store.get('batch:' + last[0])['original'] != trial):
            raise ValueError('首批尚未全部撤销核验')
    with store.db:
        store.set('open', True)
