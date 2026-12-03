<p align="center">
  <br>
<img src="assets/logo-pill.png" alt="Thunar Action Hub logo" width="360">
  <br>
</p>

# Thunar Action Hub

Thunar Action Hub is a desktop management application built with Python 3 and PyQt6 for the Xfce Thunar File Manager. It simplifies creating, organising, auditing, packaging, and backing up custom context-menu actions (`uca.xml`) through a clean graphical interface.

<p align="center">
<br>
<img src="assets/screenshots/tah-light-theme.png" alt="Thunar Action Hub light theme" width="1142">
<br>
</p>

## Overview

Thunar's User Custom Actions (`uca.xml`) system allows users to extend the Xfce file manager with custom context-menu commands. Managing complex action collections manually can lead to syntax errors, missing binary dependencies, misplaced custom scripts, and tedious configuration.

Thunar Action Hub solves these challenges by providing:
* **Model-View Management**: A filterable action table built on Qt's model-view framework.
* **Batch Operations**: Multi-selection right-click context menu for bulk editing submenus, activation states, and packaging.
* **Integrated Dependency Auditing**: Pre-flight inspection of command binaries, missing path parameters, and script permissions.
* **Managed Assets and Icons**: Automatic deployment of bundled resolution-independent SVG icons and managed scripts.
* **Zero-Friction System Detection**: Fallback support for fresh desktop installations where user configuration files have not yet been created.

## ⚡ Why Thunar Action Hub?

AI is transforming how we interact with computers and making it easier than ever to create software and solve problems. That's a positive development, but not every task needs an AI model.

There is an important distinction between solving a new problem and repeatedly performing a known operation. When a workflow is understood and its steps are defined, traditional automation is often the more efficient solution. It is predictable, repeatable, fast and doesn't need to reinvent the process every time it runs.

As more computing workflows become dependent on centralised cloud AI services, local automation also offers something increasingly valuable: independence. No API costs, unnecessary network dependencies or requirement to send files to external services.

Thunar Action Hub embraces this approach: use intelligence to develop solutions, then use reliable automation to execute them.

* Predictable Execution: File transformations (converting images, renaming, splitting PDFs) follow defined instructions and produce consistent results. No unexpected AI-generated variations between runs.
* Instant & Local: Actions execute directly on your machine, without API token costs, cloud dependencies or unnecessary network latency. Your files remain local.
* The AI + Local Hybrid Workflow: Use AI tools to write or refine complex shell scripts, then manage and trigger them reliably via right-click context menus.
* Pre-Flight Auditing: Built-in dependency auditing detects missing binaries or non-executable scripts before you run them, helping prevent execution errors.

## ✅️ Key Features

### Action Management & Submenu Organisation
* **Full Action Operations**: Create, edit, duplicate, toggle, and delete actions without editing raw XML files.
* **Submenu Structuring**: Organise actions into logical context-menu submenus with live validation.
* **Right-Click Batch Context Menu**: Multi-select actions in the table view to execute batch operations:
  * **Batch Submenu Editing**: Assign or clear submenus across multiple selected actions simultaneously.
  * **Batch Enable and Disable**: Bulk toggle the activation state of highlighted actions in one click.
  * **Batch Export**: Package selected actions into an archive bundle for sharing.
  * **Batch Delete**: Remove multiple actions safely with confirmation prompts.

### Bundled SVG Icon Library & Inline Drawer
* **Bundled Vector Icons**: Includes a curated set of resolution-independent SVG icons (`tah-*`) covering documents, media, terminals, archives, and system utilities.
* **Collapsible Inline Drawer**: Visual icon picker built directly into the Action Editor basic info tab.
* **Automatic Desktop Deployment**: Selected bundled or custom SVG icons are deployed to `~/.local/share/thunar-action-hub/icons/` with absolute paths written to `uca.xml`.

### Real-Time Dependency Auditing
* **Binary Verification**: Scans action commands to verify that required system binaries (such as `ffmpeg` or `pandoc`) are installed in the system `PATH`.
* **Script Inspection**: Verifies that custom script paths exist and possess proper execution permissions.
* **Visual Audit Panel**: Color-coded status indicators highlight missing tools or path errors before actions fail.

### Managed Script Editor
* **Embedded Code Editor**: Create and edit shell scripts directly inside `~/.local/share/thunar-action-hub/scripts/`.
* **Permission Management**: Automatically sets and verifies execution permissions on saved scripts.
* **Placeholder Insertion**: Quick-insert buttons for Thunar context placeholders (`%f`, `%F`, `%d`, `%n`, `%N`, `%u`, `%U`).

