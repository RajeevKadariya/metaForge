#!/usr/bin/env bash
# Build a Debian package containing PyInstaller bundles of the GUI and CLI.
#
# Prerequisites:
#   python -m pip install ".[gui]" pyinstaller
#   sudo apt install dpkg-dev librsvg2-bin libxcb-cursor0
#
# Usage:
#   ./packaging/build-deb.sh
#
# Environment:
#   PYTHON=/path/to/python   interpreter used to run PyInstaller
#
# The package installs under /opt/metaforge and adds /usr/bin/metaforge and
# /usr/bin/metaforge-gui wrappers plus the desktop entry and icon.  Qt and the
# Python runtime are bundled, so no Python packages are needed at runtime.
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
ARCH="$(dpkg --print-architecture 2>/dev/null || echo amd64)"
WORK="$ROOT/build/deb"
DIST="$ROOT/dist"
PKG="$WORK/metaforge_${VERSION}_${ARCH}"

rm -rf "$WORK"
mkdir -p "$WORK" "$DIST" \
    "$PKG/DEBIAN" \
    "$PKG/opt/metaforge/cli" \
    "$PKG/opt/metaforge/gui" \
    "$PKG/usr/bin" \
    "$PKG/usr/share/applications" \
    "$PKG/usr/share/icons/hicolor/256x256/apps"

if command -v rsvg-convert >/dev/null 2>&1; then
    rsvg-convert -w 256 -h 256 packaging/metaforge.svg -o "$WORK/metaforge.png"
elif command -v inkscape >/dev/null 2>&1; then
    inkscape packaging/metaforge.svg --export-type=png \
        --export-filename="$WORK/metaforge.png" --export-width=256 --export-height=256 >/dev/null
else
    echo "error: install librsvg2-bin or inkscape to convert the SVG icon" >&2
    exit 1
fi

echo "Building MetaForge $VERSION binaries with PyInstaller..."
"$PYTHON" -m PyInstaller \
    --noconfirm --clean --onedir --windowed \
    --name metaforge-gui \
    --icon "$WORK/metaforge.png" \
    --distpath "$WORK/pyinstaller-gui" \
    --workpath "$WORK/pyinstaller-build-gui" \
    --specpath "$WORK/spec-gui" \
    --collect-all pikepdf \
    --collect-all pypdf \
    --collect-all lxml \
    --exclude-module tkinter \
    packaging/metaforge_gui.py

"$PYTHON" -m PyInstaller \
    --noconfirm --clean --onedir --console \
    --name metaforge \
    --distpath "$WORK/pyinstaller-cli" \
    --workpath "$WORK/pyinstaller-build-cli" \
    --specpath "$WORK/spec-cli" \
    --collect-all pikepdf \
    --collect-all pypdf \
    --collect-all lxml \
    --exclude-module PySide6 \
    --exclude-module tkinter \
    packaging/metaforge_cli.py

cp -a "$WORK/pyinstaller-gui/metaforge-gui/." "$PKG/opt/metaforge/gui/"
cp -a "$WORK/pyinstaller-cli/metaforge/." "$PKG/opt/metaforge/cli/"
install -m 0644 packaging/metaforge.desktop \
    "$PKG/usr/share/applications/metaforge.desktop"
install -m 0644 "$WORK/metaforge.png" \
    "$PKG/usr/share/icons/hicolor/256x256/apps/metaforge.png"

cat > "$PKG/usr/bin/metaforge-gui" <<'EOF'
#!/bin/sh
exec /opt/metaforge/gui/metaforge-gui "$@"
EOF
cat > "$PKG/usr/bin/metaforge" <<'EOF'
#!/bin/sh
exec /opt/metaforge/cli/metaforge "$@"
EOF
chmod 0755 "$PKG/usr/bin/metaforge-gui" "$PKG/usr/bin/metaforge"

INSTALLED_SIZE="$(du -sk "$PKG" | cut -f1)"
cat > "$PKG/DEBIAN/control" <<EOF
Package: metaforge
Version: $VERSION
Section: utils
Priority: optional
Architecture: $ARCH
Installed-Size: $INSTALLED_SIZE
Maintainer: MetaForge contributors <metaforge@example.org>
Depends: libc6, libxcb-cursor0, libxcb-icccm4, libxcb-image0, libxcb-keysyms1, libxcb-render-util0, libxcb-shape0, libxcb-xinerama0, libxkbcommon0, libxkbcommon-x11-0, libxrender1, libsm6, libice6, libglib2.0-0, libgl1, libegl1, libfontconfig1, libdbus-1-3
Recommends: libimage-exiftool-perl
Description: view and edit PDF, DOCX, Python and filesystem metadata
 MetaForge stages metadata edits in memory, writes them only on Save,
 optionally keeps a .bak backup, and verifies the result by re-reading
 the file.  It handles PDF Info/XMP, DOCX OOXML properties, Python
 source metadata and Linux filesystem metadata.  This package contains
 a bundled GUI and CLI built with PyInstaller.
EOF

dpkg-deb --build --root-owner-group "$PKG" "$DIST/metaforge_${VERSION}_${ARCH}.deb"
echo "Built $DIST/metaforge_${VERSION}_${ARCH}.deb"
