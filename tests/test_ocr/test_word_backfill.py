"""Wort-Tabelle: Zerlegung und Backfill.

Der Backfill ist das Stueck, das auf der Produktions-Instanz einmal laeuft und
danach nie wieder -- deshalb wird hier vor allem eines geprueft: dass ein
zweiter Lauf und ein abgebrochener Lauf jeweils dasselbe Ergebnis liefern wie
ein durchgehender.
"""

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker

from src.rotary_archiv.core.database import Base
from src.rotary_archiv.core.models import BBox, Word
from src.rotary_archiv.ocr.word_backfill import (
    backfill,
    extract_word_rows,
    reset,
)


@pytest.fixture
def session_factory(tmp_path):
    """Temporaere Datenbank mit dem Modell-Schema; die Live-DB bleibt unberuehrt."""
    engine = create_engine(f"sqlite:///{tmp_path / 'words.db'}")
    Base.metadata.create_all(engine)
    yield sessionmaker(bind=engine)
    engine.dispose()


def _boxen(session_factory, *daten):
    """Boxen anlegen als Tupel (id, text, page_id)."""
    with session_factory() as session:
        for box_id, text, page_id in daten:
            session.add(BBox(id=box_id, box_type="ocr", text=text, page_id=page_id))
        session.commit()


def _woerter(session_factory):
    with session_factory() as session:
        return session.execute(
            select(
                Word.bbox_id, Word.page_id, Word.ord, Word.text, Word.normalized
            ).order_by(Word.bbox_id, Word.ord)
        ).all()


def _offen(session_factory) -> int:
    with session_factory() as session:
        return session.scalar(
            select(func.count())
            .select_from(BBox)
            .where(BBox.words_extracted_at.is_(None))
        )


@pytest.mark.unit
class TestZerlegung:
    def test_einfache_box(self):
        zeilen, verworfen = extract_word_rows(
            "Rotary Club Dresden", bbox_id=7, page_id=3
        )

        assert verworfen == 0
        assert [z["text"] for z in zeilen] == ["Rotary", "Club", "Dresden"]
        assert [z["normalized"] for z in zeilen] == ["rotary", "club", "dresden"]
        assert [z["ord"] for z in zeilen] == [0, 1, 2]
        assert {z["bbox_id"] for z in zeilen} == {7}
        assert {z["page_id"] for z in zeilen} == {3}

    def test_trennzeichen_sind_keine_verworfenen_tokens(self):
        """Satzzeichen ist Wortgrenze, kein Token -- deshalb 0 verworfen.

        Mit der frueheren Whitespace-Zerlegung war ``Rotary, --- Club`` ein
        Token ``Rotary,`` plus zwei Getrennte, und das Komma wurde als
        leeres Ergebnis verworfen. ``split_tokens`` liefert nur Buchstaben-
        und Ziffernfolgen -- es gibt nichts mehr zu verwerfen. Die Reihen-
        folge bleibt deshalb automatisch lueckenlos, was der Prueflauf als
        Lesereihenfolge der Box liest.
        """
        zeilen, verworfen = extract_word_rows("Rotary, --- Club", bbox_id=1, page_id=1)

        assert verworfen == 0
        assert [(z["ord"], z["text"]) for z in zeilen] == [(0, "Rotary"), (1, "Club")]

    def test_leerer_und_fehlender_text(self):
        assert extract_word_rows(None, bbox_id=1, page_id=None) == ([], 0)
        assert extract_word_rows("", bbox_id=1, page_id=None) == ([], 0)
        # Nur Satzzeichen ergibt keine Zeile -- und auch keinen verworfenen
        # Token, weil die Zerlegung dort gar nichts liefert.
        assert extract_word_rows("...", bbox_id=1, page_id=None) == ([], 0)

    def test_zeilenumbruch_ist_wortgrenze(self):
        zeilen, _ = extract_word_rows(
            "# Protokoll\nROTARY   CLUB \n DRESDEN", bbox_id=1, page_id=1
        )

        assert [z["text"] for z in zeilen] == ["Protokoll", "ROTARY", "CLUB", "DRESDEN"]

    def test_mitteldot_ist_wortgrenze(self):
        """`CLUB·DRESDEN` wird in zwei Zeilen zerlegt -- das trägt die Wortgruppe.

        Mit der frueheren Zerlegung stand ``clubdresden`` als **ein** Schluessel
        in der Tabelle, und eine Suche nach der Wortgruppe ``"club dresden"``
        verfehlte die Ueberschrift, weil dort kein zweites Wort stand. Jetzt
        liegen ``club`` und ``dresden`` mit ``ord`` und ``ord+1`` in derselben
        Box -- genau die Nachbarschaft, die ``seiten_mit_gruppe`` prueft.
        """
        zeilen, _ = extract_word_rows("CLUB·DRESDEN", bbox_id=1, page_id=1)

        assert [z["normalized"] for z in zeilen] == ["club", "dresden"]
        assert [z["ord"] for z in zeilen] == [0, 1]


