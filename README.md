# D-Tunnel

**Discord, on networks that block it.** A small tray app for Windows and macOS that opens the official Discord
desktop client through a local anti-censorship tunnel. Only Discord goes through the tunnel; the rest of your
computer is untouched. There is no server, no account and no telemetry (error reports are
optional and described [below](#error-reports-and-privacy)).

[Türkçe](#türkçe) · [Download](../../releases/latest) · [Verify a download](#verify-a-download) ·
[Security](SECURITY.md) · [License: MIT](LICENSE)

> D-Tunnel is an independent community project. It is not affiliated with, endorsed by or sponsored by
> Discord Inc. "Discord" is a trademark of Discord Inc.

## Features

- **One click:** opens Discord through the tunnel from its own icon (desktop, Start menu, Applications).
- **Only Discord:** voice, video, screen share and Discord's own updater go through the tunnel; nothing else.
- **Self-repairing:** a crashed tunnel helper restarts in a second; a blocked method is swapped for a working one.
- **Never surprises you:** if Discord was opened without the tunnel, it asks once. It never closes Discord on its own.
- **In-app updates:** a notice when a new version is out, release notes in the *What's new* page, one click to
  install. Every update is checked against the project's seal before it runs.
- **Problem report:** one menu item writes a zip with redacted logs (no names, tokens, emails or chats).

## How it works

1. A bundled [ByeDPI](https://github.com/hufrea/byedpi) helper (`ciadpi`) runs on localhost; D-Tunnel finds a
   method that works on your network.
2. A small local bridge (SOCKS5 + HTTP CONNECT) sits in front of it, so the helper can be restarted or swapped
   without Discord noticing. It only accepts connections from Discord and only to Discord's own servers.
3. The official, signature-checked Discord client is started with a proxy setting pointing at the bridge.

## Install

| Windows 10/11 | macOS (Apple Silicon and Intel) |
| --- | --- |
| Download `DTunnel-Setup-<version>.exe` and run it. Windows SmartScreen may warn because the app is not code-signed: *More info → Run anyway*. | Download `DTunnel-Mac-<version>.dmg`, open it and drag **D-Tunnel** to Applications. The first time, right-click the app and choose *Open*. |

The official Discord app must be installed first. Afterwards always start Discord from the **D-Tunnel** icon.

## Verify a download

Each release lists the SHA-256 of every file. On Windows: `certutil -hashfile DTunnel-Setup-<version>.exe SHA256`,
on macOS: `shasum -a 256 DTunnel-Mac-<version>.dmg`. The app itself verifies updates automatically: the release
description `guncelleme.json` is sealed with the maintainer's Ed25519 key (public half in
[`src/update_key.py`](src/update_key.py)); an update whose seal or checksum does not match is never installed,
and an older version is never offered.

## Build from source

Python 3.13. Tests run on both platforms:

```sh
python -m venv .venv
.venv/Scripts/pip install -r requirements-build.txt pystray==0.19.5 pillow==13.0.0   # macOS: .venv/bin, plus pyobjc
DT_HEADLESS=1 PYTHONPATH=src .venv/Scripts/python -m unittest discover -s tests
.venv/Scripts/pyinstaller --noconfirm DTunnel-Setup.spec           # Windows
pyinstaller --noconfirm DTunnel-mac.spec                            # macOS, needs vendor/byedpi/ciadpi (universal2)
```

## Error reports and privacy

Reports exist only in builds that ship with a report address (a Sentry project in the EU region, Frankfurt);
without it nothing is ever sent. Sending is always your choice: *Send problem report* in the tray menu asks
first, and the *Send report on error* switch (off until you say yes) controls automatic reports.

- **Sent:** app version, operating system name (Windows/macOS), the error type and message, the code location
  (file name, function, line number). A manual report also attaches the same small zip that is saved on your
  desktop (it holds the redacted tunnel event log).
- **Seen by the report service:** Sentry does not store your IP address for this project, but it derives an
  approximate location (city and country) from the connection and shows it with the report.
- **Never sent:** passwords, tokens, account data, Discord messages, your user name or computer name, full
  file paths, environment variables or local variable values. User names, e-mail addresses, ids and query
  strings are removed before anything leaves the computer.
- **Limits:** the same error is reported at most once a day, at most 5 automatic reports per run, manual
  reports at most one per 2 minutes. Reports go straight to Sentry over HTTPS, not through the tunnel.
- **Turn off:** untick *Send report on error* in the tray menu (or answer "No" when asked once).

## Türkçe

D-Tunnel, resmî Discord uygulamasını bilgisayardaki yerel bir tünelden açan küçük bir programdır; Discord'un
engellendiği ağlarda çalışmasını sağlar. Yalnız Discord tünelden geçer, bilgisayarın geri kalanına dokunmaz.
Hesap istemez; siz izin vermedikçe hiçbir veri göndermez.

- **Kurulum:** Windows'ta `DTunnel-Setup` dosyasını çalıştırın; Mac'te DMG'yi açıp D-Tunnel'ı Uygulamalar'a
  sürükleyin. Önce resmî Discord kurulu olmalı.
- **Kullanım:** Discord'u her zaman **D-Tunnel** simgesinden açın. Saatin yanındaki (Mac'te menü çubuğundaki)
  simgede yeşil nokta bağlı demektir.
- **Güncellemeler:** Yeni sürüm çıkınca bildirim gelir; *Güncellemeler → Güncellemeyi kur* ile kurulur.
  *Neler yeni* sayfası her sürümde neyin eklendiğini ve düzeldiğini gösterir.
- **Sorun olursa:** Simge menüsünden *Sorun raporu gönder* deyin; rapor geliştiriciye gider, bir kopyası masaüstüne de kaydedilir.
- **Hata raporları:** Yalnız siz izin verirseniz gider (*Sorun raporu gönder*, *Hata olunca rapor gönder*). İçinde şifre, hesap bilgisi, mesaj ya da kullanıcı adı yoktur; yalnız sürüm, işletim sistemi, hatanın yeri ve kısa açıklaması vardır. Avrupa'daki (AB) sunucuya gider; IP adresi saklanmaz ama yaklaşık konum (şehir) görünür. Menüden istediğiniz zaman kapatabilirsiniz.

## Credits

- [ByeDPI](https://github.com/hufrea/byedpi) by hufrea, MIT License (`vendor/byedpi/LICENSE.txt`).
- Python packages: pystray, Pillow, certifi, PyObjC (macOS), PyInstaller.

## License

MIT — see [LICENSE](LICENSE).
