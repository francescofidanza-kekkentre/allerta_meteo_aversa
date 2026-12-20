from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
import json
import os
import re
import sys
from urllib.parse import urljoin
from zoneinfo import ZoneInfo
from bs4 import BeautifulSoup
import requests

ROME = ZoneInfo("Europe/Rome")
BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
        " (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    )
}
REGIONE_API_URL = "https://centrofunzionale.regione.campania.it/CentroFunzionalePortaleRest/rest/bollettinometeo/findLastBollettinoInserito/"
DPC_REPO = "pcm-dpc/DPC-Bollettini-Criticita-Idrogeologica-Idraulica"
# Nome della zona di allerta DPC che contiene Aversa (= Zona 1 Campania)
COMUNE = "Aversa"


class AlertSourceError(Exception):
    """Il bollettino ufficiale non è disponibile o non è interpretabile."""


class BollettinoScaduto(AlertSourceError):
    """L'ultimo bollettino regionale ha un periodo di validità già concluso."""


class BollettinoNonAncoraValido(AlertSourceError):
    """L'ultimo bollettino regionale entra in vigore più tardi (es. emesso la sera
    per il giorno dopo): non descrive la situazione attuale.

    `prossima` contiene l'allerta prevista, da mostrare a parte come "in arrivo".
    """

    def __init__(self, messaggio, prossima):
        super().__init__(messaggio)
        self.prossima = prossima


# Colori come parole intere (maschile e femminile: la Regione scrive "giallo",
# il DPC "ALLERTA GIALLA"). Niente ricerca per sottostringa: "PROSSIME"
# contiene "ROSS" e prima diventava un'allerta rossa.
_LIVELLI = (
    ("ROSSA", re.compile(r"\bROSS[AO]\b")),
    ("ARANCIONE", re.compile(r"\bARANCION[EI]\b")),
    ("GIALLA", re.compile(r"\bGIALL[AO]\b")),
    ("VERDE", re.compile(r"\bVERD[EI]\b|\bNESSUNA\s+ALLERTA\b")),
)


def _livello_da_testo(testo):
    """Livello di allerta da una descrizione ufficiale, es.
    "Livello di allerta idrogeologica e/o idraulica giallo" (Regione) o
    "Ordinaria per rischio idrogeologico / ALLERTA GIALLA" (DPC).

    Se il testo non cita nessun livello, o ne cita più di uno, il dato non è
    affidabile: AlertSourceError (si passa all'altra fonte).
    """
    t = testo.upper() if isinstance(testo, str) else ""
    trovati = [livello for livello, regex in _LIVELLI if regex.search(t)]
    if len(trovati) != 1:
        raise AlertSourceError(f"Livello di allerta non riconosciuto: {testo!r}")
    return trovati[0]


def _data_regione(valore):
    """Converte "10:00 - 07/11/2026" in datetime (ora di Roma)."""
    if not isinstance(valore, str):
        raise ValueError(f"data non testuale: {valore!r}")
    return datetime.strptime(valore.strip(), "%H:%M - %d/%m/%Y").replace(tzinfo=ROME)


