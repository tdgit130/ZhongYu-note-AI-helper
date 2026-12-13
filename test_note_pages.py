import contextlib
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / 'app'))
import remote_profile
import codex_common
import zy_client
from note_pages import page_images


PNG = b'\x89PNG\r\n\x1a\n' + b'page-data'


class NotePages(unittest.TestCase):
    def setUp(self):
        (ROOT / '_out').mkdir(exist_ok=True)
        self.temp = Path(self.enterContext(
            tempfile.TemporaryDirectory(dir=ROOT / '_out')))
        self.client = Mock()

    def resource(self, page, name):
        return dict(pageIndex=page, ossImageUrl=f'https://notes.aliyuncs.com/{page}/{name}')

    def test_resource_order_and_photo_fallback(self):
        rows = [
            self.resource('10', 'screenshot.png'),
            self.resource('2', 'screenshot.png'),
            self.resource('10', 'photo.webp'),
            self.resource('2', 'photo.jpg'),
            self.resource('2', 'router.bin'),
            self.resource('0', 'screenshot.png'),
        ]
        self.assertEqual(page_images(rows, screenshots=True), [
            'https://notes.aliyuncs.com/0/screenshot.png',
            'https://notes.aliyuncs.com/2/screenshot.png',
            'https://notes.aliyuncs.com/10/screenshot.png',
        ])
        self.assertEqual(page_images(rows, screenshots=False), [
            'https://notes.aliyuncs.com/0/screenshot.png',
            'https://notes.aliyuncs.com/2/photo.jpg',
            'https://notes.aliyuncs.com/10/photo.webp',
        ])

    def test_codex_page_download_and_partial_wait(self):
        self.client.get_resources.return_value = [
            self.resource('1', 'screenshot.png'),
            self.resource('0', 'screenshot.png'),
        ]
        response = Mock()
        response.read.return_value = PNG
        with patch.object(zy_client, 'open_request',
                          return_value=contextlib.nullcontext(response)):
            paths = codex_common.page_images(
                self.client, 'note', self.temp, require_all=False)
        self.assertEqual([path.name for path in paths], ['page-0.png', 'page-1.png'])
        self.assertTrue(all(path.read_bytes() == PNG for path in paths))

        self.client.get_resources.return_value = [
            self.resource('0', 'screenshot.png'),
            self.resource('1', 'header.bin'),
        ]
        with self.assertRaisesRegex(codex_common.PagesPending, '未同步'):
            codex_common.page_images(self.client, 'note', self.temp, require_all=True)

    def test_more_than_eight_synced_pages_are_downloaded_in_order(self):
        self.client.get_resources.return_value = [
            self.resource(index, 'screenshot.png') for index in reversed(range(9))]
        response = Mock()
        response.read.return_value = PNG
        with patch.object(zy_client, 'open_request',
                          return_value=contextlib.nullcontext(response)) as request:
            paths = codex_common.page_images(
                self.client, 'note', self.temp, require_all=True)

        self.assertEqual([path.name for path in paths], [f'page-{index}.png' for index in range(9)])
        self.assertEqual([call.args[0].full_url for call in request.call_args_list],
                         [f'https://notes.aliyuncs.com/{index}/screenshot.png' for index in range(9)])
        self.assertTrue(all(path.read_bytes() == PNG for path in paths))

    def test_foreign_page_host_is_rejected(self):
        self.client.get_resources.return_value = [
            dict(pageIndex=0, ossImageUrl='https://example.invalid/screenshot.png')]
        with self.assertRaisesRegex(ValueError, '来源不受支持'):
            codex_common.page_images(self.client, 'note', self.temp)


if __name__ == '__main__':
    unittest.main()
