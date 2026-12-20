"""Test della tabella dei codici meteo WMO (Open-Meteo).

Esecuzione dalla radice del repository:  python -m unittest discover -s tests
"""
import os
import re
import sys
import unittest

RADICE = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, RADICE)
import fetch_alerts as fa  # noqa: E402

# Codici WMO documentati da Open-Meteo: https://open-meteo.com/en/docs
CODICI_OPEN_METEO = {0, 1, 2, 3, 45, 48, 51, 53, 55, 56, 57, 61, 63, 65, 66, 67,
                     71, 73, 75, 77, 80, 81, 82, 85, 86, 95, 96, 99}


def tabella_pagina():
    """WMO_MAP di index.html come {codice: descrizione}."""
    with open(os.path.join(RADICE, "index.html"), encoding="utf-8") as f:
        html = f.read()
    blocco = re.search(r"const WMO_MAP = \{(.*?)\n    \};", html, re.S).group(1)
    return {int(c): d for c, d in re.findall(r"(\d+): \{ desc: '([^']+)'", blocco)}


class CodiciMeteo(unittest.TestCase):
    def test_pagina_copre_tutti_i_codici(self):
        self.assertEqual(set(tabella_pagina()), CODICI_OPEN_METEO)

    def test_script_copre_tutti_i_codici(self):
        for codice in CODICI_OPEN_METEO:
            self.assertNotEqual(fa.translate_wmo_code(codice), "Non disponibile", codice)

    def test_pagina_e_script_coincidono(self):
        for codice, descrizione in tabella_pagina().items():
            self.assertEqual(fa.translate_wmo_code(codice), descrizione, codice)

    def test_neve_e_grandine(self):
        self.assertIn("Neve", fa.translate_wmo_code(73))
        self.assertIn("grandine", fa.translate_wmo_code(96))

    def test_codice_sconosciuto(self):
        self.assertEqual(fa.translate_wmo_code(42), "Non disponibile")


if __name__ == "__main__":
    unittest.main()