### Backup, Export & Portability
* **Action Archive Packaging**: Export individual or selected actions along with associated scripts and custom icons into archive bundles.
* **Workspace Backup & Restore**: Snapshot custom action configurations for recovery or system migration.
* **Conflict Resolution**: Collision policies (Skip, Overwrite, Auto-Rename) when importing packages.

### System Default Fallback Detection
* **Fresh Profile Awareness**: Automatically detects and reads system template default actions (such as `/etc/xdg/Thunar/uca.xml` or `/usr/share/Thunar/uca.xml`) on fresh OS profiles where `~/.config/Thunar/uca.xml` does not yet exist.
* **Seamless First Save**: Automatically initializes user configuration files upon the first modification without requiring manual Thunar setup.

## 💻️ System Requirements & Compatibility

| Component | Requirement / Specification |
| :--- | :--- |
| **Primary Development Platform** | Xubuntu 26.04 LTS (Xfce 4.18+ / GTK3 & Qt6) |
| **Verified Test Platforms** | Xubuntu 26.10 (Native Python & Standalone AppImage) |
| **File Manager** | Thunar File Manager (`thunar >= 4.18`) |
| **Python Runtime** | Python 3.11 or higher |
| **GUI Framework** | PyQt6 (`PyQt6-Qt6`, `PyQt6-svg`) |

## 👩‍💻️ Getting Started

### Prerequisites

Ensure the following system packages are installed on your Linux distribution:
* Python 3.11+ and `venv` module
* Thunar File Manager (`thunar >= 4.18`)
* Qt6 SVG libraries (`libqt6svg6` or equivalent)

### Installation & Execution

1. Clone the repository and navigate to the project directory.
2. Create and activate a local virtual environment (`python3 -m venv .venv` and `source .venv/bin/activate`).
3. Install the package in editable mode (`pip install -e .[dev]`).
4. Launch Thunar Action Hub (`python3 -m thunar_action_hub`).

## ⚠️ Developer & Testing Workflow

Thunar Action Hub provides developer tooling and testing scripts.

### Test & Audit Pipeline

The developer audit script (`./scripts/audit.sh`) executes unit and integration tests, strict type checking, and linting checks. *The audit script automatically detects and sources `.venv` if present, so manual activation is optional.*

### Direct Tool Execution

Commands can also be run directly via the virtual environment binaries (`.venv/bin/pytest`, `.venv/bin/mypy src`, `.venv/bin/python -m thunar_action_hub`).

## Building Standalone Packages

To generate a self-contained executable for deployment across Linux distributions, run `./scripts/build_appimage.sh`. The resulting executable is generated in the `dist/` directory.

## Project Architecture

```
thunar-action-hub/
├── assets/                       # Desktop entry icons and application branding
├── scripts/                      # Developer helper scripts (audit.sh, build_appimage.sh)
├── src/
│   └── thunar_action_hub/
│       ├── core/                 # Models, UCA XML parser, auditor, disabled action store
│       ├── resources/            # App icons and bundled SVG action icons (resources/icons/)
│       ├── storage/              # Backup service, asset deployer, package bundler
│       ├── ui/                   # PyQt6 user interface components
│       │   ├── models/           # ActionTableModel (Qt model-view layer)
│       │   ├── views/            # MainWindow, ActionEditorDialog, tabs, dependency panel
│       │   └── theme.py          # Qt stylesheet building and icon resolution
│       ├── config.py             # Path management and system fallback candidate resolution
│       └── __main__.py           # Application entry point
├── tests/
│   ├── integration/              # End-to-end backup, deployment, and transfer tests
│   └── unit/                     # Unit tests for models, parsers, and UI components
├── pyproject.toml                # Build configuration and dependency specifications
└── README.md                     # Project documentation
```

## Configuration & Storage Paths

Thunar Action Hub operates on standard XDG specification paths:

| Data Type | Target System Path |
| :--- | :--- |
| **Thunar Custom Actions** | `~/.config/Thunar/uca.xml` |
| **System Template Fallbacks** | `/etc/xdg/Thunar/uca.xml`, `/usr/share/Thunar/uca.xml` |
| **Deployed Action Icons** | `~/.local/share/thunar-action-hub/icons/` |
| **Managed Shell Scripts** | `~/.local/share/thunar-action-hub/scripts/` |
| **Disabled Actions Store** | `~/.local/share/thunar-action-hub/disabled_actions.json` |
| **Application Backups** | `~/.local/share/thunar-action-hub/backups/` |
