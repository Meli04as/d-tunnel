# Contributing

Thanks for helping. D-Tunnel is a small project with a narrow goal: make the official Discord desktop app
usable on networks that block it, while touching nothing else on the user's computer.

## Reporting a bug

- Use the in-app *Sorun raporu gönder* (problem report), or open an issue with the **Sorun bildir** form.
- Include the D-Tunnel version, your operating system and what you expected to happen.
- Do not paste logs that contain user names, e-mail addresses, tokens or chat content.
- Security problems: see [SECURITY.md](SECURITY.md); please do not open a public issue.

## Pull requests

1. Keep changes small and focused; explain the user-visible effect in the description.
2. Run the tests on your platform:
   ```sh
   DT_HEADLESS=1 PYTHONPATH=src python -m unittest discover -s tests
   ```
3. New behaviour needs a test. Use synthetic data only (no real user names, paths or accounts).
4. User-facing text is Turkish, short and plain; code, comments and commit messages are English.

## Ground rules for the code

- Only Discord's traffic may go through the tunnel; system network settings (DNS, proxy, VPN, firewall) are
  never changed.
- Nothing personal leaves the computer. Anything sent in a report goes through `report.scrub()`.
- Never delete user data: move it, and roll back on failure.
- Releases are built and sealed by the maintainer; pull requests never change `src/update_key.py`.
