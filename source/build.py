# -*- coding: utf-8 -*-
"""PyInstaller 打包脚本 - 生成与 v3 一致的 onedir 产物

注意：OTTOAgent 运行环境会注入 TCL_LIBRARY / TK_LIBRARY 指向它自己的
_tcl_data（Tcl 8.6.12），与系统 Python 3.13 的 Tcl 8.6.15 版本冲突。
这会导致 PyInstaller 找不到 tkinter 组件、打不出 tk86t.dll，
最终产物启动即崩溃。所以打包前必须清除这些变量。
"""
import os
import subprocess
import sys
import json
import shutil
import tempfile
from pathlib import Path

from updater import DEFAULT_VERSION, normalize_repo, version_tuple

HERE = os.path.dirname(os.path.abspath(__file__))
NAME = 'Wwise响度与增益管理器'


def stage_ffmpeg(source, output):
    """Bundle the used command, its local PE dependencies, and notices only.

    Upstream FFmpeg downloads also contain ffplay/ffprobe and sometimes large
    documentation/source trees. They are not part of this app's runtime.
    """
    import pefile  # Installed with PyInstaller; used only while building.

    source = Path(source).resolve()
    runtime = Path(tempfile.mkdtemp(prefix='ffmpeg-runtime-', dir=output)).resolve()
    if not runtime.is_relative_to(Path(output).resolve()):
        raise ValueError('FFmpeg 暂存目录超出构建目录。')
    available = {path.name.casefold(): path for path in source.iterdir()
                 if path.is_file() and path.suffix.casefold() == '.dll'}
    pending, copied = [source / 'ffmpeg.exe'], set()
    while pending:
        path = pending.pop()
        if path.name.casefold() in copied:
            continue
        copied.add(path.name.casefold())
        shutil.copy2(path, runtime / path.name)
        with pefile.PE(str(path), fast_load=True) as binary:
            binary.parse_data_directories(directories=[
                pefile.DIRECTORY_ENTRY['IMAGE_DIRECTORY_ENTRY_IMPORT'],
                pefile.DIRECTORY_ENTRY['IMAGE_DIRECTORY_ENTRY_DELAY_IMPORT']])
            for entry in list(getattr(binary, 'DIRECTORY_ENTRY_IMPORT', ())) + list(
                    getattr(binary, 'DIRECTORY_ENTRY_DELAY_IMPORT', ())):
                dependency = available.get(entry.dll.decode('ascii').casefold())
                if dependency is not None:
                    pending.append(dependency)
    notice_names = ('license', 'copying', 'notice', 'source', 'readme', 'configure',
                    'build-info', 'build-configuration')
    for path in source.iterdir():
        if path.is_file() and path.suffix.casefold() not in ('.exe', '.dll', '.zip', '.tar', '.gz', '.xz', '.7z') and (
                path.name.casefold().startswith(notice_names)):
            shutil.copy2(path, runtime / path.name)
    licenses = source / 'licenses'
    if licenses.is_dir():
        for path in licenses.rglob('*'):
            if path.is_file() and path.suffix.casefold() not in ('.exe', '.dll', '.zip', '.tar', '.gz', '.xz', '.7z'):
                target = runtime / path.relative_to(source)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, target)
    print('FFmpeg 运行组件:', ', '.join(sorted(copied)))
    return runtime


def verify_build_size(build, maximum_mb):
    """Keep regressions in runtime dependencies visible in the build result."""
    build = Path(build)
    files = [path for path in build.rglob('*') if path.is_file()]
    size = sum(path.stat().st_size for path in files)
    prohibited = [path for path in files if path.name.casefold() in ('ffplay.exe', 'ffprobe.exe')]
    if prohibited:
        raise ValueError('运行包包含未使用的 FFmpeg 工具：' + ', '.join(path.name for path in prohibited))
    print('安装目录: %.2f MB (%s 文件)' % (size / 1_000_000, len(files)))
    if maximum_mb > 0 and size > maximum_mb * 1_000_000:
        largest = sorted(files, key=lambda path: path.stat().st_size, reverse=True)[:10]
        for path in largest:
            print('  %.2f MB %s' % (path.stat().st_size / 1_000_000, path.relative_to(build)))
        raise ValueError('完整安装目录超过 %.2f MB 预算。' % maximum_mb)
    return {'installed_bytes': size, 'file_count': len(files), 'maximum_MB': maximum_mb}


