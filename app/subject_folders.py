"""按云账号和 profile 登记学科目录。"""
import remote_profile as RP

import argparse
import json

import zy_upload


SUBJECTS = ('语文', '数学', '英语', '物理', '化学', '生物')


def ensure_child(client, parent, name, children):
    matches = [item for item in children if item.get('fileName') == name
               and not item.get('wasDeleted')]
    if not matches:
        return zy_upload.create_folder(client, name, parent)
    if len(matches) == 1 and str(matches[0].get('type')) == '0':
        folder = str(matches[0].get('fileId') or '')
        if folder and folder not in ('0', parent):
            return folder
    raise ValueError(f'无法唯一定位「{name}」，请检查同名项。')


def provision(client, db):
    key = (client.api_base, client.user_name, RP.PROFILE)
    db.execute('''CREATE TABLE IF NOT EXISTS subject_folders(
        api TEXT, user TEXT, profile TEXT, tree TEXT NOT NULL, PRIMARY KEY(api,user,profile))''')
    root = ensure_child(client, '0', 'Codex学科问答', client.folder_notes('0'))
    children = client.folder_notes(root)
    control = ensure_child(client, root, '控制', children)
    subjects = ensure_child(client, root, '学科', children)
    children = client.folder_notes(subjects)
    folders = {name: ensure_child(client, subjects, name, children) for name in SUBJECTS}
    ids = [root, control, subjects, *folders.values()]
    if len(set(ids)) != len(ids) or not all(ids) or '0' in ids:
        raise ValueError('云端目录 ID 冲突')
    tree = dict(root=root, control=control, subject_root=subjects, subjects=folders)
    with db:
        db.execute('INSERT OR REPLACE INTO subject_folders VALUES (?,?,?,?)',
                   (*key, json.dumps(tree, ensure_ascii=False)))
    return tree


def provision_materials(client):
    materials = ensure_child(client, '0', '资料', client.folder_notes('0'))
    children = client.folder_notes(materials)
    return {subject: ensure_child(client, materials, subject, children) for subject in SUBJECTS}


def _find_folder(children, name):
    matches = [n for n in children if n.get('fileName') == name and not n.get('wasDeleted')]
    if len(matches) != 1 or str(matches[0].get('type')) != '0' or not matches[0].get('fileId'):
        raise ValueError(f'云端目录「{name}」缺失或重名，请核对目录。')
    return str(matches[0]['fileId'])


def verified_materials(client):
    created = provision_materials(client)
    root = _find_folder(client.folder_notes('0'), '资料')
    children = client.folder_notes(root)
    found = {subject: _find_folder(children, subject) for subject in SUBJECTS}
    if found != created or len(set(['0', root, *found.values()])) != len(found) + 2:
        raise ValueError('云端资料目录 ID 核对失败')
    return found


def archive_note(client, subject, file_id, title):
    notes = [row for row in client.get_all_notes() if str(row.get('fileId')) == file_id
             and not row.get('wasDeleted')]
    if len(notes) != 1 or notes[0].get('fileName') != title or str(notes[0].get('type')) != '12':
        raise ValueError('文件 ID、笔记类型或原题名不匹配')
    note = notes[0]
    if note.get('parentId') is None or not note.get('fileUrl'):
        raise ValueError('笔记缺少原目录或内容地址，无法安全移动')
    root = _find_folder(client.folder_notes('0'), '资料')
    target = _find_folder(client.folder_notes(root), subject)
    if target in ('0', root, file_id) or root == '0':
        raise ValueError('目标目录 ID 无效')
    if str(note['parentId']) != target:
        zy_upload.move_note(client, note, target)
    matches = [n for n in client.folder_notes(target) if str(n.get('fileId')) == file_id
               and not n.get('wasDeleted')]
    if (len(matches) != 1 or matches[0].get('fileName') != title
            or matches[0].get('fileUrl') != note['fileUrl']):
        raise ValueError('未能在目标目录核对笔记 ID、标题和内容地址')
    return target


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='在云笔记根目录创建资料文件夹和六科子目录。')
    parser.add_argument('--create-materials', action='store_true', required=True, help='创建或复用六科资料目录')
    parser.parse_args()
    import zy_client
    for subject in provision_materials(zy_client.build_client()):
        print(f'资料 → {subject}')
