"""Unit-Tests fuer die repraesentative Seitenauswahl -- ohne DB, PDF, Tesseract."""

from pathlib import Path

import pytest

from scripts.poc_textverify.run import (
    PageGroup,
    _doc_quotas,
    _pick_evenly,
    group_pages,
    load_payload,
    select_pages,
)

PDF = Path("data/documents/beispiel.pdf")


def page(page_id: int, doc: int, n_boxes: int, *, pdf_page: int = 1):
    """Seitengruppe mit `n_boxes` Boxen."""
    return PageGroup(
        document_page_id=page_id,
        document_id=doc,
        pdf_path=PDF,
        pdf_page=pdf_page,
        ocr_width=674,
        ocr_height=1000,
        samples=[{"bbox_id": i} for i in range(n_boxes)],
    )


def box_counts(groups) -> list[int]:
    return sorted(len(g.samples) for g in groups)


class TestPickEvenly:
    def test_leer_und_null(self):
        assert _pick_evenly([], 3) == []
        assert _pick_evenly([1, 2, 3], 0) == []
        assert _pick_evenly([1, 2, 3], -1) == []

    def test_mehr_als_vorhanden_liefert_alle(self):
        assert _pick_evenly([1, 2, 3], 10) == [1, 2, 3]

    def test_eins_nimmt_die_mitte(self):
        # Reihenfolge nach Boxzahl -> die *typische* Seite, nicht eine Randseite
        assert _pick_evenly([1, 2, 3, 4, 5], 1) == [3]

    def test_endpunkte_und_anzahl(self):
        picked = _pick_evenly(list(range(10)), 4)
        assert len(picked) == 4
        assert picked[0] == 0
        assert picked[-1] == 9
        assert picked == sorted(picked)
        assert len(set(picked)) == 4

    def test_deterministisch(self):
        assert _pick_evenly(list(range(17)), 5) == _pick_evenly(list(range(17)), 5)


class TestDocQuotas:
    def test_leer(self):
        assert _doc_quotas({}, 5) == {}
        assert _doc_quotas({1: ["a"]}, 0) == {}

    def test_summe_entspricht_plaetzen(self):
        by_doc = {1: list(range(10)), 2: list(range(3)), 3: list(range(40))}
        for k in range(1, 30):
            quotas = _doc_quotas(by_doc, k)
            assert sum(quotas.values()) == k

    def test_mindestens_eins_je_dokument(self):
        by_doc = {1: list(range(10)), 2: list(range(3)), 3: list(range(40))}
        quotas = _doc_quotas(by_doc, 6)
        assert set(quotas) == {1, 2, 3}
        assert all(q >= 1 for q in quotas.values())

    def test_rest_proportional_zur_seitenzahl(self):
        by_doc = {1: list(range(10)), 2: list(range(3)), 3: list(range(40))}
        quotas = _doc_quotas(by_doc, 10)
        # 3 Grundplaetze + 7 proportional zu 10/3/40 (groesste Reste)
        assert quotas[3] > quotas[1]
        assert quotas[2] >= 1
        assert sum(quotas.values()) == 10

    def test_weniger_plaetze_als_dokumente_ohne_mindestricht(self):
        by_doc = {1: list(range(10)), 2: list(range(3)), 3: list(range(40))}
        quotas = _doc_quotas(by_doc, 1)
        assert sum(quotas.values()) == 1
        # proportional -> das grosse Dokument bekommt den Platz
        assert quotas == {3: 1}

    def test_kein_platz_geht_verloren(self):
        by_doc = {1: ["a"], 2: ["b"], 3: ["c"]}
        assert sum(_doc_quotas(by_doc, 5).values()) == 5


@pytest.fixture
def pool() -> list:
    """Seitenpool wie in der DB: 5 Scan-Dokumente plus born-digital Seite 15.

    Dokument 3 ist klein, Dokument 9 gross; die Boxzahlen spannen den
    vollen Bereich von 1 bis 30.
    """
    groups = []
    pid = 1
    plan = {2: 12, 3: 4, 4: 8, 5: 6, 9: 20}
    for doc, n_pages in plan.items():
        for i in range(n_pages):
            # abwechselnd sparse/medium/dense, damit Streuung messbar ist
            groups.append(page(pid, doc, [1, 6, 15, 30][i % 4], pdf_page=i + 1))
            pid += 1
    # geburtige Seiten: durchweg wenige Boxen
    for i in range(5):
        groups.append(page(900 + i, 15, 3, pdf_page=i + 1))
    return groups


