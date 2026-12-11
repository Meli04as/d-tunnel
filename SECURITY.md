# Security policy

## Supported versions

Only the latest release receives fixes. The app offers updates itself (*Güncellemeler* menu).

## Reporting a vulnerability

Please **do not open a public issue** for security problems. Use GitHub's private reporting instead:
**Security → Report a vulnerability** on this repository. Include the D-Tunnel version, your operating system,
what an attacker could do, and the steps to reproduce. You will get a first answer within a week.

Especially welcome: anything that could make the app run code that is not a sealed release, send traffic
other than Discord's through the tunnel, or leak personal data in the problem report.

## How releases are protected

- Every update is described in `guncelleme.json`, sealed with the maintainer's Ed25519 key. The public half is in
  `src/update_key.py`; the private half never leaves the maintainer's computer and is not stored on GitHub.
- The app installs an update only if the seal matches, the version is newer than the installed one, and the
  downloaded file's size and SHA-256 equal the sealed values.
- Releases are published as immutable GitHub releases: files cannot be changed after publication.
- Each release lists the SHA-256 of every file (`SHA256SUMS.txt`).

## Error reports

Optional error reports go to a Sentry project in the EU region. The client address (DSN) in
`src/report_config.py` can only submit events; it cannot read anything. What is sent and what is removed
before sending is described in the README (*Error reports and privacy*).
