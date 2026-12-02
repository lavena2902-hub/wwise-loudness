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


def check_installation_directory(target, check_write=False):
    """Verify the app-owned files without rejecting drive roots or user homes."""
    target = Path(target).resolve()
    executable = installed_executable(target)
    runtime = target / '_internal'
    manifest_path = target / PACKAGE_MANIFEST
    if (runtime.is_symlink() or getattr(runtime, 'is_junction', lambda: False)()):
        raise UpdateError('程序运行库目录 _internal 是链接目录。请在普通文件夹内解压完整程序包后更新。',
                          code='INSTALL_RUNTIME_LINK')
    if not runtime.is_dir() or manifest_path.is_symlink() or not manifest_path.is_file():
        raise UpdateError('程序目录缺少完整安装清单或运行库。请重新解压完整程序包，保留原有记录。',
                          code='INSTALL_INCOMPLETE')
    try:
        manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
        files = manifest.get('files', {})
        executable_hashes = [files.get(name) for name in (EXE_NAME, LEGACY_EXE_NAME)] if isinstance(files, dict) else []
        valid = (manifest.get('application') == APP_ID and manifest.get('schema') == 1 and
                 any(name.startswith('_internal/') for name in files) and
                 file_hash(executable) in executable_hashes)
    except (OSError, ValueError, AttributeError, TypeError) as exc:
        raise UpdateError('无法读取程序安装清单。请重新解压完整程序包，保留原有记录。',
                          code='INSTALL_MANIFEST_INVALID') from exc
    if not valid:
        raise UpdateError('程序文件与安装清单不匹配。请重新解压完整程序包，保留原有记录。',
                          code='INSTALL_MANIFEST_INVALID')
    if check_write:
        try:
            with tempfile.TemporaryFile(dir=target, prefix='.wwise-write-check-') as probe:
                probe.write(b'write-check')
                probe.flush()
        except OSError as exc:
            raise UpdateError('程序目录没有写入权限，尚未下载更新。请关闭程序，以管理员身份运行后更新，'
                              '或将完整程序包放到可写的文件夹。\n目录：' + str(target),
                              code='INSTALL_WRITE_DENIED') from exc
    return executable


def check_legacy_installation(target, version):
    target = Path(target).resolve()
    executable = check_installation_directory(target)
    manifest_path = target / PACKAGE_MANIFEST
    if executable.name != LEGACY_EXE_NAME:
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



SHORTCUT_API = r'''
Add-Type -TypeDefinition @"
using System;
using System.IO;
using System.Text;
using System.Runtime.InteropServices;
using System.Runtime.InteropServices.ComTypes;

[ComImport, Guid("00021401-0000-0000-C000-000000000046")]
internal class WwiseShellLink {}

[ComImport, Guid("000214F9-0000-0000-C000-000000000046"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
internal interface WwiseShellLinkW {
    void GetPath([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder path, int capacity, IntPtr findData, uint flags);
    void GetIDList(out IntPtr list);
    void SetIDList(IntPtr list);
    void GetDescription([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder value, int capacity);
    void SetDescription([MarshalAs(UnmanagedType.LPWStr)] string value);
    void GetWorkingDirectory([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder value, int capacity);
    void SetWorkingDirectory([MarshalAs(UnmanagedType.LPWStr)] string value);
    void GetArguments([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder value, int capacity);
    void SetArguments([MarshalAs(UnmanagedType.LPWStr)] string value);
    void GetHotkey(out short value);
    void SetHotkey(short value);
    void GetShowCmd(out int value);
    void SetShowCmd(int value);
    void GetIconLocation([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder path, int capacity, out int index);
    void SetIconLocation([MarshalAs(UnmanagedType.LPWStr)] string path, int index);
    void SetRelativePath([MarshalAs(UnmanagedType.LPWStr)] string path, uint reserved);
    void Resolve(IntPtr window, uint flags);
    void SetPath([MarshalAs(UnmanagedType.LPWStr)] string path);
}

public sealed class WwiseShortcutFile : IDisposable {
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern uint GetLongPathName(string shortPath, StringBuilder longPath, uint capacity);
    public static string CanonicalPath(string path) {
        if (string.IsNullOrWhiteSpace(path)) return "";
        string probe = Path.GetFullPath(path);
        var suffix = new System.Collections.Generic.Stack<string>();
        while (true) {
            var buffer = new StringBuilder(32768);
            uint size = GetLongPathName(probe, buffer, (uint)buffer.Capacity);
            if (size > 0 && size < buffer.Capacity) {
                string result = buffer.ToString();
                while (suffix.Count > 0) result = Path.Combine(result, suffix.Pop());
                return result;
            }
            string parent = Path.GetDirectoryName(probe);
            if (string.IsNullOrEmpty(parent) || parent == probe) return Path.GetFullPath(path);
            suffix.Push(Path.GetFileName(probe));
            probe = parent;
        }
    }
    private WwiseShellLinkW link;
    private readonly string fileName;
    public WwiseShortcutFile(string path) {
        fileName = Path.GetFullPath(path);
        link = (WwiseShellLinkW)new WwiseShellLink();
        try { if (File.Exists(fileName)) ((IPersistFile)link).Load(fileName, 0); }
        catch { Dispose(); throw; }
    }
    public string TargetPath {
        get { var b = new StringBuilder(32768); link.GetPath(b, b.Capacity, IntPtr.Zero, 4); return b.ToString(); }
        set { link.SetPath(value); }
    }
    public string WorkingDirectory {
        get { var b = new StringBuilder(32768); link.GetWorkingDirectory(b, b.Capacity); return b.ToString(); }
        set { link.SetWorkingDirectory(value); }
    }
    public string Arguments {
        get { var b = new StringBuilder(32768); link.GetArguments(b, b.Capacity); return b.ToString(); }
        set { link.SetArguments(value); }
    }
    public string Description {
        get { var b = new StringBuilder(32768); link.GetDescription(b, b.Capacity); return b.ToString(); }
        set { link.SetDescription(value); }
    }
    public string IconLocation {
        get { var b = new StringBuilder(32768); int i; link.GetIconLocation(b, b.Capacity, out i); return b.ToString() + "," + i; }
        set { int comma = value.LastIndexOf(','); int i; if (comma >= 0 && int.TryParse(value.Substring(comma + 1), out i)) link.SetIconLocation(value.Substring(0, comma), i); else link.SetIconLocation(value, 0); }
    }
    public void Save() { ((IPersistFile)link).Save(fileName, true); }
    public void Dispose() { if (link != null) { Marshal.FinalReleaseComObject(link); link = null; } }
}
"@
'''

