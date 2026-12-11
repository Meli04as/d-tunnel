# Privacy

D-Tunnel has no account, no server of its own and no telemetry. The only data that can ever leave your
computer is an error report, and only when you allow it.

## When a report is sent

- **You ask for it:** *Sorun raporu gönder* (Send problem report) in the tray menu. The app asks first.
- **Automatically, if you said yes once:** the *Hata olunca rapor gönder* (Send report on error) switch. It is
  off until you agree, and you can switch it off at any time.

## What a report contains

- App version and operating system (Windows or macOS).
- The error type, a short message and where in the code it happened.
- For a problem report: a small zip with the tunnel's event log. The same zip is also saved on your desktop,
  so you can see exactly what was sent.

## What is never sent

Passwords, tokens, account data, Discord messages, your user name or computer name, full file paths and IP
addresses. These are removed on your computer before anything is sent.

## Where it goes

Reports go over HTTPS to an error-tracking service ([Sentry](https://sentry.io)) in the EU region. The service
does not store your IP address, but it can show an approximate location (city) derived from the connection.
Reports go directly, not through the tunnel.

## Limits

The same error is reported at most once a day and at most 5 times per run; problem reports at most once every
two minutes.
