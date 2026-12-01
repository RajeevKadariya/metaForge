#!/usr/bin/env bash
# Build a self-contained MetaForge AppImage with PyInstaller.
#
# Prerequisites:
#   python -m pip install ".[gui]" pyinstaller
#   sudo apt install librsvg2-bin libxcb-cursor0
#   appimagetool on PATH: https://github.com/AppImage/appimagetool/releases
#
# Usage:
#   ./packaging/build-appimage.sh
#
# Environment:
#   PYTHON=/path/to/python   interpreter used to run PyInstaller
#   ARCH=x86_64              AppImage architecture tag
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

PYTHON="${PYTHON:-$ROOT/.venv/bin/python}"
if [[ ! -x "$PYTHON" ]]; then
    PYTHON="$(command -v python3 || true)"
fi
if [[ -z "$PYTHON" ]]; then
    echo "error: no Python interpreter found (set PYTHON=...)" >&2
    exit 1
fi

if ! "$PYTHON" -c 'import PyInstaller' >/dev/null 2>&1; then
    echo "error: PyInstaller is not installed for $PYTHON" >&2
    echo "       $PYTHON -m pip install pyinstaller" >&2
    exit 1
fi

VERSION="$("$PYTHON" -c 'import metaforge; print(metaforge.__version__)')"
WORK="$ROOT/build/appimage"
DIST="$ROOT/dist"
APPDIR="$WORK/AppDir"
ICON_PNG="$WORK/metaforge.png"

rm -rf "$WORK"
mkdir -p "$WORK" "$DIST" "$APPDIR/usr/bin" \
    "$APPDIR/usr/share/applications" \
    "$APPDIR/usr/share/icons/hicolor/256x256/apps"

if command -v rsvg-convert >/dev/null 2>&1; then
    rsvg-convert -w 256 -h 256 packaging/metaforge.svg -o "$ICON_PNG"
elif command -v inkscape >/dev/null 2>&1; then
    inkscape packaging/metaforge.svg --export-type=png \
        --export-filename="$ICON_PNG" --export-width=256 --export-height=256 >/dev/null
else
    echo "error: install librsvg2-bin or inkscape to convert the SVG icon" >&2
    exit 1
fi

echo "Building MetaForge $VERSION GUI binary with PyInstaller..."
"$PYTHON" -m PyInstaller \
    --noconfirm --clean --onefile --windowed \
    --name metaforge-gui \
    --icon "$ICON_PNG" \
    --distpath "$WORK/dist" \
    --workpath "$WORK/build" \
    --specpath "$WORK" \
    --collect-all pikepdf \
    --collect-all pypdf \
    --collect-all lxml \
    --exclude-module tkinter \
    packaging/metaforge_gui.py

install -m 0755 "$WORK/dist/metaforge-gui" "$APPDIR/usr/bin/metaforge-gui"
install -m 0644 packaging/metaforge.desktop \
    "$APPDIR/usr/share/applications/metaforge.desktop"
install -m 0644 "$ICON_PNG" \
    "$APPDIR/usr/share/icons/hicolor/256x256/apps/metaforge.png"
install -m 0644 "$ICON_PNG" "$APPDIR/metaforge.png"

cat > "$APPDIR/AppRun" <<'EOF'
#!/bin/sh
HERE="$(dirname "$(readlink -f "$0")")"
exec "$HERE/usr/bin/metaforge-gui" "$@"
EOF
chmod 0755 "$APPDIR/AppRun"

if command -v appimagetool >/dev/null 2>&1; then
    ARCH_TAG="${ARCH:-$(uname -m)}"
    echo "Packing $DIST/MetaForge-${ARCH_TAG}.AppImage..."
    ARCH="$ARCH_TAG" appimagetool --no-appstream "$APPDIR" \
        "$DIST/MetaForge-${ARCH_TAG}.AppImage"
    chmod 0755 "$DIST/MetaForge-${ARCH_TAG}.AppImage"
    echo "Built $DIST/MetaForge-${ARCH_TAG}.AppImage"
else
    echo "AppDir prepared at $APPDIR" >&2
    echo "appimagetool was not found; install it and run:" >&2
    echo "  ARCH=$(uname -m) appimagetool --no-appstream \"$APPDIR\" \"$DIST/MetaForge-$(uname -m).AppImage\"" >&2
    echo "The CLI is not bundled; install it with 'pip install metaforge'." >&2
fi
