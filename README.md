# MetaForge

MetaForge is a Linux metadata editor for **PDF**, **DOCX**, **Python source** and
**filesystem** metadata.  It ships as a PySide6 desktop application and an
argparse command line tool, both built on the same reusable core library.

The design goal is safety: edits are staged in memory, nothing is written until
you save, every in-place save can leave a `filename.ext.bak` backup, and the
saved file is read back and verified before MetaForge reports success.

```
metaforge/
├── core/        format handlers, models, validation, save/verify service
├── cli/         metaforge command line interface
├── gui/         PySide6 desktop application
└── tests/       pytest fixtures and tests (generated files, no binaries)
```

## Features

- **Staged editing.**  Every change lives in an in-memory session with undo,
  redo and revert.  Disk is untouched until `Save`.
- **Safe saves.**  In-place saves use a temporary file, an optional
  `filename.ext.bak` backup and an atomic `os.replace()`.  The result is
  reopened and compared field by field.  `Save a copy` writes elsewhere and
  leaves the original alone.
- **Format detection by content.**  PDF magic bytes, the ZIP/OOXML structure and
  Python shebangs are checked before the extension is trusted, so a mislabelled
  `.pdf` is reported as corrupt instead of being parsed as something else.
- **PDF.**  Info dictionary (standard and custom fields), parsed XMP plus the
  raw XML packet, trailer `/ID` pair, version, page count and sizes, encryption,
  linearization, fonts, annotations, attachments, bookmarks and read-only form
  fields.  Detects leftover incremental-save revisions and warns about them.
- **DOCX.**  Core, application and custom properties (add, edit and delete),
  tracked changes and comments (read-only unless stripping), embedded objects,
  external linked paths and a hidden-text indicator.
- **Python.**  Shebang, PEP 263 encoding declaration, module docstring, module
  dunder assignments, `# Author:` / `# Created:` style header comments, plus
  line/function/class/import statistics.  Edits use `ast` source positions and
  only replace the relevant literal or comment value.
- **Filesystem metadata.**  Size, permissions, owner/group, inode, MIME type,
  SHA-256, mtime/atime/ctime and birth time, and editable `user.*` extended
  attributes.  `ctime` is shown read-only with an explanation; MetaForge does
  not forge filesystem timestamps by changing the clock.
- **GUI.**  Drag and drop or File → Open, group sidebar, filterable table with
  **Field / Value / Type / Original value**, modified-value highlighting, raw
  view tab, search, add/delete/restore, JSON export/import, password prompts and
  the system light or dark palette.
- **CLI.**  `show`, `set`, `delete`, `strip`, `export` and `import` with
  machine-readable JSON and stable exit codes.  Optional `exiftool` is used as
  an independent cross-check when it happens to be installed; it is never
  required.

## Requirements

- Linux with Python **3.11 or newer**
- `pikepdf`, `pypdf` and `lxml`
- PySide6 (Qt 6) for the GUI
- Optional: `exiftool` for extra PDF cross-checks, `stat` from coreutils for
  birth-time lookup

## Installation

### Debian / Ubuntu

Runtime tools and a virtual environment:

```bash
sudo apt update
sudo apt install python3 python3-venv python3-pip libxcb-cursor0
```

Install the Python dependencies into a project virtual environment:

```bash
cd /path/to/metadata-mod
python3 -m venv .venv
. .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e ".[gui]"
```

If you prefer distribution packages over PyPI wheels, install the Qt binding
system-wide and reuse it from the virtual environment:

```bash
sudo apt install python3-pyside6.qtwidgets
python3 -m venv --system-site-packages .venv
. .venv/bin/activate
python -m pip install -e .        # CLI + core; system PySide6 is reused
```

Building `pikepdf` or `lxml` from source (only needed when no wheel exists for
your platform) requires:

```bash
sudo apt install build-essential pkg-config libqpdf-dev libxml2-dev libxslt1-dev
```

