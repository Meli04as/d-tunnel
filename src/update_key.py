"""Public key that release signatures are checked against (Ed25519).

The signing key itself is never part of this repository.
None means: no seal yet, so the app never installs an update (it can still show release notes).
"""
PUBLIC_KEY_HEX = 'a9df5ab540d0e14ba69a6d1b182f07560f9b990eafca016c96e390497da70e38'
