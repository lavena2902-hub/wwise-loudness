#!/usr/bin/env bash
# Reproduce the LGPL audio-only Windows FFmpeg engine on an Ubuntu CI runner.
# Required host packages: curl, xz-utils, make, gcc, binutils-mingw-w64-x86-64, python3.
set -euo pipefail

output="$PWD/audio-engine"
work="$PWD/.audio-engine-build"
while (($#)); do
    case "$1" in
        --output) output="$2"; shift 2 ;;
        --work) work="$2"; shift 2 ;;
        *) printf 'Unknown option: %s\n' "$1" >&2; exit 2 ;;
    esac
done
mkdir -p "$output" "$work"
output="$(cd "$output" && pwd)"
work="$(cd "$work" && pwd)"
script="$(cd "$(dirname "$0")" && pwd)/$(basename "$0")"
version=8.0.1
source_sha=05ee0b03119b45c0bdb4df654b96802e909e0a752f72e4fe3794f487229e5a41
zig_sha=d45312e61ebcc48032b77bc4cf7fd6915c11fa16e4aad116b66c9468211230ea
source_url="https://ffmpeg.org/releases/ffmpeg-$version.tar.xz"
zig_url=https://ziglang.org/download/0.13.0/zig-linux-x86_64-0.13.0.tar.xz
binutils_prefix="${BINUTILS_PREFIX:-x86_64-w64-mingw32-}"
for tool in curl tar make gcc python3 "${binutils_prefix}ar" "${binutils_prefix}nm" "${binutils_prefix}strip"; do
    command -v "$tool" >/dev/null || { printf 'Required build tool missing: %s\n' "$tool" >&2; exit 2; }
done

download_verified() {
    local url="$1" path="$2" digest="$3"
    if [[ ! -f "$path" ]] || ! printf '%s  %s\n' "$digest" "$path" | sha256sum -c - >/dev/null 2>&1; then
        curl --fail --location --retry 3 --output "$path" "$url"
    fi
    printf '%s  %s\n' "$digest" "$path" | sha256sum -c -
}
download_verified "$source_url" "$work/ffmpeg-$version.tar.xz" "$source_sha"
download_verified "$zig_url" "$work/zig-linux-x86_64-0.13.0.tar.xz" "$zig_sha"
[[ -d "$work/ffmpeg-$version" ]] || tar -xJf "$work/ffmpeg-$version.tar.xz" -C "$work"
[[ -d "$work/zig-linux-x86_64-0.13.0" ]] || tar -xJf "$work/zig-linux-x86_64-0.13.0.tar.xz" -C "$work"
zig="$work/zig-linux-x86_64-0.13.0/zig"
mkdir -p "$work/build" "$output/runtime/licenses" "$output/sources"
cd "$work/build"

"$work/ffmpeg-$version/configure" \
    --prefix="$output/runtime" \
    --target-os=mingw32 --arch=x86_64 --enable-cross-compile \
    --cc="$zig cc -target x86_64-windows-gnu" \
    --ld="$zig cc -target x86_64-windows-gnu" --host-cc=gcc \
    --ar="${binutils_prefix}ar" --ranlib="${binutils_prefix}ranlib" --nm="${binutils_prefix}nm" \
    --disable-stripping --enable-debug=0 --disable-doc --disable-network \
    --disable-x86asm --disable-autodetect --disable-everything --enable-small \
    --enable-static --disable-shared --disable-avdevice --disable-swscale \
    --disable-ffplay --disable-ffprobe \
    --enable-ffmpeg --enable-avcodec --enable-avformat --enable-avfilter --enable-swresample \
    --enable-protocol=file \
    --enable-demuxer=wav,aiff,flac,ogg,mp3,aac,mov \
    --enable-decoder=pcm_s8,pcm_u8,pcm_s16le,pcm_s16be,pcm_u16le,pcm_u16be,pcm_s24le,pcm_s24be,pcm_u24le,pcm_u24be,pcm_s32le,pcm_s32be,pcm_u32le,pcm_u32be,pcm_f32le,pcm_f32be,pcm_f64le,pcm_f64be,flac,vorbis,mp3,mp3float,aac,alac \
    --enable-parser=aac,aac_latm,flac,mpegaudio,vorbis \
    --enable-muxer=null,wav --enable-encoder=pcm_s16le,pcm_s24le,pcm_f32le,wrapped_avframe \
    --enable-filter=ebur128,ametadata,apad,aresample,aformat,anull,asplit,atrim,asetpts,anullsink \
    --extra-cflags='-Oz -ffunction-sections -fdata-sections' \
    --extra-ldflags='-Wl,--gc-sections'