def get_bollettino_regione(adesso):
    """Ultimo bollettino del Centro Funzionale Multirischi Campania per la Zona 1.

    Solleva BollettinoScaduto se il periodo di validità è terminato (la Regione
    pubblica un nuovo bollettino solo quando emette un avviso),
    BollettinoNonAncoraValido se il periodo non è ancora iniziato e
    AlertSourceError se il dato non è affidabile.
    """
    try:
        response = requests.get(REGIONE_API_URL, headers=BROWSER_HEADERS, timeout=20)
        response.raise_for_status()
        dati = response.json()
    except (requests.RequestException, ValueError) as e:
        raise AlertSourceError(f"API Centro Funzionale non disponibile: {e}") from e

    if not isinstance(dati, dict):
        raise AlertSourceError("Risposta del Centro Funzionale non valida.")
    try:
        valido_da = _data_regione(dati["dataDa"])
        valido_a = _data_regione(dati["dataA"])
    except (KeyError, TypeError, ValueError) as e:
        raise AlertSourceError(f"Periodo di validità del bollettino regionale non leggibile: {e}") from e
    if adesso > valido_a:
        raise BollettinoScaduto(
            f"Bollettino regionale del {dati.get('dataEmissione')} scaduto alle {dati['dataA']}."
        )

    aree = dati.get("bollettinoMeteoBindList") if isinstance(dati, dict) else None
    if not isinstance(aree, list):
        raise AlertSourceError("Elenco delle zone assente nel bollettino del Centro Funzionale.")
    area = next((a for a in aree if isinstance(a, dict) and a.get("zona") == 1), None)
    if area is None:
        raise AlertSourceError("Zona 1 assente nel bollettino del Centro Funzionale.")

    status = _livello_da_testo(area.get("livelloDesc"))
    fenomeni = area.get("fenomeni")
    fenomeni = fenomeni.strip() if isinstance(fenomeni, str) else ""
    validita = f"Valido dalle {dati['dataDa']} alle {dati['dataA']}."

    if adesso < valido_da:
        prossima = {
            "status": status,
            "message": f"{fenomeni} {validita}".strip(),
            "valid_from": valido_da.isoformat(),
        }
        raise BollettinoNonAncoraValido(
            f"Bollettino regionale ({status}) in vigore solo dalle {dati['dataDa']}.", prossima
        )
    # Fenomeni meteo segnalati senza allerta (es. venti forti con livello verde):
    # vanno mostrati a parte, non nel messaggio "Nessuna allerta".
    avviso_meteo = None

    if status != "VERDE":
        raw_message = (
            f"Allerta meteo {status} confermata dal bollettino del "
            f"Centro Funzionale Multirischi Campania per la Zona 1. {fenomeni} {validita}"
        )
    elif fenomeni:
        raw_message = (
            "Nessuna allerta meteo in vigore per la Zona 1 (Piana Campana) secondo il "
            f"bollettino del Centro Funzionale Multirischi Campania. {validita}"
        )
        avviso_meteo = fenomeni
    else:
        raw_message = (
            "Nessuna allerta meteo in vigore. Condizioni meteorologiche nella norma"
            f" per la Zona 1 (Piana Campana). {validita}"
        )

    print(f"✅ Bollettino regionale Zona 1: {status} (emesso {dati.get('dataEmissione')}, {validita})")
    return status, raw_message.strip(), avviso_meteo


