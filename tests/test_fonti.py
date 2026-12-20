"""Test della lettura delle fonti delle allerte con risposte malformate o parziali.

Esecuzione dalla radice del repository:  python -m unittest discover -s tests
"""
from datetime import datetime, timedelta
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import fetch_alerts as fa  # noqa: E402

ADESSO = datetime(2026, 12, 20, 21, 0, tzinfo=fa.ROME)
FMT = "%H:%M - %d/%m/%Y"


class Risposta:
    def __init__(self, dati, stato=200):
        self.dati, self.status_code = dati, stato

    def raise_for_status(self):
        if self.status_code >= 400:
            raise fa.requests.HTTPError(f"HTTP {self.status_code}")

    def json(self):
        if isinstance(self.dati, Exception):
            raise self.dati
        return self.dati


def regione_valida(**sostituzioni):
    dati = {
        "dataDa": (ADESSO - timedelta(hours=3)).strftime(FMT),
        "dataA": (ADESSO + timedelta(hours=20)).strftime(FMT),
        "dataEmissione": "x",
        "bollettinoMeteoBindList": [
            {"zona": 1, "livelloDesc": "Livello di allerta idrogeologica e/o idraulica giallo", "fenomeni": "Temporali."}
        ],
    }
    dati.update(sostituzioni)
    return dati


def topojson(livello="Ordinaria per rischio idrogeologico / ALLERTA GIALLA"):
    return {"objects": {"zone": {"geometries": [
        {"properties": {"Nome zona": "Camp-1", "Comuni": ["Napoli", "Aversa"], "Rappresentata nella mappa": livello}}
    ]}}}


class FonteRegionaleMalformata(unittest.TestCase):
    """Con una risposta regionale strana si deve passare al bollettino nazionale."""

    def stato_con_regione(self, dati_regione):
        with mock.patch.object(fa.requests, "get", return_value=Risposta(dati_regione)), \
                mock.patch.object(fa, "get_bollettino_nazionale", return_value=("ARANCIONE", "nazionale")), \
                mock.patch.object(fa, "datetime", wraps=datetime) as dt:
            dt.now.return_value = ADESSO
            return fa.get_campania_alert_status()[0]

    def test_regione_valida(self):
        self.assertEqual(self.stato_con_regione(regione_valida()), "GIALLA")

    def test_casi_malformati_passano_al_nazionale(self):
        casi = {
            "dataDa null": regione_valida(dataDa=None),
            "zona nulla nell'elenco": regione_valida(bollettinoMeteoBindList=[None, 5, "x"]),
            "elenco non lista": regione_valida(bollettinoMeteoBindList={"zona": 1}),
            "livello numerico": regione_valida(bollettinoMeteoBindList=[{"zona": 1, "livelloDesc": 3}]),
            "risposta lista": [1, 2, 3],
            "JSON non valido": ValueError("JSON rotto"),
        }
        for nome, dati in casi.items():
            with self.subTest(nome):
                self.assertEqual(self.stato_con_regione(dati), "ARANCIONE")

    def test_fenomeni_non_testuali_ignorati(self):
        dati = regione_valida(bollettinoMeteoBindList=[
            {"zona": 1, "livelloDesc": "Livello di allerta idrogeologica e/o idraulica giallo", "fenomeni": 42}
        ])
        self.assertEqual(self.stato_con_regione(dati), "GIALLA")


class BollettinoNazionale(unittest.TestCase):
    def esegui(self, commit_files, risposte_file):
        """commit_files: lista di liste di (filename, status), dal commit più recente."""
        commits = [{"sha": str(i)} for i in range(len(commit_files))]

        def github_get(url):
            if "/commits?" in url:
                return commits
            return {"files": [{"filename": f, "status": s} for f, s in commit_files[int(url.rsplit("/", 1)[1])]]}

        richiesti = []

        def get(url, **_):
            nome = url.rsplit("/", 1)[1]
            richiesti.append(nome)
            return risposte_file.get(nome, Risposta({}, 404))

        with mock.patch.object(fa, "_github_get", side_effect=github_get), \
                mock.patch.object(fa.requests, "get", side_effect=get):
            return fa.get_bollettino_nazionale(ADESSO)[0], richiesti

    def test_aggiornamento_parziale_usa_il_bollettino_precedente(self):
        # Il DPC pubblica alle 18 solo "tomorrow": per oggi vale il "today" delle 14.
        stato, richiesti = self.esegui(
            [[("files/topojson/20261220_1800_tomorrow.json", "added")],
             [("files/topojson/20261220_1400_today.json", "added"),
              ("files/topojson/20261220_1400_tomorrow.json", "added")]],
            {"20261220_1400_today.json": Risposta(topojson())},
        )
        self.assertEqual(stato, "GIALLA")
        self.assertEqual(richiesti, ["20261220_1400_today.json"])

    def test_file_rimosso_ignorato(self):
        stato, richiesti = self.esegui(
            [[("files/topojson/20261220_1500_today.json", "removed")],
             [("files/topojson/20261220_1400_today.json", "added")]],
            {"20261220_1400_today.json": Risposta(topojson())},
        )
        self.assertEqual(richiesti, ["20261220_1400_today.json"])

    def test_file_illeggibile_si_passa_al_successivo(self):
        stato, richiesti = self.esegui(
            [[("files/topojson/20261220_1500_today.json", "added")],
             [("files/topojson/20261219_1400_tomorrow.json", "added")]],
            {"20261220_1500_today.json": Risposta({"objects": "rotto"}),
             "20261219_1400_tomorrow.json": Risposta(topojson("Moderata per rischio idraulico / ALLERTA ARANCIONE"))},
        )
        self.assertEqual(stato, "ARANCIONE")
        self.assertEqual(richiesti, ["20261220_1500_today.json", "20261219_1400_tomorrow.json"])

    def test_bollettino_troppo_vecchio(self):
        with self.assertRaises(fa.AlertSourceError):
            self.esegui([[("files/topojson/20261217_1400_today.json", "added")]], {})


class LinkOrdinanza(unittest.TestCase):
    def test_domini_ammessi(self):
        self.assertEqual(fa._link_comune("https://comune.aversa.ce.it/x"), "https://comune.aversa.ce.it/x")
        self.assertEqual(fa._link_comune("https://aversa.nuvolapalitalsoft.it/?p=1"), "https://aversa.nuvolapalitalsoft.it/?p=1")

    def test_domini_non_ammessi(self):
        for url in ("http://comune.aversa.ce.it/x", "https://esempio.org/ordinanza",
                    "https://comune.aversa.ce.it.esempio.org/", "/relativo", None):
            self.assertIsNone(fa._link_comune(url), url)


if __name__ == "__main__":
    unittest.main()
