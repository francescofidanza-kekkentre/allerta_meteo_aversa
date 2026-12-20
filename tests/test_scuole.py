"""Test del riconoscimento delle ordinanze di chiusura delle scuole.

Esecuzione dalla radice del repository:  python -m unittest discover -s tests
"""
from datetime import date
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import fetch_alerts as fa  # noqa: E402

OGGI = date(2026, 12, 20)


def albo(oggetto, data_atto=OGGI, numero="45", tipo="Ordinanza"):
    """Atto dell'albo pretorio nel formato restituito da _atti_albo_pretorio."""
    mostrato = f"{tipo} n. {numero} del {data_atto:%d/%m/%Y}: {oggetto}"
    return (mostrato, oggetto, data_atto, "https://example.org/atto", numero)


def feed(testo, data_atto=OGGI):
    """Notizia di un feed del sito del Comune (senza numero d'atto)."""
    return (testo, testo, data_atto, "https://example.org/notizia", None)


def stato(*atti, oggi=OGGI):
    chiuse_oggi, chiuse_domani, _ = fa._stato_scuole(list(atti), oggi)
    return chiuse_oggi, chiuse_domani


class DateDiEfficacia(unittest.TestCase):
    def test_chiusura_futura_non_vale_oggi(self):
        # La data dell'atto (20/12) non deve far risultare le scuole chiuse oggi.
        self.assertEqual(stato(albo("Chiusura di tutte le scuole il 24 dicembre per allerta meteo")), (False, False))

    def test_chiusura_domani(self):
        self.assertEqual(stato(albo("Chiusura di tutte le scuole il 21 dicembre per allerta meteo")), (False, True))

    def test_chiusura_oggi_con_data_numerica(self):
        self.assertEqual(
            stato(albo("Sospensione delle attività didattiche in tutte le scuole di ogni ordine e grado per il giorno 20/12/2026")),
            (True, False),
        )

    def test_data_dell_atto_nel_testo_ignorata(self):
        testo = "Ordinanza n. 12 del 20/12/2026: chiusura delle scuole per allerta meteo il 22 dicembre"
        self.assertEqual(stato(feed(testo)), (False, False))

    def test_ordinanza_di_ieri_senza_date(self):
        # "Ordinanza del 19/12/2026" è la data dell'atto: senza altre date vale per il giorno dopo l'emissione.
        testo = "Ordinanza del 19/12/2026, chiusura delle scuole per maltempo"
        self.assertEqual(stato(feed(testo, data_atto=date(2026, 12, 19))), (True, False))

    def test_periodo_dal_al(self):
        self.assertEqual(stato(albo("Chiusura di tutte le scuole dal 21 al 23 dicembre per neve")), (False, True))
        self.assertEqual(
            stato(albo("Chiusura di tutte le scuole dal 19 al 23 dicembre per neve", data_atto=date(2026, 12, 18))),
            (True, True),
        )

    def test_periodo_a_cavallo_d_anno(self):
        self.assertEqual(
            stato(
                albo("Chiusura di tutte le scuole dal 30 dicembre al 2 gennaio per neve", data_atto=date(2026, 12, 29)),
                oggi=date(2026, 12, 31),
            ),
            (True, True),
        )

    def test_date_elencate(self):
        self.assertEqual(stato(albo("Chiusura delle scuole il 20 e 21 dicembre per allerta meteo")), (True, True))


class FinoARevoca(unittest.TestCase):
    def test_fino_a_revoca_e_una_chiusura(self):
        self.assertEqual(stato(albo("Chiusura di tutte le scuole fino a revoca per maltempo")), (True, True))

    def test_fino_a_revoca_scade_dopo_14_giorni(self):
        vecchia = albo("Chiusura di tutte le scuole fino a revoca per maltempo", data_atto=date(2026, 12, 1))
        self.assertEqual(stato(vecchia), (False, False))

    def test_fino_a_nuove_disposizioni(self):
        self.assertEqual(
            stato(albo("Sospensione delle attività didattiche in tutte le scuole fino a nuove disposizioni")),
            (True, True),
        )


class Ambito(unittest.TestCase):
    def test_scuola_singola_non_e_chiusura_generale(self):
        self.assertEqual(stato(albo("Chiusura della scuola Cirillo per maltempo")), (False, False))

    def test_plesso_singolo(self):
        self.assertEqual(stato(albo("Chiusura del plesso di via Roma per guasto all'impianto di riscaldamento")), (False, False))

    def test_motivo_meteo_con_traffico_conta(self):
        self.assertEqual(
            stato(albo("Chiusura scuole per allerta meteo e sospensione del traffico veicolare in via Roma")),
            (True, False),
        )

    def test_chiusura_al_traffico_presso_scuola_ignorata(self):
        self.assertEqual(stato(albo("Via Roma: chiusura al traffico presso il plesso scolastico Cirillo")), (False, False))

    def test_atto_non_pertinente(self):
        self.assertEqual(stato(albo("Approvazione bando per il servizio di mensa scolastica")), (False, False))


class Revoche(unittest.TestCase):
    CHIUSURA = albo("Chiusura di tutte le scuole il 20 e 21 dicembre per allerta meteo", numero="45",
                    data_atto=date(2026, 12, 19))

    def test_revoca_con_numero(self):
        revoca = albo("Revoca ordinanza n. 45 di chiusura delle scuole", numero="46")
        self.assertEqual(stato(self.CHIUSURA, revoca), (False, False))

    def test_revoca_generale_successiva(self):
        revoca = feed("Riapertura di tutte le scuole: revocata la chiusura delle scuole")
        self.assertEqual(stato(self.CHIUSURA, revoca), (False, False))

    def test_revoca_parziale_non_annulla_la_chiusura_generale(self):
        revoca = albo("Revoca chiusura del plesso di via Roma", numero="47")
        self.assertEqual(stato(self.CHIUSURA, revoca), (True, True))

    def test_revoca_di_altra_ordinanza(self):
        revoca = albo("Revoca ordinanza n. 30 di chiusura delle scuole", numero="46")
        self.assertEqual(stato(self.CHIUSURA, revoca), (True, True))

    def test_revoca_precedente_alla_chiusura(self):
        revoca = feed("Revocata la chiusura delle scuole per allerta meteo", data_atto=date(2026, 12, 18))
        self.assertEqual(stato(self.CHIUSURA, revoca), (True, True))


class StatoPrecedente(unittest.TestCase):
    def test_nessuna_fonte_e_stato_vecchio_diventa_ignoto(self):
        import json
        import tempfile
        from datetime import datetime

        adesso = datetime(2026, 12, 20, 22, 0, tzinfo=fa.ROME)
        cartella = tempfile.mkdtemp()
        corrente = os.getcwd()
        try:
            os.chdir(cartella)
            with open("alert.json", "w", encoding="utf-8") as f:
                json.dump({"schools_closed": True, "schools_checked_at": "2026-12-20T12:00:00+01:00"}, f)
            self.assertEqual(fa._stato_scuole_precedente(adesso), (None, None, None, None))
            with open("alert.json", "w", encoding="utf-8") as f:
                json.dump({"schools_closed": True, "schools_closed_tomorrow": False,
                           "schools_checked_at": "2026-12-20T21:00:00+01:00"}, f)
            self.assertEqual(fa._stato_scuole_precedente(adesso)[:2], (True, False))
        finally:
            os.chdir(corrente)


if __name__ == "__main__":
    unittest.main()