SHORTCUT_SCRIPT = r'''
$RequestPath = $env:WWISE_SHORTCUT_REQUEST
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$ErrorActionPreference = 'Stop'
$request = Get-Content -LiteralPath $RequestPath -Raw -Encoding UTF8 | ConvertFrom-Json
$oldTarget = [WwiseShortcutFile]::CanonicalPath($request.old)
$updated = [System.Collections.Generic.List[string]]::new()
$errors = [System.Collections.Generic.List[string]]::new()
foreach ($root in $request.roots) {
    if (-not (Test-Path -LiteralPath $root -PathType Container)) { continue }
    $files = Get-ChildItem -LiteralPath $root -File -Filter '*.lnk' -Recurse -ErrorAction SilentlyContinue
    foreach ($file in $files) {
        $shortcut = $null
        try {
            $shortcut = [WwiseShortcutFile]::new($file.FullName)
            if (-not [string]::Equals([WwiseShortcutFile]::CanonicalPath($shortcut.TargetPath), $oldTarget, [StringComparison]::OrdinalIgnoreCase)) { continue }
            $shortcut.TargetPath = $request.new
            $shortcut.WorkingDirectory = [IO.Path]::GetDirectoryName($request.new)
            if ([string]::Equals([WwiseShortcutFile]::CanonicalPath(($shortcut.IconLocation -split ',')[0]), $oldTarget, [StringComparison]::OrdinalIgnoreCase)) {
                $shortcut.IconLocation = $request.new + ',0'
            }
            $shortcut.Description = 'Wwise 响度与增益管理器'
            $shortcut.Save()
            $updated.Add($file.FullName)
        } catch { $errors.Add($file.FullName + ': ' + $_.Exception.Message) }
        finally { if ($null -ne $shortcut) { $shortcut.Dispose() } }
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
            command = base64.b64encode((SHORTCUT_API + SHORTCUT_SCRIPT).encode('utf-16-le')).decode('ascii')
            result = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-EncodedCommand', command], env=environment,
                capture_output=True, encoding='utf-8', errors='replace', timeout=30, creationflags=subprocess.CREATE_NO_WINDOW)
            if result.returncode:
                return {'updated': [], 'errors': ['快捷方式修复失败，请重新创建启动快捷方式。']}
            return json.loads(result.stdout.strip())
    except Exception:
        return {'updated': [], 'errors': ['快捷方式修复失败，请重新创建启动快捷方式。']}
