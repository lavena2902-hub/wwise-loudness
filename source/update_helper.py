"""Standalone Windows installer; runs from a staging directory outside the app."""
import argparse
import ctypes
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import traceback

from updater import APP_ID, EXE_NAME, LEGACY_EXE_NAME, PACKAGE_MANIFEST, UpdateError, validate_payload, write_json, build_info
from identity import installed_executable, check_installation_directory, check_legacy_installation, rename_installation, repair_shortcuts


def wait_for_parent(pid, cancel, timeout=90):
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    kernel.OpenProcess.restype = ctypes.c_void_p
    kernel.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = kernel.OpenProcess(0x00100000, False, pid)
    if not handle:
        if ctypes.get_last_error() == 87:  # Process already exited.
            return
        raise UpdateError('无法等待原程序退出，请关闭程序后重试。')
    try:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if cancel.exists():
                raise UpdateError('安装已取消。')
            result = kernel.WaitForSingleObject(handle, 200)
            if result == 0:
                return
            if result != 258:
                raise UpdateError('等待原程序退出失败。')
        raise UpdateError('原程序未退出，更新已停止。')
    finally:
        kernel.CloseHandle(handle)


def create_transaction_directory(target):
    # Work on the same volume as the app. If its parent is protected, use a
    # unique app-local work folder; never move, delete or enumerate target itself.
    workspace = target.parent if target != target.parent else target
    try:
        transaction = Path(tempfile.mkdtemp(prefix='.wwise-update-', dir=workspace)).resolve()
    except PermissionError:
        workspace = target
        transaction = Path(tempfile.mkdtemp(prefix='.wwise-update-', dir=workspace)).resolve()
    assert transaction.parent == workspace.resolve()
    return transaction, workspace


def install_transaction(payload, target, version, health_check):
    payload, target = Path(payload).resolve(), Path(target).resolve()
    current_exe = check_installation_directory(target, check_write=True)
    if (payload == target or target.is_relative_to(payload) or
            payload.is_relative_to(target / '_internal')):
        raise UpdateError('更新缓存与程序运行库目录重叠。请使用更新修复工具重新下载更新。',
                          code='INSTALL_PATH_OVERLAP')
    validate_payload(payload, version)
    transaction, workspace = create_transaction_directory(target)
    candidate, backup = transaction / 'payload', transaction / 'backup'
    components = ['_internal', PACKAGE_MANIFEST]
    if (payload / '使用说明.md').is_file():
        components.append('使用说明.md')
    moved, installed = [], []
    try:
        shutil.copytree(payload, candidate)
        validate_payload(candidate, version)
        if (candidate / LEGACY_EXE_NAME).is_file():
            rename_installation(candidate, version)
        validate_payload(candidate, version)
        backup.mkdir()
        for name in [current_exe.name] + components:
            old = target / name
            if old.is_symlink():
                raise UpdateError('安装目录包含不支持的链接：' + name)
            if old.exists():
                os.replace(old, backup / name)
                moved.append(name)
        for name in [EXE_NAME] + components:
            os.replace(candidate / name, target / name)
            installed.append(name)
        health_check(target / EXE_NAME, version)
    except Exception as exc:
        recovery_errors = []
        for name in reversed(installed):
            try:
                os.replace(target / name, candidate / name)
            except OSError as error:
                recovery_errors.append(str(error))
        for name in reversed(moved):
            try:
                os.replace(backup / name, target / name)
            except OSError as error:
                recovery_errors.append(str(error))
        if recovery_errors:
            raise UpdateError('更新失败，部分文件未能恢复。备份目录：%s；%s' % (backup, '；'.join(recovery_errors))) from exc
        raise UpdateError('更新未完成，已恢复旧版。请关闭同目录的其他程序窗口，并检查磁盘空间与目录写入权限。\n%s' % exc) from exc
    finally:
        # Only the uniquely created payload may be deleted. The app and backup stay.
        if (candidate.exists() and not candidate.is_symlink() and
                candidate.resolve().parent == transaction and transaction.parent == workspace.resolve()):
            shutil.rmtree(candidate, ignore_errors=True)
    shortcut_result = repair_shortcuts(current_exe, target / EXE_NAME)
    if shortcut_result['updated'] or shortcut_result['errors']:
        write_json(backup / 'shortcut-result.json', shortcut_result)
    return backup


