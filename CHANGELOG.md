# Changelog

All notable changes. The app shows the same notes in Turkish on its *Neler yeni* page
([`src/surum_notlari.json`](src/surum_notlari.json)). Versions follow [Semantic Versioning](https://semver.org/).

## 0.5.4 - not released yet

In the source code only; the latest download is 0.5.3.

### Fixed
- macOS: the tunnel helper (ByeDPI) no longer stays behind when the app is ended from outside ("Quit & Reopen"
  after a permission change, logout, Force Quit, a crash). A small guard ends it together with the app, and helpers
  left behind by older versions are stopped at the next start. Only the app's own helper is ever touched.
- Windows: the helper now sits in a job object that Windows closes together with the app.
- No more false "Discord without tunnel" alarm when Discord's starter or a second copy runs next to the tunnelled
  Discord. An uncertain reading no longer counts as "without tunnel", and a certain one must last about half a minute.
- The question about it is asked at most once per session. The status line in the menu keeps showing the state, and a
  click on the D-Tunnel icon brings the question back. A late "Yes" no longer restarts a Discord that is fine.
- The tunnel no longer closes after the computer wakes up because of one failed reading before or during sleep,
  or because Discord happened to be restarting on both sides of it.
- Windows: Discord's own start at login is recognised in its new form too (newer Discord installs start `Discord.exe`
  instead of `Update.exe`), so both no longer start together. Uninstalling or switching off gives the entry back
  unchanged. Only a program in Discord's own folder counts.
- Discord is found where it is really installed, not only in the usual folder, and only the officially signed one
  counts. If there is none, the app says so. The start-at-login entry is given back with its registry type.
- Windows: closing Discord ends only Discord's own processes, no longer also programs it merely opened (for example a
  browser started from a link).
- The event log now notes which kinds of Discord processes were seen (kind and switch names only, no personal data).
- The status text no longer says "tunnelled" after a connection repair while Discord runs without the tunnel.
- macOS uninstall says so when something could not be moved to the Trash, instead of reporting success,
  and removes only the installers the app downloaded, not other files in that folder.
- macOS uninstall also moves the kept old versions of the app to the Trash and removes its small leftover files and
  the empty folder.
- The tunnel recovers by itself: without a connection at start it waits and keeps trying (Discord stays open until the
  tunnel works), an unreadable Discord state no longer ends it, a long one-way transfer is no longer cut after
  5 minutes, and Discord may be away for up to 90 seconds while it updates itself right after its launch.

### Changed
- macOS: releases are signed with a fixed certificate. Full Disk Access (only used by *Hide from Dock*) can drop once
  more with this update; it is expected to stay from the next update on (not verified yet).

## [0.5.3] - 2026-12-13

### Fixed
- macOS: when *Hide from Dock* lacks Full Disk Access, the menu item now says "izin gerekli" and the app explains
  the real fix: remove the stale D-Tunnel entry from the Full Disk Access list and add it again (needed after each
  update, because the ad-hoc signature changes).
- macOS: no more pointless "reopen Discord?" question while the permission is missing.

## [0.5.2] - 2026-12-11

### Fixed
- The installer downloaded by an in-app update is removed once the new version is running
  (it used to stay in the app's `guncelleme` folder; about 29 MB on macOS).
- A clearer log line when the app is closed by the installer during an update.

## [0.5.1] - 2026-12-11

### Fixed
- An app started by the installer in unattended mode (`--yes`) stayed unattended and silently skipped sending
  problem reports; it now asks and sends like a normal start.

## [0.5.0] - 2026-12-11

First public release. The project is renamed from "Discord Tunnel" to **D-Tunnel**.

### Added
- In-app updates: a daily check (can be turned off), a notice when a new version is out, one-click install.
  Every update is signed (Ed25519) and checked (seal, version, size, SHA-256) before it runs.
- *What's new* page with the notes of every version.
- One-click problem report sent to the developer, and optional automatic error reports
  (asked once, at most once a day per error, personal data removed). See the README.
- Safe migration from 0.4.x: settings, shortcuts and autostart move to the new name; nothing is deleted and
  a failed move is rolled back.

### Fixed
- Old log lines in the problem report could contain the computer's user name; they are now redacted.

## [0.4.7] - 2026-12-10

### Added
- The tunnel helper restarts itself within seconds if it stops; a health check every five minutes swaps in
  another method if the current one breaks.
- The problem report includes Discord's own update errors (without personal data).

### Fixed
- macOS: the Full Disk Access question is asked once per version, not at every start.

## [0.4.6] - 2026-12-10

### Added
- Discord's new Windows launcher and Discord 2.0 are recognised.

### Fixed
- Discord is never closed in a loop any more; if it was opened without the tunnel, the app asks once.
- Discord's own updater also goes through the tunnel.
- A second click on the icon brings Discord to the front instead of showing an error.

[0.5.3]: https://github.com/Meli04as/d-tunnel/releases/tag/v0.5.3
[0.5.2]: https://github.com/Meli04as/d-tunnel/releases/tag/v0.5.2
[0.5.1]: https://github.com/Meli04as/d-tunnel/releases/tag/v0.5.1
[0.5.0]: https://github.com/Meli04as/d-tunnel/releases/tag/v0.5.0