def _github_get(url):
    headers = {"Accept": "application/vnd.github+json"}
    token = os.environ.get("GITHUB_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    response = requests.get(url, headers=headers, timeout=20)
    response.raise_for_status()
    return response.json()


def _zona_nazionale(dati):
    """Proprietà della zona che contiene Aversa in un file TopoJSON del DPC.

    Solleva ValueError se la struttura non è quella attesa o la zona manca.
    """
    oggetti = dati.get("objects") if isinstance(dati, dict) else None
    if not isinstance(oggetti, dict):
        raise ValueError("campo 'objects' assente")
    for oggetto in oggetti.values():
        geometrie = oggetto.get("geometries") if isinstance(oggetto, dict) else None
        for g in geometrie if isinstance(geometrie, list) else []:
            proprieta = g.get("properties") if isinstance(g, dict) else None
            if isinstance(proprieta, dict) and isinstance(proprieta.get("Comuni"), list) \
                    and COMUNE in proprieta["Comuni"]:
                return proprieta
    raise ValueError(f"zona di {COMUNE} assente")


def get_bollettino_nazionale(adesso):
    """Livello per la zona di Aversa dal Bollettino di criticità nazionale (Protezione Civile).

    Il DPC pubblica ogni giorno (entro le 16) i file "<data>_<ora>_today.json" e
    "..._tomorrow.json": si usa l'ultimo emesso, scegliendo "today" se è di oggi
    o "tomorrow" se è di ieri (bollettino di oggi non ancora uscito).
    """
    # File effettivamente pubblicati negli ultimi commit (esclusi quelli rimossi),
    # raggruppati per emissione: {"20261107_1405": {"today", "tomorrow"}}.
    pubblicati = {}

    def candidati():
        """(emissione, file) validi per oggi, dal più recente: "today" emesso oggi
        oppure "tomorrow" emesso ieri."""
        trovati = []
        for emissione, tipi in pubblicati.items():
            giorni = (adesso.date() - datetime.strptime(emissione, "%Y%m%d_%H%M").date()).days
            tipo = {0: "today", 1: "tomorrow"}.get(giorni)
            if tipo in tipi:
                trovati.append((emissione, f"files/topojson/{emissione}_{tipo}.json"))
        return sorted(trovati, reverse=True)

    try:
        commits = _github_get(
            f"https://api.github.com/repos/{DPC_REPO}/commits?path=files/topojson&per_page=10"
        )
        for commit in commits:
            dettaglio = _github_get(f"https://api.github.com/repos/{DPC_REPO}/commits/{commit['sha']}")
            for f in dettaglio.get("files", []):
                m = re.fullmatch(r"files/topojson/(\d{8}_\d{4})_(today|tomorrow)\.json", f.get("filename", ""))
                if m and f.get("status") != "removed":
                    pubblicati.setdefault(m.group(1), set()).add(m.group(2))
            # Due candidati bastano: il più recente e una riserva se non è leggibile.
            if len(candidati()) >= 2:
                break
    except (requests.RequestException, ValueError, KeyError, TypeError, AttributeError) as e:
        raise AlertSourceError(f"Bollettino nazionale non disponibile: {e}") from e
    if not candidati():
        raise AlertSourceError("Nessun bollettino nazionale valido per oggi tra quelli pubblicati.")

    # Il più recente leggibile e con la struttura attesa; altrimenti il successivo.
    zona = None
    for emissione, file_scelto in candidati():
        try:
            response = requests.get(
                f"https://raw.githubusercontent.com/{DPC_REPO}/master/{file_scelto}", timeout=30
            )
            response.raise_for_status()
            zona = _zona_nazionale(response.json())
            break
        except (requests.RequestException, ValueError) as e:
            print(f"⚠️ Bollettino nazionale {file_scelto} non utilizzabile: {e}")
    if zona is None:
        raise AlertSourceError("Nessun file del bollettino nazionale leggibile.")
    emesso = datetime.strptime(emissione, "%Y%m%d_%H%M").replace(tzinfo=ROME)

    status = _livello_da_testo(zona.get("Rappresentata nella mappa"))
    fonte = (
        "Bollettino di criticità nazionale della Protezione Civile del"
        f" {emesso.strftime('%d/%m/%Y')} ore {emesso.strftime('%H:%M')}"
    )
    if status == "VERDE":
        raw_message = (
            "Nessuna allerta meteo in vigore per la Zona 1 (Piana Campana)"
            f" secondo il {fonte}."
        )
    else:
        rischi = [
            f"{k[len('Per rischio '):]}: {v.split('/')[0].strip().lower()}"
            for k, v in zona.items()
            if k.startswith("Per rischio ") and isinstance(v, str) and "NESSUNA ALLERTA" not in v.upper()
        ]
        raw_message = (
            f"Allerta meteo {status} per la Zona 1 (Piana Campana) secondo il {fonte}."
            + (f" Rischio {', '.join(rischi)}." if rischi else "")
        )

    print(f"✅ Bollettino nazionale ({file_scelto.split('/')[-1]}), zona {zona.get('Nome zona')}: {status}")
    return status, raw_message


def get_campania_alert_status():
    """Stato dell'allerta per Aversa da fonti ufficiali.

    Usa il bollettino regionale se è in corso di validità; se è scaduto o non
    disponibile ripiega sul Bollettino di criticità nazionale. Se nessuna
    delle due fonti è affidabile solleva AlertSourceError (alert.json non viene
    sovrascritto con un VERDE "di default").

    Se il bollettino regionale entra in vigore più tardi, lo stato attuale viene
    dal bollettino nazionale e quello regionale è restituito come allerta prevista.

    Restituisce (stato, messaggio, avviso_meteo, prossima_allerta); avviso_meteo
    è il testo dei fenomeni segnalati senza allerta, prossima_allerta un dict
    con status/message/valid_from; entrambi possono essere None.
    """
    adesso = datetime.now(ROME)
    prossima = None
    try:
        status, raw_message, avviso_meteo = get_bollettino_regione(adesso)
        return status, raw_message, avviso_meteo, None
    except BollettinoNonAncoraValido as e:
        print(f"⚠️ {e} Stato attuale dal Bollettino di criticità nazionale.")
        if e.prossima["status"] != "VERDE":
            prossima = e.prossima
    except AlertSourceError as e:
        print(f"⚠️ {e} Uso il Bollettino di criticità nazionale.")
    except Exception as e:  # risposta regionale con un formato imprevisto
        print(f"⚠️ Bollettino regionale non interpretabile ({type(e).__name__}: {e}). "
              "Uso il Bollettino di criticità nazionale.")
    try:
        status, raw_message = get_bollettino_nazionale(adesso)
    except AlertSourceError:
        raise
    except Exception as e:
        raise AlertSourceError(f"Bollettino nazionale non interpretabile ({type(e).__name__}: {e})") from e
    return status, raw_message, None, prossima


def get_aversa_open_meteo_forecast():
    """Estrae le previsioni meteo dettagliate per Aversa tramite Open-Meteo."""
    # Coordinate geografiche di Aversa (CE)
    lat = 40.9731
    lon = 14.2043
    
    url = f"https://api.open-meteo.com/v1/forecast?latitude={lat}&longitude={lon}&current=temperature_2m,relative_humidity_2m,apparent_temperature,weather_code,wind_speed_10m&daily=weather_code,temperature_2m_max,temperature_2m_min&timezone=Europe%2FRome"
    
    forecast_info = {
        "temp_current": None,
        "temp_max": None,
        "temp_min": None,
        "weather_desc": "Previsioni in aggiornamento",
        "wind_speed": None
    }

    try:
        response = requests.get(url, timeout=10)
        if response.status_code == 200:
            data = response.json()
            
            current = data.get("current", {})
            daily = data.get("daily", {})
            
            forecast_info["temp_current"] = current.get("temperature_2m")
            forecast_info["wind_speed"] = current.get("wind_speed_10m")
            
            if daily.get("temperature_2m_max"):
                forecast_info["temp_max"] = daily["temperature_2m_max"][0]
            if daily.get("temperature_2m_min"):
                forecast_info["temp_min"] = daily["temperature_2m_min"][0]
                
            # Codici meteo semplificati WMO
            wmo_code = current.get("weather_code", 0)
            forecast_info["weather_desc"] = translate_wmo_code(wmo_code)
            
            print("✅ Previsioni Open-Meteo per Aversa scaricate con successo!")
    except Exception as e:
        print(f"⚠️ Errore nel recupero dati Open-Meteo: {e}")

    return forecast_info


def translate_wmo_code(code):
    """Converte il codice WMO di Open-Meteo in una descrizione in italiano.

    Tutti i codici di https://open-meteo.com/en/docs; stessa tabella di WMO_MAP in index.html.
    """
    weather_map = {
        0: "Sereno",
        1: "Quasi sereno",
        2: "Poco nuvoloso",
        3: "Coperto",
        45: "Nebbia",
        48: "Nebbia con brina",
        51: "Pioviggine leggera",
        53: "Pioviggine",
        55: "Pioviggine fitta",
        56: "Pioviggine gelata leggera",
        57: "Pioviggine gelata fitta",
        61: "Pioggia debole",
        63: "Pioggia",
        65: "Pioggia forte",
        66: "Pioggia gelata debole",
        67: "Pioggia gelata forte",
        71: "Neve debole",
        73: "Neve",
        75: "Neve forte",
        77: "Neve granulosa",
        80: "Rovesci",
        81: "Rovesci intensi",
        82: "Rovesci violenti",
        85: "Rovesci di neve",
        86: "Rovesci di neve forti",
        95: "Temporale",
        96: "Temporale con grandine",
        99: "Temporale con grandine forte",
    }
    return weather_map.get(code, "Non disponibile")


# ---------------------------------------------------------------------------
# Chiusura scuole: fonti ufficiali del Comune di Aversa
# ---------------------------------------------------------------------------
ALBO_URL = "https://aversa.nuvolapalitalsoft.it/?page_id=35624"  # Albo pretorio online
COMUNE_FEED_URL = "https://comune.aversa.ce.it/feed/?post_type=notizia"  # Novità del sito istituzionale
COMUNE_DOCUMENTI_URL = "https://comune.aversa.ce.it/feed/?post_type=documento_pubblico"  # Documenti/ordinanze sul sito

MESI = {
    "gennaio": 1, "febbraio": 2, "marzo": 3, "aprile": 4, "maggio": 5, "giugno": 6,
    "luglio": 7, "agosto": 8, "settembre": 9, "ottobre": 10, "novembre": 11, "dicembre": 12,
}
_MESE = "(?:" + "|".join(MESI) + ")"
_DATA = r"\d{1,2}[/.-]\d{1,2}[/.-]\d{4}|\d{1,2}\s+" + _MESE + r"(?:\s+\d{4})?"

# Un atto riguarda le scuole se cita una chiusura/sospensione delle scuole o
# delle attività didattiche (entro poche parole: "chiusura di tutte le scuole",
# "sospensione delle attività didattiche", "scuole chiuse").
_OGGETTO_SCUOLA = r"(?:scuol|istitut|plessi|plesso|attivit\w*\s+didattic|didattic|lezioni)"
RE_CHIUSURA_SCUOLE = re.compile(
    r"(?:chius\w*|sospension\w*|sospes\w*|interruzion\w*)(?:\s+[\w'’]+){0,5}?\s+" + _OGGETTO_SCUOLA
    + r"|" + _OGGETTO_SCUOLA + r"\w*(?:\s+[\w'’]+){0,3}?\s+(?:chius\w*|sospes\w*)"
)
# Chiusura "al traffico" presso una scuola: è viabilità, non chiusura delle scuole.
RE_VIABILITA = re.compile(r"traffico|circolazione|\bsosta\b|viabilit|transito|veicolar")
# Ambito generale esplicito.
RE_TUTTE = re.compile(
    r"ogni ordine|tutte le scuole|tutti gli istituti|tutti i plessi|intero territorio"
    r"|territorio comunale|tutte le istituzioni scolastiche|scuole cittadine|scuole comunali"
    r"|scuole di ogni|scuole pubbliche e private|scuole del comune|scuole di aversa"
)
# Indizi di una chiusura parziale (una scuola, un plesso, una sede).
RE_PARZIALE = re.compile(
    r"\b(?:della|alla|nella|la)\s+scuola\b|\b(?:il|del|al|nel)\s+plesso\b|\bplesso\b"
    r"|\b(?:dell'|dell’|l'|l’)istituto\b|\bdel\s+liceo\b|\bsede\b|\bsingol"
    r"|\bi\.?\s?c\.?\s|\bcircolo didattico\b"
)
# Motivo meteo/emergenza: con "le scuole" al plurale indica una chiusura cittadina.
RE_MOTIVO_GENERALE = re.compile(
    r"allerta|meteo|maltempo|avvers|precipitazion|vento|neve|protezione civile|emergenz"
)
# Revoca vera: "fino a revoca", "salvo revoca" ecc. NON sono revoche.
RE_FALSA_REVOCA = re.compile(r"(?:fino|sino|salvo|sino)\s+a(?:lla)?\s+(?:nuova\s+)?revoc\w*|salvo\s+revoc\w*")
RE_REVOCA = re.compile(r"revoc\w*|riapertura|riapr\w+")
RE_FINO_A_REVOCA = re.compile(
    r"(?:fino|sino)\s+a(?:lla)?\s+(?:revoc\w*|nuov\w+\s+(?:disposizion|comunicazion|ordinanz)\w*|divers\w+\s+disposizion\w*)"
)
# "n. 123 del 19/12/2026", "ordinanza del 19 dicembre": data dell'atto, non di efficacia.
RE_DATA_ATTO = re.compile(
    r"(?:\b(?:n\.?|nr\.?|numero|prot\.?)\s*\d+(?:\s*/\s*\d+)?\s+|\bordinanza\s+(?:sindacale\s+)?)"
    r"(?:del(?:l['’])?|in data)\s+(?:" + _DATA + r")"
)
RE_NUMERI_ATTO = re.compile(r"\b(?:n\.?|nr\.?|numero)\s*(\d+)")
# Durata massima di una chiusura "fino a revoca" senza revoca trovata.
GIORNI_MAX_FINO_A_REVOCA = 14


def _data(g, m, a, riferimento):
    anno = int(a) if a else riferimento.year
    try:
        d = datetime(anno, int(m), int(g)).date()
    except ValueError:
        return None
    if not a and (d - riferimento).days < -180:  # es. atto di dicembre per gennaio
        d = d.replace(year=d.year + 1)
    return d


def _date_singole(testo, riferimento):
    """Date citate nel testo: "12/11/2026", "12 novembre", "11 e 12 novembre"."""
    date = []
    for g, m, a in re.findall(r"\b(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})\b", testo):
        d = _data(g, m, a, riferimento)
        if d:
            date.append(d)
    pattern_mese = r"((?:\b\d{1,2}\s*(?:,|e|ed|/)?\s*)+)(" + "|".join(MESI) + r")(?:\s+(\d{4}))?"
    for giorni, mese, anno in re.findall(pattern_mese, testo):
        for g in re.findall(r"\d{1,2}", giorni):
            d = _data(g, MESI[mese], anno, riferimento)
            if d:
                date.append(d)
    return date


def _giorni_di_efficacia(testo, data_atto):
    """Giorni in cui l'atto ha effetto, dal solo testo dell'oggetto.

    Restituisce (giorni, aperto): `giorni` è l'insieme delle date citate, con i
    periodi "dal X al Y" espansi; `aperto` è la data da cui vale una chiusura
    "fino a revoca" (o None). La data dell'atto ("n. 12 del 19/12") è esclusa.
    """
    t = RE_DATA_ATTO.sub(" ", testo)
    giorni = set()
    # Periodi espliciti: "dal 21 al 23 dicembre", "dal 21/12/2026 al 23/12/2026", "dal 30 dicembre al 2 gennaio"
    pattern_periodo = re.compile(
        r"\bdal(?:l['’])?\s+(\d{1,2})(?:\s+(" + "|".join(MESI) + r")|[/.-](\d{1,2})[/.-](\d{4}))?(?:\s+(\d{4}))?"
        r"\s+(?:al(?:l['’])?|a|fino\s+al(?:l['’])?|sino\s+al(?:l['’])?)\s+"
        r"(\d{1,2})(?:\s+(" + "|".join(MESI) + r")|[/.-](\d{1,2})[/.-](\d{4}))(?:\s+(\d{4}))?"
    )
    for m in pattern_periodo.finditer(t):
        g1, mese1, mm1, aa1, a1, g2, mese2, mm2, aa2, a2 = m.groups()
        fine = _data(g2, MESI[mese2] if mese2 else mm2, aa2 or a2, data_atto)
        if fine is None:
            continue
        anno_esplicito = aa1 or a1
        inizio = _data(g1, MESI[mese1] if mese1 else (mm1 or fine.month), anno_esplicito or fine.year, data_atto)
        if inizio is not None and inizio > fine and not anno_esplicito:
            # "dal 30 dicembre al 2 gennaio": l'inizio è nell'anno precedente alla fine
            inizio = _data(inizio.day, inizio.month, inizio.year - 1, data_atto)
        if inizio is None or inizio > fine:
            continue
        if (fine - inizio).days <= 31:
            giorni.update(inizio + timedelta(days=i) for i in range((fine - inizio).days + 1))
        t = t.replace(m.group(0), " ")
    giorni.update(_date_singole(t, data_atto))

    aperto = None
    if RE_FINO_A_REVOCA.search(t):
        aperto = min(giorni) if giorni else data_atto
    return giorni, aperto


def _riguarda_chiusura_scuole(t):
    """True se il testo dispone la chiusura/sospensione di scuole (non al traffico)."""
    for m in RE_CHIUSURA_SCUOLE.finditer(t):
        if not RE_VIABILITA.search(m.group(0)):
            return True
    return False


def _ambito_generale(t):
    """True se la chiusura riguarda tutte le scuole della città."""
    if RE_TUTTE.search(t):
        return True
    if RE_PARZIALE.search(t):
        return False
    # "chiusura delle scuole per allerta meteo": plurale + motivo generale
    return bool(re.search(r"\bscuole\b|attivit\w*\s+didattich", t) and RE_MOTIVO_GENERALE.search(t))


def _valuta_atto(oggetto, data_atto, oggi):
    """Classifica un atto: dict con "tipo" ("chiusura" o "revoca"), "oggi",
    "domani", "generale", "numeri"; None se l'atto non riguarda le scuole.

    `oggetto` è il solo testo dell'atto (senza tipo, numero e data dell'albo).
    """
    t = oggetto.lower()
    if not _riguarda_chiusura_scuole(t):
        return None
    domani = oggi + timedelta(days=1)
    generale = _ambito_generale(t)
    numeri = set(RE_NUMERI_ATTO.findall(t))

    senza_false_revoche = RE_FALSA_REVOCA.sub(" ", t)
    if RE_REVOCA.search(senza_false_revoche):
        recente = 0 <= (oggi - data_atto).days <= 2
        return {"tipo": "revoca", "recente": recente, "generale": generale, "numeri": numeri}

    giorni, aperto = _giorni_di_efficacia(t, data_atto)
    if aperto is not None:
        fine = aperto + timedelta(days=GIORNI_MAX_FINO_A_REVOCA)
        attivo_oggi = aperto <= oggi <= fine
        attivo_domani = aperto <= domani <= fine
    elif giorni:
        attivo_oggi = oggi in giorni
        attivo_domani = domani in giorni
    else:
        # Nessuna data: vale solo se emesso oggi o ieri (per il giorno stesso).
        attivo_oggi = 0 <= (oggi - data_atto).days <= 1
        attivo_domani = False
    return {
        "tipo": "chiusura", "oggi": attivo_oggi, "domani": attivo_domani,
        "generale": generale, "numeri": numeri,
    }


def _atti_albo_pretorio(headers):
    """Atti in pubblicazione sull'albo pretorio: (testo mostrato, oggetto, data atto, link, numero)."""
    # Connessione breve: l'albo non risponde dagli IP esteri (es. runner GitHub)
    resp = requests.get(ALBO_URL, headers=headers, timeout=(8, 30))
    resp.raise_for_status()
    soup = BeautifulSoup(resp.content, "lxml")
    tabella = soup.find("table", id="tabella_risultati")
    if tabella is None or tabella.tbody is None:
        raise ValueError("tabella dell'albo pretorio non trovata")
    atti = []
    for riga in tabella.tbody.find_all("tr"):
        celle = [td.get_text(" ", strip=True) for td in riga.find_all("td")]
        if len(celle) < 7:
            continue
        tipo, numero, data_str, oggetto = celle[2], celle[3], celle[4], celle[5]
        try:
            data_atto = datetime.strptime(data_str, "%d/%m/%Y").date()
        except ValueError:
            continue
        link = riga.find("a", href=True)
        atti.append((
            f"{tipo} n. {numero} del {data_str}: {oggetto}",
            oggetto,
            data_atto,
            urljoin(ALBO_URL, link["href"]) if link else ALBO_URL,
            re.sub(r"\D", "", numero.split("/")[0]) or None,
        ))
    return atti


def _feed_sito_comune(url, headers):
    """Elementi di un feed RSS del sito del Comune: (testo mostrato, testo, data, link, None)."""
    resp = requests.get(url, headers=headers, timeout=30)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.content, "xml")
    # Una pagina HTML (es. manutenzione) con HTTP 200 non è un feed valido.
    if soup.find("rss") is None or soup.find("channel") is None:
        raise ValueError("la risposta non è un feed RSS")
    notizie = []
    for item in soup.find_all("item"):
        if not (item.title and item.pubDate):
            continue
        estratto = BeautifulSoup(item.description.text, "lxml").get_text(" ", strip=True) if item.description else ""
        data = parsedate_to_datetime(item.pubDate.text).astimezone(ROME).date()
        titolo = item.title.text.strip()
        notizie.append((
            titolo,
            f"{titolo} - {estratto}",
            data,
            item.link.text.strip() if item.link else url,
            None,
        ))
    return notizie


