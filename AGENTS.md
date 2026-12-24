# AGENTS.md - ShamsiTray Development Guide

ShamsiTray is a lightweight Persian (Jalali/Shamsi) calendar app for Windows. It
shows the current day in the system tray and provides a calendar popup, date
converter, date-distance tool, holiday viewer, user events with reminders, a
theme gallery, built-in help, and automatic app/holiday updates for installed
and portable builds.

This file is the short operating guide for agents: commands, conventions, and
traps. Detailed behavior contracts belong in code docstrings and tests; update
those when behavior changes.

## 1. Project Overview

- **Stack**: Python 3.12+, PySide6 (Qt 6), jdatetime, pywin32. Windows only.
- **Flavors**:
  - **Installed**: data in `%LOCALAPPDATA%\ShamsiTray`.
  - **Portable**: data in `Data\` beside the exe, marked by `portable.flag`.
  - The flavor is resolved once at import in `src/config.py`
    (`Config.IS_PORTABLE_BUILD`).
- **User data**: `settings.json`, `user_events.json`, `holidays.json`, and
  `logs\shamsitray.log` under the flavor's data directory.
- **Repository map**:

  ```
  src/
    config.py             single source of truth (version, paths, keys, URLs, constants)
    main.py               boot: lock, update self-heal, settings migration, QApplication, tray
    portable_common.py    Qt-free shared primitives for portable/update/updater/packaging
    updater_main.py       standalone Qt-free updater exe (supports --self-check)
    themes.py             theme palettes
    help_content.py       F1 help text (Qt-free)
    core/                 app_controller, event_service, update_checker,
                          portable_update, reminder_engine
    ui/windows/           calendar, converter, distance, manager, viewer, gallery, help, tutorial, base
    ui/widgets/           shared widgets: day cell, editors, dialogs, reminder card/controls, menus, gallery
    utils/                persistence, settings, logging, dates/text, registry/theme/sound helpers
  assets/                 bundled fonts/data/icons/welcome.gif, screenshots
  build/                  PyInstaller config, Inno Setup script, version resources, release scripts, update-test repo generator
  tests/                  pytest + pytest-qt suite
  output/                 local build artifacts (gitignored)
  .github/workflows/      windows.yml (reusable build/test), ci.yml, release.yml
  ```

## 2. Quick Start

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
pip install -r requirements-dev.txt
python run.py
pytest
```

`pytest.ini` sets `testpaths = tests`, `pythonpath = src` and deselects the
`windows_integration` marker by default. Run `pytest -m windows_integration`
only when intentionally exercising the real Windows registry.

## 3. Key Files

| Path | Responsibility |
|---|---|
| `src/config.py` | Version, paths/flavor, settings keys, update URLs, theme registry export, constants. |
| `src/main.py` | Boot sequence, single-instance lock, portable self-heal, `--self-check`, update epilogue. |
| `src/portable_common.py` | Shared Qt-free primitives for updater, app staging, and packaging. |
| `src/updater_main.py` | Standalone Qt-free updater executable (`updater.exe`). |
| `src/core/app_controller.py` | `SystemTrayIcon`: tray, tool windows, timers, reminders, update flow. |
| `src/core/event_service.py` | Single owner of the user-event store and all mutations/saves. |
| `src/core/update_checker.py` | App/holiday update checks, download, sha256 verification. |
| `src/core/reminder_engine.py` | Pure Qt-free reminder, ack, and snooze semantics. |
| `src/core/portable_update.py` | App-side portable update staging and updater launch. |
| `src/utils/event_io.py` | Versioned event store (v2), keys, recurrence, import/export helpers. |
| `src/utils/json_settings.py` | Atomic JSON-backed `JsonSettings` replacing `QSettings`. |
| `src/ui/windows/`, `src/ui/widgets/` | Tool windows and shared UI components. |
| `build/` | Freeze/package/installer scripts, PyInstaller config, Inno Setup script, version files. |
| `tests/conftest.py` | Headless Qt, registry fake, log isolation, tray disposal fixtures. |

## 4. Versioning & Release

- `APP_VERSION` in `src/config.py` is the source of truth. Run
  `python build/check_versions.py`; it gates that the value matches
  `MyAppVersion` in `build/SetupScript.iss` and the version resources in
  `build/details.txt` and `build/updater_details.txt`.
