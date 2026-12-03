import asyncio
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

spec = importlib.util.spec_from_file_location('music_app', Path(__file__).resolve().parent.parent / 'amazon_music_winui.py')
app = importlib.util.module_from_spec(spec)
spec.loader.exec_module(app)


class InputTests(unittest.TestCase):
    def test_escaped_pasted_links_use_track_asin_and_deduplicate(self):
        text = r'https\://music.amazon.com/albums/B0BTT5MBD8?do=play&trackAsin=B0BTT7VYPK&ts=1796259155\\'
        text += '\n[歌曲](https://music.amazon.com/albums/B0BTT5MBD8?trackAsin=B0BTT7VYPK)'
        text += '\nhttps://music.amazon.co.jp/albums/B0BZP1JM15?trackAsin=B0BZP32VN7&amp;ref=test'
        self.assertEqual(app.parse_inputs(text), [{'asin':'B0BTT7VYPK','type_hint':'track'},
                                                 {'asin':'B0BZP32VN7','type_hint':'track'}])

    def test_album_is_not_expanded_when_track_selected(self):
        self.assertEqual(app.parse_inputs('https://music.amazon.com/albums/B0BTT5MBD8'),
                         [{'asin':'B0BTT5MBD8','type_hint':'album'}])
        self.assertEqual(app.parse_inputs('B0BTT7VYPK'), [{'asin':'B0BTT7VYPK','type_hint':None}])

    def test_invalid_inputs(self):
        for text in ['', 'hello', 'https://music.amazon.com/artists/B0BTT5MBD8',
                     'https://music.amazon.com/albums/B0BTT5MBD8?trackAsin=invalid']:
            with self.subTest(text=text), self.assertRaises(ValueError):
                app.parse_inputs(text)

    def test_log_redaction(self):
        text = app.sanitize('failed https://x.example/?token=SECRET refresh_token=SECRET access_token:SECRET')
        self.assertNotIn('SECRET', text)


class EngineTests(unittest.TestCase):
    def test_bundled_initialization_never_installs_packages(self):
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder)
            (state/'downloader/.git').mkdir(parents=True)
            (state/'downloader/src/amzdl').mkdir(parents=True)
            (state/'downloader/src/amzdl/__init__.py').write_text('', encoding='utf-8')
            calls = []
            with patch.dict(os.environ, {'AMAZON_MUSIC_BUNDLED_PACKAGES':folder}), \
                 patch.object(app.shutil,'which',return_value='git.exe'), \
                 patch.object(app,'run_command',side_effect=lambda args:calls.append(args)), \
                 patch.object(app,'emit'):
                app.initialize(state)
                self.assertTrue(app.is_ready(state))
            self.assertFalse((state/'engine-env').exists())
            self.assertFalse(any('pip' in str(part) for args in calls for part in args))
            profile = json.loads((state/'backend.json').read_text(encoding='utf-8'))
            self.assertEqual(profile['python'], sys.executable)

    def test_no_spatial_stream_does_not_download_flac(self):
        track = SimpleNamespace(asin='B0BTT7VYPK',artist='Test',title='Track')
        for quality in ['SPATIAL_RA360','SPATIAL_ATMOS']:
            with self.subTest(quality=quality), tempfile.TemporaryDirectory() as folder:
                events = []
                with patch('amzdl.api.auth.get_session',return_value=object()), \
                     patch('amzdl.metadata.metadata.fetch_metadata',return_value=('track',track)), \
                     patch('amzdl.download.mpd_info.fetch_representations',return_value=[
                         {'codec':'flac','bandwidth':9999999,'track_type':'UHD'}]), \
                     patch('amzdl.download.fetch_track.process_track',new_callable=AsyncMock) as process, \
                     patch.object(app,'emit',side_effect=lambda event,**data:events.append({'event':event,**data})):
                    code = asyncio.run(app.download(Path(folder), {'quality':quality,'account':'US',
                                                                  'text':'B0BTT7VYPK','output':folder}))
                process.assert_not_called()
                self.assertEqual(code,0)
                report = json.loads(next((Path(folder)/'_reports').glob('*.json')).read_text(encoding='utf-8'))
                self.assertEqual(report['tracks'],[])
                self.assertEqual(len(report['unavailable']),1)
                self.assertFalse(list(Path(folder).rglob('*.flac')))

    def test_oauth_callback_is_delivered_without_echoing_callback(self):
        events = []
        def fake_login(country):
            from amzdl.api import auth
            returned = auth._cli_oauth_callback('https://amazon.example/oauth','app',country)
            self.assertEqual(returned,'https://amazon.example/return?code=PRIVATE')
        from amzdl.api import auth
        with patch.object(auth,'_cli_oauth_callback'), patch.object(auth,'login',side_effect=fake_login), \
             patch('sys.stdin',io.StringIO('https://amazon.example/return?code=PRIVATE\n')), \
             patch.object(app,'emit',side_effect=lambda event,**data:events.append({'event':event,**data})):
            app.login(Path('.'),{'account':'US'})
        self.assertEqual([e['event'] for e in events],['oauth','done'])
        self.assertNotIn('PRIVATE',json.dumps(events))


if __name__ == '__main__':
    unittest.main(verbosity=2)
