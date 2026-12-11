"""Where error reports go. Empty = the feature is fully off: nothing is ever sent, the tray menu keeps
the old "Sorun raporu oluştur" (zip on the desktop) and the automatic-report switch is hidden.

A Sentry DSN is public by design (it can only submit events); the developer fills it in at release time,
e.g. 'https://<public key>@<org>.ingest.de.sentry.io/<project id>' (EU region). Never put a secret here.
"""
REPORT_DSN = 'https://7248c69038d7cc85e799d5f7053014e6@o4512582400081920.ingest.de.sentry.io/4512582432587856'
