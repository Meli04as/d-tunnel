# Contributing

D-Tunnel has a narrow goal: make the official Discord desktop app usable on networks that block it, while
touching nothing else on the user's computer. Contributions that serve that goal are welcome; the most useful
ones are bug reports and bug fixes.

## Reporting a bug

- Use *Sorun raporu gönder* in the app, or open an issue with the **Sorun bildir** form.
- Include the D-Tunnel version, your operating system and what you expected to happen.
- Do not paste logs that contain user names, e-mail addresses, tokens or chat content.
- Security problems: see [SECURITY.md](SECURITY.md).

## Pull requests

1. Open an issue first for anything larger than a small fix.
2. Keep the change small and focused; describe the user-visible effect.
3. Add a test for new behaviour, using made-up data only.
4. Make sure the tests pass (they also run automatically on Windows and macOS):

   ```sh
   python -m venv .venv
   .venv/Scripts/pip install -r requirements-build.txt pystray==0.19.5 pillow==13.0.0   # macOS: .venv/bin, plus pyobjc
   DT_HEADLESS=1 PYTHONPATH=src .venv/Scripts/python -m unittest discover -s tests
   ```

User-facing text is Turkish, short and plain. Code, comments and commit messages are English.

## Building

Python 3.13 and PyInstaller:

```sh
.venv/Scripts/pyinstaller --noconfirm DTunnel-Setup.spec   # Windows
pyinstaller --noconfirm DTunnel-mac.spec                    # macOS (needs a universal2 ByeDPI in vendor/byedpi/)
```

## Ground rules

- Only Discord's traffic may use the tunnel; system network settings are never changed.
- Nothing personal leaves the computer; everything in a report goes through `report.scrub()`.
- Never delete user data: move it, and roll back on failure.
- Pull requests do not change the update public key (`src/update_key.py`).
