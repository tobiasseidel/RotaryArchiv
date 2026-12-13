"""Gemeinsame Vorbereitung fuer die Tests.

Setzt einen gueltigen Session-Schluessel: ab DEBUG=False (Produktiv-
Modus) lehnt die Anmeldung den im Repository dokumentierten Standardwert
ab -- ohne diesen Wert wuerden alle Login-Tests mit 503 scheitern, wenn
die Suite mit DEBUG=False laeuft (so laeuft sie in der Entwicklung).
"""

import os

os.environ.setdefault(
    "AUTH_SECRET_KEY",
    "test-session-secret-0123456789abcdef0123456789abcdef",
)
