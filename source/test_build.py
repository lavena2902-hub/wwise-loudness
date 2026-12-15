"""Headless safeguards for the compact build; never create Tk or call Wwise."""
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import patch
import zlib

import build


class CompactBuildTests(unittest.TestCase):
    def test_runtime_keeps_recursive_and_delay_imports_and_license_files(self):
        # A tiny PE graph models a shared FFmpeg build. A copied dependency can
        # itself need a DLL, and delay imports must not disappear from the ZIP.
        graph = {'ffmpeg.exe': (['AVCODEC.DLL'], ['avformat.dll']),
                 'avcodec.dll': (['avutil.dll', 'kernel32.dll'], []),
                 'avformat.dll': (['avutil.dll'], []),
                 'avutil.dll': (['avcodec.dll'], [])}

        class PE:
            def __init__(self, path, fast_load):
                imported, delayed = graph[Path(path).name.casefold()]
                self.DIRECTORY_ENTRY_IMPORT = [types.SimpleNamespace(dll=name.encode()) for name in imported]
                self.DIRECTORY_ENTRY_DELAY_IMPORT = [types.SimpleNamespace(dll=name.encode()) for name in delayed]

            def parse_data_directories(self, directories):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

        fake_pefile = types.SimpleNamespace(PE=PE, DIRECTORY_ENTRY={
            'IMAGE_DIRECTORY_ENTRY_IMPORT': 1, 'IMAGE_DIRECTORY_ENTRY_DELAY_IMPORT': 13})
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'input'
            source.mkdir()
            for name in (*graph, 'ffplay.exe', 'ffprobe.exe', 'unrelated.dll'):
                (source / name).write_bytes(b'fixture')
            (source / 'COPYING.LGPLv3').write_text('license fixture', encoding='utf-8')
            (source / 'NOTICE.md').write_text('exact source and build notice', encoding='utf-8')
            (source / 'BUILD-CONFIGURATION.txt').write_text('--disable-everything --enable-ffmpeg', encoding='utf-8')
            (source / 'SOURCE.tar.xz').write_bytes(b'source archive is not a runtime file')
            (source / 'licenses').mkdir()
            (source / 'licenses' / 'COPYING.LGPLv2.1').write_text('license fixture', encoding='utf-8')
            with patch.dict(sys.modules, {'pefile': fake_pefile}):
                runtime = build.stage_ffmpeg(source, root)
            self.assertEqual({path.relative_to(runtime).as_posix() for path in runtime.rglob('*') if path.is_file()},
                             {'ffmpeg.exe', 'avcodec.dll', 'avformat.dll', 'avutil.dll',
                              'COPYING.LGPLv3', 'NOTICE.md', 'BUILD-CONFIGURATION.txt', 'licenses/COPYING.LGPLv2.1'})

    def test_size_limit_counts_nested_files_and_rejects_unused_tools(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / '_internal').mkdir()
            (root / '_internal/runtime.dll').write_bytes(b'x' * 800)
            (root / 'app.exe').write_bytes(b'x' * 200)
            self.assertEqual(build.verify_build_size(root, 0.001)['installed_bytes'], 1000)
            with self.assertRaises(ValueError):
                build.verify_build_size(root, 0.000999)
            (root / '_internal/ffprobe.exe').write_bytes(b'')
            with self.assertRaises(ValueError):
                build.verify_build_size(root, 0)

    def test_all_avatar_pngs_are_valid_rgb_assets_at_their_declared_size(self):
        assets = Path(build.HERE) / 'assets'
        for size in (64, 80, 96, 112, 128, 160, 192, 256, 384):
            with self.subTest(size=size):
                raw = (assets / ('avatar-%d.png' % size)).read_bytes()
                self.assertEqual(raw[:8], b'\x89PNG\r\n\x1a\n')
                width, height, depth, color = struct.unpack('>IIBB', raw[16:26])
                self.assertEqual((width, height, depth, color), (size, size, 8, 2))
                chunks, offset = [], 8
                while offset < len(raw):
                    length = struct.unpack('>I', raw[offset:offset + 4])[0]
                    name = raw[offset + 4:offset + 8]
                    data = raw[offset + 8:offset + 8 + length]
                    crc = struct.unpack('>I', raw[offset + 8 + length:offset + 12 + length])[0]
                    self.assertEqual(zlib.crc32(name + data), crc)
                    if name == b'IDAT':
                        chunks.append(data)
                    offset += 12 + length
                self.assertEqual(len(zlib.decompress(b''.join(chunks))), size * (size * 3 + 1))

    def test_waapi_import_and_excel_export_work_without_excluded_runtime_modules(self):
        # Run a fresh interpreter so already-imported optional packages cannot
        # hide a dependency accidentally introduced into the production build.
        code = '''
import builtins, sys
from pathlib import Path
blocked = {'PIL', 'numpy', 'pandas', 'matplotlib', 'scipy'}
original_import = builtins.__import__
def limited_import(name, *args, **kwargs):
    if name.split('.')[0] in blocked:
        raise ImportError('Excluded runtime dependency: ' + name)
    return original_import(name, *args, **kwargs)
builtins.__import__ = limited_import
from waapi import WaapiClient
import event_report
from openpyxl import load_workbook
path = Path(sys.argv[1])
event_report.export_xlsx({'status': 'verified', 'events': [], 'changed_entries': [],
    'warnings': [], 'lookup_complete': True, 'time': 'test'}, str(path))
workbook = load_workbook(path)
assert workbook.sheetnames == ['事件名单', '修改明细']
assert not (blocked & {name.split('.')[0] for name in sys.modules})
print('WAAPI import and typed Excel report passed without optional runtime packages')
'''
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run([sys.executable, '-c', code, str(Path(directory) / 'report.xlsx')],
                                    cwd=build.HERE, capture_output=True, text=True,
                                    encoding='utf-8', env={**__import__('os').environ, 'PYTHONIOENCODING': 'utf-8'})
            self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == '__main__':
    unittest.main()
