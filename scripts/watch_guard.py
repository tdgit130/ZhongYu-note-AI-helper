"""Windows 云笔记问答监听器守护进程。"""
import argparse
import errno
import logging
from logging.handlers import RotatingFileHandler
import msvcrt
import os
from pathlib import Path
import subprocess
import sys
import threading
import time


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'app'))
import remote_profile as RP

OUTPUT = Path(RP.output_dir(str(ROOT / '_out'))) / 'codex-watch'
PYTHON = Path(os.environ['LOCALAPPDATA']) / 'Programs/Python/Python313/python.exe'
GUARD = ROOT / 'scripts/watch_guard.py'
SERVICES = {
    'control': ('listener.lock', [ROOT / 'app/codex_watch.py']),
    'subject': ('subject.lock', [ROOT / 'app/subject_watch.py']),
}
POLL_SECONDS = 30
STARTUP_SECONDS = 60


def try_lock(handle):
    handle.seek(0)
    try:
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError as exc:
        if exc.errno != errno.EACCES:
            raise
        return False
    return True


def is_running(path):
    try:
        handle = path.open('rb')
    except FileNotFoundError:
        return False
    with handle:
        return not try_lock(handle)


def lock_path(label):
    return OUTPUT / SERVICES[label][0]


def child_env():
    return dict(os.environ, PYTHONPATH='', PYTHONIOENCODING='utf-8', PYTHONUNBUFFERED='1')


def launch_guard():
    return subprocess.Popen(
        [PYTHON, '-B', GUARD], cwd=ROOT, env=child_env(),
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP,
    )


def forward_output(pipe, logger, label):
    with pipe:
        while line := pipe.readline(64 * 1024):
            logger.info('%s | %s', label, line.decode('utf-8', errors='replace').rstrip('\r\n'))


def start_listener(logger, label):
    process = subprocess.Popen(
        [PYTHON, '-B', *SERVICES[label][1]], cwd=ROOT, env=child_env(),
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    logger.info('%s | 拉起监听器 PID=%d', label, process.pid)
    threading.Thread(target=forward_output, args=(process.stdout, logger, label), daemon=True).start()
    return process


def supervise(logger):
    processes = {}
    deadlines = {}
    while True:
        for label in SERVICES:
            try:
                process = processes.get(label)
                if process is not None and process.poll() is not None:
                    logger.warning('%s | 监听器退出 PID=%d exit=%d', label, process.pid, process.returncode)
                    del processes[label]
                if is_running(lock_path(label)) or time.monotonic() < deadlines.get(label, 0):
                    continue
                if label in processes:
                    logger.warning('%s | 子进程存活，等待取得锁 PID=%d', label, processes[label].pid)
                    continue
                logger.warning('%s | 检测到监听器离线', label)
                processes[label] = start_listener(logger, label)
                deadlines[label] = time.monotonic() + STARTUP_SECONDS
            except Exception:
                logger.exception('%s | 检查或拉起监听器时发生异常', label)
        time.sleep(POLL_SECONDS)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--detach', action='store_true', help='脱离当前会话启动守护进程')
    if parser.parse_args().detach:
        print(f'已发起守护进程 PID={launch_guard().pid}，运行状态请用 --status 核实。')
        return
    OUTPUT.mkdir(parents=True, exist_ok=True)
    try:
        guard_lock = (OUTPUT / 'guard.lock').open('a+b')
    except PermissionError:
        return
    with guard_lock:
        if not try_lock(guard_lock):
            return
        handler = RotatingFileHandler(OUTPUT / 'guard.log', maxBytes=2 * 1024**2,
                                      backupCount=1, encoding='utf-8')
        handler.setFormatter(logging.Formatter('%(asctime)s %(levelname)s %(message)s'))
        logger = logging.getLogger('codex-watch')
        logger.setLevel(logging.INFO)
        logger.addHandler(handler)
        try:
            logger.info('守护进程启动 PID=%d', os.getpid())
            supervise(logger)
        except Exception:
            logger.exception('守护进程异常退出')
            raise
        finally:
            logger.removeHandler(handler)
            handler.close()


if __name__ == '__main__':
    main()
