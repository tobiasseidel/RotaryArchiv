"""Gemeinsame Vorbereitung fuer die Tests.

Setzt einen gueltigen Session-Schluessel: ab DEBUG=False (Produktiv-
Modus) lehnt die Anmeldung den im Repository dokumentierten Standardwert
ab -- ohne diesen Wert wuerden alle Login-Tests mit 503 scheitern, wenn
die Suite mit DEBUG=False laeuft (so laeuft sie in der Entwicklung).

Und ein Scan-Verzeichnis: der ``/scans``-Mount in ``main.py`` wird nur
angelegt, wenn der Pfad existiert -- der Docker-Default ``/app/scans``
gibt es auf dem Entwicklungsrechner nicht, waere der Mount also gar da,
waeren die Schutz-Tests ``404`` statt ``401``. Der Wert wird bewusst
erzwungen (nicht ``setdefault``), damit die Suite nie in ein echtes
Scan-Verzeichnis schreibt.
"""

import atexit
import os
from pathlib import Path
import shutil
import tempfile

os.environ.setdefault(
    "AUTH_SECRET_KEY",
    "test-session-secret-0123456789abcdef0123456789abcdef",
)

_SCANS_DIR = Path(tempfile.mkdtemp(prefix="rotary_test_scans_"))
os.environ["SCANS_PATH"] = str(_SCANS_DIR)
atexit.register(shutil.rmtree, _SCANS_DIR, ignore_errors=True)
