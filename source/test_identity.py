"""Real legacy protocol fixtures, atomic renames and file-based shortcut checks."""
import importlib.util
import base64
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import identity
import updater as u
from update_helper import install_transaction
from release import create_release
from test_updater import payload


def load_legacy(name):
    path = Path(__file__).parent / 'compat' / (name + '_v104.py')
    spec = importlib.util.spec_from_file_location('legacy_' + name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


legacy_updater = load_legacy('updater')
with patch.dict(sys.modules, {'updater': legacy_updater}):
    legacy_helper = load_legacy('update_helper')


def to_legacy(folder):
    folder = Path(folder)
    os.rename(folder / u.EXE_NAME, folder / u.LEGACY_EXE_NAME)
    manifest = json.loads((folder / u.PACKAGE_MANIFEST).read_text(encoding='utf-8'))
    manifest['files'][u.LEGACY_EXE_NAME] = manifest['files'].pop(u.EXE_NAME)
    manifest['executable'] = u.LEGACY_EXE_NAME
    u.write_json(folder / u.PACKAGE_MANIFEST, manifest)
    return folder


def snapshot(folder):
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob('*') if p.is_file()}


class IdentityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='wwise-identity-')
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def test_104_stages_installs_and_migrates_with_preserved_state(self):
        old = to_legacy(payload(self.root / 'installed', '1.0.4', b'old'))
        (old / 'undo_state.json').write_text('keep this', encoding='utf-8')
        build = payload(self.root / 'build', '1.0.5', b'new')
        modern, manifest_path = create_release(build, self.root / 'releases', '1.0.5')
        manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
        release = legacy_updater.check_release('test-owner/test-repo', '1.0.4', lambda _: manifest)
        legacy_archive = modern.parent / manifest['windows_x64']['asset']
        self.assertEqual(release['sha256'], u.file_hash(legacy_archive))
        with patch.dict(os.environ, {'LOCALAPPDATA': str(self.root / 'cache')}):
            stage = legacy_updater.stage_release(release, opener=lambda _: legacy_archive.open('rb'))
        calls = []
        backup = legacy_helper.install_transaction(stage / 'payload', old, '1.0.5', lambda exe, v: calls.append(exe.name))
        self.assertEqual(calls, [u.LEGACY_EXE_NAME])
        self.assertEqual((backup / u.LEGACY_EXE_NAME).read_bytes(), b'old')
        identity.rename_installation(old, '1.0.5', lambda exe, v: calls.append(exe.name))
        self.assertEqual(calls[-1], u.EXE_NAME)
        self.assertFalse((old / u.LEGACY_EXE_NAME).exists())
        self.assertEqual((old / u.EXE_NAME).read_bytes(), b'new')
        self.assertEqual((old / 'undo_state.json').read_text(), 'keep this')
        self.assertEqual(json.loads((old / u.PACKAGE_MANIFEST).read_text(encoding='utf-8'))['files'][u.EXE_NAME], u.file_hash(old / u.EXE_NAME))

    def test_new_clients_prefer_modern_package_and_validate_legacy_fallback(self):
        modern, path = create_release(payload(self.root / 'build'), self.root / 'releases', '1.0.1')
        manifest = json.loads(path.read_text(encoding='utf-8'))
        release = u.check_release('test-owner/test-repo', '1.0.0', lambda _: manifest)
        self.assertTrue(release['url'].endswith(modern.name))
        self.assertEqual(release['sha256'], u.file_hash(modern))
        manifest['windows_x64_modern']['asset'] = 'invalid.zip'
        with self.assertRaises(u.UpdateError):
            u.check_release('test-owner/test-repo', '1.0.0', lambda _: manifest)
        del manifest['windows_x64_modern']
        self.assertIn('/X3-Wwise-', u.check_release('test-owner/test-repo', '1.0.0', lambda _: manifest)['url'])

    def test_new_installer_normalizes_legacy_payload_and_rolls_back_original_name(self):
        old = to_legacy(payload(self.root / 'old', '1.0.4', b'old'))
        new = to_legacy(payload(self.root / 'new', '1.0.5', b'new'))
        before = snapshot(old)
        def fail(*_):
            raise RuntimeError('health failure')
        with self.assertRaisesRegex(u.UpdateError, '已恢复旧版'):
            install_transaction(new, old, '1.0.5', fail)
        self.assertEqual(snapshot(old), before)
        with patch('update_helper.repair_shortcuts', return_value={'updated': [], 'errors': []}):
            install_transaction(new, old, '1.0.5', lambda *_: None)
        self.assertEqual(identity.installed_executable(old).name, u.EXE_NAME)
        self.assertFalse((old / u.LEGACY_EXE_NAME).exists())
        u.validate_payload(old, '1.0.5')

    def test_manually_renamed_old_exe_can_update(self):
        old = to_legacy(payload(self.root / 'old', '1.0.4', b'old'))
        os.rename(old / u.LEGACY_EXE_NAME, old / u.EXE_NAME)
        install_transaction(payload(self.root / 'new', '1.0.5'), old, '1.0.5', lambda *_: None)
        u.validate_payload(old, '1.0.5')

    def test_name_migration_rolls_back_exact_manifest_on_failed_health_or_write(self):
        old = to_legacy(payload(self.root / 'old', '1.0.5'))
        before = snapshot(old)
        def fail(*_):
            raise RuntimeError('health failure')
        with self.assertRaises(u.UpdateError):
            identity.rename_installation(old, '1.0.5', fail)
        self.assertEqual(snapshot(old), before)
        with patch('identity.write_json', side_effect=OSError('disk full')):
            with self.assertRaises(u.UpdateError):
                identity.rename_installation(old, '1.0.5')
        self.assertEqual(snapshot(old), before)

    def test_name_migration_rejects_conflicts_and_tamper(self):
        old = to_legacy(payload(self.root / 'old', '1.0.5'))
        (old / u.EXE_NAME).write_bytes(b'unrelated')
        before = snapshot(old)
        with self.assertRaises(u.UpdateError):
            identity.rename_installation(old, '1.0.5')
        self.assertEqual(before, snapshot(old))
        (old / u.EXE_NAME).unlink()
        (old / u.LEGACY_EXE_NAME).write_bytes(b'tampered')
        with self.assertRaises(u.UpdateError):
            identity.rename_installation(old, '1.0.5')

    def test_health_check_skips_migration_and_migration_precedes_tk(self):
        import app
        with patch.object(app.updater, 'start_name_migration', return_value=True) as migrate, patch.object(app.tk, 'Tk') as create, patch.object(sys, 'argv', ['app.exe']):
            app.main()
            migrate.assert_called_once_with()
            create.assert_not_called()
        receipt = self.root / 'health.json'
        fake_ffmpeg = self.root / 'ffmpeg.exe'
        fake_ffmpeg.write_bytes(b'engine')
        with patch.object(app.updater, 'start_name_migration') as migrate, patch.object(app.tk, 'Tk'), patch.object(app.ttk, 'Style'), patch.object(app, 'App'), patch.object(app, 'find_ffmpeg', return_value=str(fake_ffmpeg)), patch.object(sys, 'argv', ['app.exe','--update-health-check',str(receipt)]):
            app.main()
            migrate.assert_not_called()
        self.assertTrue(json.loads(receipt.read_text())['ok'])

    @unittest.skipUnless(os.name == 'nt', 'Windows .lnk files')
    def test_shortcut_file_repair_preserves_unrelated_targets_and_arguments(self):
        folder = self.root / 'shortcuts'
        folder.mkdir()
        old, new = self.root / u.LEGACY_EXE_NAME, self.root / u.EXE_NAME
        request = self.root / 'shortcuts.json'
        u.write_json(request, {'folder':str(folder),'old':str(old),'new':str(new)})
        script = self.root / 'test-shortcuts.ps1'
        script.write_text(r'''
$RequestPath=$env:WWISE_SHORTCUT_REQUEST
$Read=$env:WWISE_SHORTCUT_READ -eq '1'
[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)
$ErrorActionPreference='Stop'
$request=Get-Content -LiteralPath $RequestPath -Raw -Encoding UTF8 | ConvertFrom-Json
if (-not $Read) {
    foreach ($name in @('匹配','其他','新版')) {
        $link=[WwiseShortcutFile]::new((Join-Path $request.folder ($name+'.lnk')))
        $link.TargetPath=if($name -eq '匹配'){$request.old}elseif($name -eq '新版'){$request.new}else{'C:\Windows\notepad.exe'}
        $link.Arguments='--preserve argument'
        $link.Save()
        $link.Dispose()
    }
} else {
    $result=@{}
    foreach($file in Get-ChildItem -LiteralPath $request.folder -Filter '*.lnk') {
        $link=[WwiseShortcutFile]::new($file.FullName)
        $result[$file.BaseName]=@{target=$link.TargetPath;args=$link.Arguments;canonical=[WwiseShortcutFile]::CanonicalPath($link.TargetPath)}
        $link.Dispose()
    }
    $result | ConvertTo-Json -Compress
}
''', encoding='utf-8-sig')
        command=['powershell.exe','-NoProfile','-NonInteractive','-EncodedCommand',base64.b64encode((identity.SHORTCUT_API + script.read_text(encoding='utf-8-sig')).encode('utf-16-le')).decode('ascii')]
        environment = {**os.environ, 'WWISE_SHORTCUT_REQUEST': str(request)}
        created = subprocess.run(command, env=environment, capture_output=True, encoding='utf-8', errors='replace', creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(created.returncode, 0, created.stderr)
        before=subprocess.run(command, env={**environment, 'WWISE_SHORTCUT_READ': '1'}, check=True,capture_output=True,encoding='utf-8',errors='replace',creationflags=subprocess.CREATE_NO_WINDOW)
        result=identity.repair_shortcuts(old,new,roots=[folder])
        self.assertEqual(result['errors'], [])
        self.assertEqual(len(result['updated']), 1, json.dumps({'requested':str(old),'canonical':str(old.resolve()),'before':json.loads(before.stdout),'result':result}, ensure_ascii=False))
        read=subprocess.run(command, env={**environment, 'WWISE_SHORTCUT_READ': '1'}, check=True,capture_output=True,encoding='utf-8',errors='replace',creationflags=subprocess.CREATE_NO_WINDOW)
        links=json.loads(read.stdout)
        self.assertEqual(Path(links['匹配']['target']).resolve(),new.resolve())
        self.assertEqual(links['匹配']['args'],'--preserve argument')
        self.assertEqual(links['其他']['target'],r'C:\Windows\notepad.exe')


if __name__ == '__main__':
    unittest.main(verbosity=2)