def main():
    import argparse
    parser = argparse.ArgumentParser(description='构建独立 Windows 桌面程序')
    parser.add_argument('--output', default=os.path.join(HERE, 'work', 'package'))
    parser.add_argument('--version', default=DEFAULT_VERSION)
    parser.add_argument('--repo', default='')
    parser.add_argument('--ffmpeg', help='ffmpeg.exe 所在目录')
    parser.add_argument('--max-installed-mb', type=float, default=50.0,
                        help='完整安装目录大小上限（十进制 MB），0 表示仅报告大小')
    parser.add_argument('--no-gui-preflight', action='store_true', help='仅检查 Tcl，不创建本机窗口；GUI 检查由 CI 完成')
    options = parser.parse_args()
    output = os.path.abspath(options.output)
    version_tuple(options.version)
    repository = normalize_repo(options.repo) if options.repo else ''
    ffmpeg = options.ffmpeg or os.path.join(HERE, 'ffmpeg_src')
    if not os.path.isdir(ffmpeg):
        ffmpeg = os.path.join(os.path.dirname(HERE), '_internal', 'ffmpeg')
    if not os.path.isfile(os.path.join(ffmpeg, 'ffmpeg.exe')):
        print('找不到 ffmpeg.exe：请保留程序目录中的 _internal/ffmpeg。')
        return 2
    os.makedirs(output, exist_ok=True)
    ffmpeg = str(stage_ffmpeg(ffmpeg, output))
    py = sys.executable
    print('使用解释器:', py)

    # 关键：清掉 OTTOAgent 注入的 Tcl/Tk 路径，否则 tkinter 打包失败
    env = os.environ.copy()
    removed = []
    for k in ('TCL_LIBRARY', 'TK_LIBRARY', 'TCL_LIBRARY_ORIG', 'TK_LIBRARY_ORIG'):
        if k in env:
            removed.append('%s=%s' % (k, env[k]))
            del env[k]
    if removed:
        print('已清除干扰变量:')
        for r in removed:
            print('   ', r)

    # 自检：确认 tkinter 真的可用
    chk = subprocess.run(
        [py, '-c', ('import tkinter; print(tkinter.Tcl().eval("info patchlevel"))'
                   if options.no_gui_preflight else
                   'import tkinter; r=tkinter.Tk(); r.withdraw(); print(tkinter.TkVersion); r.destroy()')],
        capture_output=True, text=True, env=env)
    if chk.returncode != 0:
        print('!! tkinter 自检失败：')
        print(chk.stderr[:1200])
        return 2
    print('tkinter 自检通过, TkVersion =', chk.stdout.strip())

    config = Path(output) / 'build-config.json'
    config.write_text(json.dumps({'version': options.version.lstrip('v'), 'repository': repository}), encoding='utf-8')
    helper_output = Path(output) / 'helper'
    helper_args = [py, '-m', 'PyInstaller', '--noconfirm', '--clean', '--onefile', '--windowed',
        '--name', 'update-helper', '--distpath', str(helper_output / 'dist'),
        '--workpath', str(helper_output / 'build'), '--specpath', str(helper_output),
        '--add-data', str(config) + os.pathsep + '.',
        os.path.join(HERE, 'update_helper.py')]
    helper_result = subprocess.call(helper_args, cwd=HERE, env=env)
    if helper_result:
        return helper_result

    repair_output = Path(output) / 'repair'
    repair_result = subprocess.call([py, '-m', 'PyInstaller', '--noconfirm', '--clean', '--onefile', '--console',
        '--name', 'Wwise更新修复工具', '--icon', os.path.join(HERE, 'assets', 'app.ico'),
        '--distpath', str(repair_output / 'dist'), '--workpath', str(repair_output / 'build'),
        '--specpath', str(repair_output), '--add-data', str(config) + os.pathsep + '.',
        os.path.join(HERE, 'repair_update.py')], cwd=HERE, env=env)
    if repair_result:
        return repair_result

    args = [
        py, '-m', 'PyInstaller',
        '--noconfirm',
        '--clean',
        '--onedir',
        '--windowed',
        '--name', NAME,
        '--icon', os.path.join(HERE, 'assets', 'app.ico'),
        '--add-data', os.path.join(HERE, 'assets') + os.pathsep + 'assets',
        '--distpath', os.path.join(output, 'dist'),
        '--workpath', os.path.join(output, 'build'),
        '--specpath', output,
        '--add-data', ffmpeg + os.pathsep + 'ffmpeg',
        '--add-data', str(config) + os.pathsep + '.',
        '--add-binary', str(helper_output / 'dist' / 'update-helper.exe') + os.pathsep + '.',
        '--hidden-import', 'waapi',
        '--collect-all', 'waapi',
        '--exclude-module', 'PIL',
        '--exclude-module', 'numpy',
        '--exclude-module', 'pandas',
        '--exclude-module', 'matplotlib',
        '--exclude-module', 'scipy',
        os.path.join(HERE, 'app.py'),
    ]
    print('执行打包 ...')
    rc = subprocess.call(args, cwd=HERE, env=env)
    print('PyInstaller 返回:', rc)
    if rc == 0:
        manual = Path(HERE).parent / '使用说明.md'
        if manual.is_file():
            shutil.copy2(manual, Path(output) / 'dist' / NAME / manual.name)
        result = verify_build_size(Path(output) / 'dist' / NAME, options.max_installed_mb)
        (Path(output) / 'build-size.json').write_text(
            json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    return rc


if __name__ == '__main__':
    sys.exit(main())
