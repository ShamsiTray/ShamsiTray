<div dir="ltr" align=center>
    
[**فارسی**](README.fa.md)
</div>

<div align="center">
  <img src="https://raw.githubusercontent.com/ShamsiTray/ShamsiTray/main/assets/images/icons/logo.png" width="128" height="128" />
</div>

<h1 align="center">
	ShamsiTray
</h1>

<div align="center">
ShamsiTray is a lightweight Persian (Jalali/Shamsi) calendar app for Windows that displays the current day of the month in the system tray as an icon. It provides an intuitive calendar popup, a date conversion tool, holiday tracking, and the ability to add user events to dates.

### 
<a href="https://github.com/ShamsiTray/ShamsiTray/releases/latest">
  <img src="https://img.shields.io/badge/Download-Green?style=flat" width="150" />
</a>
<br>

[![Windows Only](https://custom-icon-badges.demolab.com/badge/Windows%20Only-0078D6?logo=windows11&logoColor=white)](#) [![Downloads](https://img.shields.io/github/downloads/ShamsiTray/ShamsiTray/total?style=flat&logo=github&label=Downloads&labelColor=27303D&color=0D1117)](#)

</div>

## 🖼️ Pictures
<img src="https://github.com/user-attachments/assets/16873e50-b1f1-4cae-8ccb-2407847159a8" width="320" />
<img src="https://github.com/user-attachments/assets/f7a33070-9abc-4ff7-88c8-b08f57b78770" width="500" />

## ✨ Features

- Shows the current Shamsi (Jalali) date in the system tray.
- Quick access to a small calendar popup.
- Displays detailed information in the tray icon tooltip, including day of the week, month and year, holidays, and user-added events.
- Includes a simple Shamsi(Jalali)–Gregorian date converter.
- Measures the distance between two arbitrary dates («فاصله دو تاریخ»), showing the total in days, a year/month/day breakdown when it says more, and which date is the first and which the second.
- Allows adding events with options for yearly/monthly recurrence, automatic deletion after the event date passes, and full edit/delete support.
- Provides an Event Manager window to search, filter, edit, delete, import and export all events at once.
- Provides a Holiday Viewer window to browse official holidays year by year.
- Checks for new app releases automatically (downloads and sha256-verifies the installer) and keeps the local holiday data up to date.
- Provides a “Go to Date” option.
- The tray icon date color turns red on holidays and Fridays.
- Shows holiday or event details when hovering over a highlighted date in the calendar popup (red for holidays, green/blue for events).
- Uses a local holidays.json file for holiday data (years 1400–1411 included). Users can freely modify or add holidays.
- Includes a “Today” button to instantly jump back to the current date in the calendar popup.
- Clicking a date in the calendar popup reveals its Gregorian equivalent, and the display format can be toggled between numeric (e.g., 12/24/2025) and long-form (e.g., Dec 24, 2025).
- Option to launch at Windows startup.
- Theme Gallery: preview the actual calendar in 70+ dark and light themes, and apply the one you like (plus favourite-themes bookmarks).

## 💡 Usage Tips

- Single-click the tray icon to open the calendar popup.
- Right-click the tray icon for quick actions: Date Converter, Date Distance, Theme Gallery, Launch at Windows startup and Exit.
- Hover the mouse on the tray icon for the details tooltip.
- Hover the mouse on the days with holiday/event in the calendar popup to see the details.
- Right-clicking on a Date in the calendar popup allows you to add/edit and remove events.
- Right-clicking on the year at the top of the calendar popup allows you to use the feature "Go To Date".
- Left-clicking on the results in the date converter window copies them.

## 💿 Portable flavor

Every release also ships a portable zip (`ShamsiTrayPortable-<version>.zip`) beside the installer. Unpack it anywhere — a USB stick works — and run `ShamsiTray.exe`. A portable copy keeps its settings, events and holiday data in a `Data` folder right beside the exe, so the whole folder travels together.

Portable copies update themselves too: the app downloads the new release zip and the bundled `ShamsiTrayUpdater.exe` verifies and swaps the folder in place; your data and settings ride along. The previous version stays next to it as `<folder>.old` for a manual rollback. The next update refuses while that backup exists, so move or remove `<folder>.old` after a successful update before checking for updates again.

To roll back after a completed update, close the app, move the live `<folder>` aside without deleting it, rename `<folder>.old` to `<folder>`, move `Data` from the folder you set aside into the restored folder, then start the app.

If an update is ever interrupted mid-swap (power loss, a USB stick pulled out), the folder can be left with `ShamsiTray.old` beside it and no `Data` folder. Starting the app repairs the usual case on its own — it moves your `Data` back out of `ShamsiTray.old` and tells you, and `ShamsiTray.old` stays there as the previous version until you inspect or delete it. In the worst layout, where the `ShamsiTray` folder itself is gone and only `ShamsiTray.old` remains, restore by hand: rename `ShamsiTray.old` back to `ShamsiTray` and start it. This recovery is for an interrupted update only; a completed update's `.old` holds no `Data`.

## 📝 Notes
The concept of this app was inspired by the software [LeoMoon JalaliTray](https://leomoon.com/downloads/desktop-apps/leomoon-jalalitray/), but I found it lacking in features, so I kept adding more until I ended up with **ShamsiTray**. The calendar popup UI was inspired by [Widgetify](https://widgetify.ir/).

The app keeps getting small improvements — recent releases added the Event Manager, the Holiday Viewer, and an automatic update checker.  
I initially planned to use an API to fetch holiday reasons, but due to the lack of a stable and dependable API, I opted for a local, file-based implementation instead (the bundled data now updates itself automatically).

Also this app was almost entirely vibe-coded.

## 🛠️ Contributing

Bug reports, small fixes and suggestions are welcome.  
Feel free to open an issue or submit a pull request.

## 📜 License

This work is under an [MIT license](LICENSE)