- **SemVer**: PATCH for bug fixes, MINOR for backward-compatible features,
  MAJOR for breaking changes.
- **Releases are tag-driven**:
  1. Write notes under `## [X.Y.Z] - YYYY-MM-DD` in `CHANGELOG.md` (or leave
     them under `## [Unreleased]`; the workflow publishes the matching section).
  2. Bump the four version sources and commit.
  3. `git tag -a vX.Y.Z -m "Release X.Y.Z"` then push the commit and tag.
- The tag runs `.github/workflows/windows.yml` (version gate, ruff, pytest,
  freeze, both artifacts, smoke tests). `.github/workflows/release.yml` then
  publishes the GitHub release with the installer and portable zip, and commits
  the updated `update.json` feed to `main`. A manual dispatch of `release.yml`
  is a dry run by default; a branch dispatch never publishes, so to publish
  manually, dispatch from the release tag with `dry_run: false`.
- `update.json` is the app's primary update feed (tag, notes, assets with
  name/size/sha256). The GitHub Releases API is the fallback. The app always
  verifies the downloaded asset's sha256 before applying it.
- Local builds when needed (install PyInstaller with `pip install pyinstaller`;
  install Inno Setup 6/7 so `ISCC.exe` is found, or pass `--iscc` to the
  installer build):
  - `python build/freeze_app.py` -> `output\ShamsiTray`
  - `python build/package_portable.py` -> `output\ShamsiTrayPortable-X.Y.Z.zip`
  - `python build/build_installer.py` -> `output\ShamsiTraySetup-X.Y.Z.exe`
- For an end-to-end update rehearsal, use `build/make_update_test_repo.py`
  (it derives a renamed public test repository; see its docstring/`--help`).

## 5. Code Conventions

- **Language/tooling**: Python 3.12+, PEP 8, type hints where practical.
  Imports: stdlib, then third-party, then local (`from config import APP_CONFIG`).
  Ruff config lives in `ruff.toml`.
- **Logging**: call `utils.logger.setup_logging(__name__)` in each module that
  logs. `utils.logger` sets `propagate = False`; tests attach handlers to the
  specific module logger.
- **Errors**: handle expected failures with user-facing themed dialogs or
  messages; never leak raw exceptions into dialogs. Log details.
- **Comments**: explain *why* (constraints, tradeoffs, workarounds), not *what*.
  State a rule once at its owner and refer to it by symbol elsewhere. Test
  docstrings may state the behavior or regression they pin.
- **Settings**: use `JsonSettings` (`utils/json_settings.py`), never `QSettings`
  directly. Keys live in `src/config.py`. Writes are atomic. Never write user
  data to the registry; the legacy `HKCU\Software\ShamsiTray` key is read once by
  `settings_migration.py`.
- **Events**: all reads/writes go through `EventService`
  (`src/core/event_service.py`) and `src/utils/event_io.py`. Do not mutate or
  save the event dict directly.
- **Themes**: palettes live in `src/themes.py`. `Config.set_theme(resolved_key)`
  only changes the current palette; app-wide theme application belongs to
  `SystemTrayIcon._apply_theme()`, which sets the global stylesheet and restyles
  visible windows. The persisted preference is `Appearance/ThemeChoice` (`system`
  or a theme key; legacy `"light"` maps to `Config.SYSTEM_LIGHT_THEME`). Restyle
  every window/widget through its `update_styles()` hook.
- **UI text**: user-facing copy is Persian. Use shared bidi/text helpers
  (`utils/display_text.py`, `utils/ui_helpers.py`) rather than ad-hoc marks.
- **No magic values**: versions, paths, settings keys, and URLs belong in
  `config.py` (or `portable_common.py` for updater constants).
- **Qt-free modules**: keep `portable_common.py`, `updater_main.py`,
  `reminder_engine.py`, `help_content.py`, and `display_text.py` free of Qt
  imports (the frozen updater's banned-module self-check enforces this for its
  modules).

## 6. Architecture & Critical Invariants

### Boot, flavor, and process lifecycle

