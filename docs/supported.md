# Supported Discord installs

Applies from 0.5.4 (not released yet). Measured on 28 December 2026 with Discord's official installers on a clean
Windows machine.

| Discord | Supported | Notes |
| --- | --- | --- |
| Official installer from discord.com, Windows | Yes | Installs per user into `%LOCALAPPDATA%\Discord`; no folder choice was found |
| Same, moved or installed in another local folder | Yes | Found through the running app, the uninstall entry, the `discord://` link or the Start menu shortcut |
| winget and Microsoft Store, Windows | Yes | Both run the same official installer |
| `Discord.app` in Applications (system or user), macOS | Yes | |
| Same in another folder, macOS | Yes | Found through macOS itself; only as `Discord.app`, and not on another volume, a disk image or in the Trash |
| Discord PTB and Discord Canary | No, on purpose | Test editions with their own folders and start-at-login entries; D-Tunnel leaves them alone |
| Discord on a network drive | Not tested | A network path (`\\server\share`) is refused on purpose |
| Modified or repackaged clients | No, on purpose | Only files signed by Discord Inc. are started |
| Discord in a browser | Partly | *Tünelli tarayıcı aç* in the tray menu; Safari is not supported |

A Discord that cannot be verified is never started by D-Tunnel.

## Türkçe

- **Desteklenen:** discord.com, winget ya da Microsoft Store'dan kurulan normal Discord; başka bir yerel klasörde
  olsa da bulunur.
- **Bilerek desteklenmeyen:** Discord PTB ve Canary (deneme sürümleri), ağ yolundaki (`\\sunucu\paylaşım`) Discord,
  değiştirilmiş istemciler.
- **Denenmedi:** harf verilmiş ağ sürücüsündeki Discord.