make -j "${BUILD_JOBS:-2}"
cp ffmpeg.exe "$output/runtime/ffmpeg.exe"
"${binutils_prefix}strip" --strip-all "$output/runtime/ffmpeg.exe"
cp "$work/ffmpeg-$version/COPYING.LGPLv2.1" "$output/runtime/licenses/FFmpeg-LGPL-2.1.txt"
cp "$work/zig-linux-x86_64-0.13.0/lib/libc/mingw/COPYING" "$output/runtime/licenses/MinGW-w64.txt"
sed -n 's/^FFMPEG_CONFIGURATION=//p' ffbuild/config.mak > "$output/runtime/BUILD-CONFIGURATION.txt"
cp "$work/ffmpeg-$version.tar.xz" "$output/sources/"
cp "$script" "$output/sources/build_audio_engine.sh"
cp "$output/runtime/BUILD-CONFIGURATION.txt" "$output/sources/"
cp -R "$output/runtime/licenses" "$output/sources/"

python3 - "$output" "$source_url" "$source_sha" "$zig_url" "$zig_sha" <<'PY'
import hashlib
import json
from pathlib import Path
import sys
import zipfile

output = Path(sys.argv[1])
binary = output / 'runtime/ffmpeg.exe'
size = binary.stat().st_size
if size > 6_000_000:
    raise SystemExit(f'Audio engine exceeds its 6 MB budget: {size} bytes')
record = {
    'ffmpeg_version': '8.0.1', 'license': 'LGPL-2.1-or-later',
    'ffmpeg_source': sys.argv[2], 'ffmpeg_source_sha256': sys.argv[3],
    'ffmpeg_source_modified': False, 'zig_version': '0.13.0',
    'zig_linux_source': sys.argv[4], 'zig_linux_sha256': sys.argv[5],
    'mingw_runtime_source_in_zig_bundle': 'lib/libc/mingw/',
    'mingw_runtime_license_in_zig_bundle': 'lib/libc/mingw/COPYING',
    'binary_bytes': size, 'binary_sha256': hashlib.sha256(binary.read_bytes()).hexdigest(),
    'linkage': 'static; Windows system DLLs only; verified separately on Windows',
}
notice = (
    'FFmpeg 8.0.1 audio-only build. LGPL version 2.1 or later.\n'
    'Copyright (c) 2000-2025 the FFmpeg developers.\n'
    'Exact source and toolchain checksums are in SOURCE.json; options are in BUILD-CONFIGURATION.txt.\n'
    'The FFmpeg source was not modified. Compiler-bundled MinGW runtime source and license are\n'
    'available at the exact Zig URL/checksum in SOURCE.json, under lib/libc/mingw/.\n'
    'Distribute the corresponding FFmpeg source archive and reproducible build script with the\n'
    'same release as this executable; the generated ffmpeg-8.0.1-sources.zip provides them.\n'
    'No Zig, MSYS2, make, compiler or external codec packages are needed on user PCs.\n'
)
for folder in ('runtime', 'sources'):
    (output / folder / 'SOURCE.json').write_text(json.dumps(record, indent=2) + '\n', encoding='utf-8')
    (output / folder / 'LICENSE-README.txt').write_text(notice, encoding='utf-8')
with zipfile.ZipFile(output / 'ffmpeg-8.0.1-sources.zip', 'w', zipfile.ZIP_DEFLATED) as archive:
    for path in sorted((output / 'sources').rglob('*')):
        if path.is_file():
            archive.write(path, path.relative_to(output / 'sources'))
print(json.dumps(record, indent=2))
PY