def verify_startup(executable, version, stage):
    receipt = stage / 'health.json'
    receipt.unlink(missing_ok=True)
    environment = os.environ.copy()
    for name in ('TCL_LIBRARY', 'TK_LIBRARY', 'TCL_LIBRARY_ORIG', 'TK_LIBRARY_ORIG'):
        environment.pop(name, None)
    process = subprocess.Popen([str(executable), '--update-health-check', str(receipt)], cwd=executable.parent,
                               env=environment, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    try:
        code = process.wait(timeout=45)
    except subprocess.TimeoutExpired:
        # PyInstaller onefile/onedir bootloaders may have a child process.
        # Terminate only this health-check process tree so it cannot lock rollback.
        subprocess.run(['taskkill.exe', '/PID', str(process.pid), '/T', '/F'],
                       creationflags=subprocess.CREATE_NO_WINDOW, timeout=10,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        process.wait(timeout=10)
        raise UpdateError('新版启动检查超时。')
    if code or not receipt.is_file() or json.loads(receipt.read_text(encoding='utf-8')) != {'version': version, 'ok': True}:
        raise UpdateError('新版启动检查失败。')


def failure_result(exc, target, stage, request=None):
    request = request or {}
    return {'status': 'failed', 'error': str(exc), 'error_code': getattr(exc, 'code', 'UPDATE_FAILED'),
            'target': str(target) if target is not None else None, 'stage': str(stage),
            'payload': str(Path(stage) / 'payload'), 'requested_version': request.get('version'),
            'mode': request.get('mode', 'install'), 'installer_version': build_info()['version'],
            'exception_type': type(exc).__name__, 'traceback': traceback.format_exc()}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--request', required=True)
    options = parser.parse_args()
    request_path = Path(options.request).resolve()
    stage = request_path.parent
    target = None
    request = {}
    try:
        request = json.loads(request_path.read_text(encoding='utf-8'))
        if request.get('application') != APP_ID:
            raise UpdateError('安装请求不匹配。')
        target = Path(request['target']).resolve()
        mode = request.get('mode', 'install')
        if mode == 'rename':
            check_legacy_installation(target, request['version'])
        elif mode == 'install':
            validate_payload(stage / 'payload', request['version'])
        else:
            raise UpdateError('安装请求模式不支持。')
        write_json(stage / 'ready.json', {'ready': True})
        wait_for_parent(int(request['parent_pid']), stage / 'cancel')
        if (stage / 'cancel').exists():
            raise UpdateError('安装已取消。')
        if mode == 'rename':
            rename_installation(target, request['version'],
                lambda executable, version: verify_startup(executable, version, stage))
            shortcuts = repair_shortcuts(target / LEGACY_EXE_NAME, target / EXE_NAME)
            write_json(stage / 'result.json', {'status': 'renamed', 'version': request['version'], 'shortcuts': shortcuts})
        else:
            backup = install_transaction(stage / 'payload', target, request['version'],
                lambda executable, version: verify_startup(executable, version, stage))
            write_json(stage / 'result.json', {'status': 'updated', 'version': request['version'], 'backup': str(backup)})
            staged_payload = (stage / 'payload').resolve()
            assert staged_payload.parent == stage.resolve()
            shutil.rmtree(staged_payload)
        subprocess.Popen([str(target / EXE_NAME)], cwd=target)
    except Exception as exc:
        write_json(stage / 'result.json', failure_result(exc, target, stage, request))
        ctypes.windll.user32.MessageBoxW(0, str(exc) + '\n\n更新日志：' + str(stage / 'result.json'), 'Wwise 更新', 16)
        if target and (stage / 'ready.json').exists() and not (stage / 'cancel').exists():
            try:
                subprocess.Popen([str(installed_executable(target)), '--skip-name-migration'], cwd=target)
            except UpdateError:
                pass
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
