"""Create GitHub Releases assets from an onedir build; never include user state."""
import argparse
import json
from pathlib import Path
import zipfile

from updater import APP_ID, EXE_NAME, LEGACY_EXE_NAME, PACKAGE_MANIFEST, file_hash, version_tuple


def create_release(build, output, version, notes='', bootstrap=False, max_installed_mb=50.0):
    build, output = Path(build).resolve(), Path(output).resolve()
    version_tuple(version)
    version = version.lstrip('v')
    config = json.loads((build / '_internal' / 'build-config.json').read_text(encoding='utf-8'))
    if config.get('version') != version or (not config.get('repository') and not bootstrap):
        raise ValueError('构建版本不匹配或未设置 GitHub 仓库；请使用 build.py --version --repo。')
    files = [build / EXE_NAME] + sorted((build / '_internal').rglob('*'))
    if (build / '使用说明.md').is_file():
        files.append(build / '使用说明.md')
    files = [path for path in files if path.is_file()]
    manifest = {'application': APP_ID, 'schema': 1, 'version': version,
                'executable': EXE_NAME,
                'files': {path.relative_to(build).as_posix(): file_hash(path) for path in files}}
    (build / PACKAGE_MANIFEST).write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    from build import verify_build_size
    verify_build_size(build, max_installed_mb)
    # Detect accidental user-state contamination before any distributable is written.
    for path in files:
        if path.is_symlink():
            raise ValueError('发布包不能包含符号链接。')
    output.mkdir(parents=True, exist_ok=True)
    archive = output / f'Wwise-{version}-windows-x64.zip'
    with zipfile.ZipFile(archive, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=6) as bundle:
        for path in files + [build / PACKAGE_MANIFEST]:
            bundle.write(path, path.relative_to(build).as_posix())
    # 1.0.0-1.0.4 hard-code the old archive and executable names. Keep a
    # separate verified payload for them; its app migrates before opening UI.
    legacy_manifest = {**manifest, 'executable': LEGACY_EXE_NAME, 'files': dict(manifest['files'])}
    legacy_manifest['files'][LEGACY_EXE_NAME] = legacy_manifest['files'].pop(EXE_NAME)
    legacy_archive = output / f'X3-Wwise-{version}-windows-x64.zip'
    with zipfile.ZipFile(legacy_archive, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=6) as bundle:
        for path in files:
            name = path.relative_to(build).as_posix()
            bundle.write(path, LEGACY_EXE_NAME if name == EXE_NAME else name)
        bundle.writestr(PACKAGE_MANIFEST, json.dumps(legacy_manifest, ensure_ascii=False, indent=2))
    release = {'schema': 1, 'application': APP_ID, 'version': version, 'notes': notes,
               'windows_x64': {'asset': legacy_archive.name, 'sha256': file_hash(legacy_archive), 'size': legacy_archive.stat().st_size},
               'windows_x64_modern': {'asset': archive.name, 'sha256': file_hash(archive), 'size': archive.stat().st_size}}
    manifest_path = output / 'update.json'
    manifest_path.write_text(json.dumps(release, ensure_ascii=False, indent=2), encoding='utf-8')
    return archive, manifest_path


def main():
    parser = argparse.ArgumentParser(description='生成 GitHub Releases 更新附件')
    parser.add_argument('--build', required=True)
    parser.add_argument('--output', required=True)
    parser.add_argument('--version', required=True)
    parser.add_argument('--notes-file')
    parser.add_argument('--bootstrap', action='store_true', help='创建尚未预设仓库的一次性初始安装包')
    parser.add_argument('--max-installed-mb', type=float, default=50.0,
                        help='最终完整安装目录大小上限（含发布清单），0 表示仅报告')
    options = parser.parse_args()
    notes = Path(options.notes_file).read_text(encoding='utf-8') if options.notes_file else ''
    for path in create_release(options.build, options.output, options.version, notes, options.bootstrap,
                               options.max_installed_mb):
        print(path)


if __name__ == '__main__':
    main()