# Domini da cui può provenire il link di un'ordinanza (albo pretorio e sito del Comune).
DOMINI_COMUNE = ("aversa.nuvolapalitalsoft.it", "comune.aversa.ce.it")


def _link_comune(url):
    """L'URL se è https su un dominio del Comune, altrimenti None."""
    from urllib.parse import urlparse
    try:
        parti = urlparse(url)
    except (TypeError, ValueError):
        return None
    host = (parti.hostname or "").lower()
    if parti.scheme == "https" and any(host == d or host.endswith("." + d) for d in DOMINI_COMUNE):
        return url
    return None


def _stato_scuole(atti, oggi):
    """Decide lo stato delle scuole dagli atti letti.

    Restituisce (chiuse_oggi, chiuse_domani, avviso). Contano solo le chiusure
    generali; una revoca annulla una chiusura se ne cita il numero, oppure se è
    generale e successiva (o dello stesso giorno).
    """
    chiusure, revoche = [], []
    for mostrato, oggetto, data_atto, link, numero in atti:
        esito = _valuta_atto(oggetto, data_atto, oggi)
        if esito is None:
            continue
        voce = (data_atto, mostrato, link, numero, esito)
        if esito["tipo"] == "chiusura" and esito["generale"] and (esito["oggi"] or esito["domani"]):
            chiusure.append(voce)
        elif esito["tipo"] == "revoca" and esito["recente"]:
            revoche.append(voce)

    def revocata(chiusura):
        data_c, _, _, numero_c, _ = chiusura
        for data_r, testo_r, _, _, esito_r in revoche:
            if numero_c and numero_c in esito_r["numeri"]:
                print(f"🏫 Chiusura revocata: {testo_r}")
                return True
            if esito_r["generale"] and not esito_r["numeri"] and data_r >= data_c:
                print(f"🏫 Chiusura revocata: {testo_r}")
                return True
        return False

    valide = [c for c in chiusure if not revocata(c)]
    if not valide:
        return False, False, None
    chiuse_oggi = any(c[4]["oggi"] for c in valide)
    chiuse_domani = any(c[4]["domani"] for c in valide)
    # Avviso: l'atto più recente tra quelli che valgono per oggi (o, se nessuno, per domani)
    pertinenti = [c for c in valide if c[4]["oggi"]] or valide
    data_c, testo_c, link_c, _, _ = max(pertinenti, key=lambda c: c[0])
    print(f"🏫 Chiusura scuole trovata (oggi: {chiuse_oggi}, domani: {chiuse_domani}): {testo_c}")
    return chiuse_oggi, chiuse_domani, {"text": testo_c, "url": _link_comune(link_c)}


