# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

<!--
The release workflow publishes the section whose heading names the tag's
version (`vX.Y.Z` -> `[X.Y.Z]`) as the release body (and with it the app's
update card), falling back to GitHub's generated notes when the tag has no
section here. Keep the heading shape:

    ## [X.Y.Z] - YYYY-MM-DD
-->

## [Unreleased]

## [1.4.0] - 2026-12-15

<!-- Write this release's notes here. -->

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

[Unreleased]: https://github.com/ShamsiTray/ShamsiTray/compare/v1.4.0...HEAD
[1.4.0]: https://github.com/ShamsiTray/ShamsiTray/compare/v1.3.1...v1.4.0
[1.3.1]: https://github.com/ShamsiTray/ShamsiTray/compare/v1.3...v1.3.1
[1.3]: https://github.com/ShamsiTray/ShamsiTray/compare/v1.2...v1.3
[1.2]: https://github.com/ShamsiTray/ShamsiTray/releases/tag/v1.2
