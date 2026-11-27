# Krita Open Documents Manager

A Krita docker for working with many open files at once: see them all in one
list, jump between them, and save or close several in one step.

## Features

- List of every open document with a thumbnail; `●` marks unsaved files and
  the active document is bold
- Filter box to narrow the list by name
- Columns: when the docker is wider than tall, the list arranges itself
  into several columns
- Color marks (right-click → Color mark) for the files you are actually
  working on; the ★ button shows only marked files, and marks are remembered
  per file between sessions
- Mouse back/forward buttons step through the marked files (or through all
  files when nothing is marked); can be turned off in the ☰ menu
- Sorting (☰ → Sort by): manual, marked first, name, recently used,
  recently opened; drag entries to reorder them manually
- Sessions (☰ → Sessions): save the set of open files under a name and
  reopen it later
- Click to switch to a document; Ctrl/Shift-click to select several
- Large preview with path and size when hovering over an entry
- **Save** – save all selected documents
- **Close** – close the selection, asking once for all of them
  (Save / Discard / Cancel)
- **Discard & close** – close the selection immediately, without saving and
  without asking
- Right-click menu: close all others, close all unmarked, copy file path

The docker can be dragged out of the main window and used as a floating
window.

## Requirements

Krita 5.x (PyQt5). The code is also written to run on Krita 6 (PyQt6).

## Installation

### From the web

1. In Krita: **Tools → Scripts → Import Python Plugin from Web...**
2. Paste the repository address:
   `https://github.com/sandner-art/krita-open-documents-manager`
3. Confirm enabling the plugin and restart Krita.

### From a file

1. Download the **Source code (zip)** of the latest
   [release](https://github.com/sandner-art/krita-open-documents-manager/releases)
   (or **Code → Download ZIP**).
2. In Krita: **Tools → Scripts → Import Python Plugin from File...** and pick
   the zip.
3. Restart Krita.

### Manually

1. In Krita: **Settings → Manage Resources → Open Resource Folder**.
2. Copy `open_documents_manager.desktop` and the `open_documents_manager`
   folder into the `pykrita` folder there.
3. Restart Krita and enable the plugin in **Settings → Configure Krita →
   Python Plugin Manager**, then restart once more.

## Updating

Install the new version the same way as the first time, confirm
overwriting, and restart Krita. Color marks, sessions and settings are kept.

## Usage

Turn the docker on in **Settings → Dockers → Open Documents**.

Warning: **Discard & close** and **Close selected without saving** drop
unsaved changes with no confirmation. That is their purpose.

## License

GPL-3.0-or-later. Copyright © 2026 Dan Sandner.