On Fedora use `python3-devel python3-pyside6 libqpdf-devel libxml2-devel
libxslt-devel`; on Arch use `python python-pyside6 qpdf libxml2 libxslt`.  The
package-manager names change between releases, but the Python requirements are
the same.

### Run from a checkout

```bash
./run.sh                              # GUI
./metaforge-cli.sh show report.pdf    # CLI
```

Both scripts prefer `.venv/bin/python` and fall back to `python3`.

### Installed commands

After `pip install`, the following entry points are available:

```bash
metaforge show report.pdf
metaforge-gui report.pdf
```

## GUI

Start with `./run.sh`, `metaforge-gui`, or `python -m metaforge.gui.app`.
Open a file with **File → Open** (`Ctrl+O`) or by dropping it on the window.

- The left sidebar filters by group: Document, Application, Custom, Filesystem,
  XMP, Extended attributes, Structure, Tracked changes, Comments, Annotations,
  Attachments, Bookmarks, Form fields, Fonts, Pages and Statistics.
- Search filters across field names, keys, groups, values and notes.
- Double-click a **Value** cell to edit it in place.  `F2` opens a larger
  multi-line editor, which is useful for XMP JSON, docstrings and long values.
- Modified values are highlighted; new fields are shown in the link colour and
  deleted fields are struck through until you save or revert.
- **Raw** shows the XMP packet, `docProps` XML, the Python source header and
  other format-specific raw views.  Raw views are read-only.
- **Add field** (`Ctrl+N`) creates a format-appropriate field: a custom PDF Info
  key or XMP property, a DOCX core/app/custom property, a Python dunder,
  docstring, shebang or header comment, or a `user.*` extended attribute.
- **Remove all metadata** stages a strip.  For DOCX it can also accept tracked
  changes and remove comments.
- **Save** (`Ctrl+S`) writes in place with a backup.  **Save a copy**
  (`Ctrl+Shift+S`) leaves the original untouched.  **Revert** (`Ctrl+R`)
  discards all staged edits.
- **File → Export JSON** and **File → Import JSON** (`Ctrl+E`, `Ctrl+I`) move
  metadata between files or into version control.

The GUI follows the desktop's Qt palette; it does not force a light or dark
theme.  Read-only values are greyed out and cannot be edited or deleted.

## CLI

Run `metaforge --help` or `metaforge <command> --help` for the full option list.

### Show metadata

```bash
metaforge show report.pdf
metaforge show report.pdf --json
metaforge show report.pdf --group Document --group Filesystem
metaforge show notes.docx --no-hash
```

`--json` emits a stable `metaforge-1` document containing path, handler, every
field (key, name, value, type, group, source, read-only/deleted flags, original
value) and raw views.  `--no-hash` skips the SHA-256 calculation for large
files; it is cheap enough for normal documents.

### Edit fields

```bash
metaforge set report.pdf Title "Quarterly report" Author "Ada Lovelace"
metaforge set report.pdf Department=Research ReviewCount=7
metaforge set report.pdf Department Research --type string
metaforge delete report.pdf Keywords Subject
```

Fields can be addressed by key (`info.Title`), display name (`Title`) or a
convenient spelling (`author`, `py.__author__`, `core.title`, `xmp.dc:creator`).
Existing fields keep their own type.  If a field does not exist, MetaForge
creates the format-appropriate one:

| File | New field name | Created as |
| --- | --- | --- |
| PDF | `Department` | custom PDF Info entry |
| PDF | `xmp.dc:subject` or `dc:subject` | XMP property in a known namespace |
| DOCX | `Department` | custom document property |
| DOCX | `core.title`, `app.Company` | core/application property when writable |
| Python | `__author__` | module-level dunder assignment |
| Python | `# Author`, `Module docstring`, `Shebang` | header comment, docstring or shebang |
| Any | `user.rating` | `user.rating` extended attribute |

`--type string|integer|float|boolean|datetime|octal|bytes` validates newly
created fields and applies to **every** new field in that invocation, so all of
their values must fit the type.  PDF Info values are ultimately stored as text
even when the value was validated as an integer or boolean.