@pytest.mark.unit
class TestBackfill:
    def test_boxen_werden_in_wortzeilen_ueberfuehrt(self, session_factory):
        _boxen(session_factory, (11, "Rotary Club", 5), (12, "Dresden", 6))

        zaehl = backfill(session_factory)

        assert zaehl["boxen"] == 2
        assert zaehl["woerter"] == 3
        assert zaehl["eindeutige_schluessel"] == 3
        assert [(r.bbox_id, r.text) for r in _woerter(session_factory)] == [
            (11, "Rotary"),
            (11, "Club"),
            (12, "Dresden"),
        ]
        assert all(
            r.page_id == (5 if r.bbox_id == 11 else 6)
            for r in _woerter(session_factory)
        )

    def test_boxen_ohne_inhalt_werden_abgehakt_statt_wiederholt(self, session_factory):
        """Leere Boxen und Boxen ohne verwertbaren Inhalt sind erledigt, sobald
        sie einmal bearbeitet wurden -- sonst wird der Lauf sie bei jedem
        Aufruf erneut pruefen.

        Die Box mit nur Satzzeichen liefert mit ``split_tokens`` keine
        Zeile und damit auch keinen verworfenen Token; sie wird trotzdem
        abgehakt, weil ``words_extracted_at`` gesetzt wird.
        """
        _boxen(session_factory, (1, None, 1), (2, "...", 1), (3, "Text", 1))

        zaehl = backfill(session_factory)

        assert zaehl["boxen"] == 3
        assert zaehl["leere_boxen"] == 1
        assert zaehl["verworfene_tokens"] == 0
        assert _offen(session_factory) == 0
        assert [r.bbox_id for r in _woerter(session_factory)] == [3]

    def test_zweiter_lauf_ist_noop(self, session_factory):
        _boxen(session_factory, (1, "Rotary Club", 1), (2, "Dresden", 1))
        backfill(session_factory)
        vorher = _woerter(session_factory)

        zaehl = backfill(session_factory)

        assert zaehl["boxen"] == 0
        assert zaehl["woerter"] == 0
        assert _woerter(session_factory) == vorher

    def test_abgebrochener_lauf_wird_weitergefuehrt(self, session_factory):
        _boxen(
            session_factory,
            (1, "eins zwei", 1),
            (2, "drei vier", 1),
            (3, "fuenf sechs", 1),
        )

        teil = backfill(session_factory, fenster=1, boxen=1)
        assert teil["boxen"] == 1
        assert _offen(session_factory) == 2

        rest = backfill(session_factory, fenster=1)

        assert rest["boxen"] == 2
        assert _offen(session_factory) == 0
        assert [r.bbox_id for r in _woerter(session_factory)] == [1, 1, 2, 2, 3, 3]

    def test_wiederholtes_fenster_schreibt_nicht_doppelt(self, session_factory):
        """Ein Fenster, das erneut laeuft (z.B. nach Abbruch mitten im
        Fenster), darf die bestehenden Zeilen ersetzen, nicht ergaenzen."""
        _boxen(session_factory, (1, "Rotary Club", 1))
        backfill(session_factory)
        with session_factory() as session:
            session.execute(
                BBox.__table__.update()
                .where(BBox.id == 1)
                .values(words_extracted_at=None)
            )
            session.commit()

        backfill(session_factory)

        assert [r.text for r in _woerter(session_factory)] == ["Rotary", "Club"]

    def test_trockenlaeuft_waehrend(self, session_factory):
        _boxen(session_factory, (1, "Rotary Club", 1))

        zaehl = backfill(session_factory, trocken=True)

        assert zaehl["boxen"] == 1
        assert zaehl["woerter"] == 2
        assert zaehl["eindeutige_schluessel"] is None
        assert _woerter(session_factory) == []
        assert _offen(session_factory) == 1

    def test_zuruecksetzen_macht_alles_offen(self, session_factory):
        _boxen(session_factory, (1, "Rotary Club", 1))
        backfill(session_factory)

        rueck = reset(session_factory)

        assert rueck["woerter"] == 2
        assert rueck["boxen"] == 1
        assert _woerter(session_factory) == []
        assert _offen(session_factory) == 1