class TestSelectPages:
    def test_standard_hat_genau_eine_geburtige_seite(self, pool):
        picked = select_pages(pool, 10)
        assert len(picked) == 10
        assert sum(1 for g in picked if g.document_id == 15) == 1

    def test_native_quota_null_ohne_geburtige(self, pool):
        picked = select_pages(pool, 8, native_quota=0)
        assert len(picked) == 8
        assert all(g.document_id != 15 for g in picked)

    def test_alle_scan_dokumente_sind_dabei(self, pool):
        picked = select_pages(pool, 10, native_quota=1)
        docs = {g.document_id for g in picked}
        assert {2, 3, 4, 5, 9} <= docs
        assert 15 in docs

    def test_keine_doppelten_seiten(self, pool):
        picked = select_pages(pool, 12)
        ids = [g.document_page_id for g in picked]
        assert len(ids) == len(set(ids))

    def test_boxzahl_wird_gestreut(self, pool):
        """Nicht nur mittlere Seiten: sparse und dichte muessen drin sein."""
        picked = select_pages(pool, 10, native_quota=0)
        counts = box_counts(picked)
        assert 1 in counts, "eine Seite mit nur einer Box fehlt"
        assert 30 in counts, "eine Seite mit dreissig Boxen fehlt"

    def test_in_dokument_mit_zwei_plaetzen_gibt_es_randseiten(self, pool):
        picked = select_pages(pool, 10, native_quota=0)
        doc9 = [g for g in picked if g.document_id == 9]
        if len(doc9) == 2:
            counts = box_counts(doc9)
            assert counts == [1, 30]

    def test_geburtige_seite_ist_die_typische(self, pool):
        picked = select_pages(pool, 1, native_quota=1)
        assert len(picked) == 1
        assert picked[0].document_id == 15
        assert len(picked[0].samples) == 3  # Median der geburtigen Boxzahlen

    def test_native_quote_ist_obergrenze(self, pool):
        """Auch bei sehr grossem n bleibt es bei einer geburtigen Seite."""
        picked = select_pages(pool, 10_000)
        scans = [g for g in picked if g.document_id != 15]
        assert len(scans) == 50, "alle Scan-Seiten"
        assert sum(1 for g in picked if g.document_id == 15) == 1

    def test_mehr_nativeplaetze_auf_anfrage(self, pool):
        assert len(select_pages(pool, 10_000, native_quota=99)) == len(pool)

    def test_deterministisch(self, pool):
        a = [g.document_page_id for g in select_pages(pool, 9)]
        b = [g.document_page_id for g in select_pages(pool, 9)]
        assert a == b


def payload_with(samples: list[dict], documents: dict[str, str]) -> dict:
    return {"documents": documents, "samples": samples}


def sample(page_id: int, doc: int, *, pdf_page: int = 1, n: int = 1) -> list[dict]:
    return [
        {
            "bbox_id": page_id * 100 + i,
            "document_id": doc,
            "document_page_id": page_id,
            "pdf_page": pdf_page,
            "bbox_px": [10.0, 10.0, 100.0, 40.0],
            "text": f"Text {i}",
            "ocr_width": 674,
            "ocr_height": 1000,
        }
        for i in range(n)
    ]


class TestGroupPages:
    def _payload(self) -> dict:
        samples = []
        for i in range(6):
            samples += sample(page_id=10 + i, doc=2, pdf_page=i + 1, n=3)
        for i in range(4):
            samples += sample(page_id=500 + i, doc=15, pdf_page=i + 1, n=2)
        return payload_with(
            samples, {"2": "data/documents/a.pdf", "15": "data/documents/b.pdf"}
        )

    def test_seiten_mit_unterschiedlicher_boxzahl_groesse(self):
        groups = group_pages(self._payload())
        assert len(groups) == 10
        assert {len(g.samples) for g in groups} == {2, 3}

    def test_repraesentative_auswahl_benutzt_boxbestand(self):
        groups = group_pages(self._payload(), n=5, native_quota=1)
        assert len(groups) == 5
        assert sum(1 for g in groups if g.document_id == 15) == 1
        # die vier Scan-Seiten stammen aus dem vollstaendigen Boxbestand
        assert all(len(g.samples) == 3 for g in groups if g.document_id == 2)

    def test_expliciteseiten_ueberschreiben_auswahl(self):
        groups = group_pages(self._payload(), page_ids=[10, 503])
        assert [g.document_page_id for g in groups] == [10, 503]

    def test_alle_seiten_bei_n_groesser_pool(self):
        assert len(group_pages(self._payload(), n=99)) == 10


class TestLoadPayload:
    def test_ohne_boxbestand_fallback_auf_grundtruth(self, tmp_path, capsys):
        gt = tmp_path / "dataset.json"
        gt.write_text('{"samples": [{"bbox_id": 1}]}', encoding="utf-8")
        payload, quelle = load_payload(gt, tmp_path / "boxes.json")
        assert quelle == "ground_truth"
        assert payload["samples"] == [{"bbox_id": 1}]
        assert "Boxen angezeigt" in capsys.readouterr().out

    def test_boxbestand_hat_vorrang(self, tmp_path, capsys):
        gt = tmp_path / "dataset.json"
        gt.write_text('{"samples": [{"bbox_id": 1}]}', encoding="utf-8")
        boxes = tmp_path / "boxes.json"
        boxes.write_text(
            '{"samples": [{"bbox_id": 1}, {"bbox_id": 2}]}', encoding="utf-8"
        )
        payload, quelle = load_payload(gt, boxes)
        assert quelle == "boxes"
        assert len(payload["samples"]) == 2
        assert capsys.readouterr().out == ""

    def test_veralteter_boxbestand_wird_gemeldet(self, tmp_path, capsys):
        import os

        gt = tmp_path / "dataset.json"
        boxes = tmp_path / "boxes.json"
        boxes.write_text('{"samples": []}', encoding="utf-8")
        gt.write_text('{"samples": []}', encoding="utf-8")
        os.utime(boxes, (1000, 1000))
        os.utime(gt, (2000, 2000))
        _, quelle = load_payload(gt, boxes)
        assert quelle == "boxes"
        assert "aelter" in capsys.readouterr().out

    def test_ohne_grundtruth_ist_abbruch(self, tmp_path):
        with pytest.raises(SystemExit):
            load_payload(tmp_path / "dataset.json", tmp_path / "boxes.json")