Use `FIELD=VALUE` when the value starts with `-`.  Values with spaces should be
quoted.  By default the input file is edited in place and a `.bak` backup is
created.  Add `--no-backup` to skip it, or `--output copy.pdf` to write a copy.
`--no-verify` skips the post-save re-read (not recommended) and `--no-hash`
skips the checksum during verification.

### Remove metadata

```bash
metaforge strip report.pdf
metaforge strip notes.docx --tracked --comments
metaforge strip module.py
```

`strip` removes document metadata but keeps filesystem metadata (permissions,
times, xattrs).  `--tracked` accepts Word tracked changes (insertions kept,
deletions dropped, change records removed); `--comments` removes Word comments
and their markers.  For Python, strip removes dunders and header comments but
intentionally keeps the shebang and module docstring because they affect
runtime behaviour and documentation.

### JSON export and import

```bash
metaforge export report.pdf metadata.json
metaforge export report.pdf -            # stdout
metaforge import other.pdf metadata.json
```

`import` is a merge, not a replace: entries in the JSON are applied to the
target, fields that are absent from the JSON are left alone, and read-only
entries are skipped with a warning.  A bad entry aborts the whole import before
anything is saved.

### Encrypted PDFs

```bash
metaforge show secret.pdf --password 'correct horse battery staple'
METAFORGE_PASSWORD='...' metaforge set secret.pdf Title "Internal"
metaforge show secret.pdf                # prompts on a TTY
```

When no password is supplied and stdin is a terminal, MetaForge prompts with
`getpass` and allows three attempts.  Non-interactive runs fail with exit code
5 instead of hanging.  Prefer the environment variable or prompt: a password
passed with `--password` is visible in the process list.

### Exit codes

| Code | Meaning |
| ---: | --- |
| 0 | success |
| 1 | unexpected internal error |
| 2 | bad command line usage |
| 3 | input file not found |
| 4 | unsupported file format |
| 5 | password required or rejected |
| 6 | invalid value or JSON document |
| 7 | verification failed after saving |
| 8 | corrupt or unreadable file |
| 9 | write, permission or backup failure |
| 10 | operation not supported for this format |
| 130 | interrupted (Ctrl+C) |

Errors go to stderr; normal output goes to stdout, so `metaforge show --json`
can be piped safely.

## What is editable

MetaForge deliberately separates values it can write from values it only
displays.

| Area | Editable | Read-only / preservation only |
| --- | --- | --- |
| PDF Info | standard and custom entries | — |
| PDF XMP | scalar properties, arrays/objects as JSON | unknown namespace prefixes are preserved but can only be edited when already present |
| PDF structure | — | version, page count/sizes, `/ID`, encryption, linearization |
| PDF objects | — | fonts, annotations, attachments, bookmarks, form field values |
| DOCX core/app | writable standard properties | application statistics and other generated values |
| DOCX custom | scalar properties (add/edit/delete) | vector/variant values |
| DOCX body | — | tracked changes, comments, hidden text, embedded/linked objects |
| Python | module dunders, docstring, shebang, header comments | encoding declaration, code, statistics |
| Filesystem | permissions, mtime/atime, `user.*` xattrs | size, owner/group, inode, links, ctime, birth time, MIME, SHA-256 |

Dates are normalised to UTC ISO-8601 (`2024-01-31T12:00:00Z`).  Naive input is
interpreted as UTC.  Permissions accept octal (`644`) or symbolic
(`rw-r--r--`) forms.  Boolean fields accept `true/false`, `yes/no` and `1/0`.
Binary xattrs are displayed as base64 and must remain valid base64 when edited.

## Safety model

1. A session reads the original file into an in-memory `MetadataSet`, keeping
   each field's original value.
2. Edits only mutate that working set; the file on disk is not opened for
   writing.
3. On save, the service validates every changed value, creates the backup,
   writes the new content to a temporary file in the same directory, copies the
   original mode/owner/user xattrs, applies staged filesystem edits, and only
   then calls `os.replace()`.
