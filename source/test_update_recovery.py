"""Filesystem-only regression checks for installer locations and old-client repair."""
import contextlib
import ctypes
import io
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import identity
import repair_update
import update_helper as helper
import updater as u
from test_updater import payload
from test_identity import legacy_helper, legacy_updater, snapshot, to_legacy


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='wwise-recovery-')
        self.root = Path(self.temp.name).resolve()

    def tearDown(self):
        self.temp.cleanup()

    def installed(self, name='用户的程序', legacy=False):
        target = payload(self.root / name, '1.0.5', b'old')
        if legacy:
            to_legacy(target)
        for name in ('undo_state.json', 'last_write_report.json', 'update_config.json', '其他软件.txt'):
            (target / name).write_text('保留 ' + name, encoding='utf-8')
        return target

    def assert_state(self, target):
        for name in ('undo_state.json', 'last_write_report.json', 'update_config.json', '其他软件.txt'):
            self.assertEqual((target / name).read_text(encoding='utf-8'), '保留 ' + name)

    def test_user_home_rejected_by_old_helper_can_update_in_place(self):
        target = self.installed(legacy=True)
        new = payload(self.root / 'new', '1.0.6')
        with patch('pathlib.Path.home', return_value=target):
            with self.assertRaisesRegex(legacy_updater.UpdateError, '安装目录无效'):
                legacy_helper.install_transaction(new, target, '1.0.6', lambda *_: None)
            self.assertEqual(u.preflight_installation(target).name, u.LEGACY_EXE_NAME)
            backup = helper.install_transaction(new, target, '1.0.6', lambda *_: None)
        self.assertEqual((target / u.EXE_NAME).read_bytes(), b'new')
        self.assertEqual((backup / u.LEGACY_EXE_NAME).read_bytes(), b'old')
        self.assert_state(target)

    def test_nested_user_cache_is_allowed_and_unrelated_files_survive(self):
        target = self.installed(legacy=True)
        cache = target / 'AppData' / 'Local' / 'X3-Wwise' / 'updates'
        cache.mkdir(parents=True)
        new = payload(cache / 'payload', '1.0.6')
        with self.assertRaisesRegex(legacy_updater.UpdateError, '安装目录无效'):
            legacy_helper.install_transaction(new, target, '1.0.6', lambda *_: None)
        helper.install_transaction(new, target, '1.0.6', lambda *_: None)
        self.assertTrue((new / u.EXE_NAME).exists())
        self.assert_state(target)

    @unittest.skipUnless(os.name == 'nt', 'Windows drive root paths')
    def test_drive_root_uses_a_unique_child_workspace_without_writing_the_root(self):
        drive_root = Path(self.root.anchor).resolve()
        synthetic = drive_root / '.wwise-update-test-only'
        with patch.object(helper.tempfile, 'mkdtemp', return_value=str(synthetic)) as create:
            transaction, workspace = helper.create_transaction_directory(drive_root)
        self.assertEqual(create.call_args.kwargs['dir'], drive_root)
        self.assertEqual(workspace, drive_root)
        self.assertEqual(transaction.parent, drive_root)

    def test_protected_parent_falls_back_to_app_directory(self):
        target = self.installed()
        new = payload(self.root / 'new', '1.0.6')
        original = tempfile.mkdtemp
        def create(*args, **kwargs):
            if Path(kwargs.get('dir', '')).resolve() == target.parent:
                raise PermissionError('protected parent')
            return original(*args, **kwargs)
        with patch.object(helper.tempfile, 'mkdtemp', side_effect=create):
            backup = helper.install_transaction(new, target, '1.0.6', lambda *_: None)
        self.assertTrue(backup.is_relative_to(target))
        self.assertEqual((backup / u.EXE_NAME).read_bytes(), b'old')
        self.assert_state(target)

    def test_app_local_work_folder_rolls_back_all_managed_files(self):
        target = self.installed()
        new = payload(self.root / 'new', '1.0.6')
        before = snapshot(target)
        original = tempfile.mkdtemp
        def create(*args, **kwargs):
            if Path(kwargs.get('dir', '')).resolve() == target.parent:
                raise PermissionError('protected parent')
            return original(*args, **kwargs)
        with patch.object(helper.tempfile, 'mkdtemp', side_effect=create):
            with self.assertRaisesRegex(u.UpdateError, '已恢复旧版'):
                helper.install_transaction(new, target, '1.0.6', Mock(side_effect=RuntimeError('health failed')))
        self.assertEqual(before, snapshot(target))

    def test_payload_inside_runtime_is_rejected_before_any_replacement(self):
        target = self.installed()
        (target / '_internal' / 'cache').mkdir()
        new = payload(target / '_internal' / 'cache' / 'payload', '1.0.6')
        before = snapshot(target)
        with self.assertRaises(u.UpdateError) as error:
            helper.install_transaction(new, target, '1.0.6', Mock())
        self.assertEqual(error.exception.code, 'INSTALL_PATH_OVERLAP')
        self.assertEqual(before, snapshot(target))

    def test_manifest_ownership_and_tamper_are_checked(self):
        target = self.installed()
        manifest_path = target / u.PACKAGE_MANIFEST
        manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
        manifest['application'] = 'another-app'
        u.write_json(manifest_path, manifest)
        with self.assertRaises(u.UpdateError) as error:
            u.preflight_installation(target)
        self.assertEqual(error.exception.code, 'INSTALL_MANIFEST_INVALID')
        manifest['application'] = u.APP_ID
        u.write_json(manifest_path, manifest)
        (target / u.EXE_NAME).write_bytes(b'tampered')
        with self.assertRaises(u.UpdateError) as error:
            u.preflight_installation(target)
        self.assertEqual(error.exception.code, 'INSTALL_MANIFEST_INVALID')

    def test_write_permission_failure_is_specific_and_preserves_files(self):
        target = self.installed()
        before = snapshot(target)
        with patch.object(identity.tempfile, 'TemporaryFile', side_effect=PermissionError('read-only')):
            with self.assertRaises(u.UpdateError) as error:
                u.preflight_installation(target)
        self.assertEqual(error.exception.code, 'INSTALL_WRITE_DENIED')
        self.assertIn(str(target), str(error.exception))
        self.assertEqual(before, snapshot(target))

    def test_ui_preflight_failure_does_not_confirm_or_download(self):
        import app
        fake = SimpleNamespace(working=False, available_release={'version':'1.0.6'}, update_status_var=Mock())
        failure = u.UpdateError('目录没有写入权限', code='INSTALL_WRITE_DENIED')
        with patch('sys.frozen', True, create=True), patch.object(app.updater, 'preflight_installation', side_effect=failure), \
             patch.object(app.messagebox, 'askyesno') as dialog, patch.object(app.updater, 'stage_release') as download:
            app.App.on_install_update(fake)
        dialog.assert_not_called()
        download.assert_not_called()
        fake.update_status_var.set.assert_called_once_with(str(failure))

    def test_failure_log_identifies_target_version_and_reason(self):
        error = u.UpdateError('目录没有写入权限', code='INSTALL_WRITE_DENIED')
        result = helper.failure_result(error, self.root / '用户目录', self.root / 'stage',
                                      {'version':'1.0.6', 'mode':'repair'})
        self.assertEqual(result['target'], str(self.root / '用户目录'))
        self.assertEqual(result['requested_version'], '1.0.6')
        self.assertEqual(result['error_code'], 'INSTALL_WRITE_DENIED')
        self.assertEqual(result['mode'], 'repair')

    def test_repair_cli_upgrades_a_legacy_installation_and_preserves_state(self):
        target = self.installed(legacy=True)
        stage = self.root / 'stage'
        stage.mkdir()
        payload(stage / 'payload', '1.0.6')
        release = {'version':'1.0.6'}
        with patch.object(repair_update.u, 'check_release', return_value=release), \
             patch.object(repair_update.u, 'stage_release', return_value=stage), \
             patch.object(repair_update, 'verify_startup') as health, \
             contextlib.redirect_stdout(io.StringIO()):
            code = repair_update.main([str(target / u.LEGACY_EXE_NAME), '--yes'])
        self.assertEqual(code, 0)
        health.assert_called_once()
        result = json.loads((stage / 'result.json').read_text(encoding='utf-8'))
        self.assertEqual(result['status'], 'updated')
        self.assertEqual(result['mode'], 'repair')
        self.assertEqual((target / u.EXE_NAME).read_bytes(), b'new')
        self.assert_state(target)

    def test_cancelled_repair_does_not_download_or_replace(self):
        target = self.installed()
        before = snapshot(target)
        with patch.object(repair_update.u, 'check_release', return_value={'version':'1.0.6'}), \
             patch.object(repair_update.u, 'stage_release') as download:
            self.assertIsNone(repair_update.run_repair(target, confirm=lambda _: False))
        download.assert_not_called()
        self.assertEqual(before, snapshot(target))

    def test_repair_waits_for_the_fixed_release_without_installing_old_helpers(self):
        target = self.installed()
        with patch.object(repair_update.u, 'check_release', return_value={'version':'1.0.5'}), \
             patch.object(repair_update.u, 'stage_release') as download:
            with self.assertRaisesRegex(u.UpdateError, '尚未正式发布'):
                repair_update.run_repair(target)
        download.assert_not_called()

    @unittest.skipUnless(os.name == 'nt', 'Windows file sharing')
    def test_locked_exe_stops_repair_before_network_or_download(self):
        target = self.installed()
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.CreateFileW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32,
                                      ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p]
        kernel.CreateFileW.restype = ctypes.c_void_p
        kernel.CloseHandle.argtypes = [ctypes.c_void_p]
        handle = kernel.CreateFileW(str(target / u.EXE_NAME), 0x80000000, 1, None, 3, 0, None)
        self.assertNotEqual(handle, ctypes.c_void_p(-1).value)
        try:
            with patch.object(repair_update.u, 'check_release') as network:
                with self.assertRaises(u.UpdateError) as error:
                    repair_update.run_repair(target)
            self.assertEqual(error.exception.code, 'INSTALL_FILE_IN_USE')
            network.assert_not_called()
        finally:
            kernel.CloseHandle(handle)


if __name__ == '__main__':
    unittest.main(verbosity=2)
