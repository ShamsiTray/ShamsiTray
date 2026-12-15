# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

<!--
Work in progress lives under «Unreleased». The release workflow publishes the
section whose heading names the tag's version (`vX.Y.Z` -> `[X.Y.Z]`), or the
«Unreleased» section when the version heading has not been added yet, as the
release body (and with it the app's update card). A missing or empty section
falls back to GitHub's generated notes. Keep the heading shape:

    ## [X.Y.Z] - YYYY-MM-DD
-->

## [Unreleased]

### Added

- **Event manager** (مدیریت رویدادها): see all your events in one searchable window, filter them by month or repeat type, and hide past events if you want. You can edit an event (including moving it to another date), delete it with a confirmation, add more than one event to the same day, and back up or restore everything with import and export. Search accepts different spellings of Persian words, with or without half-spaces.
- **Repeating events**: events can repeat every month or every year, and a day can hold one event of each type. If an edit would collide with another event, the app asks whether you want to merge them instead of quietly replacing one.
- **Reminders** (یادآوری): choose how many days before an event you want to be reminded — from the day itself up to 30 days before — and at what time. The next new event starts with the same time and lead day you used last time, ready to tick on. Reminders that could no longer fire are hidden or blocked before you save them by mistake.
- **Reminder card**: when a reminder is due, a card appears on top of other windows with the event details and plays the reminder sound Windows assigns to calendar reminders. You can dismiss it, jump to the event in the calendar, or snooze it for 10 minutes, an hour or tomorrow. Snoozing shows a short confirmation with an undo option. A reminder can also repeat every day from its lead day through the event day («هر روز»).
- **Portable version**: ShamsiTray now also comes as a portable ZIP alongside the installer. Extract it anywhere — a USB stick included — and run it without installing. Its settings, events and holiday data stay in a `Data` folder beside the app. It updates itself by downloading the new portable build, swapping its folder safely and telling you when the new version starts. Autostart is off by default for a portable copy and is kept separate from an installed copy.
- **Theme gallery** (تم‌ها): browse 72 themes with a live preview of the real calendar, filter by light, dark or favorites, and star the ones you like. Applying a theme keeps the gallery open so you can keep looking. «هماهنگ با سیستم» follows Windows' light/dark setting as you switch it.
- **In-app help** (راهنما or F1): a searchable manual that covers the app's features and keyboard shortcuts. The current app version is shown at the bottom of the help window.
- **Full keyboard use**: you can now use most of the app without a mouse. Tab visits every control in a sensible order, arrow keys move between related fields and buttons, and focus outlines appear only while you are using the keyboard. The calendar's day grid can be walked with the arrow keys, Home/End, PageUp/PageDown and Ctrl+Home. Shortcuts include Ctrl+G (go to date), N or Ctrl+N (new event on the selected day), Ctrl+C (open the copy-date menu), Ctrl+D (distance from today), Ctrl+PageUp/PageDown (change year), Delete (remove an event), Ctrl+F and Ctrl+N in the event manager, and F1 for help. Tab and Enter work naturally inside dialogs, popups and the reminder card.
- **Distance from Today** (فاصله تا امروز): right-click a day to see how far it is from today, with a year/month/day breakdown; the separate distance window (فاصله دو تاریخ) compares any two dates in either the Jalali or Gregorian calendar, shows the total days plus a months/weeks breakdown, and lets you copy any line or all of them at once. The date converter's elapsed-time line can be copied with a click too.
- **Copy Date** (کپی تاریخ): copy a day's date from the day menu in six formats — short or long, Jalali, Gregorian or both.
- **Always on top** (تقویم همیشه در بالا): the calendar can now stay pinned above other windows or behave like a normal flyout that closes when you click elsewhere. The default is unchanged (pinned).
- **Holiday viewer** (مشاهده تعطیلات): browse the year's holidays grouped by month, change the year from the header, see how many days are left on each upcoming holiday, and open straight on the next upcoming holiday instead of an empty year.
- **Updates show what changed**: the app checks for updates daily (you can turn that off) or on demand with «بررسی بروزرسانی». The update offer lists the release notes and shows how large the download is, and downloads show progress you can cancel. A failed download can be retried, and a dropped download picks up where it stopped instead of starting over. Downloads are checked before they are offered, and parts of a finished update are cleaned up afterwards.
- **Update notices after installing**: the next launch after a completed update tells you which version you are now on, whether you updated through the app or installed the new setup by hand.
- **Saved event drafts**: if the calendar closes while you are writing an event (for example because you clicked the tray icon), the editor puts your unfinished text back the next time you open the add-event window for that day.
- **Reminder sound toggle**: a row in the tray menu lets you turn reminder sounds on or off without changing Windows' own sound settings.
- **Autostart is now honest**: the autostart setting checks what Windows actually has registered instead of trusting its own stored value, and each type of copy (installed or portable) manages its own startup entry.

### Changed

- The date converter got a simpler layout: pick Jalali or Gregorian with the switch at the top, see both results side by side, and click a date to copy it. Invalid years get a clear red border and message, and the Convert button waits until the date is valid.
- The event editor was reworked for clarity: numbered months in the date picker, reminder presets as chips with a custom days stepper, a two-cell clock with quick time buttons, and a summary line that spells out exactly when the reminder will fire. The event manager shows a reminder badge and a countdown to each event.
- All messages, confirmations, progress windows and update prompts now use the app's own theme and can be dragged by any empty area. Deleting events and «فاصله تا امروز» happen inside the calendar instead of in separate windows.
- Copying a date now always gives the same confirmation («✓ کپی شد»), whether you copy from the day menu, the converter or the distance window. The day grid also marks days with several events (one small dot per extra event) and gives a holiday that falls on a Friday or an event day its own dot.
- The calendar opens on the month you were last browsing, the tray menu groups tools, settings, help and exit more clearly, and minimized tool windows restore instead of staying hidden.
- Tool windows and dialogs open on the monitor with the tray icon, remember their size on smaller screens and high display scaling, and dropdown lists open downward while there is room and stay off the taskbar.
- The app updates its theme immediately when Windows switches between light and dark, including the tray icon, open menus and reminders that are already showing. The 72 gallery themes are ordered by popularity and wrap long names neatly.
- Settings, events and holidays are now stored in plain files under `%LOCALAPPDATA%\ShamsiTray`, with older settings and events moved over automatically on first launch. On a portable copy they live in its `Data` folder instead. A log file in `%LOCALAPPDATA%\ShamsiTray\logs` helps diagnose problems.
- Holiday data updates separately from app releases and is refreshed automatically, so fixed holiday dates no longer need a whole app release.
- The Setup now wears the app's logo, while the uninstaller keeps the standard Windows icon. Upgrading over a running copy closes it cleanly first.
- The app's internals were modernized (a newer supported UI framework and the free Font Awesome 7 icon set) and it now supports Windows 10 version 1809 and newer.

### Fixed

- Corrupt or badly formatted settings, events or holiday files no longer crash the app or wipe your data. A damaged settings file is set aside instead of being overwritten, and a bad holiday entry only skips that entry instead of clearing the whole year.
- Impossible dates (such as 31 Mehr) are ignored, and holiday descriptions using Arabic or different digit styles now display consistently in Persian digits.
- Launching the app twice at the same time no longer causes settings conflicts; the second launch simply leaves the first copy running.
- The calendar opens on the correct monitor, copes with disconnects and remote desktop sessions, and dialogs centered over it can no longer end up partly off-screen. Tool windows no longer hide partly behind the taskbar when dragged down.
- Left-clicking the tray icon behaves consistently while the event editor or calendar popup is open, including when the icon is inside the hidden-icons overflow menu. Stale hover highlights, open menus and tooltips no longer linger after a menu closes.
- A burst of system clock changes or waking from sleep causes one calm refresh instead of repeated flicker and keeps reminders firing at the right time. The remaining time to midnight and the date-change refresh also stay accurate across daylight-saving changes.
- Dragging frameless windows keeps working when the pointer leaves the window, and the tutorial no longer glitches or leaks resources when closed with Alt+F4.
- The date converter's field quirks are fixed: choosing a month or day no longer jumps the caret back to the year, the dropdown opens in the right direction, and copied results stay selectable. «برو به تاریخ» no longer opens behind an open menu, year navigation stops at year 1200, and the day/month fields give clear errors.
- Editing an event keeps its original date and repeat anchor, importing an event file replaces only events that actually conflict instead of whole dates, and a repeated event is marked in the day's tooltip. Long or multi-line event text no longer stretches menus or rows out of shape.
- Reminder fixes: a reminder set for one minute ago is clearly flagged as late and cannot be saved by accident; a reminder that changes after its time has passed does not suddenly fire; snoozed reminders return at the chosen time with no false «گذشته» tag; daily reminders only count as done after every day is acknowledged; and the reminder card scrolls when many are due, stays inside the screen, and never covers an open menu or the Windows tray panels.
- Download and update fixes: the progress bar looks right from the first byte and shows the percentage inside it; release notes scroll inside their box with their frame and Persian text kept in order; a failed download offers a retry; updates no longer leave large files in your personal folders; an installed update's setup file is removed after it has done its job.
- Portable update fixes: updates refuse to run from a copy still inside the ZIP's temporary folder, leave no half-extracted folder behind when something fails, recover if a previous update was interrupted (for example by shutting down mid-update), and avoid deleting a folder another program still has open.
- Installer and uninstaller fixes: silent uninstall no longer crashes, uninstalling never touches files it did not install, and upgrading or uninstalling only closes the ShamsiTray copy in the selected install folder.
- «فاصله تا امروز» and the converter agree on date distances, dates around month ends and leap years break down correctly, and all numbers in menus, tooltips and notices use Persian digits consistently.
- The tray icon's day number is easier to read on two-digit days and wide dates no longer get clipped or stretched.

## [1.3.1] - 2026-05-20

### Changed
- Added pre-warming to make the calendar window load faster on the first click after startup

### Fixed
- Fixed the holiday dates issue for 1405

Note: If you prefer not to update the entire app for the fixed holidays, you can simply replace the `holidays.json` file in your installation folder with the latest version available [here](https://github.com/ShamsiTray/ShamsiTray/blob/main/assets/data/holidays.json).

## [1.3] - 2026-01-30

### Changed
- Migrated the application from PyQt5 to PyQt6
- Improved overall calendar visuals
- Improved user event visuals
- Enhanced dropdown behavior
- Refined calendar layout spacing and reduced excess empty space in the Date Converter using a grid layout
- Added an error message to Go To Date
- Blocked calendar interactions while overlays (Go To Date, User Event) are open
- Made Date Converter results copyable with a click

### Fixed
- Fixed Go To Date dropdown opening in the wrong direction
- Fixed a visual glitch caused by repeatedly right-clicking calendar dates
- Fixed Date Converter behavior where selecting method/month/day would re-select the year field
- Fixed an error in the Tutorial window and corrected its size
- Fixed sharp corners on calendar tooltips

## [1.2] - 2025-12-12

Previous builds of this app were never released on GitHub or public for that matter. This is the first and probably the last version that will be released. The changes from v1.1 to v1.2 were so substantial that the app transformed from a 3-script project into what you see now.

I hope you enjoy the app and that it proves useful!

[Unreleased]: https://github.com/ShamsiTray/ShamsiTray/compare/v1.3.1...HEAD
[1.3.1]: https://github.com/ShamsiTray/ShamsiTray/compare/v1.3...v1.3.1
[1.3]: https://github.com/ShamsiTray/ShamsiTray/compare/v1.2...v1.3
[1.2]: https://github.com/ShamsiTray/ShamsiTray/releases/tag/v1.2
