#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

# Auto-activate local .venv if present and not already active
if [ -z "${VIRTUAL_ENV:-}" ] && [ -f ".venv/bin/activate" ]; then
    set +u
    source .venv/bin/activate
    set -u
fi

if ! python3 -m PyInstaller --version >/dev/null 2>&1; then
    echo "Error: PyInstaller is required (pip install pyinstaller)." >&2
    exit 1
fi

ARCH="${ARCH:-$(uname -m)}"
APPIMAGETOOL_VERSION="1.9.1"
RUNTIME_VERSION="20251108"
case "$ARCH" in
    x86_64)
        APPIMAGETOOL_SHA256="ed4ce84f0d9caff66f50bcca6ff6f35aae54ce8135408b3fa33abfc3cb384eb0"
        RUNTIME_SHA256="2fca8b443c92510f1483a883f60061ad09b46b978b2631c807cd873a47ec260d"
        ;;
    aarch64)
        APPIMAGETOOL_SHA256="f0837e7448a0c1e4e650a93bb3e85802546e60654ef287576f46c71c126a9158"
        RUNTIME_SHA256="00cbdfcf917cc6c0ff6d3347d59e0ca1f7f45a6df1a428a0d6d8a78664d87444"
        ;;
    *)
        echo "Error: No pinned SHA-256 checksum configured for architecture '$ARCH'." >&2
        exit 1
        ;;
esac

XKB_SEARCH_DIRS=("/usr/lib/${ARCH}-linux-gnu" "/lib/${ARCH}-linux-gnu")
if command -v gcc >/dev/null 2>&1; then
    MULTIARCH_TRIPLET="$(gcc -print-multiarch 2>/dev/null || true)"
    if [ -n "${MULTIARCH_TRIPLET}" ] && [ "${MULTIARCH_TRIPLET}" != "${ARCH}-linux-gnu" ]; then
        XKB_SEARCH_DIRS+=("/usr/lib/${MULTIARCH_TRIPLET}" "/lib/${MULTIARCH_TRIPLET}")
    fi
fi
XKB_SEARCH_DIRS+=("/usr/lib64" "/usr/lib" "/lib64" "/lib")

echo "--> Validating host system build libraries..."
MISSING_DEPS=()
for lib in libxkbcommon-x11.so.0 libxcb-cursor.so.0; do
    found_dep=false
    if PATH="$PATH:/sbin:/usr/sbin" ldconfig -p 2>/dev/null | grep -qF "$lib"; then
        found_dep=true
    else
        for lib_dir in "${XKB_SEARCH_DIRS[@]}"; do
            if [ -e "${lib_dir}/${lib}" ]; then
                found_dep=true
                break
            fi
        done
    fi
    if [ "$found_dep" != "true" ]; then
        MISSING_DEPS+=("$lib")
    fi
