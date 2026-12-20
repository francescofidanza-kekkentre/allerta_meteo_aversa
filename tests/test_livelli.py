"""Test del riconoscimento del livello di allerta (_livello_da_testo).

Esecuzione dalla radice del repository:  python -m unittest discover -s tests
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import fetch_alerts as fa  # noqa: E402


class LivelloDaTesto(unittest.TestCase):
    def test_descrizioni_reali_regione(self):
        base = "Livello di allerta idrogeologica e/o idraulica "
        self.assertEqual(fa._livello_da_testo(base + "giallo"), "GIALLA")
        self.assertEqual(fa._livello_da_testo(base + "arancione"), "ARANCIONE")
        self.assertEqual(fa._livello_da_testo(base + "rosso"), "ROSSA")
        self.assertEqual(fa._livello_da_testo(base + "verde"), "VERDE")

    def test_descrizioni_reali_nazionale(self):
        casi = {
            "Assenza di fenomeni significativi prevedibili / NESSUNA ALLERTA": "VERDE",
            "Ordinaria per rischio idrogeologico / ALLERTA GIALLA": "GIALLA",
            "Ordinaria per rischio temporali / ALLERTA GIALLA": "GIALLA",
            "Moderata per rischio idraulico / ALLERTA ARANCIONE": "ARANCIONE",
            "Elevata per rischio idrogeologico / ALLERTA ROSSA": "ROSSA",
        }
        for testo, atteso in casi.items():
            self.assertEqual(fa._livello_da_testo(testo), atteso, testo)

    def test_prossime_non_e_rosso(self):
        # "PROSSIME" contiene "ROSS": prima diventava un'allerta rossa.
        self.assertEqual(fa._livello_da_testo("Verde - nessun fenomeno nelle prossime ore"), "VERDE")

    def test_parole_che_contengono_colori(self):
        self.assertEqual(fa._livello_da_testo("Allerta gialla per i prossimi giorni, rossore del cielo"), "GIALLA")

    def test_livelli_diversi_nello_stesso_testo_non_affidabile(self):
        with self.assertRaises(fa.AlertSourceError):
            fa._livello_da_testo("Allerta gialla, in passaggio ad arancione")

    def test_testo_senza_livello_o_non_stringa(self):
        for valore in ("", None, 3, "Bollettino in aggiornamento"):
            with self.assertRaises(fa.AlertSourceError):
                fa._livello_da_testo(valore)


if __name__ == "__main__":
    unittest.main()
