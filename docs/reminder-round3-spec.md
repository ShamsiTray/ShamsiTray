# Reminder round 3 — spec

## Bugs

**R1. Minimizing the manager closes its editor.** `EventManagerWindow.hideEvent` tears down the editor, the scrim and `_editing_key` on every hide, and Qt calls it on minimize. Skip the teardown when the window is minimized (`self.isMinimized()`); a close (✕) and a real hide still tear down. After restore, the editor and scrim must be exactly as left, with draft text intact. Test with a real minimize/restore.

**R2. Stale expired/spent verdicts after midnight.** The manager decides expired/spent when `refresh_list` builds rows, and `showEvent` skips the rebuild while `_built_from` and `_built_acked` match. Add the build date to that freshness snapshot (e.g. `_built_today`), so a date change forces a rebuild on the next show. Also have `_on_midnight_timer_triggered` ask a visible manager to refresh. Test: build on day N, fake day N+1, a row for day N is expired and its chip grey without any store change.

**R3. Clock cells clip their digits.** In the compact sub-page and the manager, the segmented clock cells cut off the first digit (e.g. `۸` instead of `۰۸`). Size each cell at runtime from `QFontMetrics.horizontalAdvance` of the widest two-digit string in the app's font plus padding and border, and keep the field's height equal to the chips. Verify with the real bundled font at 100%, 125% and a large font scale; the test must fail for the old width.

**R4. Editor overlay larger than the manager window.** Reproduce first: in a real window, open the manager editor in its tallest state (reminder on, custom lead row open, daily row visible) and compare `editor.geometry()` to the window rect and to the editor's `minimumSizeHint`. Report the numbers. Fix so the overlay never leaves the window with a margin on every side: the text box gives up height (stretch priority) before the editor grows, and the editor's minimum height must fit inside the window. Add a test for the tallest state.

**R5. Checked reminder greyed on a past date.** Reproduce first, in the compact editor and the manager: tick the reminder on a future date, change to a past date. The code says the box stays enabled when checked, so report exactly which control looks grey (checkbox, pill, sub-page controls, summary). Then: keep the checkbox checked and enabled, never auto-uncheck, show a warning line in the warning color «تاریخ گذشته است؛ یادآوری فعال نمی‌شود.»، and keep whatever is shown consistent across both editors. Decide and state in the commit message what Save stores for a past one-time date (my preference: the reminder is kept as chosen; the engine already never fires it).

## UI

**R6. Reminder card divider.** The line between the clock button and the rest of the card (the snooze menu separator) is too short and looks unlike the app's other separators. Reuse the same painted separator the app's menus use: full menu width, same inset, same color and thickness.

**R7. Pill tooltip, no repeated date.**
- Same-day plain: «۲۸ آبان، ساعت ۰۵:۰۵ (همان روز رویداد). برای تغییر کلیک کنید.»
- Plain with lead: «۸ دی، ساعت ۱۹:۵۰ (۲ روز قبل از رویداد). برای تغییر کلیک کنید.»
- Daily: keep the current wording, but never state the same date twice.
Keep returning None (caption fallback) when the reminder wouldn't fire.

**R8. Compact sub-page height follows state.** When «همان روز» is chosen the daily row is hidden and leaves a large empty gap. Make the sub-page's height follow its content, top edge fixed, like the main page does; no disabled placeholder checkbox. Use one shared gap value between all rows on both pages and the manager (check the gap above and below the «یادآوری:» row against it).

**R9. FontAwesome − and +.** Use the app's FontAwesome glyphs (minus / plus) for the stepper buttons instead of text characters, in the font the app already ships. Same size, centering and hover as now.

**R10. Custom lead redesign (compact sub-page AND manager).**
- The chip row is always visible. Picking «…» turns that chip into the selected value chip (e.g. «۱۵ روز») and shows a stepper row below it; picking any preset chip returns to a preset and hides the stepper. Remove the «پیشنهادها» button entirely.
- The stepper row: `−  [number box]  روز قبل  +` with «روز قبل» as a label outside the box. The box holds only digits (max 2), accepts Persian, Arabic-Indic and Latin digits, selects all on focus, ↑/↓ ±1, PageUp/PageDown ±7, wheel ±1, hold-to-repeat on −/+ as now.
- Clamp live while typing (typing 45 shows 30 at once, never an out-of-range state), commit on Enter or focus-out.
- Limit message: a stable line under the stepper, in the warning color with a subtle warning border on the box, shown immediately when a typed or stepped value hits the limit and kept until the value is valid again (not a timed flash). Reserve its height so nothing jumps. When the limit is below 30 because the event is soon, say so: «تا رویداد فقط N روز مانده است.»; otherwise «حداکثر ۳۰ روز قبل ممکن است.»
- Both editors use the same shared widget; the card/overlay heights follow the state.

**R11. Snooze feedback.** After choosing a snooze kind, show a short confirmation line on the card for about 3 seconds: «تا ۱۴:۳۰ به تعویق افتاد» (the real resurface time; for «فردا» include the day) with a «بازگردانی» link that removes the snooze and brings the row back. If it was the last row, keep the card visible for the confirmation, then close it. The line must be in the app font, RTL, correct digit placement. Tests: confirmation text per kind, undo restores the row and clears the stored entries, the card closes after the delay.

**R12. Snooze vs edits (pin, no behavior change).** Add wiring tests: (a) editing a snoozed reminder's time drops the old snooze and the new time governs; (b) editing its date does the same; (c) a new time already past today is born-acknowledged. Report if any of these behaves differently from what I described.

**R13. Day counter on manager rows.** After the date on each row, add a short muted countdown: «امروز», «فردا», «N روز دیگر», «N روز پیش» for past one-time events; for recurring events count to the next occurrence. Reuse the reminder card's countdown helper and wording. It must not crowd the reminder chip at 125% DPI (elide the counter first).

## Rules
- Update README/AGENTS.md for changed invariants (the manager's freshness snapshot, hide/minimize behavior, snooze confirmation).
- Tests for every item; behavior changed on purpose gets its tests inverted, not deleted.
