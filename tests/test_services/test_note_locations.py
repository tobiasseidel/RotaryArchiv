"""Tests für note_locations - Ortsauflösung ohne N+1.

Der Zweck der Funktion ist nicht, schnell zu sein, sondern die Zahl der
Abfragen konstant zu halten. Deshalb wird die Abfragezahl gemessen und nicht
die Laufzeit: Laufzeiten schwanken, Abfragen sind entscheidbar.
"""

from sqlalchemy import event

from src.rotary_archiv.core.models import (
    BBox,
    Document,
    DocumentPage,
    DocumentStatus,
    OCRResult,
    OCRSource,
)
from src.rotary_archiv.services.note_locations import OHNE_ORT, note_orte

# ─── Helfer ─────────────────────────────────────────────────────────────────


def _make_doc(db, filename="protokoll.pdf"):
    doc = Document(
        filename=filename,
        file_path=f"/data/{filename}",
        file_type="application/pdf",
        status=DocumentStatus.UPLOADED,
        is_composite=0,
    )
    db.add(doc)
    db.commit()
    db.refresh(doc)
    return doc


def _make_page(db, doc, page_number=1):
    page = DocumentPage(
        document_id=doc.id,
        page_number=page_number,
        file_path=f"scans/{doc.id}/{page_number}.png",
        file_type="png",
        is_extracted=True,
    )
    db.add(page)
    db.commit()
    db.refresh(page)
    return page


def _make_ocr(db, doc, page):
    ocr = OCRResult(
        document_id=doc.id,
        document_page_id=page.id,
        source=OCRSource.OLLAMA_VISION,
        text="Klee Club Dresden",
    )
    db.add(ocr)
    db.commit()
    db.refresh(ocr)
    return ocr


def _make_note(db, ocr=None, page_id=None):
    note = BBox(
        ocr_result_id=ocr.id if ocr else None,
        page_id=page_id,
        box_type="note",
        note_text="Notiz",
    )
    db.add(note)
    db.commit()
    db.refresh(note)
    return note


def _zaehlen(session, funktion, *args):
    """Ruft `funktion` auf und liefert (Ergebnis, Anzahl Statements)."""
    bind = session.get_bind()
    zaehler = {"n": 0}

    def _hinzuzu(_conn, _cursor, _statement, *_args, **_kwargs):
        zaehler["n"] += 1

    event.listen(bind, "before_cursor_execute", _hinzuzu)
    try:
        ergebnis = funktion(session, *args)
    finally:
        event.remove(bind, "before_cursor_execute", _hinzuzu)
    return ergebnis, zaehler["n"]


# ─── Tests ──────────────────────────────────────────────────────────────────


class TestGrundfaelle:
    def test_leere_liste_ergibt_leere_mappe(self, db_session):
        assert note_orte(db_session, []) == {}

    def test_page_id_reicht_ohne_umweg(self, db_session):
        """page_id aus Schritt 1 trägt die Auflösung allein."""
        doc = _make_doc(db_session)
        page = _make_page(db_session, doc, page_number=7)
        note = _make_note(db_session, page_id=page.id)

        orte = note_orte(db_session, [note])

        assert orte[note.id].page_id == page.id
        assert orte[note.id].document_id == doc.id
        assert orte[note.id].page_number == 7

    def test_rueckfallebene_ohne_page_id(self, db_session):
        """Ohne page_id geht der alte Umweg über ocr_results noch immer."""
        doc = _make_doc(db_session)
        page = _make_page(db_session, doc, page_number=3)
        ocr = _make_ocr(db_session, doc, page)
        note = _make_note(db_session, ocr=ocr, page_id=None)

        orte = note_orte(db_session, [note])

        assert orte[note.id].page_id == page.id
        assert orte[note.id].document_id == doc.id
        assert orte[note.id].page_number == 3

    def test_note_ohne_jeden_seitenbezug(self, db_session):
        """Persönliche Notiz ohne OCR-Bezug: kein Ort, aber auch kein Fehler."""
        note = _make_note(db_session)

        orte = note_orte(db_session, [note])

        assert orte[note.id] == OHNE_ORT

    def test_unbekannte_page_id_faellt_auf_keinen_ort(self, db_session):
        """page_id verweist auf eine gelöschte Seite: nicht abstürzen."""
        note = _make_note(db_session, page_id=99999)

        orte = note_orte(db_session, [note])

        assert orte[note.id].page_id == 99999
        assert orte[note.id].document_id is None

    def test_jede_box_kommt_in_die_mappe(self, db_session):
        """Auch Boxen ohne Treffer stehen im Dict -- Aufrufer dürfen indizieren."""
        doc = _make_doc(db_session)
        page = _make_page(db_session, doc)
        mit_seite = _make_note(db_session, page_id=page.id)
        ohne_seite = _make_note(db_session)

        orte = note_orte(db_session, [mit_seite, ohne_seite])

        assert set(orte) == {mit_seite.id, ohne_seite.id}


class TestAbfragezahl:
    """Hier geht es um die Sache: konstante Zahl von Statements.

    Wichtig: die Boxen werden vor der Messung frisch aus der DB geladen.
    Nach einem commit() sind ORM-Objekte abgelaufen, und jeder Zugriff auf
    eine Spalte lädt einzeln nach -- das wäre eine N+1 in der Messtrecke,
    nicht in der Funktion. Die Aufrufer (Story-Endpunkte) holen die Notizen
    ohnehin frisch über die Relationship.
    """

    def test_eine_abfrage_fuer_beliebig_viele_notes(self, db_session):
        doc = _make_doc(db_session)
        page = _make_page(db_session, doc)
        for _ in range(25):
            _make_note(db_session, page_id=page.id)
        db_session.commit()
        notes = db_session.query(BBox).all()

        _, bei_einer = _zaehlen(db_session, note_orte, notes)
        _, bei_zwei = _zaehlen(db_session, note_orte, notes + notes)

        assert bei_einer == 1
        assert bei_zwei == 1

    def test_hoechstens_zwei_abfragen_mit_mischbestand(self, db_session):
        """page_id gesetzt und nicht gesetzt gemischt: zwei Wege, zwei Abfragen."""
        doc = _make_doc(db_session)
        page = _make_page(db_session, doc)
        ocr = _make_ocr(db_session, doc, page)
        for _ in range(10):
            _make_note(db_session, page_id=page.id)
        for _ in range(10):
            _make_note(db_session, ocr=ocr)
        db_session.commit()
        notes = db_session.query(BBox).all()

        _, anzahl = _zaehlen(db_session, note_orte, notes)

        assert anzahl == 2

    def test_leere_liste_fragt_nichts_ab(self, db_session):
        _, anzahl = _zaehlen(db_session, note_orte, [])
        assert anzahl == 0
