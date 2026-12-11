<div align="center">

<img src="docs/images/logo.png" width="112" alt="D-Tunnel logo">

# D-Tunnel

**Discord, on networks that block it.**

A small tray app for Windows and macOS that opens the official Discord desktop app through a local
anti-censorship tunnel. Only Discord goes through it; the rest of your computer is untouched.

[![Latest release](https://img.shields.io/github/v/release/Meli04as/d-tunnel?label=release)](../../releases/latest)
[![Tests](https://github.com/Meli04as/d-tunnel/actions/workflows/test.yml/badge.svg)](../../actions/workflows/test.yml)
[![Platforms](https://img.shields.io/badge/platform-Windows%2010%2F11%20%7C%20macOS-blue)](#install)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

<a href="https://github.com/Meli04as/d-tunnel/releases/download/v0.5.2/DTunnel-Setup-0.5.2.exe"><img src="https://img.shields.io/badge/Download-Windows-5865F2?style=for-the-badge&logo=windows&logoColor=white" alt="Download for Windows"></a>
<a href="https://github.com/Meli04as/d-tunnel/releases/download/v0.5.2/DTunnel-Mac-0.5.2.dmg"><img src="https://img.shields.io/badge/Download-macOS-5865F2?style=for-the-badge&logo=apple&logoColor=white" alt="Download for macOS"></a>

<a href="docs/guides/D-Tunnel-Windows-Rehber.pdf"><img src="https://img.shields.io/badge/Guide-Windows%20(PDF)-30363d?style=for-the-badge" alt="Windows guide (PDF)"></a>
<a href="docs/guides/D-Tunnel-Mac-Rehber.pdf"><img src="https://img.shields.io/badge/Guide-macOS%20(PDF)-30363d?style=for-the-badge" alt="macOS guide (PDF)"></a>

Version 0.5.2 · [All releases](../../releases) · [Türkçe](#türkçe) · [Privacy](docs/privacy.md) · [Security](SECURITY.md)

</div>

> D-Tunnel is an independent community project. It is not affiliated with, endorsed by or sponsored by
> Discord Inc. "Discord" is a trademark of Discord Inc.

## Features

- **One click** — opens Discord through the tunnel from its own icon.
- **Only Discord** — voice, video, screen share and Discord's own updater use the tunnel; nothing else does.
  DNS, proxy, VPN and firewall settings are never changed.
- **Self-repairing** — a stopped tunnel restarts by itself, and a blocked method is swapped for a working one.
- **Signed updates** — new versions install from the menu, and each one is checked before it runs.
- **Clean uninstall** — removes itself and gives Discord back its own autostart.

## Screenshots

<p align="center">
  <img src="docs/images/showcase.png" alt="D-Tunnel menu on Windows and macOS">
</p>

Everything is in the tray icon (menu bar on macOS): start or stop the tunnel, open a tunneled browser for
Discord's login checks, updates, problem reports and uninstall.

<p align="center">
  <a href="CHANGELOG.md"><img src="docs/images/whats-new.png" width="640" alt="What's new page"></a>
</p>

The *Neler yeni* (What's new) page lists what changed in each version; click it, or see
[CHANGELOG.md](CHANGELOG.md) and the [release notes](../../releases) for every detail. The interface is in Turkish.

## Install

| Windows 10/11 | macOS (Apple Silicon and Intel) |
| --- | --- |
| Run `DTunnel-Setup-<version>.exe`. If SmartScreen warns: *More info → Run anyway*. | Open `DTunnel-Mac-<version>.dmg` and drag **D-Tunnel** to Applications. The first time: right-click → *Open*. |

The official Discord app must be installed first. Afterwards, start Discord from the **D-Tunnel** icon.

**Uninstall:** *Kaldır…* in the tray (menu bar) menu. On Windows also *Settings → Apps → D-Tunnel*.

## How it works

1. A bundled [ByeDPI](https://github.com/hufrea/byedpi) helper runs on your own computer and finds a method that
   works on your network.
2. A small local bridge in front of it accepts connections only from Discord, and only to Discord's servers.
3. The official Discord app is started with a proxy setting that points at the bridge.

No traffic is sent to a third-party server: this is not a VPN.

## FAQ

**Why does Windows or macOS warn when I open it?**
The app is not signed with a paid developer certificate. Each release includes `SHA256SUMS.txt` if you want to
check that your download is the published file.

**Discord opened without the tunnel.**
Discord sometimes restarts itself after its own update. D-Tunnel notices and asks once whether to reopen it.

**Something is wrong.**
Choose *Sorun raporu gönder* in the tray menu, or [open an issue](../../issues/new/choose).

## Privacy

No account and no telemetry. Error reports are sent only if you allow them, contain no personal data, and can
be turned off from the menu at any time. See [docs/privacy.md](docs/privacy.md).

## Türkçe

D-Tunnel, resmî Discord uygulamasını bilgisayarınızdaki yerel bir tünelden açar; Discord'un engellendiği
ağlarda çalışmasını sağlar. Yalnız Discord tünelden geçer, bilgisayarın geri kalanına dokunmaz. Hesap istemez;
siz izin vermedikçe hiçbir veri göndermez.

- **Resimli rehber:** [Windows (PDF)](docs/guides/D-Tunnel-Windows-Rehber.pdf) · [Mac (PDF)](docs/guides/D-Tunnel-Mac-Rehber.pdf)
- **Kurulum:** Windows'ta `DTunnel-Setup` dosyasını çalıştırın; Mac'te DMG'yi açıp D-Tunnel'ı Uygulamalar'a
  sürükleyin. Önce resmî Discord kurulu olmalı.
- **Kullanım:** Discord'u her zaman **D-Tunnel** simgesinden açın. Saatin yanındaki (Mac'te menü çubuğundaki)
  simgede yeşil nokta bağlı demektir.
- **Güncellemeler:** Yeni sürüm çıkınca haber verir; *Güncellemeler → Güncellemeyi kur* ile kurulur.
- **Sorun olursa:** Simge menüsünden *Sorun raporu gönder* deyin.

## Contributing

Bug fixes are welcome; see [CONTRIBUTING.md](CONTRIBUTING.md). Version history: [CHANGELOG.md](CHANGELOG.md).

## Credits

[ByeDPI](https://github.com/hufrea/byedpi) by hufrea (MIT) · pystray · Pillow · certifi · PyObjC · PyInstaller

## License

[MIT](LICENSE)
