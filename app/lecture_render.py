"""Offline HTML-to-image renderer for cloud-note pages; no rendered content is sent to a web service."""
import base64
import datetime
import io
import json
import math
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
from urllib.parse import unquote

from PIL import Image, ImageOps
import websocket

ASSETS = Path(__file__).with_name("lecture_assets")
PAGE = 1920, 1080
LAYOUT = 1100, 618.75
DEVICE_SCALE = PAGE[0] / LAYOUT[0]
MAX_IMAGE_BYTES = 12 * 1024 * 1024


def _browser():
    candidates = [Path(os.environ[var]) / "Google/Chrome/Application/chrome.exe"
                  for var in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA") if os.environ.get(var)]
    candidates += [Path(os.environ[var]) / "Microsoft/Edge/Application/msedge.exe"
                   for var in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA") if os.environ.get(var)]
    exe = next((p for p in candidates if p.is_file()), None)
    if exe is None:
        raise RuntimeError("未找到 Microsoft Edge 或 Google Chrome，无法离线生成讲义。")
    return exe


class _Browser:
    def __init__(self, profile):
        self.profile = profile
        self.proc = None
        self.ws = None
        self.seq = 0
        self.session = None

    def __enter__(self):
        env = {k: v for k, v in os.environ.items() if not k.upper().endswith('_PROXY')}
        try:
            self.proc = subprocess.Popen([
                str(_browser()), '--headless=new', '--disable-gpu', '--no-first-run', '--no-default-browser-check',
                '--disable-background-networking', '--disable-component-update', '--disable-sync',
                '--no-proxy-server', '--remote-debugging-port=0', '--remote-debugging-address=127.0.0.1',
                '--user-data-dir=' + str(self.profile), 'about:blank',
            ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            address = self.profile / 'DevToolsActivePort'
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                if self.proc.poll() is not None:
                    raise RuntimeError('本地浏览器启动失败。')
                if address.is_file():
                    lines = address.read_text(encoding='ascii').splitlines()
                    if len(lines) >= 2:
                        break
                time.sleep(.08)
            else:
                raise RuntimeError('本地浏览器启动超时。')
            self.ws = websocket.create_connection('ws://127.0.0.1:' + lines[0] + lines[1],
                                                  timeout=60, suppress_origin=True)
            target = self.call('Target.createTarget', {'url': 'about:blank'})['targetId']
            self.session = self.call('Target.attachToTarget', {'targetId': target, 'flatten': True})['sessionId']
            self.call('Network.enable')
            self.call('Network.setBlockedURLs', {'urls': ['http://*', 'https://*', 'ftp://*']})
            self.call('Emulation.setDeviceMetricsOverride', {'width': LAYOUT[0], 'height': math.ceil(LAYOUT[1]),
                                                            'deviceScaleFactor': DEVICE_SCALE, 'mobile': False})
            self.call('Page.navigate', {'url': (ASSETS / 'index.html').as_uri()})
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                if self.evaluate('typeof window.composeLecture === "function" && document.readyState === "complete"'):
                    return self
                time.sleep(.075)
            raise RuntimeError('离线讲义脚本加载失败，请检查安装包的 lecture_assets。')
        except BaseException:
            self.__exit__(None, None, None)
            raise

    def call(self, method, params=None):
        self.seq += 1
        msg = {'id': self.seq, 'method': method, 'params': params or {}}
        if self.session and not method.startswith(('Browser.', 'Target.')):
            msg['sessionId'] = self.session
        self.ws.send(json.dumps(msg))
        while True:
            res = json.loads(self.ws.recv())
            if res.get('id') == self.seq:
                if 'error' in res:
                    raise RuntimeError(method + ': ' + res['error'].get('message', 'browser error'))
                return res.get('result', {})

    def evaluate(self, expression, wait=False):
        out = self.call('Runtime.evaluate', {'expression': expression, 'awaitPromise': wait, 'returnByValue': True})
        if 'exceptionDetails' in out:
            raise RuntimeError(str(out.get('result', {}).get('description') or out['exceptionDetails'])[:1200])
        return out['result'].get('value')

    def __exit__(self, *_):
        if self.ws:
            try:
                # Browser.close may close the socket before sending a response.
                self.ws.send(json.dumps({'id': self.seq + 1, 'method': 'Browser.close'}))
            except Exception:
                pass
            finally:
                self.ws.close(timeout=1)
        if self.proc and self.proc.poll() is None:
            try:
                self.proc.wait(timeout=7)
            except subprocess.TimeoutExpired:
                self.proc.terminate()
                self.proc.wait(timeout=5)


def _data(image):
    buf = io.BytesIO()
    image.save(buf, format='PNG')
    return 'data:image/png;base64,' + base64.b64encode(buf.getvalue()).decode('ascii')


def _image(name, directory):
    if directory is None or not isinstance(name, str):
        return None
    src = Path(unquote(name))
    if src.is_absolute() or src.drive or '..' in src.parts or ':' in str(src):
        return None
    if src.suffix.lower() not in ('.png', '.jpeg', '.jpg', '.webp', '.gif', '.bmp'):
        return None
    try:
        path = (directory / src).resolve(strict=True)
        if not path.is_relative_to(directory) or not path.is_file() or path.stat().st_size > MAX_IMAGE_BYTES:
            return None
        with Image.open(path) as im:
            if im.width * im.height > 24_000_000:
                return None
            img = ImageOps.exif_transpose(im).convert('RGBA')
            img.thumbnail((1900, 1050), Image.Resampling.LANCZOS)
            return _data(img)
    except (OSError, ValueError, Image.DecompressionBombError):
        return None


def _visuals(browser, raw, directory):
    text = re.sub(r'^\s*#\s+[^\n]*(?:\n|$)', '', raw, count=1)
    blocks = browser.evaluate('window.parseLecture(' + json.dumps(text) + ')')
    visuals = {}
    for block in blocks:
        lang = block['lang']
        if lang in ('smiles', 'smi', 'chem', 'mol', 'structure'):
            from viz import render_molecule
            values = []
            for s in block['text'].splitlines()[:60]:
                mol, _, caption = s.partition('|')
                mol = mol.strip()
                if not mol or mol.startswith('#'):
                    continue
                result = render_molecule(mol, max_w=185, max_h=119, scale=2) if len(mol) < 700 else None
                values.append({'art': _data(result[0]) if result else None, 'label': caption.strip() or mol})
            visuals[str(block['line'])] = {'kind': 'molecule', 'items': values}
        elif lang in ('image', 'images', 'photo'):
            items = []
            for line in block['text'].splitlines()[:40]:
                s, _, label = line.partition('|')
                art = _image(s.strip(), directory)
                if art:
                    items.append({'art': art, 'label': label.strip() or Path(s.strip()).stem})
            visuals[str(block['line'])] = {'kind': 'photo', 'items': items}
    candidates = browser.evaluate('window.lectureImageRefs(' + json.dumps(text) + ')')
    images = {k: v for k in candidates[:60] if (v := _image(k, directory))} if directory else {}
    return visuals, images


def render(payload):
    raw = payload['raw'].replace('\r\n', '\n').replace('\r', '\n').lstrip('\ufeff')
    png, jpg = Path(payload['png']), Path(payload['jpg'])
    png.parent.mkdir(parents=True, exist_ok=True)
    jpg.parent.mkdir(parents=True, exist_ok=True)
    model = os.environ.get('REPLY_MODEL_LABEL') or 'Codex'
    path = payload.get('image_dir')
    root = Path(path).resolve() if path else None
    with tempfile.TemporaryDirectory(prefix='zy-lecture-', ignore_cleanup_errors=True) as tmp, _Browser(Path(tmp)) as browser:
        visuals, images = _visuals(browser, raw, root)
        title = payload.get('title') or '电脑发来的笔记'
        data = {'title': title, 'raw': raw, 'model': model,
                'answerModel': (payload.get('answer_model') or '').rsplit('/', 1)[-1],
                'visuals': visuals, 'images': images, 'date': datetime.date.today().isoformat(),
                'layout': os.environ.get('REPLY_LAYOUT', 'auto'),
                'density': payload.get('density') or os.environ.get('REPLY_DENSITY') or 'reading'}
        report = browser.evaluate('window.composeLecture(' + json.dumps(data) + ')', wait=True)
        count = report['pageCount']
        if report['overflow']:
            raise RuntimeError('讲义分页检测到正文超出画布，未上传。')
        merge = (bool(payload.get('merge')) or os.environ.get('REPLY_MERGE') == '1') and 1 < count <= 6
        combined = Image.new('RGB', (PAGE[0], PAGE[1] * count)) if merge else None
        pages = []
        for i in range(count):
            browser.evaluate('Array.from(document.querySelectorAll(".sheet")).forEach((e,i) => e.hidden = i !== ' + str(i) + ')')
            shot = browser.call('Page.captureScreenshot', {'format': 'png', 'fromSurface': True,
                                  'clip': {'x': 0, 'y': 0, 'width': LAYOUT[0],
                                           'height': math.ceil(LAYOUT[1]), 'scale': 1}})
            p = png if i == 0 else png.with_name(f'{png.stem}-{i + 1}.png')
            page_jpg = jpg if i == 0 else jpg.with_name(f'{jpg.stem}-{i + 1}.jpg')
            with Image.open(io.BytesIO(base64.b64decode(shot['data']))) as screenshot:
                frame = screenshot.convert('RGB')
                if abs(frame.width - PAGE[0]) > 2 or frame.height < PAGE[1] - 2:
                    raise RuntimeError('本地浏览器输出了非标准页尺寸：' + str(frame.size))
                if frame.width >= PAGE[0] and frame.height >= PAGE[1]:
                    frame = frame.crop((0, 0, *PAGE))
                elif frame.size != PAGE:
                    frame = frame.resize(PAGE, Image.Resampling.LANCZOS)
                frame.save(p, 'PNG')
                frame.save(page_jpg, 'JPEG', quality=94, optimize=True, subsampling=0)
                if combined is not None:
                    combined.paste(frame, (0, i * PAGE[1]))
            pages.append({'index': i + 1, 'png': str(p), 'jpg': str(page_jpg)})
    merged = None
    if combined is not None:
        mp, mj = png.with_name(png.stem + '-全文.png'), jpg.with_name(jpg.stem + '-全文.jpg')
        combined.save(mp, 'PNG')
        combined.save(mj, 'JPEG', quality=94, optimize=True, subsampling=0)
        merged = {'png': str(mp), 'jpg': str(mj), 'pages': count, 'width': combined.width, 'height': combined.height}
        combined.close()
    return dict(report, pages=pages, merged=merged, png=str(png), jpg=str(jpg))
