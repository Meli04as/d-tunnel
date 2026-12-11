# Security policy

## Supported versions

Only the latest release receives fixes. The app offers new versions itself.

## Reporting a vulnerability

Please **do not open a public issue**. Use **Security → Report a vulnerability** on this repository to report
privately. Include the D-Tunnel version, your operating system and the steps to reproduce. You will get a first
answer within a week.

Especially welcome: anything that could make the app run code that is not an official release, send traffic
other than Discord's through the tunnel, or leak personal data in a report.

## How updates are protected

- Every release is signed. The app checks the signature, that the version is newer, and the file's size and
  checksum before it installs anything; an update that does not match is never installed.
- The signing key is not stored in this repository or on GitHub.
- Releases are immutable: their files cannot be changed after publication.