4. Unless disabled, the new file is reopened with the same handler and every
   staged change is compared with the value read back.  Strip operations are
   also checked for leftover fields.
5. A verification failure is reported and the CLI exits 7.  The file has still
   been written; the `.bak` backup is the recovery path.

Content preservation is tested rather than assumed: PDF text is extracted with
`pypdf` before and after, DOCX body XML and untouched ZIP members are compared
byte for byte, and Python source is re-parsed and compiled after every edit.

## Development

```bash
. .venv/bin/activate
python -m pytest              # offscreen Qt is used for the GUI tests
python -m compileall metaforge
```

The test suite generates its own PDF, DOCX and Python fixtures in `tmp_path`.
It does not ship binary fixtures and does not require Word, LibreOffice or
network access.  GUI tests use `QT_QPA_PLATFORM=offscreen`, so they can run on a
headless machine.  Optional `exiftool` tests are skipped when it is absent.

Key modules:

- `metaforge/core/models.py` — fields, groups, change detection, JSON
- `metaforge/core/service.py` — sessions, save/backup/verify, import/export
- `metaforge/core/pdf_handler.py` — pikepdf/pypdf PDF reader and writer
- `metaforge/core/docx_handler.py` — OOXML package reader and zip-preserving writer
- `metaforge/core/py_handler.py` — encoding-aware `ast` source editor
- `metaforge/core/fs_handler.py` — stat, MIME, SHA-256 and xattr support
- `metaforge/cli/main.py` — CLI contract and exit codes
- `metaforge/gui/` — window, table model and dialogs

## Packaging

The application is plain Python and can be installed with `pip`.  The scripts in
`packaging/` build self-contained AppImage and Debian bundles with PyInstaller;
they are convenience wrappers, not a requirement for using MetaForge.

### Wheel and sdist

```bash
python -m pip install build
python -m build
python -m pip install dist/metaforge-0.1.0-py3-none-any.whl
```

The wheel contains the core, CLI and GUI.  The GUI needs PySide6, which is an
optional `gui` extra; the CLI works without it.

### AppImage

Install the build tools first:

```bash
python -m pip install ".[gui]" pyinstaller
sudo apt install librsvg2-bin libxcb-cursor0
# appimagetool: https://github.com/AppImage/appimagetool/releases
```

Then run:

```bash
./packaging/build-appimage.sh
```

The script builds a one-file GUI binary, creates an `AppDir` with the desktop
entry and icon, and calls `appimagetool` if it is on `PATH`.  The resulting
`MetaForge-x86_64.AppImage` is portable between distributions with a
compatible glibc.  Build on the oldest distribution you intend to support.
The CLI is best installed with `pip`; the AppImage is GUI-focused.

### Debian package

Install the build tools:

```bash
python -m pip install ".[gui]" pyinstaller
sudo apt install dpkg-dev
```

Then run:

```bash
./packaging/build-deb.sh
```

The script builds GUI and CLI PyInstaller bundles under `/opt/metaforge`, adds
`/usr/bin/metaforge` and `/usr/bin/metaforge-gui` wrappers, installs the
desktop file and icon, and produces `dist/metaforge_0.1.0_amd64.deb` with
`dpkg-deb`.  Install it with `sudo apt install ./dist/metaforge_*.deb`.

These bundles include Qt and the Python runtime, so they are large (tens of
megabytes).  If you prefer Debian's Python packages, use the `pip` installation
above or package your virtual environment with `dh-virtualenv`.

## Limitations and things to know

MetaForge is an editor, not a forensic sanitiser.  `Remove all metadata` is
best-effort and should not be treated as proof that a document is anonymous.

- **Backups keep the original metadata.**  A `.bak` file is a full copy of the
  file before the save.  Each save overwrites the same `filename.ext.bak`, so
  only the most recent pre-save version is kept.  Delete it (or use
  `--no-backup`) when the backup itself must not retain sensitive values.