done
if [ ${#MISSING_DEPS[@]} -ne 0 ]; then
    echo "ERROR: Missing required build dependencies on host: ${MISSING_DEPS[*]}" >&2
    echo "Please install them (e.g. 'sudo apt-get install libxkbcommon-x11-0 libxcb-cursor0') before building." >&2
    exit 1
fi

TOOLS_DIR="$ROOT_DIR/build/tools"
APPIMAGETOOL_BIN="${APPIMAGETOOL:-$(command -v appimagetool || true)}"
if [ -z "$APPIMAGETOOL_BIN" ]; then
    CACHED_TOOL="$TOOLS_DIR/appimagetool-${APPIMAGETOOL_VERSION}-${ARCH}.AppImage"
    if [ ! -x "$CACHED_TOOL" ]; then
        mkdir -p "$TOOLS_DIR"
        if [ -x /tmp/appimagetool.AppImage ]; then
            cp /tmp/appimagetool.AppImage "$CACHED_TOOL"
        else
            if ! command -v curl >/dev/null 2>&1; then
                echo "Error: appimagetool not found and curl is unavailable to fetch it." >&2
                exit 1
            fi
            curl -fsSL -o "${CACHED_TOOL}.tmp" \
                "https://github.com/AppImage/appimagetool/releases/download/${APPIMAGETOOL_VERSION}/appimagetool-${ARCH}.AppImage"
            mv "${CACHED_TOOL}.tmp" "$CACHED_TOOL"
        fi
        chmod +x "$CACHED_TOOL"
    fi
    printf '%s  %s\n' "$APPIMAGETOOL_SHA256" "$CACHED_TOOL" | sha256sum -c -
    APPIMAGETOOL_BIN="$CACHED_TOOL"
fi

RUNTIME_FILE="${APPIMAGE_RUNTIME_FILE:-}"
if [ -z "$RUNTIME_FILE" ]; then
    CACHED_RUNTIME="$TOOLS_DIR/runtime-${RUNTIME_VERSION}-${ARCH}"
    if [ ! -f "$CACHED_RUNTIME" ]; then
        mkdir -p "$TOOLS_DIR"
        if ! command -v curl >/dev/null 2>&1; then
            echo "Error: AppImage runtime not cached and curl is unavailable to fetch it." >&2
            exit 1
        fi
        curl -fsSL -o "${CACHED_RUNTIME}.tmp" \
            "https://github.com/AppImage/type2-runtime/releases/download/${RUNTIME_VERSION}/runtime-${ARCH}"
        mv "${CACHED_RUNTIME}.tmp" "$CACHED_RUNTIME"
    fi
    printf '%s  %s\n' "$RUNTIME_SHA256" "$CACHED_RUNTIME" | sha256sum -c -
    RUNTIME_FILE="$CACHED_RUNTIME"
fi

VERSION="$(python3 -c 'import thunar_action_hub; print(thunar_action_hub.__version__)')"
BUILD_ROOT="$ROOT_DIR/build/appimage"
APPDIR="$BUILD_ROOT/ThunarActionHub.AppDir"
DIST_DIR="$ROOT_DIR/dist"
OUTPUT_APPIMAGE="$DIST_DIR/Thunar_Action_Hub-${VERSION}-${ARCH}.AppImage"

rm -rf "$BUILD_ROOT" "$DIST_DIR/thunar-action-hub"
mkdir -p "$APPDIR/usr/bin" "$APPDIR/usr/lib" "$APPDIR/usr/share/applications" "$APPDIR/usr/share/icons/hicolor/scalable/apps" "$DIST_DIR"

python3 -m PyInstaller \
    --noconfirm \
    --clean \
    --windowed \
    --name thunar-action-hub \
    --paths "$ROOT_DIR/src" \
    --collect-submodules thunar_action_hub \
    --collect-data thunar_action_hub \
    --copy-metadata thunar-action-hub \
    --hidden-import defusedxml.ElementTree \
    --hidden-import defusedxml.common \
    --distpath "$BUILD_ROOT/pyinstaller-dist" \
    --workpath "$BUILD_ROOT/pyinstaller-work" \
    --specpath "$BUILD_ROOT" \
    "$ROOT_DIR/src/thunar_action_hub/__main__.py"

cp -a "$BUILD_ROOT/pyinstaller-dist/thunar-action-hub/." "$APPDIR/usr/bin/"

# Ensure PyInstaller-bundled and host XKB/XCB libraries are present in usr/lib.
find "$BUILD_ROOT/pyinstaller-dist/thunar-action-hub" \
    \( -name 'libxkbcommon*.so*' -o -name 'libxcb-cursor*.so*' -o -name 'libxcb-xkb*.so*' \) \
    -exec cp -aL {} "$APPDIR/usr/lib/" \;

for lib_dir in "${XKB_SEARCH_DIRS[@]}"; do
    [ -d "${lib_dir}" ] || continue
    for target_lib in \
        "${lib_dir}"/libxkbcommon*.so* \
        "${lib_dir}"/libxcb-cursor*.so* \
        "${lib_dir}"/libxcb-xkb*.so*; do
        if [ -f "${target_lib}" ] && [ ! -e "$APPDIR/usr/lib/$(basename "${target_lib}")" ]; then
            cp -aL "${target_lib}" "$APPDIR/usr/lib/"
        fi
    done
done

for req_lib in libxkbcommon-x11.so.0 libxcb-cursor.so.0; do
    if [ ! -f "$APPDIR/usr/lib/$req_lib" ]; then
        echo "ERROR: Required library '$req_lib' was not bundled into $APPDIR/usr/lib/." >&2
        exit 1
    fi
done

cat << 'APPRUN' > "$APPDIR/AppRun"
#!/bin/sh
SELF=$(readlink -f "$0")
HERE=${SELF%/*}
export TAH_ORIG_LD_LIBRARY_PATH="${TAH_ORIG_LD_LIBRARY_PATH:-${LD_LIBRARY_PATH:-}}"
export PATH="${HERE}/usr/bin:${PATH}"
export LD_LIBRARY_PATH="${HERE}/usr/lib:${HERE}/usr/bin/_internal:${HERE}/usr/bin${LD_LIBRARY_PATH:+:${LD_LIBRARY_PATH}}"
export QT_QPA_PLATFORM="${QT_QPA_PLATFORM:-xcb}"
export QT_NO_XDG_DESKTOP_PORTAL=1
export QT_IM_MODULE="${QT_IM_MODULE:-compose}"
export XMODIFIERS="${XMODIFIERS:-@im=none}"
export GIO_MODULE_DIR=""
export GIO_EXTRA_MODULES=""
exec "$HERE/usr/bin/thunar-action-hub" "$@"
APPRUN
chmod +x "$APPDIR/AppRun"

cat << 'DESKTOP' > "$APPDIR/thunar-action-hub.desktop"
[Desktop Entry]
Type=Application
Name=Thunar Action Hub
Comment=Manage, audit, and sync Thunar custom actions (uca.xml)
Exec=thunar-action-hub
Icon=thunar-action-hub
Categories=Utility;System;
Terminal=false
DESKTOP
cp "$APPDIR/thunar-action-hub.desktop" "$APPDIR/usr/share/applications/thunar-action-hub.desktop"

resolve_repo_icon() {
    local name="$1"
    for cand in \
        "$ROOT_DIR/src/thunar_action_hub/resources/$name" \
        "$ROOT_DIR/src/thunar_action_hub/resources/icons/$name" \
        "$ROOT_DIR/assets/$name"; do
        if [ -f "$cand" ]; then
            printf '%s\n' "$cand"
            return 0
        fi
    done
    return 1
}

ICON_LARGE="$(resolve_repo_icon "icon-large.svg" || printf '%s\n' "$ROOT_DIR/assets/thunar-action-hub.svg")"
ICON_SMALL="$(resolve_repo_icon "icon-small.svg" || printf '%s\n' "$ICON_LARGE")"

cp "$ICON_LARGE" "$APPDIR/thunar-action-hub.svg"
cp "$ICON_LARGE" "$APPDIR/.DirIcon"
cp "$ICON_LARGE" "$APPDIR/usr/share/icons/hicolor/scalable/apps/thunar-action-hub.svg"

mkdir -p \
    "$APPDIR/usr/share/icons/hicolor/16x16/apps" \
    "$APPDIR/usr/share/icons/hicolor/32x32/apps" \
    "$APPDIR/usr/share/icons/hicolor/128x128/apps" \
    "$APPDIR/usr/share/icons/hicolor/256x256/apps"

QT_QPA_PLATFORM=offscreen python3 - "$ICON_SMALL" "$ICON_LARGE" "$APPDIR/usr/share/icons/hicolor" << 'ICON_PY'
import sys
from pathlib import Path
from PyQt6.QtGui import QGuiApplication, QIcon

small_svg, large_svg, hicolor_dir = sys.argv[1], sys.argv[2], Path(sys.argv[3])
app = QGuiApplication([])
small_icon = QIcon(small_svg)
large_icon = QIcon(large_svg)
if small_icon.isNull():
    raise SystemExit(f"Invalid SVG: {small_svg}")
if large_icon.isNull():
    raise SystemExit(f"Invalid SVG: {large_svg}")

for size, icon in (
    (16, small_icon),
    (32, small_icon),
    (128, large_icon),
    (256, large_icon),
):
    out_path = hicolor_dir / f"{size}x{size}" / "apps" / "thunar-action-hub.png"
    pixmap = icon.pixmap(size, size)
    if pixmap.isNull() or not pixmap.save(str(out_path), "PNG"):
        raise SystemExit(f"Failed to save rendered icon: {out_path}")
ICON_PY

ARCH="$ARCH" APPIMAGE_EXTRACT_AND_RUN=1 "$APPIMAGETOOL_BIN" --runtime-file "$RUNTIME_FILE" "$APPDIR" "$OUTPUT_APPIMAGE"
chmod +x "$OUTPUT_APPIMAGE"

SMOKE_TMP="$(mktemp -d)"
trap 'rm -rf "$SMOKE_TMP"' EXIT
mkdir -p "$SMOKE_TMP/home" "$SMOKE_TMP/config" "$SMOKE_TMP/data"

APPIMAGE_EXTRACT_AND_RUN=1 QT_QPA_PLATFORM=offscreen "$OUTPUT_APPIMAGE" --version
APPIMAGE_EXTRACT_AND_RUN=1 \
    QT_QPA_PLATFORM=offscreen \
    HOME="$SMOKE_TMP/home" \
    XDG_CONFIG_HOME="$SMOKE_TMP/config" \
    XDG_DATA_HOME="$SMOKE_TMP/data" \
    "$OUTPUT_APPIMAGE" --check

echo "Built and verified AppImage: $OUTPUT_APPIMAGE"
