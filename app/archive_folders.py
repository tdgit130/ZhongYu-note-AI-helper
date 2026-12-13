"""收纳目录只在明确初始化时创建，后续按已登记的 ID 核对。"""
import remote_profile as RP

from subject_folders import SUBJECTS, _find_folder, ensure_child


KINDS = ('习题', '试卷', '作文', '知识笔记', '复习资料')


def kinds(subject):
    return tuple(kind for kind in KINDS if kind != '作文' or subject in ('语文', '英语'))


def active(row):
    return not any(str(row.get(field)).lower() in ('true', '1') for field in ('wasDeleted', 'isRecycleBin'))


def children(client, parent):
    rows = [row for row in client.folder_notes(parent) if active(row)]
    if any(str(row.get('parentId', parent)) != parent for row in rows):
        raise ValueError('目录返回了不属于该层的文件')
    return rows


def paths():
    yield '资料'
    for subject in SUBJECTS:
        yield '资料/' + subject
        for kind in kinds(subject):
            yield f'资料/{subject}/{kind}'


def verify(client, store, create=False):
    expected = store.get('folders', {})
    result = {}
    cache = {}
    for path in paths():
        above, _, name = path.rpartition('/')
        parent = result[above] if above else '0'
        if parent not in cache:
            cache[parent] = children(client, parent)
        if create and path not in expected:
            fid = ensure_child(client, parent, name, cache[parent])
        else:
            fid = _find_folder(cache[parent], name)
        if fid in ('', '0') or fid in result.values() or expected.get(path, fid) != fid:
            raise ValueError(f'{path} 目录 ID 冲突或已变更')
        result[path] = fid
    if create:
        if verify(client, store) != result:
            raise ValueError('创建后逐层读回与预期不符')
        with store.db:
            store.set('folders', result)
    return result


def sources(client, control):
    root = _find_folder(children(client, '0'), 'Codex学科问答')
    entries = children(client, root)
    if _find_folder(entries, '控制') != control:
        raise ValueError('控制目录已改变')
    parent = _find_folder(entries, '学科')
    entries = children(client, parent)
    folders = {name: _find_folder(entries, name) for name in SUBJECTS}
    if len(set([*folders.values(), root, parent, control, '0'])) != len(SUBJECTS) + 4:
        raise ValueError('学科目录 ID 冲突')
    return folders