def check_aversa_school_status():
    """Verifica sulle fonti ufficiali del Comune se le scuole di Aversa sono chiuse.

    Restituisce (chiuse_oggi, chiuse_domani, avviso) dove avviso è {"text", "url"}
    dell'atto trovato, oppure None se nessuna fonte è leggibile.
    """
    oggi = datetime.now(ROME).date()

    atti, fonti_ok = [], 0
    fonti = (
        ("albo pretorio", _atti_albo_pretorio),
        ("novità sito Comune", lambda h: _feed_sito_comune(COMUNE_FEED_URL, h)),
        ("documenti sito Comune", lambda h: _feed_sito_comune(COMUNE_DOCUMENTI_URL, h)),
    )
    for nome, fonte in fonti:
        try:
            risultati = fonte(BROWSER_HEADERS)
            print(f"🏫 {nome}: {len(risultati)} atti/notizie letti")
            atti.extend(risultati)
            fonti_ok += 1
        except Exception as e:
            print(f"⚠️ Errore lettura {nome}: {e}")
    if fonti_ok == 0:
        return None
    return _stato_scuole(atti, oggi)


# Se nessuna fonte del Comune è leggibile si riusa l'ultimo stato solo se
# verificato da poco; altrimenti lo stato diventa "non disponibile" (null).
SCUOLE_MAX_ETA = timedelta(hours=3)


