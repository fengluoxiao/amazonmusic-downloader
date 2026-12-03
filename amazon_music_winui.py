"""Single-file Python / real WinUI 3 front end for allclients2/downloader.

Python 3.10–3.13, 64-bit Windows 10 19041+ / Windows 11. Run this file
with Python; the UI dependencies bootstrap into an isolated environment.
The Initialize button downloads the pinned backend including its submodule.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
from datetime import datetime
import hashlib
import html
import importlib.util
import json
import logging
import mmap
import os
from pathlib import Path
import queue
import re
import shutil
import struct
import subprocess
import sys
import threading
from urllib.parse import parse_qs, urlparse
import urllib.request
import venv
import webbrowser
import zipfile

REPOSITORY = 'https://github.com/allclients2/downloader.git'
REVISION = 'fca0ebb629b929ab3ab34da7e601e33d64ce3586'
SUBMODULE_REVISION = '964b0fd5278fe20306be20ab64f2cafb026945fb'
UI_PACKAGES = [
    'win32more==0.8.1', 'win32more-core==0.8.7', 'win32more-appsdk==0.8.3',
    'win32more-Microsoft.WindowsAppSDK==0.8.1.8.250907003',
    'win32more-Microsoft.Windows.SDK.Contracts==0.8.10.0.26100.7705',
    'win32more-Microsoft.Windows.SDK.Win32Metadata==0.8.71.0.45',
    'win32more-Microsoft.Windows.WDK.Win32Metadata==0.8.0.13.25',
    'win32more-Microsoft.Web.WebView2==0.8.1.0.3485.44',
    'win32more-Microsoft.Graphics.Win2D==0.8.1.3.0',
]
QUALITIES = ['SPATIAL_RA360', 'SPATIAL_ATMOS', 'UHD', 'HD']
SCRIPT = Path(__file__).resolve()
NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
ASIN_RE = re.compile(r'^[A-Z0-9]{10}$')
URL_RE = re.compile(r'https?://music\.amazon\.[a-z.]+/[^\s<>\[\]()"\u3000]+', re.I)


def default_state():
    return Path(os.environ.get('LOCALAPPDATA', str(Path.home() / 'AppData/Local'))) / 'AmazonMusicWinUI'


def atomic_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + '.tmp')
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    temp.replace(path)


def read_json(path, default=None):
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {} if default is None else default


def parse_inputs(text):
    """Accept pasted messages/Markdown/escaped links; trackAsin takes priority."""
    text = html.unescape(text).replace('\\', '')
    urls = list(URL_RE.finditer(text))
    candidates = [m.group().rstrip('，。；;,') for m in urls]
    remainder = URL_RE.sub(' ', text)
    candidates += re.findall(r'(?<![A-Za-z0-9])[A-Z0-9]{10}(?![A-Za-z0-9])', remainder)
    result, seen = [], set()
    for value in candidates:
        if ASIN_RE.fullmatch(value):
            asin, kind = value, None
        else:
            parsed = urlparse(value)
            track = parse_qs(parsed.query).get('trackAsin', [''])[0]
            parts = [p for p in parsed.path.split('/') if p]
            if track:
                asin, kind = track, 'track'
            elif len(parts) >= 2 and parts[0] in ('albums', 'tracks'):
                asin, kind = parts[1], 'album' if parts[0] == 'albums' else 'track'
            else:
                raise ValueError('请使用歌曲或专辑链接；暂不支持歌手主页和歌单。')
        if not ASIN_RE.fullmatch(asin):
            raise ValueError('链接中的 ASIN 无效，请重新复制 Amazon Music 歌曲或专辑链接。')
        if asin not in seen:
            result.append({'asin': asin, 'type_hint': kind})
            seen.add(asin)
    if not result:
        raise ValueError('没有找到有效的 Amazon Music 链接或 10 位 ASIN。')
    return result


def sanitize(text):
    text = re.sub(r'\x1b\[[0-9;]*m', '', str(text))
    text = re.sub(r'https?://\S+', '[链接]', text)
    return re.sub(r'(?i)(access_token|refresh_token|authorization|password|code_verifier)([\s\"\x27:=]+)\S+', r'\1=[已隐藏]', text)[:1200]


def emit(kind, **data):
    print(json.dumps({'event': kind, **data}, ensure_ascii=False), file=sys.__stdout__, flush=True)


def run_command(args, cwd=None):
    emit('log', message='运行：' + ' '.join(str(a) for a in args[:4]))
    env = dict(os.environ, PYTHONUTF8='1', PYTHONUNBUFFERED='1', GIT_TERMINAL_PROMPT='0')
    with subprocess.Popen([str(a) for a in args], cwd=cwd, env=env,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          stdin=subprocess.DEVNULL, text=True, encoding='utf-8',
                          errors='replace', creationflags=NO_WINDOW) as process:
        for line in process.stdout:
            if line.strip():
                emit('log', message=sanitize(line.strip()))
        if process.wait():
            raise RuntimeError(f'{Path(str(args[0])).name} 执行失败，请查看上方日志并重试。')


def engine_python(state):
    if os.environ.get('AMAZON_MUSIC_BUNDLED_PACKAGES'):
        return Path(sys.executable)
    local = state / 'engine-env/Scripts/python.exe'
    if local.is_file():
        return local
    shared = read_json(state / 'backend.json')
    if shared.get('revision') == REVISION and shared.get('python'):
        return Path(shared['python'])
    return local


def backend_source(state):
    binding = read_json(state / 'backend.json')
    if binding.get('source') and (Path(binding['source']) / 'amzdl/__init__.py').is_file():
        return Path(binding['source'])
    candidates = [state / 'engine-env/Lib/site-packages']
    if binding.get('python'):
        candidates.append(Path(binding['python']).parent.parent / 'Lib/site-packages')
    return next((path for path in candidates if (path / 'amzdl/__init__.py').is_file()), None)


def import_saved_login(source, state):
    """Copy an explicitly selected local login, without loading its pickle."""
    source = Path(source).resolve()
    target = state / 'config'
    accounts = read_json(source / 'config.json')
    credentials = source / 'credentials.bin'
    if not credentials.is_file() or not credentials.stat().st_size:
        raise ValueError('此文件夹没有 credentials.bin，请选择下载器原来的 config 文件夹。')
    if not isinstance(accounts.get('accounts'), dict) or not accounts['accounts']:
        raise ValueError('此文件夹的 config.json 未包含已保存账号。')
    target.mkdir(parents=True, exist_ok=True)
    if source != target.resolve():
        temporary = target / 'credentials.bin.importing'
        shutil.copy2(credentials, temporary)
        temporary.replace(target / 'credentials.bin')
        settings = read_json(target / 'config.json')
        settings['accounts'] = accounts['accounts']
        settings['default_account'] = accounts.get('default_account', '')
        atomic_json(target / 'config.json', settings)
    return saved_login_regions(state)


def saved_login_regions(state):
    if not (state / 'config/credentials.bin').is_file():
        return []
    accounts = read_json(state / 'config/config.json').get('accounts', {})
    if not isinstance(accounts, dict):
        return []
    return sorted({str(info.get('country','')).upper() for info in accounts.values()
                   if isinstance(info, dict) and info.get('country')})


def is_ready(state):
    marker = read_json(state / 'ready.json')
    ready = marker.get('revision') == REVISION and engine_python(state).is_file()
    return ready and (not os.environ.get('AMAZON_MUSIC_BUNDLED_PACKAGES') or backend_source(state) is not None)


def fetch_github_archive(repository, revision, destination, state):
    archive = state / (revision+'.zip')
    unpack = state / (revision+'.extracting')
    url = f'https://codeload.github.com/{repository}/zip/{revision}'
    emit('log', message=f'下载 GitHub ZIP：{repository} @ {revision[:8]}')
    request = urllib.request.Request(url, headers={'User-Agent':'AmazonMusicWinUI/1.0'})
    with urllib.request.urlopen(request, timeout=60) as response, archive.open('wb') as target:
        shutil.copyfileobj(response, target, length=1024*1024)
    if unpack.exists():
        shutil.rmtree(unpack)
    unpack.mkdir()
    with zipfile.ZipFile(archive) as source:
        for member in source.infolist():
            path = (unpack / member.filename).resolve()
            if not path.is_relative_to(unpack.resolve()):
                raise ValueError('GitHub ZIP 包含无效路径。')
        source.extractall(unpack)
    roots = list(unpack.iterdir())
    if len(roots) != 1 or not roots[0].is_dir():
        raise ValueError('GitHub ZIP 目录结构异常。')
    if destination.exists():
        if any(destination.iterdir()):
            raise ValueError('解压目标非空，请重新初始化。')
        destination.rmdir()
    roots[0].replace(destination)
    unpack.rmdir()
    archive.unlink()


def initialize(state):
    git = shutil.which('git')
    state.mkdir(parents=True, exist_ok=True)
    (state / 'ready.json').unlink(missing_ok=True)
    repo = state / 'downloader'
    emit('status', message='正在从 GitHub 下载项目…')
    archive_marker = repo / '.archive-revisions.json'
    if git and not archive_marker.is_file():
        if not (repo / '.git').is_dir():
            if repo.exists() and any(repo.iterdir()):
                raise RuntimeError(f'项目目录不完整：{repo}。请将此目录重命名后重试。')
            run_command([git, 'clone', '--no-checkout', '--filter=blob:none', REPOSITORY, repo])
        run_command([git, '-C', repo, 'fetch', '--depth', '1', 'origin', REVISION])
        run_command([git, '-C', repo, 'checkout', '--detach', REVISION])
        emit('status', message='正在下载 Amazon Music 子模块…')
        run_command([git, '-C', repo, 'submodule', 'update', '--init', '--recursive'])
    else:
        if not (repo / 'pyproject.toml').is_file():
            fetch_github_archive('allclients2/downloader', REVISION, repo, state)
        submodule = repo / 'src/amazonmusic'
        if not (submodule / 'azapi.py').is_file():
            emit('status', message='正在下载 Amazon Music 子模块 ZIP…')
            fetch_github_archive('bascurtiz/orpheusdl-amazonmusic', SUBMODULE_REVISION, submodule, state)
        atomic_json(archive_marker, {'revision':REVISION, 'submodule':SUBMODULE_REVISION})
    if os.environ.get('AMAZON_MUSIC_BUNDLED_PACKAGES'):
        emit('status', message='正在使用 EXE 内置依赖校验下载器…')
        source = repo / 'src'
        run_command([sys.executable, '-S', '-c',
                     'import sys;sys.path.insert(0,sys.argv[1]);'
                     'from amzdl.api import auth;from amzdl.download.fetch_track import process_track;'
                     'from amzdl.download.mpd_info import select_representation;print("bundled backend OK")', source])
        atomic_json(state / 'backend.json', {'python':sys.executable, 'source':str(source), 'revision':REVISION})
        atomic_json(state / 'ready.json', {'revision':REVISION, 'repository':REPOSITORY,
                                         'initialized_at':datetime.now().isoformat(timespec='seconds'),
                                         'dependencies':'bundled in EXE'})
        emit('done', message='初始化完成，已使用内置依赖，无需安装 Python 包。')
        return
    emit('status', message='正在创建独立 Python 下载环境…')
    target_python = state / 'engine-env/Scripts/python.exe'
    if not target_python.is_file():
        venv.EnvBuilder(with_pip=True).create(state / 'engine-env')
    emit('status', message='正在安装下载依赖…')
    run_command([target_python, '-m', 'pip', 'install', '--disable-pip-version-check', str(repo)])
    run_command([target_python, '-c',
                 'from amzdl.api import auth; from amzdl.download.fetch_track import process_track; '
                 'from amzdl.download.mpd_info import fetch_representations, select_representation; '
                 'from amzdl.remux.mp4 import find_box; print("backend import OK")'])
    atomic_json(state / 'ready.json', {'revision': REVISION, 'repository': REPOSITORY,
                                     'initialized_at': datetime.now().isoformat(timespec='seconds')})
    emit('done', message='初始化完成，可以登录账号并下载。')


def configure_engine(state):
    config = state / 'config'
    config.mkdir(parents=True, exist_ok=True)
    os.environ['AMZDL_CONFIG_DIR'] = str(config)
    os.environ['AMZ_CREDENTIALS_FILE'] = str(config / 'credentials.bin')
    logging.disable(logging.CRITICAL)
    if os.environ.get('AMAZON_MUSIC_BUNDLED_PACKAGES'):
        source = backend_source(state)
        if source is not None and str(source) not in sys.path:
            sys.path.append(str(source))


def login(state, request):
    from amzdl.api import auth

    def callback(url, app, country):
        emit('oauth', url=url, message='在浏览器完成登录后，将地址栏完整回调链接粘贴到下方。')
        returned = sys.stdin.readline().strip()
        if not returned or not returned.startswith(('https://', 'http://')):
            raise ValueError('未收到有效回调链接。')
        return returned

    auth._cli_oauth_callback = callback
    auth.login(request['account'])
    emit('done', message=f"{request['account']} 账号登录成功。")


def verify_audio(path, track, quality):
    """Check actual output rather than trusting the requested quality label."""
    result = {'bytes': path.stat().st_size}
    if path.suffix == '.flac':
        from mutagen.flac import FLAC
        audio = FLAC(path)
        if quality.startswith('SPATIAL_'):
            raise ValueError('现有文件是 FLAC，无法作为空间音频跳过；请更换输出目录。')
        result.update(codec='FLAC', duration_seconds=audio.info.length,
                      sample_rate_hz=audio.info.sample_rate, bits_per_sample=audio.info.bits_per_sample,
                      embedded_cover=bool(audio.pictures), embedded_lyrics=bool(audio.get('lyrics')))
    elif path.suffix == '.mp4':
        from amzdl.remux.mp4 import find_box, find_path, iter_boxes
        from mutagen.mp4 import MP4
        with path.open('rb') as source, mmap.mmap(source.fileno(), 0, access=mmap.ACCESS_READ) as buf:
            moov = find_box(buf, 0, len(buf), b'moov')
            if not moov:
                raise ValueError('文件缺少 MP4 元数据。')
            stsd = find_path(buf, moov[1], moov[2], b'trak', b'mdia', b'minf', b'stbl', b'stsd')
            mdhd = find_path(buf, moov[1], moov[2], b'trak', b'mdia', b'mdhd')
            stsz = find_path(buf, moov[1], moov[2], b'trak', b'mdia', b'minf', b'stbl', b'stsz')
            if not all((stsd, mdhd, stsz)):
                raise ValueError('音频轨道不完整。')
            entries = list(iter_boxes(buf, stsd[1]+8, stsd[2]))
            expected = (b'mha1', b'mhm1') if quality == 'SPATIAL_RA360' else (b'ec-3',)
            if not quality.startswith('SPATIAL_') or len(entries) != 1 or entries[0][0] not in expected:
                raise ValueError('文件实际编码与所选音质不符；请更换输出目录。')
            entry = entries[0]
            children = list(iter_boxes(buf, entry[1]+36, entry[3]))
            if any(x[0] == b'sinf' for x in children):
                raise ValueError('文件音轨尚未完成解密。')
            if quality == 'SPATIAL_ATMOS':
                dec3 = next((x for x in children if x[0] == b'dec3'), None)
                if not dec3:
                    raise ValueError('缺少 E-AC-3 配置。')
                bits = ''.join(f'{v:08b}' for v in buf[dec3[2]:dec3[3]])
                pos = 0
                def take(n):
                    nonlocal pos
                    if pos+n > len(bits):
                        raise ValueError('E-AC-3 配置不完整。')
                    value = int(bits[pos:pos+n], 2)
                    pos += n
                    return value
                take(13)
                substreams = take(3)+1
                for _ in range(substreams):
                    take(2); take(5); take(1); take(1); take(3); take(3); take(1); take(3)
                    dependent = take(4)
                    take(9 if dependent else 1)
                take(7)
                if not take(1):
                    raise ValueError('E-AC-3 音轨未标记 Dolby Atmos JOC。')
                result['dolby_atmos_joc'] = True
            p = mdhd[1]
            if buf[p] == 0:
                scale, duration = struct.unpack_from('>II', buf, p+12)
            else:
                scale = struct.unpack_from('>I', buf, p+20)[0]
                duration = struct.unpack_from('>Q', buf, p+24)[0]
            count = struct.unpack_from('>I', buf, stsz[1]+8)[0]
            data_bytes = sum(be-bc for bt, bs, bc, be in iter_boxes(buf, 0, len(buf)) if bt == b'mdat')
            if not scale or not count or not data_bytes:
                raise ValueError('音频数据为空。')
            result.update(codec=entry[0].decode(), duration_seconds=duration/scale,
                          sample_rate_hz=struct.unpack_from('>I', buf, entry[1]+32)[0] >> 16,
                          audio_samples=count, audio_payload_bitrate_bps=round(data_bytes*8/(duration/scale)))
        tags = MP4(path).tags or {}
        result.update(embedded_cover=bool(tags.get('covr')), embedded_lyrics=bool(tags.get('\xa9lyr')))
    else:
        raise ValueError('输出文件格式不受支持。')
    if abs(result['duration_seconds']-track.duration_seconds) > 5:
        raise ValueError('文件时长与曲库相差超过 5 秒，请检查文件。')
    with path.open('rb') as source:
        digest = hashlib.sha256()
        for chunk in iter(lambda: source.read(1024*1024), b''):
            digest.update(chunk)
    result['sha256'] = digest.hexdigest()
    return result


async def download(state, request):
    from amzdl.api import auth
    from amzdl.download.fetch_track import process_track
    from amzdl.download.mpd_info import fetch_representations, select_representation
    from amzdl.metadata.metadata import fetch_metadata
    from amzdl.utils import safe_filename, build_output_filename

    quality = request['quality']
    if quality not in QUALITIES:
        raise ValueError('不支持的音质。')
    output = Path(request['output']).expanduser().resolve()
    output.mkdir(parents=True, exist_ok=True)
    session = auth.get_session(account=request['account'], interactive=False)
    tracks, known, failures = [], set(), []
    for item in parse_inputs(request['text']):
        emit('status', message=f"正在解析 {item['asin']}…")
        try:
            kind, metadata = await asyncio.to_thread(fetch_metadata, session, item['asin'], type_hint=item['type_hint'])
            if kind not in ('track', 'album'):
                raise ValueError('此版本只支持单曲和专辑。')
            for track in [metadata] if kind == 'track' else metadata.tracks:
                if track.asin not in known:
                    tracks.append(track)
                    known.add(track.asin)
        except Exception as exc:
            failures.append({'asin': item['asin'], 'error': sanitize(exc)})
            emit('log', message=f"解析失败 {item['asin']}：{sanitize(exc)}")
    receipts, unavailable = [], []
    total = len(tracks)
    for index, track in enumerate(tracks, 1):
        label = f'{track.artist} — {track.title}'
        emit('status', message=f'{index}/{total}  {label}')
        try:
            reps = await asyncio.to_thread(fetch_representations, session, track.asin, quality)
            if quality == 'SPATIAL_RA360':
                reps = [r for r in reps if str(r.get('codec','')).startswith(('mha','mhm'))]
            elif quality == 'SPATIAL_ATMOS':
                reps = [r for r in reps if str(r.get('codec','')).lower() in ('ec-3','ec3','eac3')]
            selected = select_representation(track.asin, reps, quality)
            if not selected:
                unavailable.append({'asin': track.asin, 'title': track.title, 'requested_quality': quality})
                emit('log', message=f'不可用，已跳过：{label}（{quality}）')
                continue
            rep = selected.mpd_representation
            folder = output / safe_filename(track.album_artist, False) / safe_filename(track.album_name, False)
            stem = build_output_filename(track.disc, track.track_number, track.title)
            existing = next((folder / (stem+ext) for ext in ('.mp4','.flac','.opus','.ac4') if (folder/(stem+ext)).exists()), None)
            if not existing:
                await process_track(session, track, selected, output,
                                    on_step=lambda step: emit('log', message=f'{label} · {step}'))
            path = existing or folder / (stem+('.mp4' if quality.startswith('SPATIAL_') else '.flac'))
            if not path.is_file():
                raise ValueError('下载器未生成文件，请重试。')
            info = await asyncio.to_thread(verify_audio, path, track, quality)
            if existing:
                if quality.startswith('SPATIAL_'):
                    if info['audio_payload_bitrate_bps'] < int(rep['bandwidth'])*0.94:
                        raise ValueError('已有文件的码率低于本次所选音轨；请更换输出目录后下载。')
                else:
                    for source_key, file_key in [('sample_rate','sample_rate_hz'),('bit_depth','bits_per_sample')]:
                        if rep.get(source_key) and int(rep[source_key]) != info[file_key]:
                            raise ValueError('已有 FLAC 的采样率或位深与所选音轨不同；请更换输出目录。')
            receipts.append({'asin': track.asin, 'title': track.title, 'artist': track.artist,
                             'album': track.album_name, 'quality': quality,
                             'source_codec': rep['codec'], 'source_bandwidth_bps': int(rep['bandwidth']),
                             'existing': bool(existing), 'path': path.relative_to(output).as_posix(), **info})
            emit('log', message=f"{'已核验已有文件' if existing else '已下载并核验'}：{label} · {info['codec']}")
        except Exception as exc:
            failures.append({'asin': track.asin, 'title': track.title, 'error': sanitize(exc)})
            emit('log', message=f'失败：{label} · {sanitize(exc)}')
        finally:
            emit('progress', current=index, total=total)
    report = {'created_at': datetime.now().isoformat(timespec='seconds'), 'quality': quality,
              'repository_revision': REVISION, 'tracks': receipts,
              'unavailable': unavailable, 'failures': failures}
    stamp = datetime.now().strftime('%Y%m%d_%H%M%S_%f')
    report_path = output / '_reports' / (stamp+'.json')
    atomic_json(report_path, report)
    report_path.with_suffix('.sha256.txt').write_text('\n'.join(t['sha256']+'  '+t['path'] for t in receipts)+'\n', encoding='utf-8')
    message = f'核验通过 {len(receipts)} 首 · 不可用 {len(unavailable)} 首 · 失败 {len(failures)} 项'
    emit('summary', message=message, report=str(report_path), failures=len(failures), unavailable=len(unavailable))
    return 1 if failures else 0


def worker(action, state):
    configure_engine(state)
    try:
        with contextlib.redirect_stdout(sys.stderr):
            if action == 'initialize':
                initialize(state)
            else:
                request = json.loads(sys.stdin.readline())
                if action == 'login':
                    login(state, request)
                elif action == 'download':
                    return asyncio.run(download(state, request))
        return 0
    except Exception as exc:
        emit('error', message=f'{type(exc).__name__}：{sanitize(exc)}')
        return 1


class JobController:
    def __init__(self, state):
        self.state = state
        self.events = queue.Queue()
        self.process = None
        self.cancelled = False
        self.busy = False
        self.lock = threading.Lock()

    def start(self, action, request):
        if self.busy:
            return
        self.busy, self.cancelled = True, False
        threading.Thread(target=self._run, args=(action, request), daemon=True).start()

    def _run(self, action, request):
        try:
            python = Path(sys.executable) if action == 'initialize' else engine_python(self.state)
            with self.lock:
                if self.cancelled:
                    return
                self.process = subprocess.Popen(
                    [str(python), *(['-S'] if os.environ.get('AMAZON_MUSIC_BUNDLED_PACKAGES') else []),
                     '-u', str(SCRIPT), '--worker', action, '--state-dir', str(self.state)],
                    cwd=self.state, env=dict(os.environ, PYTHONUTF8='1', PYTHONUNBUFFERED='1'),
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    text=True, encoding='utf-8', errors='replace', creationflags=NO_WINDOW)
                process = self.process
            process.stdin.write(json.dumps(request, ensure_ascii=False)+'\n')
            process.stdin.flush()
            for line in process.stdout:
                try:
                    event = json.loads(line)
                    if not isinstance(event, dict) or 'event' not in event:
                        raise ValueError()
                except (ValueError, TypeError):
                    event = {'event':'log', 'message':sanitize(line.strip())}
                self.events.put(event)
            self.events.put({'event':'exit', 'code':process.wait(), 'cancelled':self.cancelled})
        except Exception as exc:
            self.events.put({'event':'error', 'message':sanitize(exc)})
            self.events.put({'event':'exit', 'code':1, 'cancelled':self.cancelled})
        finally:
            with self.lock:
                self.process = None
            self.busy = False

    def submit_callback(self, text):
        with self.lock:
            if not self.process or self.process.poll() is not None:
                raise ValueError('登录任务已结束，请重新点击登录。')
            self.process.stdin.write(text+'\n')
            self.process.stdin.flush()

    def cancel(self):
        self.cancelled = True
        with self.lock:
            process = self.process
            if process and process.poll() is None:
                subprocess.run(['taskkill','/PID',str(process.pid),'/T','/F'],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=NO_WINDOW)


XAML = '''
<Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
        xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml">
 <Grid x:Name="Root" Background="{ThemeResource ApplicationPageBackgroundThemeBrush}">
  <ScrollViewer VerticalScrollBarVisibility="Auto">
   <StackPanel Padding="32,24,32,28" Spacing="18">
    <Grid>
     <Grid.ColumnDefinitions><ColumnDefinition Width="*"/><ColumnDefinition Width="Auto"/></Grid.ColumnDefinitions>
     <StackPanel Spacing="4">
      <TextBlock Text="Amazon Music" FontSize="30" FontWeight="SemiBold"/>
      <TextBlock Text="下载原生空间音频，保留封面与歌词。" Opacity="0.7"/>
     </StackPanel>
     <Border Grid.Column="1" Background="{ThemeResource AccentFillColorDefaultBrush}" CornerRadius="14" Padding="14,6" VerticalAlignment="Center">
      <TextBlock Text="360 REALITY AUDIO" FontSize="11" FontWeight="SemiBold" Foreground="White"/>
     </Border>
    </Grid>
    <InfoBar x:Name="Notice" IsOpen="True" IsClosable="False" Severity="Informational" Title="开始使用" Message="先初始化下载环境，再登录 Amazon Music 账号。"/>
    <Grid ColumnSpacing="20">
     <Grid.ColumnDefinitions><ColumnDefinition Width="*"/><ColumnDefinition Width="320"/></Grid.ColumnDefinitions>
     <Border Background="{ThemeResource CardBackgroundFillColorDefaultBrush}" BorderBrush="{ThemeResource CardStrokeColorDefaultBrush}" BorderThickness="1" CornerRadius="12" Padding="22">
      <StackPanel Spacing="16">
       <TextBlock Text="下载音乐" FontSize="20" FontWeight="SemiBold"/>
       <TextBox x:Name="Links" Header="歌曲或专辑链接" PlaceholderText="粘贴一个或多个 Amazon Music 链接，每行一个" AcceptsReturn="True" TextWrapping="Wrap" Height="172" ScrollViewer.VerticalScrollBarVisibility="Auto"/>
       <Grid ColumnSpacing="16">
        <Grid.ColumnDefinitions><ColumnDefinition Width="*"/><ColumnDefinition Width="110"/></Grid.ColumnDefinitions>
        <ComboBox x:Name="Quality" Header="音质" HorizontalAlignment="Stretch" SelectedIndex="0">
         <ComboBoxItem Content="360 Reality Audio · 最高码率"/>
         <ComboBoxItem Content="Dolby Atmos · 最高码率"/>
         <ComboBoxItem Content="Ultra HD · 无损 FLAC"/>
         <ComboBoxItem Content="HD · 无损 FLAC"/>
        </ComboBox>
        <TextBox x:Name="Account" Grid.Column="1" Header="账号地区" Text="US" MaxLength="2"/>
       </Grid>
       <Grid ColumnSpacing="8">
        <Grid.ColumnDefinitions><ColumnDefinition Width="*"/><ColumnDefinition Width="Auto"/></Grid.ColumnDefinitions>
        <TextBox x:Name="Output" Header="保存到" PlaceholderText="下载文件夹路径"/>
        <Button x:Name="Browse" Grid.Column="1" Content="浏览…" VerticalAlignment="Bottom" Click="browse_click"/>
       </Grid>
       <TextBlock Text="360RA / Atmos 不可用时会跳过，并在结果清单中注明。" TextWrapping="Wrap" Opacity="0.65" FontSize="12"/>
       <StackPanel Orientation="Horizontal" Spacing="10">
        <Button x:Name="Download" Content="开始下载" Style="{StaticResource AccentButtonStyle}" Click="download_click"/>
        <Button x:Name="Cancel" Content="停止" IsEnabled="False" Click="cancel_click"/>
        <Button x:Name="OpenFolder" Content="打开文件夹" Click="open_folder_click"/>
       </StackPanel>
      </StackPanel>
     </Border>
     <StackPanel Grid.Column="1" Spacing="16">
      <Border Background="{ThemeResource CardBackgroundFillColorDefaultBrush}" BorderBrush="{ThemeResource CardStrokeColorDefaultBrush}" BorderThickness="1" CornerRadius="12" Padding="20">
       <StackPanel Spacing="12">
        <TextBlock Text="01  下载环境" FontSize="18" FontWeight="SemiBold"/>
        <TextBlock x:Name="Environment" Text="尚未初始化" TextWrapping="Wrap"/>
        <TextBlock Text="从 GitHub 获取 allclients2/downloader；EXE 已内置运行依赖。" TextWrapping="Wrap" Opacity="0.65" FontSize="12"/>
        <Button x:Name="Initialize" Content="初始化环境" HorizontalAlignment="Stretch" Click="initialize_click"/>
        <HyperlinkButton Content="查看 GitHub 项目" NavigateUri="https://github.com/allclients2/downloader" Padding="0"/>
       </StackPanel>
      </Border>
      <Border Background="{ThemeResource CardBackgroundFillColorDefaultBrush}" BorderBrush="{ThemeResource CardStrokeColorDefaultBrush}" BorderThickness="1" CornerRadius="12" Padding="20">
       <StackPanel Spacing="12">
        <TextBlock Text="02  账号登录" FontSize="18" FontWeight="SemiBold"/>
        <TextBlock x:Name="LoginState" Text="登录信息只保存在本机。" TextWrapping="Wrap" Opacity="0.7" FontSize="12"/>
        <Button x:Name="Login" Content="登录 Amazon Music" HorizontalAlignment="Stretch" Click="login_click"/>
        <Button x:Name="ImportLogin" Content="导入已有登录" HorizontalAlignment="Stretch" Click="import_login_click"/>
        <StackPanel x:Name="OAuthPanel" Spacing="10" Visibility="Collapsed">
         <Button x:Name="OpenLogin" Content="打开登录页" Click="open_login_click"/>
         <TextBox x:Name="Callback" Header="完成登录后的回调链接" PlaceholderText="从浏览器地址栏复制完整链接" TextWrapping="Wrap" MaxHeight="90"/>
         <Button x:Name="Submit" Content="提交回调链接" Click="submit_click"/>
        </StackPanel>
       </StackPanel>
      </Border>
     </StackPanel>
    </Grid>
    <Border Background="{ThemeResource CardBackgroundFillColorDefaultBrush}" BorderBrush="{ThemeResource CardStrokeColorDefaultBrush}" BorderThickness="1" CornerRadius="12" Padding="20,16">
     <StackPanel Spacing="10">
      <TextBlock x:Name="Status" Text="就绪" TextWrapping="Wrap" FontWeight="SemiBold"/>
      <ProgressBar x:Name="Progress" Minimum="0" Maximum="100" Value="0"/>
      <TextBox x:Name="Log" IsReadOnly="True" AcceptsReturn="True" TextWrapping="Wrap" Height="126" FontFamily="Cascadia Mono, Consolas" FontSize="12" ScrollViewer.VerticalScrollBarVisibility="Auto" PlaceholderText="运行日志将在这里显示…"/>
     </StackPanel>
    </Border>
   </StackPanel>
  </ScrollViewer>
 </Grid>
</Window>
'''


def launch_ui(state):
    from win32more.Microsoft.UI.Xaml import DispatcherTimer, Visibility
    from win32more.Microsoft.UI.Xaml.Controls import InfoBarSeverity
    from win32more.Microsoft.UI.Xaml.Media import MicaBackdrop
    from win32more.Windows.Foundation import TimeSpan
    from win32more.Windows.Graphics import SizeInt32
    from win32more.winui3 import XamlApplication, XamlLoader

    class App(XamlApplication):
        def OnLaunched(self, args):
            self.window = XamlLoader.Load(self, XAML)
            self.window.Title = 'Amazon Music · 360RA Downloader'
            self.window.SystemBackdrop = MicaBackdrop()
            self.window.AppWindow.Resize(SizeInt32(Width=1120, Height=970))
            self.job = JobController(state)
            self.settings = read_json(state / 'settings.json')
            self.Output.Text = self.settings.get('output', str(Path.home() / 'Music/AmazonMusic'))
            self.Account.Text = self.settings.get('account', 'US')
            quality_index = self.settings.get('quality', 0)
            self.Quality.SelectedIndex = quality_index if isinstance(quality_index, int) and 0 <= quality_index < len(QUALITIES) else 0
            self.oauth_url = None
            self.finished_message = None
            self.timer = DispatcherTimer()
            self.timer.Interval = TimeSpan(Duration=1500000)
            self.timer.add_Tick(self.tick)
            self.timer.Start()
            self.window.add_Closed(self.closed)
            self.refresh_controls()
            if saved_login_regions(state):
                self.notice('已有登录状态', '已接入本机保存的账号，可以直接粘贴链接下载。', InfoBarSeverity.Success)
            self.window.Activate()
            emit('ui_ready')

        def append_log(self, text):
            if not text:
                return
            lines = (self.Log.Text+'\n'+str(text)).splitlines()[-160:]
            self.Log.Text = '\n'.join(lines)
            self.Log.Select(len(self.Log.Text), 0)

        def notice(self, title, message, severity=InfoBarSeverity.Informational):
            self.Notice.Title = title
            self.Notice.Message = message
            self.Notice.Severity = severity

        def refresh_controls(self, busy=None):
            if busy is None:
                busy = self.job.busy
            ready = is_ready(state)
            self.Environment.Text = '已就绪 · '+REVISION[:8] if ready else '尚未初始化 · 点击下方按钮开始'
            self.Initialize.Content = '修复 / 重新初始化' if ready else '初始化环境'
            for control in (self.Initialize, self.Links, self.Quality, self.Account, self.Output, self.Browse, self.ImportLogin):
                control.IsEnabled = not busy
            self.Download.IsEnabled = ready and not busy
            self.Login.IsEnabled = ready and not busy
            self.Cancel.IsEnabled = busy
            regions = saved_login_regions(state)
            if regions:
                self.LoginState.Text = '已保存登录：'+' / '.join(regions)+'。可直接下载；失效时重新登录。'
                self.Login.Content = '重新登录 Amazon Music'
            else:
                self.LoginState.Text = '尚未登录。可登录新账号，或导入已有登录。'
                self.Login.Content = '登录 Amazon Music'

        def save_settings(self):
            atomic_json(state / 'settings.json', {'output':self.Output.Text.strip(),
                        'account':self.Account.Text.strip().upper(), 'quality':self.Quality.SelectedIndex})

        def start(self, action, request):
            self.save_settings()
            self.finished_message = None
            self.oauth_url = None
            self.Callback.Text = ''
            self.OAuthPanel.Visibility = Visibility.Collapsed
            self.Progress.Value = 0
            self.Progress.IsIndeterminate = action != 'download'
            self.Status.Text = {'initialize':'正在初始化…', 'login':'正在准备登录…','download':'正在解析链接…'}[action]
            self.notice('正在处理', self.Status.Text)
            self.job.start(action, request)
            self.refresh_controls(True)

        def account(self):
            value = self.Account.Text.strip().upper()
            if not re.fullmatch('[A-Z]{2}', value):
                raise ValueError('账号地区请填写两位字母，例如 US、JP、GB。')
            return value

        def initialize_click(self, sender, args):
            self.start('initialize', {})

        def login_click(self, sender, args):
            try:
                self.start('login', {'account':self.account()})
            except ValueError as exc:
                self.notice('请检查输入', str(exc), InfoBarSeverity.Warning)

        async def import_login_click(self, sender, args):
            try:
                from win32more.Microsoft.Windows.Storage.Pickers import FolderPicker
                folder = await FolderPicker(self.window.AppWindow.Id).PickSingleFolderAsync()
                if folder:
                    regions = import_saved_login(Path(folder.Path), state)
                    if regions and self.Account.Text.strip().upper() not in regions:
                        self.Account.Text = regions[0]
                    self.refresh_controls()
                    self.save_settings()
                    self.notice('已导入登录', '账号已保存在本机，无需再次登录。', InfoBarSeverity.Success)
            except Exception as exc:
                self.notice('导入失败', sanitize(exc), InfoBarSeverity.Warning)

        def download_click(self, sender, args):
            try:
                parse_inputs(self.Links.Text)
                if not self.Output.Text.strip():
                    raise ValueError('请选择保存文件夹。')
                self.start('download', {'text':self.Links.Text, 'quality':QUALITIES[self.Quality.SelectedIndex],
                                       'account':self.account(), 'output':self.Output.Text.strip()})
            except ValueError as exc:
                self.notice('请检查输入', str(exc), InfoBarSeverity.Warning)

        def cancel_click(self, sender, args):
            self.Cancel.IsEnabled = False
            self.Status.Text = '正在停止…'
            threading.Thread(target=self.job.cancel, daemon=True).start()

        async def browse_click(self, sender, args):
            try:
                from win32more.Microsoft.Windows.Storage.Pickers import FolderPicker
                folder = await FolderPicker(self.window.AppWindow.Id).PickSingleFolderAsync()
                if folder:
                    self.Output.Text = folder.Path
            except Exception as exc:
                self.notice('选择文件夹', '也可以直接输入完整路径。'+sanitize(exc), InfoBarSeverity.Warning)

        def open_folder_click(self, sender, args):
            path = Path(self.Output.Text.strip()).expanduser()
            if not str(self.Output.Text).strip():
                return
            path.mkdir(parents=True, exist_ok=True)
            os.startfile(str(path))

        def open_login_click(self, sender, args):
            if self.oauth_url:
                webbrowser.open(self.oauth_url)

        def submit_click(self, sender, args):
            try:
                value = self.Callback.Text.strip()
                if not value.startswith(('https://','http://')):
                    raise ValueError('请粘贴浏览器地址栏中的完整回调链接。')
                self.job.submit_callback(value)
                self.Callback.Text = ''
                self.OAuthPanel.Visibility = Visibility.Collapsed
                self.Status.Text = '正在验证登录…'
            except (ValueError, OSError) as exc:
                self.notice('登录', str(exc), InfoBarSeverity.Warning)

        def tick(self, sender, args):
            for _ in range(80):
                try:
                    event = self.job.events.get_nowait()
                except queue.Empty:
                    break
                kind = event.get('event')
                message = event.get('message','')
                if kind == 'log':
                    self.append_log(message)
                elif kind == 'status':
                    self.Status.Text = message
                elif kind == 'progress':
                    self.Progress.IsIndeterminate = False
                    self.Progress.Value = 100*event['current']/max(event['total'],1)
                elif kind == 'oauth':
                    self.oauth_url = event['url']
                    self.OAuthPanel.Visibility = Visibility.Visible
                    self.LoginState.Text = message
                    self.notice('完成浏览器登录', message)
                    self.Status.Text = '等待回调链接…'
                elif kind in ('done','summary','error'):
                    self.finished_message = message
                    severity = InfoBarSeverity.Error if kind == 'error' else InfoBarSeverity.Success
                    if kind == 'summary' and (event.get('failures') or event.get('unavailable')):
                        severity = InfoBarSeverity.Warning
                    self.notice('处理结果', message, severity)
                    self.Status.Text = message
                    self.append_log(message)
                    if event.get('report'):
                        self.append_log('结果清单：'+event['report'])
                elif kind == 'exit':
                    self.Progress.IsIndeterminate = False
                    self.OAuthPanel.Visibility = Visibility.Collapsed
                    self.oauth_url = None
                    if event['cancelled']:
                        self.Status.Text = '已停止。已完成的文件会保留，可再次运行以继续。'
                        self.notice('已停止', self.Status.Text, InfoBarSeverity.Warning)
                    elif not self.finished_message:
                        self.notice('任务结束', f"进程返回 {event['code']}，请检查日志。", InfoBarSeverity.Warning)
                    elif event['code'] == 0:
                        self.Progress.Value = 100
                    self.refresh_controls(False)

        def closed(self, sender, args):
            self.timer.Stop()
            self.save_settings()
            self.job.cancel()

    XamlApplication.Start(App)


def bootstrap_ui(state):
    if importlib.util.find_spec('win32more'):
        return None
    if os.environ.get('AMAZON_MUSIC_BUNDLED_PACKAGES'):
        raise RuntimeError('EXE 内置依赖不完整，请重新下载完整 EXE。')
    target = state / 'ui-env/Scripts/python.exe'
    marker = state / 'ui-ready.json'
    if not target.is_file() or read_json(marker).get('packages') != UI_PACKAGES:
        print('首次启动：正在安装 WinUI 3 Python 依赖，请稍候…', flush=True)
        if not target.is_file():
            venv.EnvBuilder(with_pip=True).create(target.parent.parent)
        subprocess.run([str(target), '-m', 'pip', 'install', '--disable-pip-version-check', *UI_PACKAGES],
                       check=True, creationflags=NO_WINDOW)
        atomic_json(marker, {'packages':UI_PACKAGES})
    return subprocess.call([str(target), str(SCRIPT), '--state-dir', str(state)], creationflags=NO_WINDOW)


def main():
    parser = argparse.ArgumentParser(description='Amazon Music · Python WinUI 3 downloader')
    parser.add_argument('--state-dir', type=Path, default=default_state())
    parser.add_argument('--worker', choices=['initialize','login','download'], help=argparse.SUPPRESS)
    args = parser.parse_args()
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
        sys.stderr.reconfigure(encoding='utf-8')
    if sys.platform != 'win32' or struct.calcsize('P') != 8 or not (3,10) <= sys.version_info[:2] <= (3,13):
        raise RuntimeError('需要 Windows 10/11 和 64 位 Python 3.10–3.13，推荐 Python 3.12。')
    state = args.state_dir.expanduser().resolve()
    state.mkdir(parents=True, exist_ok=True)
    if args.worker:
        return worker(args.worker, state)
    code = bootstrap_ui(state)
    if code is not None:
        return code
    import msvcrt
    instance_lock = (state / 'app.lock').open('a+b')
    if instance_lock.tell() == 0:
        instance_lock.write(b'0')
        instance_lock.flush()
    instance_lock.seek(0)
    try:
        msvcrt.locking(instance_lock.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, '此下载器已在运行，请使用已打开的窗口。', 'Amazon Music', 0x40)
        instance_lock.close()
        return 0
    try:
        launch_ui(state)
    except OSError as exc:
        if type(exc).__name__ == 'RuntimeNotFoundError':
            import ctypes
            ctypes.windll.user32.MessageBoxW(None,
                '此电脑缺少 Windows App Runtime 1.8。请安装微软官方 x64 运行时后重新打开。\n\n'
                'https://aka.ms/windowsappsdk/1.8/latest/windowsappruntimeinstall-x64.exe',
                '需要 Windows App Runtime 1.8', 0x10)
        raise
    finally:
        instance_lock.close()
    return 0


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except Exception as error:
        print(f'启动失败：{error}', file=sys.stderr)
        raise
