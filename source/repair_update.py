"""One-time recovery for clients whose old installer rejects their location."""
import argparse
import ctypes
import json
import os
from pathlib import Path
import sys
import time

import updater as u
from identity import check_installation_directory
from update_helper import install_transaction, verify_startup, failure_result

REPOSITORY = 'lavena2902-hub/wwise-loudness'
MINIMUM_REPAIR_VERSION = '1.0.6'


def check_repair_file_access(executable):
    """Probe rename access to the EXE without changing it or reading any UI."""
    if os.name != 'nt':
        return
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateFileW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32,
                                  ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p]
    kernel.CreateFileW.restype = ctypes.c_void_p
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = kernel.CreateFileW(str(executable), 0x00010000, 7, None, 3, 0, None)
    if handle == ctypes.c_void_p(-1).value:
        code = ctypes.get_last_error()
        if code in (32, 33):
            raise u.UpdateError('程序文件正在被使用。请先关闭管理器，再运行更新修复工具。',
                                code='INSTALL_FILE_IN_USE')
        raise u.UpdateError('无法替换程序文件。请关闭管理器，检查文件权限，或以管理员身份运行修复工具。',
                            code='INSTALL_WRITE_DENIED') from ctypes.WinError(code)
    kernel.CloseHandle(handle)


def resolve_target(value):
    path = Path(str(value).strip().strip('"')).expanduser().resolve()
    if path.is_file():
        if path.name == 'install.json':
            data = json.loads(path.read_text(encoding='utf-8'))
            if data.get('application') != u.APP_ID:
                raise u.UpdateError('该安装记录不属于 Wwise 响度与增益管理器。')
            return Path(data['target']).resolve()
        if path.name not in (u.EXE_NAME, u.LEGACY_EXE_NAME):
            raise u.UpdateError('请选择管理器的程序 EXE，或失败日志旁的 install.json。')
        return path.parent
    return path


def run_repair(target, confirm=lambda _: True, progress=lambda *_: None):
    target = Path(target).resolve()
    executable = check_installation_directory(target, check_write=True)
    check_repair_file_access(executable)
    current = json.loads((target / u.PACKAGE_MANIFEST).read_text(encoding='utf-8'))['version']
    release = u.check_release(REPOSITORY, '0.0.0')
    if release is None:
        raise u.UpdateError('暂时没有可安装的正式版本。')
    if u.version_tuple(release['version']) < u.version_tuple(MINIMUM_REPAIR_VERSION):
        raise u.UpdateError('修复版尚未正式发布，请稍后再运行更新修复工具。')
    if u.version_tuple(release['version']) < u.version_tuple(current):
        raise u.UpdateError('本机版本高于当前正式版，已停止修复以保留本机版本。')
    if not confirm(release):
        return None
    stage = u.stage_release(release, progress=progress)
    try:
        backup = install_transaction(stage / 'payload', target, release['version'],
            lambda exe, version: verify_startup(exe, version, stage))
        result = {'status': 'updated', 'version': release['version'], 'target': str(target),
                  'executable': str(target / u.EXE_NAME), 'backup': str(backup), 'mode': 'repair'}
        u.write_json(stage / 'result.json', result)
        return result
    except Exception as exc:
        u.write_json(stage / 'result.json', failure_result(exc, target, stage,
                     {'version': release['version'], 'mode': 'repair'}))
        raise u.UpdateError(str(exc) + '\n更新日志：' + str(stage / 'result.json'),
                            code=getattr(exc, 'code', 'UPDATE_FAILED')) from exc


def main(argv=None):
    parser = argparse.ArgumentParser(description='更新修复工具：放到管理器旁边，关闭管理器后运行。')
    parser.add_argument('path', nargs='?', help='管理器文件夹、程序 EXE 或旧版 install.json')
    parser.add_argument('--check-only', action='store_true', help='仅检查安装目录，不联网或替换程序')
    parser.add_argument('--yes', action='store_true', help='确认更新；用于命令行调用')
    options = parser.parse_args(argv)
    target = None
    try:
        if options.path:
            target = resolve_target(options.path)
        else:
            base = Path(sys.executable if getattr(sys, 'frozen', False) else __file__).parent.resolve()
            if any((base / name).is_file() for name in (u.EXE_NAME, u.LEGACY_EXE_NAME)):
                target = base
            else:
                print('请关闭管理器，将管理器 EXE 或失败日志旁的 install.json 拖入此窗口，然后按 Enter。')
                target = resolve_target(input('程序位置：'))
        executable = check_installation_directory(target, check_write=True)
        if options.check_only:
            print(json.dumps({'ok': True, 'target': str(target), 'executable': str(executable),
                              'tool_version': u.build_info()['version']}, ensure_ascii=False))
            return 0
        print('Wwise 响度与增益管理器 · 更新修复工具')
        print('程序位置：' + str(target))
        print('请先关闭管理器。更新保留撤回快照、名单和更新设置。')
        def confirm(release):
            print('将安装正式版 v' + release['version'])
            return options.yes or input('按 Enter 开始；输入 N 取消：').strip().lower() != 'n'
        last = [0.0]
        def progress(done, total, message=''):
            if time.monotonic() - last[0] >= 5 or message:
                print(message or '下载进度：%.1f%%' % (100 * done / total), flush=True)
                last[0] = time.monotonic()
        result = run_repair(target, confirm=confirm, progress=progress)
        if result is None:
            print('已取消，原程序保留。')
            return 0
        print('更新成功：v' + result['version'])
        print('可启动：' + result['executable'])
        print('之后继续在程序内使用「帮助 → 检查更新」。')
        return 0
    except (KeyboardInterrupt, EOFError):
        print('\n已取消，请保留现有程序和更新日志。')
        return 1
    except Exception as exc:
        print('更新未完成：' + u.public_message(str(exc), REPOSITORY))
        return 1
    finally:
        if getattr(sys, 'frozen', False) and not options.check_only and not options.yes:
            try:
                input('\n按 Enter 关闭窗口。')
            except (EOFError, KeyboardInterrupt):
                pass


if __name__ == '__main__':
    raise SystemExit(main())