def _stato_scuole_precedente(adesso):
    """(chiuse_oggi, chiuse_domani, avviso, verificato_il) dall'ultimo alert.json,
    se verificato da meno di SCUOLE_MAX_ETA e nello stesso giorno; altrimenti stato ignoto."""
    ignoto = (None, None, None, None)
    try:
        with open("alert.json", encoding="utf-8") as f:
            precedente = json.load(f)
        verificato = datetime.fromisoformat(precedente["schools_checked_at"])
    except (OSError, ValueError, KeyError, TypeError):
        return ignoto
    if adesso - verificato > SCUOLE_MAX_ETA or verificato.date() != adesso.date():
        return ignoto
    return (
        precedente.get("schools_closed"),
        precedente.get("schools_closed_tomorrow"),
        precedente.get("schools_notice"),
        precedente["schools_checked_at"],
    )


def clean_weather_message(raw_message):
    if not raw_message:
        return "Bollettino meteo in aggiornamento."
    pattern = (
        r"(?i)(i quotidiani locali|i giornali|il comune|ordinanza).*?(chiusura|scuole).*?\."
    )
    cleaned = re.sub(pattern, "", raw_message).strip()
    return cleaned if cleaned else raw_message


def fetch_and_update_alert():
    print("Avvio aggiornamento dati allerte, meteo e scuole...")

    try:
        status, raw_message, weather_notice, upcoming_alert = get_campania_alert_status()
    except AlertSourceError as e:
        # Non sovrascrivere alert.json: resta pubblicato l'ultimo dato valido
        # e il workflow fallisce, rendendo l'errore visibile in GitHub Actions.
        print(f"❌ {e}")
        print("❌ alert.json NON aggiornato: resta valido l'ultimo stato pubblicato.")
        sys.exit(1)

    weather_data = get_aversa_open_meteo_forecast()
    
    print(f"📡 STATO FINALE ALLERTA: {status}")

    adesso = datetime.now(ROME)
    scuole = check_aversa_school_status()
    if scuole is None:
        # Fonti del Comune non raggiungibili: ultimo stato solo se recente, altrimenti ignoto.
        schools_closed, schools_closed_tomorrow, schools_notice, schools_checked_at = (
            _stato_scuole_precedente(adesso)
        )
        print("⚠️ Stato scuole non verificabile: "
              + ("riuso l'ultimo stato recente." if schools_checked_at else "pubblico stato non disponibile."))
    else:
        schools_closed, schools_closed_tomorrow, schools_notice = scuole
        schools_checked_at = adesso.isoformat(timespec="seconds")
    etichetta = {True: "CHIUSE", False: "APERTE", None: "NON DISPONIBILE"}
    print(f"🏫 Scuole oggi: {etichetta[schools_closed]}, domani: {etichetta[schools_closed_tomorrow]}")

    message = clean_weather_message(raw_message)

    # Struttura dati completa inviata alla PWA tramite alert.json
    alert_data = {
        "status": status,
        "message": message,
        "weather_notice": weather_notice,
        # Allerta regionale già emessa ma non ancora in vigore (oppure null)
        "upcoming_alert": upcoming_alert,
        "weather_summary": weather_data["weather_desc"],
        "temperature": weather_data["temp_current"],
        "temp_max": weather_data["temp_max"],
        "temp_min": weather_data["temp_min"],
        "wind_speed": weather_data["wind_speed"],
        # true/false, oppure null se nessuna fonte del Comune è leggibile
        "schools_closed": schools_closed,
        "schools_closed_tomorrow": schools_closed_tomorrow,
        "schools_notice": schools_notice,
        "schools_checked_at": schools_checked_at,
        "updated_at": adesso.strftime("%d/%m/%Y, %H:%M:%S"),
        # Per il controllo dell'età dei dati nell'app (dati vecchi = avviso)
        "updated_at_iso": adesso.isoformat(timespec="seconds"),
    }

    # Scrittura su file temporaneo, verifica e sostituzione: alert.json non resta
    # mai a metà. Un errore fa fallire il workflow (niente commit di un file rotto).
    temporaneo = "alert.json.tmp"
    try:
        with open(temporaneo, "w", encoding="utf-8") as f:
            json.dump(alert_data, f, ensure_ascii=False, indent=2)
            f.write("\n")
        with open(temporaneo, encoding="utf-8") as f:
            if json.load(f).get("status") != status:
                raise ValueError("contenuto scritto diverso da quello atteso")
        os.replace(temporaneo, "alert.json")
        print("✅ File alert.json generato con previsioni e allerte!")
    except (OSError, ValueError) as e:
        print(f"❌ Errore durante il salvataggio di alert.json: {e}")
        try:
            os.remove(temporaneo)
        except OSError:
            pass
        sys.exit(1)


if __name__ == "__main__":
    fetch_and_update_alert()
