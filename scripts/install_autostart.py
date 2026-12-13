"""安装、卸载或检查当前用户的云笔记监听器登录启动项。"""
import argparse
import os
from pathlib import Path
import subprocess
import tempfile

import watch_guard as guard


def target_path():
    return (Path(os.environ['APPDATA']) / 'Microsoft/Windows/Start Menu/Programs/Startup'
            / (guard.RP.scoped_name('ZhongYu-Codex-Watch') + '.vbs'))


def vbs_string(value):
    parts = []
    literal = ''
    units = value.encode('utf-16-le')
    for index in range(0, len(units), 2):
        unit = int.from_bytes(units[index:index + 2], 'little')
        if 32 <= unit < 127:
            literal += chr(unit).replace('"', '""')
        else:
            if literal:
                parts.append(f'"{literal}"')
                literal = ''
            parts.append(f'ChrW(&H{unit:04X})')
    if literal or not parts:
        parts.append(f'"{literal}"')
    return ' & '.join(parts)


def startup_script():
    command = subprocess.list2cmdline(
        [str(guard.PYTHON), '-B', str(guard.GUARD), *guard.RP.profile_args()])
    return '\r\n'.join([
        'Option Explicit', 'Dim shell, env', 'Set shell = CreateObject("WScript.Shell")',
        'Set env = shell.Environment("PROCESS")', 'env("PYTHONPATH") = ""',
        f'shell.CurrentDirectory = {vbs_string(str(guard.ROOT))}',
        f'shell.Run {vbs_string(command)}, 0, False', '',
    ]).encode('ascii')


def install(target):
    if not guard.PYTHON.is_file() or not guard.GUARD.is_file():
        raise FileNotFoundError('请核实 Python 3.13 和 watch_guard.py 的路径。')
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=target.parent, suffix='.tmp', delete=False) as handle:
        temporary = Path(handle.name)
    try:
        temporary.write_bytes(startup_script())
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)


def status(target):
    state = '未安装'
    if target.is_file():
        state = '已安装' if target.read_bytes() == startup_script() else '已安装（内容不同，请重新安装）'
    print(f'启动项：{state}\n目标路径：{target}')
    for name in ('guard', *guard.SERVICES):
        try:
            path = guard.OUTPUT / 'guard.lock' if name == 'guard' else guard.lock_path(name)
            running = guard.is_running(path)
            print(f'{name}：' + ('运行中（锁被持有）' if running else '未运行（锁空闲）'))
        except OSError as exc:
            print(f'{name}：无法检查锁（{exc}）')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    for name in ('install', 'uninstall', 'status'):
        action.add_argument('--' + name, action='store_true')
    args = parser.parse_args()
    target = target_path()
    if args.install:
        install(target)
        print(f'已安装或更新：{target}')
    elif args.uninstall:
        target.unlink(missing_ok=True)
        print(f'已卸载：{target}（已运行的进程可手动停止）')
    else:
        status(target)


if __name__ == '__main__':
    main()
