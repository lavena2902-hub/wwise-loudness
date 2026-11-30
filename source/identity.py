"""Migrate the old public filename after its process exits; file operations only."""
import json
import base64
import os
from pathlib import Path
import subprocess
import tempfile

from updater import (APP_ID, EXE_NAME, LEGACY_EXE_NAME, PACKAGE_MANIFEST,
                     UpdateError, file_hash, version_tuple, write_json)


def installed_executable(target):
    target = Path(target).resolve()
    found = [target / name for name in (EXE_NAME, LEGACY_EXE_NAME) if (target / name).exists()]
    if len(found) != 1 or found[0].is_symlink() or not found[0].is_file():
        raise UpdateError('程序文件缺失或有同名文件冲突，请检查安装目录。')
    return found[0]


def check_legacy_installation(target, version):
    target = Path(target).resolve()
    executable = installed_executable(target)
    manifest_path = target / PACKAGE_MANIFEST
    if (target == target.parent or target == Path.home().resolve() or
            executable.name != LEGACY_EXE_NAME or manifest_path.is_symlink() or
            (target / '_internal').is_symlink()):
        raise UpdateError('程序改名的安装目录无效。')
    manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
    files = manifest.get('files', {})
    if (manifest.get('application') != APP_ID or manifest.get('schema') != 1 or
            version_tuple(manifest.get('version')) != version_tuple(version) or
            not isinstance(files, dict) or EXE_NAME in files or
            files.get(LEGACY_EXE_NAME) != file_hash(executable)):
        raise UpdateError('程序改名校验失败，请重新获取完整更新包。')
    return manifest


def rename_installation(target, version, health_check=lambda *_: None):
    target = Path(target).resolve()
    manifest = check_legacy_installation(target, version)
    old, new = target / LEGACY_EXE_NAME, target / EXE_NAME
    previous_manifest = (target / PACKAGE_MANIFEST).read_bytes()
    renamed = False
    try:
        # os.rename on Windows refuses to overwrite an existing destination.
        os.rename(old, new)
        renamed = True
        manifest['files'][EXE_NAME] = manifest['files'].pop(LEGACY_EXE_NAME)
        manifest['executable'] = EXE_NAME
        write_json(target / PACKAGE_MANIFEST, manifest)
        health_check(new, version)
    except Exception as exc:
        if renamed:
            try:
                os.rename(new, old)
                temporary = target / (PACKAGE_MANIFEST + '.restore')
                temporary.write_bytes(previous_manifest)
                os.replace(temporary, target / PACKAGE_MANIFEST)
            except Exception as recovery:
                raise UpdateError('改名失败，文件恢复未完成：%s' % recovery) from exc
        raise UpdateError('程序改名未完成，已保留原文件：%s' % exc) from exc
    return new


SHORTCUT_SCRIPT = r'''
$RequestPath = $env:WWISE_SHORTCUT_REQUEST
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$ErrorActionPreference = 'Stop'
$request = Get-Content -LiteralPath $RequestPath -Raw -Encoding UTF8 | ConvertFrom-Json
$shortcutShell = New-Object -ComObject WScript.Shell
$updated = [System.Collections.Generic.List[string]]::new()
$errors = [System.Collections.Generic.List[string]]::new()
foreach ($root in $request.roots) {
    if (-not (Test-Path -LiteralPath $root -PathType Container)) { continue }
    $files = Get-ChildItem -LiteralPath $root -File -Filter '*.lnk' -Recurse -ErrorAction SilentlyContinue
    foreach ($file in $files) {
        try {
            $shortcut = $shortcutShell.CreateShortcut($file.FullName)
            if (-not [string]::Equals($shortcut.TargetPath, $request.old, [StringComparison]::OrdinalIgnoreCase)) { continue }
            $shortcut.TargetPath = $request.new
            $shortcut.WorkingDirectory = [IO.Path]::GetDirectoryName($request.new)
            if ([string]::Equals(($shortcut.IconLocation -split ',')[0], $request.old, [StringComparison]::OrdinalIgnoreCase)) {
                $shortcut.IconLocation = $request.new + ',0'
            }
            $shortcut.Description = 'Wwise 响度与增益管理器'
            $shortcut.Save()
            $updated.Add($file.FullName)
        } catch { $errors.Add($file.FullName + ': ' + $_.Exception.Message) }
    }
}
@{updated=@($updated); errors=@($errors)} | ConvertTo-Json -Compress
'''


def repair_shortcuts(old, new, roots=None):
    """Edit only .lnk files whose exact target is the replaced app; no UI access."""
    old, new = Path(old).resolve(), Path(new).resolve()
    if old == new or os.name != 'nt':
        return {'updated': [], 'errors': []}
    if roots is None:
        roots = [old.parent, Path.home() / 'Desktop',
                 Path(os.environ.get('APPDATA', Path.home() / 'AppData/Roaming')) / 'Microsoft/Windows/Start Menu/Programs']
    try:
        with tempfile.TemporaryDirectory(prefix='wwise-shortcuts-') as temporary:
            temporary = Path(temporary)
            request = temporary / 'request.json'
            write_json(request, {'old': str(old), 'new': str(new), 'roots': [str(Path(root).resolve()) for root in roots]})
            environment = os.environ.copy()
            environment['WWISE_SHORTCUT_REQUEST'] = str(request)
            command = base64.b64encode(SHORTCUT_SCRIPT.encode('utf-16-le')).decode('ascii')
            result = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-EncodedCommand', command], env=environment,
                capture_output=True, encoding='utf-8', errors='replace', timeout=30, creationflags=subprocess.CREATE_NO_WINDOW)
            if result.returncode:
                return {'updated': [], 'errors': ['快捷方式修复失败，请重新创建启动快捷方式。']}
            return json.loads(result.stdout.strip())
    except Exception:
        return {'updated': [], 'errors': ['快捷方式修复失败，请重新创建启动快捷方式。']}