- `main.py` owns boot order: the single-instance `QLockFile` is acquired first;
  contention exits `ALREADY_RUNNING_EXIT` (5), not 0. The interrupted-update heal
  runs under the lock before directories are created or logging opens files;
  then data dirs, settings migration, QApplication, and the tray start.
- Installed data lives in `%LOCALAPPDATA%\ShamsiTray`; portable data lives in
  `Data\` beside the exe with `portable.flag`. Portable locks/staging/updater
  files share the per-user temp dir through `portable_common.py`.
- `portable_common.py` is the single source of portable/update primitives and
  must stay stdlib-only (never import `config`, `themes`, or Qt). The updater
  reads/writes `Data\pending_update.json` through the shared schema/writer;
  never fork that format.
- Portable self-update is transactional and failure-safe: stage, verify sha256,
  write the pending record, launch the detached updater; every refusal leaves
  the running app alive with no half-written record or temp copy. The updater
  swaps folders, verifies postconditions, launches the successor with a
  readiness token, and leaves `.old` backup cleanup to the next healthy boot.
  Never delete live data or skip the readiness handshake.
- Every deferred action uses a receiver-owned child `QTimer`, never static
  `QTimer.singleShot`, so callbacks die with their widget/controller.

### Settings, events, and persistence

- `JsonSettings` is the only settings store (atomic writes, corrupt-file
  recovery). Legacy registry migration runs once
  (`Migration/RegistryMigratedToJSON`). Autostart is the only registry write and
  goes through `utils/startup_registry.py` using the flavor-scoped Run value;
  the installer never writes the Run key.
- `EventService` is the single owner of the in-memory event mapping and its
  persistence. Mutations snapshot, mutate in place, save, and restore in place
  on failure. `on_store_changed` drives calendar/tray/manager refreshes; do not
  add direct save/refresh paths in UI callers.
- Event keys encode recurrence: `YYYY-MM-DD` once, `0000-MM-DD` yearly,
  `0000-00-DD` monthly. `event_io.py` owns normalization, key/recurrence rules,
  import/export, and visible-date collision planning (`build_import_plan` /
  `plan_import`); imports apply atomically once (`apply_import`).
- Holiday data lives in the versioned AppData store (`utils/holiday_io.py`),
  seeded from bundled assets and atomically swapped on update. Parsing is
  fault-isolated per entry.

### Updates and downloads

- `UpdateChecker` asks the static feed (`Config.APP_UPDATE_FEED_URL`,
  `update.json`) first and falls back to the GitHub Releases API; both
  normalize to one release payload shape. Only HTTPS GitHub URLs are accepted
  (`is_safe_download_url`); reject a missing/invalid sha256 or unexpected asset
  shape.
- Download the flavor's asset (installed: `ShamsiTraySetup-*.exe`; portable:
  `ShamsiTrayPortable-*.zip`), verify sha256 before offering to apply, and keep
  cancel/resume/retry state consistent. The installed flavor records the pending
  installer target; the portable flavor stages through
  `core/portable_update.stage_and_launch()`.
- Update cache and GitHub rate-limit pauses persist in settings (`Updates/*`)
  through the checker's cache. Do not bypass feed/ETag/pause logic. Holiday
  updates share the checker lifecycle.

### Reminders

- `reminder_engine.py` is pure and clock-injected: the controller owns
  `_reminder_now()`; do not call `datetime.now()` inside engine logic. Ack ids
  are contract-shaped strings parsed by `parse_ack_id`; daily chains emit one
  occurrence per chain day. Ack/snooze state persists in settings
  (`Reminders/Acked`, `Reminders/Snoozes`), written only on real change.
- Snooze targets must be honest (ahead of the clock and not past the event day).
  `allowed_snooze_kinds`, `snooze_target_allowed`, and
  `snooze_target_for_clock` are the shared rules. The reminder card never
  auto-dismisses on outside clicks; keep its z-order below the calendar and
  above ordinary windows without climbing over shell popups.
- Reminder playback goes through `utils/notification_sound.py` and respects
  `Reminders/SoundEnabled`. Do not add a second playback path.

### UI architecture and theming

- `SystemTrayIcon` (`core/app_controller.py`) owns the tray, calendar popup,
  tool windows, tray menu, timers, reminder card, and update flow. Tool windows
  are reused/raised through `_show_or_raise`; `BaseFramelessWindow` is the shared
  base.
- Keyboard/focus contracts are deliberate: keyboard-only focus rings
  (`keyboard_focus_ring_css` / `arm_keyboard_focus`), declarative arrow
  navigation (`ui/widgets/arrow_navigation.py`, installed by each surface's
  `_install_arrow_maps`), layered Esc handling in the calendar, and the focus
  reasons mixin. Do not replace them with raw Qt focus/arrow walks.
- Theming: `SystemTrayIcon._apply_theme()` calls `Config.set_theme()`, sets the
  global stylesheet, restyles visible windows and dialogs through
  `update_styles()`, and restyles open menus.
  `stylesheet_guard.install_stylesheet_guard()` is installed once at boot to
  skip identical `setStyleSheet` calls; do not bypass it with direct re-polish
  hacks.
- Use themed `ConfirmDialog` / `ConfirmOverlay` rather than stock
  `QMessageBox` / progress dialogs in UI flows. Top-level dialogs are pinned
  with `pin_dialog_wrappers()` for PySide teardown safety.
- Bidi/wrapping goes through `display_text.py` helpers. Holiday descriptions
  and digits normalize at parse time in `holiday_io.py`.

## 7. Build Process

- PyInstaller config is `build/PyinstallerConfig.json`. `python
  build/freeze_app.py` translates it, runs the four-way version gate first, and
  freezes a one-folder windowed app into `output\ShamsiTray`. Do not hand-edit
  or hand-copy the freeze output.
- `python build/package_portable.py` gates the frozen tree (binding dirs,
  tray-exe version stamp, freeze-input freshness), builds the Qt-free
  `updater.exe`, verifies both exe version stamps and the updater's
  `--self-check`, stages a copy with `portable.flag` and the bundle manifest,
  and writes `output\ShamsiTrayPortable-X.Y.Z.zip` plus its sha256.
- `python build/build_installer.py` syncs and gates the same tree, then runs
  Inno Setup (ISCC) to produce `output\ShamsiTraySetup-X.Y.Z.exe`;
  `build/setup_icon.py` stamps the Setup icon afterward. `--check-only` runs
  the gates without building.
- Keep `portable.flag` out of `output\ShamsiTray` for installer builds
  (`build/SetupScript.iss` has a compile-time `#error` backstop). `output/` and
  installers are never committed.

## 8. Testing

```powershell
pytest
pytest -m windows_integration   # opt-in: touches the real Windows registry
```

The suite runs headless via the offscreen Qt platform configured in
`tests/conftest.py`. Key autouse fixtures:
- `no_stray_network_checks`: drops the scheduled auto update check so tests
  never hit the network.
- `dispose_tray_controllers`: disposes every booted `SystemTrayIcon` and its
  pending timers between tests.
- `hold_static_dialogs`: keeps non-tracked dialogs alive until Qt's own widget
  sweep at teardown (PySide lifetime safety).
- `redirect_shared_log_handlers`: points shared rotating handlers at tmp files
  per test.

`fake_startup_registry` is not autouse: request it and pass it to
`SystemTrayIcon(startup_registry=...)`, or use the `tray` fixture, which injects
it. The live winreg path is opt-in via `pytest -m windows_integration`.

When adding tests:
- Drive real widgets with real input (`QTest.mouseClick`/`keyClicks`/`keyClick`,
  `tests/qt_mousing.py` for synthetic mouse events); do not bypass signal paths
  with private setters. Show parents before asserting child visibility.
- Assert geometry and focus as well as visibility/state. Test the exact boundary
  (limit, one below, one above). Exercise flows through their host window, not
  only a bare widget.
- A bug fix needs a regression test that fails when the fix is reverted (the PR
  template checks this).
- `load_fonts()` needs a live `QApplication` (`qapp` fixture); a pre-app call
  access-violates. Only the dedicated tray pixmap test needs bundled Vazirmatn
  metrics.
- `utils.logger` sets `propagate = False`, so `caplog` stays empty; attach a
  handler to the specific module logger. `tests/` is package-free but imported
  as `tests.xxx`; keep helper names unique.
- Mixed PySide6/PyQt6 venv: pin with `PYTEST_QT_API=pyside6`.

### Manual checklist

Checklist required by `.github/pull_request_template.md` for whatever the suite
cannot reach. At minimum spot-check:
- [ ] Tray: correct Shamsi day, red on Friday/holiday, left-click calendar,
  tooltip, day-cell dots.
- [ ] Calendar: month nav, today, go-to-date, right-click add/edit/delete,
  copy-date feedback, sub-window Esc/Tab/focus behavior.
- [ ] Keyboard/tray menu: release-to-activate, Enter/Space on focused rows, arrow
  walks, focus rings; Delete confirm card.
- [ ] Reminder card: due-minute ping, late line, topmost against ordinary
  windows, stays under calendar and shell popups, follows monitor changes;
  snooze menu, confirmation/undo, daily chain, custom clock; sound by ear
  (`Windows Notify Calendar.wav`).
- [ ] Manager/viewer/converter/distance/gallery/help: row alignment, scroll
  rails, auto-scroll to next holiday, copy-all, live theme preview/apply, F1
  search and section switch.
- [ ] Downloads/updates: Enter does nothing while downloading, Esc collapses to
  the tray bubble, retry/cancel, release notes, portable update refusal leaves
  the app running; manual update check works.
- [ ] Installer/uninstaller: autostart untouched, fresh data seeding, upgrade
  over a running tray, uninstall cleanup, 100% DPI rendering, Narrator labels,
  many-row reminder card stays inside the work area with «باشه» reachable.

## 9. Lint, Typecheck & CI

- Lint command: `ruff check src/ tests/ run.py build/` (`ruff.toml`: Python
  3.12, line length 100, rules E/F/W, E501 ignored).
- CI gates on `python build/check_versions.py`, ruff, and `pytest`.
  `ruff format src/` and `mypy src/` are optional local conveniences and are not
  CI gates.
- `.github/workflows/windows.yml` is the one reusable definition: `ci.yml` calls
  it with `package: false` on PRs/pushes to `main`; `release.yml` calls it whole
  on `v*` tags. A manual `windows.yml` dispatch builds on demand.
- The package job freezes `output`-first; smoke tests read the app's own names
  from `config`/`portable_common` and run each artifact's `--self-check`.

## 10. Git Workflow

- `main` holds linear release history; every released version is tagged. Use
  branches for work (for example `feature/<name>`, `fix/<name>`, `docs/<name>`).
- **Atomic commits**: one logical change per commit. A fix or feature lands with
  its tests in the same commit; any `AGENTS.md`/docs change the commit makes
  true rides along instead of arriving as a separate `docs:` commit. Every
  commit leaves the tree passing so history stays bisectable and revert-friendly.
- Commit subjects follow Conventional Commits and are always scoped:
  `type(scope): imperative summary`.
  - Lowercase, no trailing period, at most 72 characters, English only. Name UI
    labels by what they do, not their localized text (e.g. "Convert button").
  - Types: `feat`, `fix`, `refactor`, `test`, `docs`, `chore`, `style` (`style`
    only for purely mechanical diffs; list those in `.git-blame-ignore-revs`).
  - Scopes name the feature area, not the layer: `events`, `calendar`,
    `converter`, `holidays`, `tray`, `update`, `dialog`, `theme`, `ui`, `dates`,
    `settings`, `logging`, `installer`; tooling uses `build`, `deps`, `assets`,
    `release`; docs use `agents`, `readme`, `comments`; repo-wide changes use
    `app`.
  - Bodies are optional: a few lines on what and why (about six at most, wrapped
    at 72). No file lists, test inventories, or change narration. State changes
    in app terms, never local paths or private-project/provenance references.
- `.git-blame-ignore-revs` lists purely mechanical commits (`git config
  blame.ignoreRevsFile .git-blame-ignore-revs`; GitHub reads it
  automatically). Add a commit only if its whole diff is mechanical, and
  re-check hashes after any history rewrite.
- Never copy folders for versions; historical versions live in git history and
  tags. `assets/images/LogoEvolution/` is git-ignored design work; `build/`
  configs are tracked. Installers are never committed: they live in the
  git-ignored `output/` folder and are attached to GitHub releases.