- **A normal save rewrites the container.**  PDF content streams are preserved
  and DOCX untouched ZIP members are copied byte for byte, but the surrounding
  file is rewritten.  PDF linearization is removed, incremental-save leftovers
  are dropped, and the inode changes.  Byte-identical output is not promised;
  readable content is.
- **PDF strip scope.**  Strip removes the Info dictionary, XMP packet and
  catalog `PieceInfo`, but it does not delete annotations, attachments,
  bookmarks, form values or embedded files, and it does not scrub text or
  images.  Annotations and attachments can contain author names and paths.
  Form values, annotations, attachments and bookmarks are always read-only.
- **PDF encryption.**  Encrypted PDFs are opened with the supplied password and
  saved with encryption enabled, but MetaForge cannot recover a lost password.
  Some readers cache metadata that was visible before stripping.  New custom
  Info values are strings; `--type integer` only validates the input.
- **Incremental PDF history.**  MetaForge warns when a PDF contains multiple
  `%%EOF` markers.  A save rewrites the file and drops those old revisions, but
  any copies or backups made before the save still contain them.
- **XMP.**  Arrays and objects are edited as JSON text and must stay valid JSON.
  Unknown namespaces are shown with a stable synthetic prefix and preserved,
  but creating a property in an unknown namespace requires an existing prefix.
  `pikepdf` may normalise the XMP serialisation even when values are unchanged.
- **DOCX tracked changes and comments.**  They are informational unless you
  strip them.  Metadata-only edits preserve them.  `--tracked` accepts
  insertions and drops deletions; `--comments` removes comment parts and
  markers.  Other Word features (content controls, custom XML parts, document
  protection, macros in `.docm`) are not interpreted.  Legacy `.doc`, encrypted
  DOCX and macro-enabled files are rejected or left untouched.
- **DOCX hidden text.**  MetaForge reports a count of hidden markers but does
  not remove hidden text or reveal what it says.
- **Python scope.**  Only top-level constant dunders are editable.  Function and
  class docstrings, `__all__` lists, non-constant assignments, imports and code
  are not metadata fields.  A file with syntax errors is shown read-only.
  Editing preserves the declared encoding and line endings; a value that cannot
  be encoded in that encoding is rejected.  Strip keeps the module docstring and
  shebang by design.  Duplicate dunder assignments are reported but only the
  first is edited.
- **Filesystem limits.**  `ctime` and birth time cannot be set on Linux without
  changing the clock, which MetaForge refuses to do.  Owner, group, size, inode
  and link count are read-only.  Only `user.*` xattrs are editable; ACLs,
  capabilities, SELinux labels and other security namespaces are not copied or
  changed.  An atomic replace gives the file a new inode and changes its ctime,
  and other hard links to the old inode keep the old content.  Symlinks are
  refused for in-place saves.
- **No external-change detection.**  If another program modifies the file while
  a session is open, saving overwrites those changes.  Reload (`F5`) before
  saving when in doubt.
- **Verification coverage.**  Verification checks staged fields and strip
  results.  It is not a full binary diff, and `--no-verify` skips it entirely.
  The automated tests additionally compare document text/body content.
- **Large files.**  PDFs are loaded by `pikepdf`; very large files need memory.
  DOCX rewriting recompresses the ZIP container.  Hashing is streamed, and
  page geometry, fonts, annotations and bookmarks are capped (200/500 entries)
  with a warning so the table stays responsive.
- **GUI platform.**  The GUI requires a working Qt 6 platform plugin and an X11
  or Wayland session (or offscreen for tests).  Headless servers should use the
  CLI.  On minimal systems install `libxcb-cursor0` and the usual Qt XCB
  libraries.
- **CLI typing.**  `--type` applies to every newly created field in one command.
  Existing fields keep their type.  Import is a merge and does not delete fields
  that are absent from the JSON.
- **No i18n, no Windows/macOS support, no file-watcher, no cloud sync.**
- **Metadata is not anonymity.**  File contents, previews, thumbnails,
  attachments, annotations, revision history, filesystem snapshots, editor
  backups and copies elsewhere are outside MetaForge's control.

## License

MIT.  See `LICENSE`.
