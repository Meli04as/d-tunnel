# Changelog

All notable changes. The app shows the same notes in Turkish on its *Neler yeni* page
([`src/surum_notlari.json`](src/surum_notlari.json)). Versions follow [Semantic Versioning](https://semver.org/).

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
