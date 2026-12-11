import streamlit as st
import datetime
import pandas as pd
import os
import calendar
import math
import altair as alt
import sqlite3
import pytz
import smtplib
import importlib
import hashlib
import secrets
import re
import base64
import json
import time
import urllib.parse
import urllib.request
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from io import BytesIO


def _load_optional_dependency(module_name):
    """Carica una dipendenza opzionale senza bloccare l'app se manca."""
    try:
        return importlib.import_module(module_name)
    except ImportError:
        return None


try:
    autorefresh_module = _load_optional_dependency("streamlit_autorefresh")
    if autorefresh_module is not None:
        st_autorefresh = autorefresh_module.st_autorefresh
    else:
        def st_autorefresh(*_args, **_kwargs):
            return None
except Exception:
    def st_autorefresh(*_args, **_kwargs):
        return None


try:
    reportlab_pagesizes = _load_optional_dependency("reportlab.lib.pagesizes")
    reportlab_styles = _load_optional_dependency("reportlab.lib.styles")
    reportlab_units = _load_optional_dependency("reportlab.lib.units")
    reportlab_platypus = _load_optional_dependency("reportlab.platypus")
    reportlab_lib = _load_optional_dependency("reportlab.lib")
    if reportlab_pagesizes and reportlab_styles and reportlab_units and reportlab_platypus and reportlab_lib:
        letter = reportlab_pagesizes.letter
        A4 = reportlab_pagesizes.A4
        landscape = reportlab_pagesizes.landscape
        getSampleStyleSheet = reportlab_styles.getSampleStyleSheet
        ParagraphStyle = reportlab_styles.ParagraphStyle
        inch = reportlab_units.inch
        SimpleDocTemplate = reportlab_platypus.SimpleDocTemplate
        Table = reportlab_platypus.Table
        TableStyle = reportlab_platypus.TableStyle
        Paragraph = reportlab_platypus.Paragraph
        Spacer = reportlab_platypus.Spacer
        PageBreak = reportlab_platypus.PageBreak
        Image = reportlab_platypus.Image
        colors = reportlab_lib.colors
        PDF_AVAILABLE = True
    else:
        PDF_AVAILABLE = False
        letter = A4 = landscape = None
        getSampleStyleSheet = ParagraphStyle = None
        inch = None
        SimpleDocTemplate = Table = TableStyle = Paragraph = Spacer = PageBreak = Image = None
        colors = None
except Exception:
    PDF_AVAILABLE = False
    letter = A4 = landscape = None
    getSampleStyleSheet = ParagraphStyle = None
    inch = None
    SimpleDocTemplate = Table = TableStyle = Paragraph = Spacer = PageBreak = Image = None
    colors = None

try:
    PIL_Image = _load_optional_dependency("PIL.Image")
    PIL_AVAILABLE = PIL_Image is not None
except Exception:
    PIL_Image = None
    PIL_AVAILABLE = False

# --- CONFIGURAZIONE DATABASE SQLite ---
DB_FILE = "timbrature_aziendali.db"
DB_TIMEOUT = 30  # Timeout connessione database in secondi
TIMEZONE = pytz.timezone('Europe/Rome')  # Configurare il fuso orario appropriato

# --- CONNESSIONE AL DATABASE: file locale o database esterno persistente ---
# Di default Timbra usa il file SQLite locale DB_FILE, esattamente come sempre: va
# benissimo per l'uso in locale, per i test e per un hosting con disco persistente
# (es. un server/VPS proprio). Su un hosting SENZA disco persistente (es. Streamlit
# Community Cloud, dove ogni riavvio/redeploy dell'app cancella i file locali creati
# dall'app, .db incluso), il file locale verrebbe perso periodicamente: in quel caso va
# configurato un database esterno persistente (es. Turso, compatibile con SQLite),
# impostando le variabili TURSO_DATABASE_URL e TURSO_AUTH_TOKEN come variabili
# d'ambiente o come "Secrets" dell'app su Streamlit Community Cloud. Quando sono
# presenti, Timbra si collega automaticamente lì invece che al file locale: nessun
# altro codice va cambiato.
# NOTA - pacchetto Python del client Turso: qui si usa "libsql" (pacchetto ufficiale
# "tursodatabase/libsql-python", installabile con "pip install libsql"), che offre
# un'interfaccia sincrona identica a sqlite3 (connect/cursor/execute/commit, usabile
# con "with conn:"). È stato scelto dopo un test pratico con un database Turso reale:
# un'altra libreria candidata, "turso_serverless", si è rivelata inaffidabile (errore
# nella verifica del token di autenticazione reale: "JWT error: Base64 error"), mentre
# "libsql" si è confermata quella attivamente mantenuta e consigliata nella
# documentazione ufficiale di Turso per una connessione remota sincrona. Prima di ogni
# nuovo deploy conviene comunque rilanciare lo script di test "test_connessione_turso.py"
# fornito a parte, per riconfermare che tutto funzioni ancora con la versione della
# libreria disponibile in quel momento.
_turso_client_module = None
_turso_client_module_caricato = False

def _load_turso_client():
    """Carica il modulo client di Turso (senza bloccare l'app se non è installato: serve
    solo quando è configurato un database esterno)."""
    global _turso_client_module, _turso_client_module_caricato
    if not _turso_client_module_caricato:
        _turso_client_module = _load_optional_dependency("libsql")
        _turso_client_module_caricato = True
    return _turso_client_module

def get_turso_config():
    """Restituisce (url, auth_token) se è configurato un database Turso esterno
    (variabili d'ambiente o Secrets di Streamlit), altrimenti (None, None)."""
    url = os.getenv("TURSO_DATABASE_URL")
    token = os.getenv("TURSO_AUTH_TOKEN")
    if not url:
        try:
            url = st.secrets.get("TURSO_DATABASE_URL")
            token = st.secrets.get("TURSO_AUTH_TOKEN")
        except Exception:
            pass
    return (url, token) if url else (None, None)

class _ConnessioneSqliteConChiusuraAutomatica(sqlite3.Connection):
    """Sottoclasse di sqlite3.Connection usata come 'factory' in db_connect():
    quando la connessione viene usata come context manager ("with db_connect()
    as conn:"), dopo il commit/rollback automatico già offerto da
    sqlite3.Connection.__exit__ chiude anche la connessione stessa (.close()),
    invece di lasciarla aperta in memoria fino al passaggio del garbage
    collector. Usata nelle centinaia di punti del codice che aprono il
    database con "with db_connect() as conn:" e non chiamano .close()
    esplicitamente, per evitare un accumulo di connessioni/file descriptor
    aperti nel tempo. Chi invece chiama db_connect() direttamente (senza
    "with", es. in alcuni test) continua a dover chiudere la connessione da
    sé, come prima: il comportamento cambia solo per l'uso come context
    manager."""
    def __exit__(self, tipo_exc, valore_exc, traceback_exc):
        try:
            return super().__exit__(tipo_exc, valore_exc, traceback_exc)
        finally:
            self.close()

class _ConnessioneTursoConChiusuraAutomatica:
    """Avvolge la connessione del client Turso ('libsql') per garantire che,
    quando viene usata come context manager ("with db_connect() as conn:"),
    venga chiusa (.close()) dopo il commit/rollback - esattamente come fa
    _ConnessioneSqliteConChiusuraAutomatica per il file locale, risolvendo lo
    stesso problema di connessioni che restavano aperte in memoria. Ogni
    attributo o metodo non gestito qui viene delegato alla connessione reale,
    quindi per il resto si comporta in modo identico alla connessione Turso
    originale (stesso oggetto cursore, stesse query, ecc.)."""
    __slots__ = ("_conn",)

    def __init__(self, conn):
        self._conn = conn

    def __getattr__(self, nome):
        return getattr(self._conn, nome)

    def __enter__(self):
        if hasattr(self._conn, "__enter__"):
            self._conn.__enter__()
        return self

    def __exit__(self, tipo_exc, valore_exc, traceback_exc):
        try:
            if hasattr(self._conn, "__exit__"):
                return self._conn.__exit__(tipo_exc, valore_exc, traceback_exc)
            if tipo_exc is None and hasattr(self._conn, "commit"):
                self._conn.commit()
            elif hasattr(self._conn, "rollback"):
                self._conn.rollback()
        finally:
            if hasattr(self._conn, "close"):
                self._conn.close()

def db_connect():
    """Apre una connessione al database, da usare al posto di sqlite3.connect(...) in
    tutto il codice: se è configurato un database Turso esterno la usa (persistente
    anche su hosting senza disco persistente), altrimenti apre il file SQLite locale
    DB_FILE come sempre. La connessione restituita, se usata come context manager
    ("with db_connect() as conn:"), si chiude automaticamente (.close()) all'uscita
    del blocco "with", per non accumulare connessioni/file descriptor aperti ad ogni
    chiamata (vedi _ConnessioneSqliteConChiusuraAutomatica e
    _ConnessioneTursoConChiusuraAutomatica)."""
    url, token = get_turso_config()
    if url:
        turso = _load_turso_client()
        if turso is None:
            raise RuntimeError(
                "TURSO_DATABASE_URL è configurato ma la libreria client di Turso "
                "(libsql) non è installata: aggiungila a requirements.txt "
                "('pip install libsql') o correggi _load_turso_client() se il "
                "nome del pacchetto risultasse cambiato (vedi il commento sopra)."
            )
        return _ConnessioneTursoConChiusuraAutomatica(turso.connect(url, auth_token=token))
    return sqlite3.connect(DB_FILE, timeout=DB_TIMEOUT, factory=_ConnessioneSqliteConChiusuraAutomatica)

def db_error_classes(nome_eccezione):
    """Classi di eccezione da usare in 'except' per gli errori del database (es.
    'IntegrityError', 'OperationalError'), valide sia per il file SQLite locale sia per
    il client di un database esterno come Turso, che pur seguendo lo standard DB-API di
    Python può sollevare proprie classi di eccezione invece di quelle di sqlite3."""
    classi = [getattr(sqlite3, nome_eccezione)]
    turso = _load_turso_client()
    if turso is not None and hasattr(turso, nome_eccezione):
        classi.append(getattr(turso, nome_eccezione))
    return tuple(classi)

def db_migration_error_classes():
    """Classi di eccezione da ignorare nelle guardie di migrazione 'ALTER TABLE ADD
    COLUMN ... già esistente' in init_db(). Con il file SQLite locale basta
    OperationalError, ma verificato con un database Turso reale il client 'libsql'
    segnala il tentativo di aggiungere una colonna già esistente con un semplice
    ValueError invece che con un'eccezione OperationalError: quando è configurato
    Turso viene quindi ignorato anche quello."""
    classi = list(db_error_classes("OperationalError"))
    if get_turso_config()[0]:
        classi.append(ValueError)
    return tuple(classi)

# Ferie/permessi annuali di default, usati come punto di partenza per ogni livello
# CCNL in "livelli_ferie_permessi" e come fallback per chi non ha un livello impostato.
DEFAULT_FERIE_GIORNI = 20
DEFAULT_PERMESSO_ORE = 16.0
DEFAULT_COSTO_ORARIO = 25.0  # €/h di partenza per il costo del personale per livello (da personalizzare)
# Categoria del dipendente: il costo orario dipende da livello CCNL + categoria (un impiegato e un
# operaio dello stesso livello costano all'azienda in modo diverso).
CATEGORIE_DIPENDENTE = ["Operaio", "Impiegato"]
DEFAULT_CATEGORIA = "Impiegato"

def categoria_valida(valore):
    """'Operaio' o 'Impiegato' (anche da testo scritto a mano o vuoto: in quel caso la categoria di partenza)."""
    testo = str(valore or "").strip().lower()
    if testo.startswith("operai"):
        return "Operaio"
    if testo.startswith("impiegat"):
        return "Impiegato"
    return DEFAULT_CATEGORIA
ORE_ORDINARIE_GIORNALIERE = 8.0  # Soglia oltre la quale le ore lavorate in un giorno sono straordinario
# Arrotondamento alla mezz'ora richiesto dall'ufficio paghe: "vicino" = alla mezz'ora
# più vicina (0.25 e 0.75 salgono: 0.25 -> 0.5), "difetto" = sempre per difetto,
# "eccesso" = sempre per eccesso. Basta cambiare questo valore per cambiare la regola
# ovunque (cartellino, totali, riepilogo HR, PDF).
ARROTONDAMENTO_MEZZ_ORA = "vicino"

def arrotonda_mezz_ora(ore):
    """Ore decimali arrotondate alla mezz'ora (vedi ARROTONDAMENTO_MEZZ_ORA):
    0.64 -> 0.5, 1.39 -> 1.5, 7.86 -> 8.0. Lavora sui mezz'ore interi per evitare
    gli errori dei decimali."""
    try:
        ore = float(ore)
    except (TypeError, ValueError):
        return 0.0
    if ore != ore or ore <= 0:  # NaN o non positivo
        return 0.0
    mezz_ore = ore * 2
    if ARROTONDAMENTO_MEZZ_ORA == "difetto":
        n = math.floor(mezz_ore + 1e-9)
    elif ARROTONDAMENTO_MEZZ_ORA == "eccesso":
        n = math.ceil(mezz_ore - 1e-9)
    else:
        n = math.floor(mezz_ore + 0.5 + 1e-9)
    return n / 2

def formato_ore_portale(ore_decimali):
    """Ore nel formato del portale paghe: ORE,MINUTI (sessagesimale) e non ore
    decimali. 8.5 ore (8 ore e mezza) -> '8,30'; 9.0 -> '9,00'; 0.5 -> '0,30'. Il
    portale legge la parte dopo la virgola come minuti: scrivere 8,5 verrebbe
    letto come 8 ore e 50 minuti."""
    try:
        minuti = int(round(float(ore_decimali) * 60))
    except (TypeError, ValueError):
        minuti = 0
    minuti = max(minuti, 0)
    return f"{minuti // 60},{minuti % 60:02d}"

# Orario di fine giornata "tipo" di fallback, usato per chi non ha ancora impostato il
# proprio in "Area Personale": se un dipendente dimentica di timbrare l'Uscita (o di
# chiudere una fase) e la timbratura di chiusura arriva un giorno diverso da quello di
# apertura (o non arriva affatto), il conteggio delle ore si ferma automaticamente a
# quest'orario invece di usare l'orario di chiusura reale, molto più tardi/sbagliato
# (vedi compute_costi_fasi_commessa).
DEFAULT_ORARIO_FINE_GIORNATA = "18:00"
DEFAULT_ORARIO_FINE_GIORNATA_TIME = datetime.datetime.strptime(DEFAULT_ORARIO_FINE_GIORNATA, "%H:%M").time()

# Pausa pranzo "abituale": se in un giorno lavorato un dipendente non ha timbrato la
# pausa pranzo (Inizio Pausa + Fine Pausa), le ore di quel giorno vengono ridotte
# della parte di pausa abituale che cade dentro il suo orario di lavoro (richiesta
# di Marco: "se non vedo timbratura della pausa pranzo la calcoli di default").
# Ogni dipendente (tranne l'admin) imposta la propria in Area Personale; fino ad
# allora vale questa fascia di default.
DEFAULT_PAUSA_PRANZO_INIZIO = "12:00"
DEFAULT_PAUSA_PRANZO_FINE = "13:00"

# Stime di partenza per la sezione "Sostenibilità": quanto risparmia (in costi di
# gestione ufficio) e quanta CO2 evita l'azienda per ogni ora di smart working invece
# che in presenza. Sono stime esterne (Osservatorio Smart Working del Politecnico di
# Milano / osservatori.net), non calcolate sui dati reali dell'azienda: vanno
# personalizzate da "Sostenibilità" in base ai costi energetici e alla situazione
# reale dell'ufficio.
# - Risparmio energetico: ~500 €/anno per postazione -> /~1600 ore lavorative annue
# - CO2: ~50 kg/anno per dipendente con 2 giorni/settimana di smart working
#   -> /(2gg * ~46 settimane lavorative * 8h/giorno) = /736 ore
DEFAULT_COSTO_ORARIO_UFFICIO_EVITATO = 0.31  # €/h di smart working
DEFAULT_CO2_KG_ORARIO_EVITATO = 0.07  # kg CO2/h di smart working

# Fattore di emissione medio (kg CO2/km) usato per stimare la CO2 evitata dal mancato
# tragitto casa-lavoro nei giorni di smart working, quando il dipendente ha impostato la
# propria distanza casa-lavoro in "Area Personale". Valore di partenza: media nazionale
# 2022 delle emissioni reali su strada dell'intero parco auto italiano (161,7 g CO2/km),
# secondo i dati ISPRA (indicatoriambientali.isprambiente.it). Non tiene conto del mezzo
# realmente usato da ciascun dipendente (auto, moto, mezzi pubblici, bici): personalizza
# il valore da "Sostenibilità" se hai un dato più preciso per la tua azienda.
DEFAULT_CO2_KG_PER_KM_PENDOLARISMO = 0.162

# --- SICUREZZA PASSWORD ---
# Le password NON vengono più salvate in chiaro nel database: vengono trasformate
# con PBKDF2-HMAC-SHA256 + salt casuale per utente prima di essere salvate.
PASSWORD_HASH_ITERATIONS = 200_000

def hash_password(password, salt=None):
    """Genera un hash sicuro (salt$hash in esadecimale) per una password in chiaro."""
    if salt is None:
        salt = secrets.token_hex(16)
    pwd_hash = hashlib.pbkdf2_hmac('sha256', password.encode('utf-8'), bytes.fromhex(salt), PASSWORD_HASH_ITERATIONS)
    return f"{salt}${pwd_hash.hex()}"

def verify_password(password, stored_value):
    """Verifica una password rispetto al valore salvato (hash salt$hash)."""
    if not stored_value or "$" not in stored_value:
        return False
    salt, hash_hex = stored_value.split("$", 1)
    try:
        expected = hashlib.pbkdf2_hmac('sha256', password.encode('utf-8'), bytes.fromhex(salt), PASSWORD_HASH_ITERATIONS)
    except ValueError:
        return False
    return secrets.compare_digest(expected.hex(), hash_hex)

def is_legacy_plaintext_password(stored_value):
    """Le password già hashate hanno sempre la forma 'salt$hash'; se manca il
    separatore, si tratta di una password salvata in chiaro dalle versioni precedenti."""
    return bool(stored_value) and "$" not in stored_value

# Macro-fasi standard del processo produttivo: ogni fase di ogni commessa appartiene
# a una di queste (scelta dall'admin quando crea la fase, MAI un testo libero), che
# raggruppa le sottofasi specifiche della commessa (es. "Sviluppo Software" può avere
# le sottofasi "Firmware PLC", "Interfaccia HMI", ...). Ogni macro-fase corrisponde a
# un reparto preciso (vedi macro_fase_reparto/get_mappa_macro_fase_reparto): è quel
# reparto a decidere chi può timbrare o cambiare lo stato delle sue sottofasi.
MACRO_FASI_DISPONIBILI = [
    "Progettazione Meccanica", "Progettazione Elettrica", "Sviluppo Software",
    "Test Software", "Messa in Servizio", "Collaudo", "Avviamento",
    "Gestione Costi", "Approvvigionamento Materiale", "Gestione Magazzino",
    "Montaggio", "Cablaggio", "Gestione Fornitori", "Gestione Contratti",
]

# Voce sempre disponibile a tutti nella pagina 'Timbrature', per registrare
# un'attività che non riguarda nessuna commessa specifica (es. pulizie,
# riunioni, manutenzione reparto) - richiesta di Marco: "se un dipendente
# vuole timbrare un'attività che non c'è puoi aggiungere una voce varie?".
# Non è una commessa vera (non esiste nella tabella commesse/fasi_commessa),
# quindi non compare nella pagina Costi né nella Pianificazione/Gantt per
# commessa: resta però visibile come una normale "commessa" nei riepiloghi
# ore-per-commessa già esistenti (Riepilogo personale, report PDF), dato che
# quelli si basano sulle timbrature reali, non sull'anagrafica delle commesse.
ATTIVITA_VARIE = "Varie"

# "Attività di reparto": attività fisse di un reparto che non appartengono a nessuna
# commessa (es. fatturazione in Amministrazione, ricevimento merci in Magazzino),
# richieste da Marco perché non tutti i reparti lavorano per commessa. Come 'Varie'
# non esistono in commesse/fasi_commessa: la timbratura ha Commessa = ATTIVITA_REPARTO
# e Fase = nome dell'attività scelta da un elenco per reparto (tabella fasi_area,
# gestita da admin e responsabile). Non entrano nei costi/produttività delle commesse.
ATTIVITA_REPARTO = "Attività di reparto"

# Elenchi di partenza, caricati UNA volta sola al primo avvio (vedi init_db) e poi
# modificabili liberamente: gli altri reparti partono senza attività fisse e i loro
# utenti continuano a usare 'Varie' finché il responsabile non ne aggiunge.
ATTIVITA_REPARTO_PREDEFINITE = {
    "Amministrazione": [
        "Fatturazione e contabilità", "Ordini clienti e conferme d'ordine", "Acquisti e ordini ai fornitori",
        "Paghe, presenze e ferie", "Banche, pagamenti e solleciti",
        "Pratiche e documenti (dogana, estero, assicurazioni)", "Segreteria e centralino", "Riunioni e formazione",
    ],
    "Automazione": [
        "Corsi e formazione", "Modifica librerie e blocchi standard", "Sviluppo standard PLC / HMI",
        "Template e documentazione standard", "Supporto interno e consulenza", "Test e prove in laboratorio",
        "Backup, archivio progetti e licenze software", "Riunioni",
    ],
    "Magazzino": [
        "Ricevimento merci e controllo bolle", "Stoccaggio e riordino a scaffale", "Prelievi e preparazione ordini",
        "Spedizioni e carico automezzi", "Inventario", "Gestione ricambi",
        "Materiale di consumo, utensili e DPI", "Manutenzione carrelli e pulizia",
    ],
}

# Fase "Assistenza", richiesta da Marco: "se devo fare un'assistenza non posso
# timbrare come assistenza nelle commesse. Vorrei poter timbrare la fase
# assistenza per ogni commessa". A differenza di 'Varie' è legata a una commessa
# vera, ma non è una fase pianificata dall'admin (nessuna riga in fasi_commessa,
# nessuna ora stimata): è una fase "virtuale" sempre disponibile su OGNI
# commessa, anche già Completata o In pausa (l'assistenza si fa tipicamente a
# impianto consegnato). Le sue ore compaiono comunque nella pagina Costi, come
# riga extra della commessa (vedi compute_costi_fasi_commessa).
FASE_ASSISTENZA = "Assistenza"

# Altre due fasi "virtuali" sullo stesso modello, richieste da Marco per Automazione:
# "Ricambi su commessa" e "Manuali su commessa" (es. gestione ricambi di un impianto,
# stesura del manuale operatore). Come l'Assistenza sono sempre timbrabili su OGNI
# commessa, senza riga in fasi_commessa né ore stimate, e le loro ore compaiono nella
# pagina Costi come riga extra della commessa.
FASE_RICAMBI = "Ricambi"
FASE_MANUALI = "Manuali"
# Fasi virtuali: nome -> (etichetta nel selettore di timbratura, domanda sulla commessa,
# reparti che la vedono; None = tutti i reparti).
FASI_VIRTUALI_COMMESSA = {
    FASE_ASSISTENZA: ("🛠️ Assistenza su commessa", "🏗️ Commessa su cui fai assistenza", None),
    FASE_RICAMBI: ("🔩 Ricambi su commessa", "🏗️ Commessa per cui gestisci i ricambi", ("Automazione",)),
    FASE_MANUALI: ("📘 Manuali su commessa", "🏗️ Commessa di cui scrivi il manuale", ("Automazione",)),
}

def fasi_virtuali_per_reparto(area):
    """Nomi delle fasi virtuali (Assistenza, Ricambi, Manuali) timbrabili da un
    dipendente di questo reparto, nell'ordine di FASI_VIRTUALI_COMMESSA."""
    return [nome for nome, (_etichetta, _domanda, reparti) in FASI_VIRTUALI_COMMESSA.items()
            if reparti is None or any(_stesso_reparto(area, r) for r in reparti)]

@st.cache_resource
def init_db():
    """Inizializza il database e crea le tabelle se non esistono. Il decoratore
    'cache_resource' fa sì che questa funzione venga eseguita una sola volta
    all'avvio dell'app (o dopo un riavvio/redeploy), invece che ad ogni singola
    interazione dell'utente come farebbe normalmente Streamlit: con un database
    remoto come Turso questo evita una ventina di operazioni di rete inutili ad ogni
    clic, ed è il motivo principale per cui l'app era diventata lenta."""
    with db_connect() as conn:
        c = conn.cursor()
        # Migliora la concorrenza quando più dipendenti usano l'app contemporaneamente.
        # Hanno senso solo per il file SQLite locale: un database esterno come Turso
        # gestisce la concorrenza lato server, e potrebbe non supportare queste PRAGMA.
        if not get_turso_config()[0]:
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("PRAGMA busy_timeout=30000")

        # Tabella Utenti - AGGIUNTO RUOLO INTERMEDIO
        c.execute('''CREATE TABLE IF NOT EXISTS utenti (
                        username TEXT PRIMARY KEY,
                        nome TEXT,
                        password TEXT,
                        role TEXT,
                        area TEXT,
                        posizione TEXT,
                        responsabile_area TEXT DEFAULT NULL,
                        colore TEXT DEFAULT '#4fa8ff',
                        livello TEXT DEFAULT '',
                        data_assunzione TEXT DEFAULT '',
                        codice_fiscale TEXT DEFAULT '',
                        data_nascita TEXT DEFAULT '',
                        distanza_km REAL DEFAULT 0,
                        orario_fine_giornata TEXT DEFAULT '',
                        pausa_pranzo_inizio TEXT DEFAULT '',
                        pausa_pranzo_fine TEXT DEFAULT '',
                        email TEXT DEFAULT '',
                        categoria TEXT DEFAULT 'Impiegato'
                    )''')

        # Migrazione: aggiungi le colonne livello (inquadramento CCNL), data di
        # assunzione e i dati dell'Area Personale (codice fiscale, data di nascita,
        # distanza casa-lavoro, orario di fine giornata) se il DB esisteva già prima
        # di queste versioni
        for colonna_utente, tipo_colonna in [
            ("livello", "TEXT DEFAULT ''"), ("data_assunzione", "TEXT DEFAULT ''"),
            ("codice_fiscale", "TEXT DEFAULT ''"), ("data_nascita", "TEXT DEFAULT ''"),
            ("distanza_km", "REAL DEFAULT 0"), ("orario_fine_giornata", "TEXT DEFAULT ''"),
            ("pausa_pranzo_inizio", "TEXT DEFAULT ''"), ("pausa_pranzo_fine", "TEXT DEFAULT ''"),
            ("email", "TEXT DEFAULT ''"),
            ("categoria", "TEXT DEFAULT 'Impiegato'"),     # operaio / impiegato (esistenti: Impiegato)
        ]:
            try:
                c.execute(f"ALTER TABLE utenti ADD COLUMN {colonna_utente} {tipo_colonna}")
                conn.commit()
            except db_migration_error_classes():
                pass  # Colonna già esistente

        # Tabella Livelli CCNL - ferie/permessi annuali e costo orario per livello di
        # inquadramento (nel settore metalmeccanico il livello incide sulla paga, non
        # sulle ferie/permessi previsti dal CCNL; qui però è l'azienda a impostare i
        # propri valori per livello, configurabili liberamente dall'admin).
        c.execute('''CREATE TABLE IF NOT EXISTS livelli_ferie_permessi (
                        livello TEXT PRIMARY KEY,
                        ferie_giorni_anno REAL NOT NULL,
                        permesso_ore_anno REAL NOT NULL,
                        costo_orario REAL NOT NULL DEFAULT 25.0,
                        costo_orario_operaio REAL
                    )''')
        # Migrazione: aggiungi la colonna costo_orario se la tabella esisteva già
        try:
            c.execute(f"ALTER TABLE livelli_ferie_permessi ADD COLUMN costo_orario REAL NOT NULL DEFAULT {DEFAULT_COSTO_ORARIO}")
            conn.commit()
        except db_migration_error_classes():
            pass  # Colonna già esistente
        # Valori di partenza per i livelli standard del CCNL Metalmeccanico Industria
        # (uguali per tutti come punto di partenza: l'admin li personalizza da
        # "Gestione Utenti DB" -> "Livelli CCNL"). Il costo orario NON è un dato
        # ufficiale del CCNL: è solo un valore di partenza da correggere con il costo
        # aziendale reale del personale per livello.
        for livello_default in ["1", "2", "3", "3S", "4", "5", "5S", "6", "7"]:
            c.execute("INSERT OR IGNORE INTO livelli_ferie_permessi (livello, ferie_giorni_anno, permesso_ore_anno, costo_orario) VALUES (?,?,?,?)",
                      (livello_default, DEFAULT_FERIE_GIORNI, DEFAULT_PERMESSO_ORE, DEFAULT_COSTO_ORARIO))
        # Costo orario per categoria: 'costo_orario' è quello degli IMPIEGATI (i valori già impostati),
        # 'costo_orario_operaio' quello degli operai. Dove manca si parte dallo stesso valore degli
        # impiegati, così i costi di prima non cambiano finché non lo modifichi.
        try:
            c.execute("ALTER TABLE livelli_ferie_permessi ADD COLUMN costo_orario_operaio REAL")
            conn.commit()
        except db_migration_error_classes():
            pass  # Colonna già esistente
        c.execute("UPDATE livelli_ferie_permessi SET costo_orario_operaio = costo_orario WHERE costo_orario_operaio IS NULL")
        conn.commit()

        # Tabella Sostenibilità - parametri (personalizzabili) per stimare risparmio
        # energetico e CO2 evitata dallo smart working; riga singola (id=1).
        c.execute('''CREATE TABLE IF NOT EXISTS impostazioni_sostenibilita (
                        id INTEGER PRIMARY KEY CHECK (id = 1),
                        costo_orario_ufficio_evitato REAL NOT NULL,
                        co2_kg_orario_evitato REAL NOT NULL,
                        co2_kg_per_km_pendolarismo REAL NOT NULL DEFAULT 0.162
                    )''')
        # Migrazione: aggiungi il fattore di emissione per il tragitto casa-lavoro se la
        # tabella esisteva già prima di questa versione
        try:
            c.execute(f"ALTER TABLE impostazioni_sostenibilita ADD COLUMN co2_kg_per_km_pendolarismo REAL NOT NULL DEFAULT {DEFAULT_CO2_KG_PER_KM_PENDOLARISMO}")
            conn.commit()
        except db_migration_error_classes():
            pass  # Colonna già esistente
        c.execute("INSERT OR IGNORE INTO impostazioni_sostenibilita (id, costo_orario_ufficio_evitato, co2_kg_orario_evitato, co2_kg_per_km_pendolarismo) VALUES (1, ?, ?, ?)",
                  (DEFAULT_COSTO_ORARIO_UFFICIO_EVITATO, DEFAULT_CO2_KG_ORARIO_EVITATO, DEFAULT_CO2_KG_PER_KM_PENDOLARISMO))

        c.execute('''CREATE TABLE IF NOT EXISTS fasi_area (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        area TEXT NOT NULL,
                        fase TEXT NOT NULL,
                        UNIQUE(area, fase)
                    )''')
        # Marcatore degli elenchi di partenza già caricati (vedi
        # _precarica_attivita_reparto): evita che le voci tolte dall'utente ricompaiano.
        c.execute('''CREATE TABLE IF NOT EXISTS attivita_reparto_precompilate (area TEXT PRIMARY KEY)''')
        conn.commit()

        # Tabella Commesse - creabili solo dall'admin
        c.execute('''CREATE TABLE IF NOT EXISTS commesse (
                        nome TEXT PRIMARY KEY,
                        descrizione TEXT,
                        cliente TEXT,
                        tipologia_impianto TEXT,
                        anno_produzione INTEGER,
                        paese TEXT,
                        creata_da TEXT,
                        data_creazione TEXT
                    )''')

        # Migrazione: aggiungi le colonne anagrafiche se il DB esisteva già prima di questa versione
        for colonna_commessa, tipo_colonna in [("cliente", "TEXT"), ("tipologia_impianto", "TEXT"), ("anno_produzione", "INTEGER"), ("paese", "TEXT"),
                                                ("priorita", "TEXT"), ("stato", "TEXT"), ("data_inizio_lavori", "TEXT"),
                                                # Impianto: dove si trova lo stabilimento (indirizzo, coordinate trovate da
                                                # OpenStreetMap) e, calcolata una sola volta, la distanza in auto dalla sede.
                                                ("nome_impianto", "TEXT"), ("indirizzo_impianto", "TEXT"), ("lat", "REAL"), ("lon", "REAL"),
                                                ("dist_sede_km", "REAL"), ("dist_sede_ore", "REAL"), ("dist_sede_rif", "TEXT"),
                                                ("dist_sede_percorso", "INTEGER"),
                                                # Valore (venduto) della commessa in euro, facoltativo: serve ai grafici di marginalita'.
                                                ("valore_euro", "REAL")]:
            try:
                c.execute(f"ALTER TABLE commesse ADD COLUMN {colonna_commessa} {tipo_colonna}")
                conn.commit()
            except db_migration_error_classes():
                pass  # Colonna già esistente

        # Impostazioni generali chiave/valore (es. indirizzo e coordinate della sede aziendale).
        c.execute('''CREATE TABLE IF NOT EXISTS impostazioni_generali (chiave TEXT PRIMARY KEY, valore TEXT)''')

        # Centro notifiche dentro l'app (la campanella): una riga per destinatario.
        c.execute('''CREATE TABLE IF NOT EXISTS notifiche_app (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        destinatario TEXT NOT NULL,
                        titolo TEXT NOT NULL,
                        testo TEXT,
                        dove TEXT,
                        tipo TEXT,
                        creata TEXT NOT NULL,
                        letta INTEGER NOT NULL DEFAULT 0
                    )''')
        # Posizione GPS rilevata al momento di Ingresso/Uscita (solo se la verifica è attiva):
        # distanza dal punto in cui si doveva essere (sede o impianto della trasferta) ed esito.
        c.execute('''CREATE TABLE IF NOT EXISTS posizioni_timbrature (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        timbratura_id INTEGER,
                        dipendente TEXT,
                        data TEXT,
                        ora TEXT,
                        azione TEXT,
                        luogo TEXT,
                        lat REAL,
                        lon REAL,
                        accuratezza_m REAL,
                        riferimento TEXT,
                        raggio_m REAL,
                        distanza_m REAL,
                        esito TEXT
                    )''')

        # Le commesse create prima dell'introduzione di priorità/stato non hanno questi
        # valori: le consideriamo "Media"/"In corso" di default (già avviate, non
        # "da iniziare"), invece di lasciarle vuote nelle nuove viste per priorità/stato.
        c.execute("UPDATE commesse SET priorita = 'Media' WHERE priorita IS NULL OR priorita = ''")
        c.execute("UPDATE commesse SET stato = 'In corso' WHERE stato IS NULL OR stato = ''")
        conn.commit()

        # Tabella Fasi per Commessa - ogni fase appartiene a UNA commessa e UNA area:
        # l'admin può gestire fasi di qualsiasi area, i responsabili solo quelle della propria.
        # Le ore stimate sono obbligatorie: sono la base del calcolo di produttività
        # (ore stimate / ore effettive: >100% = si è finiti prima, <100% = si è sforato).
        # operatore_assegnato (facoltativo) indica chi, nel reparto di quella fase, ne è
        # responsabile: una fase senza operatore assegnato resta visibile a tutto il
        # reparto (per non nascondere lavoro non ancora assegnato), una fase assegnata
        # compare solo all'operatore scelto.
        c.execute('''CREATE TABLE IF NOT EXISTS fasi_commessa (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        commessa TEXT NOT NULL,
                        area TEXT NOT NULL,
                        fase TEXT NOT NULL,
                        ore_stimate REAL NOT NULL,
                        creata_da TEXT,
                        data_creazione TEXT,
                        UNIQUE(commessa, area, fase)
                    )''')
        try:
            c.execute("ALTER TABLE fasi_commessa ADD COLUMN operatore_assegnato TEXT")
            conn.commit()
        except db_migration_error_classes():
            pass  # Colonna già esistente

        # Migrazione: "macro_fase" (una delle MACRO_FASI_DISPONIBILI, es. "Sviluppo
        # Software") e "stato" (Da iniziare/In corso/In pausa/Completata, impostato
        # dall'operatore man mano che lavora, MAI scelto dall'admin alla creazione)
        # per ogni singola fase. Lo stato della commessa si calcola poi in automatico
        # dagli stati delle sue fasi (vedi ricalcola_stato_commessa()).
        for colonna_fase, tipo_colonna in [("macro_fase", "TEXT DEFAULT ''"), ("stato", "TEXT DEFAULT 'Da iniziare'")]:
            try:
                c.execute(f"ALTER TABLE fasi_commessa ADD COLUMN {colonna_fase} {tipo_colonna}")
                conn.commit()
            except db_migration_error_classes():
                pass  # Colonna già esistente
        c.execute("UPDATE fasi_commessa SET stato = 'Da iniziare' WHERE stato IS NULL OR stato = ''")
        conn.commit()

        # Tabella Mappatura Macro-fase -> Reparto: ogni macro-fase (Progettazione
        # Meccanica, Progettazione Elettrica, ...) corrisponde a un reparto preciso
        # (uno dei reparti/aree già usati per i dipendenti in "utenti"), che decide chi
        # può timbrare/cambiare lo stato delle sue sottofasi. Configurabile
        # dall'admin in "Gestione Commesse" -> "Mappatura macro-fasi/reparti": finché
        # una macro-fase non è mappata (reparto vuoto), non si possono creare fasi con
        # quella macro-fase.
        c.execute('''CREATE TABLE IF NOT EXISTS macro_fase_reparto (
                        macro_fase TEXT PRIMARY KEY,
                        reparto TEXT NOT NULL DEFAULT ''
                    )''')
        for macro_fase_default in MACRO_FASI_DISPONIBILI:
            c.execute("INSERT OR IGNORE INTO macro_fase_reparto (macro_fase, reparto) VALUES (?, '')", (macro_fase_default,))
        conn.commit()

        # Tabella Scadenze Macro-fase per Commessa - una data di termine PREVISTA
        # (obiettivo/scadenza), impostata a mano dall'admin, per ogni macro-fase di
        # ogni commessa: è un riferimento di pianificazione mostrato accanto al Gantt
        # teorico (calcolato invece automaticamente dalle ore stimate), per poter
        # confrontare "dove dovremmo essere secondo l'obiettivo" con "dove siamo
        # secondo il calcolo automatico" e con l'andamento reale.
        c.execute('''CREATE TABLE IF NOT EXISTS scadenze_macro_fase (
                        commessa TEXT NOT NULL,
                        macro_fase TEXT NOT NULL,
                        data_fine_prevista TEXT NOT NULL,
                        PRIMARY KEY (commessa, macro_fase)
                    )''')
        # Pianificazione PER REPARTO: data di inizio lavori del reparto su una
        # commessa (se manca vale quella della commessa) e scadenze per macro-fase
        # del reparto. Le imposta l'admin per qualsiasi reparto, il responsabile
        # solo per il proprio (vedi render_pianificazione_commessa).
        c.execute('''CREATE TABLE IF NOT EXISTS pianificazione_reparto (
                        commessa TEXT NOT NULL,
                        area TEXT NOT NULL,
                        data_inizio TEXT NOT NULL,
                        PRIMARY KEY (commessa, area)
                    )''')
        c.execute('''CREATE TABLE IF NOT EXISTS scadenze_macro_fase_reparto (
                        commessa TEXT NOT NULL,
                        area TEXT NOT NULL,
                        macro_fase TEXT NOT NULL,
                        data_fine_prevista TEXT NOT NULL,
                        PRIMARY KEY (commessa, area, macro_fase)
                    )''')
        conn.commit()

        # Tabella Template Fasi - fasi/ore standard per tipologia di impianto, riusabili
        # su più commesse. Una tipologia con almeno una riga qui è "standard": creando
        # una nuova commessa di quella tipologia, le fasi si possono copiare in automatico
        # invece di inserirle a mano (utile per le macchine standard, ripetitive).
        c.execute('''CREATE TABLE IF NOT EXISTS template_fasi (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        tipologia TEXT NOT NULL,
                        area TEXT NOT NULL,
                        fase TEXT NOT NULL,
                        ore_stimate REAL NOT NULL,
                        creata_da TEXT,
                        data_creazione TEXT,
                        UNIQUE(tipologia, area, fase)
                    )''')

        # Tabella Timbrature
        c.execute('''CREATE TABLE IF NOT EXISTS timbrature (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        Data TEXT,
                        Dipendente TEXT,
                        Ora TEXT,
                        Azione TEXT,
                        Luogo TEXT,
                        Dettaglio_Trasferta TEXT,
                        Commessa TEXT,
                        Fase TEXT,
                        Dettaglio_Fase TEXT,
                        Ruolo TEXT,
                        Stato TEXT DEFAULT 'Valida'
                    )''')
        
        # Migrazione: aggiungi colonna Stato se manca
        try:
            c.execute("ALTER TABLE timbrature ADD COLUMN Stato TEXT DEFAULT 'Valida'")
            conn.commit()
        except db_migration_error_classes():
            pass  # Colonna già esiste
        
        # Tabella Richieste
        c.execute('''CREATE TABLE IF NOT EXISTS richieste (
                        ID TEXT PRIMARY KEY,
                        Dipendente TEXT,
                        Tipo TEXT,
                        Data_inizio TEXT,
                        Data_fine TEXT,
                        Ore_permesso TEXT,
                        Motivo TEXT,
                        Stato TEXT,
                        Data_richiesta TEXT,
                        Approvatore_Richiesto TEXT DEFAULT 'admin'
                    )''')
        
        # Migrazione: aggiungi colonna Approvatore_Richiesto se manca
        try:
            c.execute("ALTER TABLE richieste ADD COLUMN Approvatore_Richiesto TEXT DEFAULT 'admin'")
            conn.commit()
        except db_migration_error_classes():
            pass  # Colonna già esiste
        
        # Tabella Rettifiche Timbrature - NUOVA
        c.execute('''CREATE TABLE IF NOT EXISTS rettifiche (
                        ID TEXT PRIMARY KEY,
                        Dipendente TEXT,
                        Azione TEXT,
                        Data_prevista TEXT,
                        Ora_prevista TEXT,
                        Motivo TEXT,
                        Stato TEXT,
                        Data_richiesta TEXT,
                        Approvato_da TEXT DEFAULT NULL,
                        Approvatore_Richiesto TEXT DEFAULT '',
                        Commessa TEXT DEFAULT '',
                        Fase TEXT DEFAULT ''
                    )''')
        # Migrazione: chi deve approvare la correzione (il responsabile del reparto) si
        # memorizza al momento della richiesta; il DB esistente non ha ancora la colonna.
        # Idem per Commessa e Fase: una correzione di 'Inizio fase'/'Fine fase' deve dire su
        # quale commessa e fase, altrimenti la timbratura registrata non finisce su nessuna.
        for colonna_rett in ("Approvatore_Richiesto", "Commessa", "Fase"):
            try:
                c.execute(f"ALTER TABLE rettifiche ADD COLUMN {colonna_rett} TEXT DEFAULT ''")
                conn.commit()
            except db_migration_error_classes():
                pass  # Colonna già esistente

        # Tabella Trasferte - programmate da chi fa parte dell'area Service (o
        # dall'admin) per un operatore scelto tra tutti i dipendenti. Il cliente si
        # ricava dalla commessa scelta (non si inserisce a mano); luogo di lavoro
        # (stato/indirizzo) e albergo sono campi liberi, dato che l'azienda lavora in
        # tutto il mondo; i mezzi di trasporto sono più di uno selezionabile insieme
        # (es. Aereo per arrivare + Auto a noleggio per muoversi sul posto).
        c.execute('''CREATE TABLE IF NOT EXISTS trasferte (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        dipendente TEXT NOT NULL,
                        data_inizio TEXT NOT NULL,
                        data_fine TEXT NOT NULL,
                        commessa TEXT,
                        cliente TEXT,
                        stato TEXT,
                        indirizzo TEXT,
                        albergo TEXT,
                        mezzi TEXT,
                        dettaglio_auto TEXT,
                        auto_propria INTEGER NOT NULL DEFAULT 0,
                        dettaglio_treno TEXT,
                        dettaglio_aereo TEXT,
                        dettaglio_auto_noleggio TEXT,
                        note TEXT,
                        creata_da TEXT,
                        data_creazione TEXT
                    )''')
        # Migrazione: aggiungi le nuove colonne se la tabella esisteva già in una
        # versione precedente (con un solo campo "cliente_luogo" e un solo "mezzo").
        # Le vecchie colonne mezzo/dettaglio_mezzo/cliente_luogo restano nel database
        # per compatibilità con eventuali righe già create, ma non vengono più usate.
        for colonna_trasferta, tipo_colonna in [
            ("commessa", "TEXT"), ("cliente", "TEXT"), ("stato", "TEXT"), ("indirizzo", "TEXT"),
            ("albergo", "TEXT"), ("mezzi", "TEXT"), ("dettaglio_auto", "TEXT"),
            ("dettaglio_treno", "TEXT"), ("dettaglio_aereo", "TEXT"), ("dettaglio_auto_noleggio", "TEXT"),
            ("auto_propria", "INTEGER NOT NULL DEFAULT 0"),
            # Costi di alloggio e trasporto della trasferta (inseriti a mano da chi
            # gestisce l'area Costi): il costo del personale in trasferta invece si
            # calcola sempre in automatico dalle ore lavorate, non si salva qui.
            ("costo_alloggio", "REAL DEFAULT 0"), ("costo_trasporto", "REAL DEFAULT 0"),
            # Viaggio: stima teorica (punto di partenza, destinazione, partenza prevista,
            # km, ore dell'andata, se è andata e ritorno, ore totali previste: l'admin
            # può correggerle a mano) e ore effettive indicate dall'operatore nel report
            # della trasferta. NULL = non pianificato / non ancora indicato.
            ("viaggio_partenza", "TEXT"), ("viaggio_destinazione", "TEXT"), ("viaggio_partenza_dt", "TEXT"),
            ("viaggio_km", "REAL"), ("viaggio_ore_andata", "REAL"), ("viaggio_andata_ritorno", "INTEGER DEFAULT 1"),
            ("viaggio_ore_teoriche", "REAL"), ("viaggio_ore_effettive", "REAL"), ("viaggio_ore_effettive_il", "TEXT"),
            # 1 = le ore di viaggio effettive si aggiungono al cartellino (l'operatore non
            # timbra in viaggio); 0 = sono solo un dato statistico (timbra già: niente doppio conteggio).
            ("viaggio_da_pagare", "INTEGER DEFAULT 0"),
            # Dati strutturati del volo (compagnia, numero, aeroporti, orari, andata e ritorno,
            # prenotazione) e dell'auto a noleggio, in formato JSON; le colonne dettaglio_aereo e
            # dettaglio_auto_noleggio ne contengono il riassunto leggibile.
            ("dati_volo", "TEXT"), ("dati_noleggio", "TEXT"),
        ]:
            try:
                c.execute(f"ALTER TABLE trasferte ADD COLUMN {colonna_trasferta} {tipo_colonna}")
                conn.commit()
            except db_migration_error_classes():
                pass  # Colonna già esistente

        # Tabella Report Interventi - compilata dal dipendente per una sua trasferta
        # (una trasferta può avere più report, es. più clienti visitati nello stesso viaggio).
        c.execute('''CREATE TABLE IF NOT EXISTS report_interventi (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        trasferta_id INTEGER NOT NULL,
                        dipendente TEXT NOT NULL,
                        cliente_luogo TEXT,
                        descrizione TEXT,
                        ore_lavoro REAL,
                        commessa TEXT,
                        fase TEXT,
                        data_intervento TEXT,
                        data_creazione TEXT
                    )''')
        # Migrazione: aggiungi la colonna data_intervento se la tabella esisteva già
        # (il giorno specifico a cui si riferiscono le ore calcolate dalle timbrature)
        try:
            c.execute("ALTER TABLE report_interventi ADD COLUMN data_intervento TEXT")
            conn.commit()
        except db_migration_error_classes():
            pass  # Colonna già esistente
        # Ore di viaggio effettive dichiarate in questo report (vedi salva_report_intervento)
        try:
            c.execute("ALTER TABLE report_interventi ADD COLUMN ore_viaggio REAL")
            conn.commit()
        except db_migration_error_classes():
            pass  # Colonna già esistente

        # Tabella Foto Report Interventi - le foto vengono ridimensionate/compresse
        # prima di essere salvate (vedi comprimi_immagine_upload) per non appesantire
        # troppo il database, soprattutto su un database esterno come Turso.
        c.execute('''CREATE TABLE IF NOT EXISTS report_interventi_foto (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        report_id INTEGER NOT NULL,
                        nome_file TEXT,
                        foto BLOB NOT NULL,
                        data_caricamento TEXT
                    )''')

        # Inserimento dell'utente Admin di base se il DB è vuoto
        c.execute("SELECT COUNT(*) FROM utenti")
        if c.fetchone()[0] == 0:
            c.execute("INSERT INTO utenti (username, nome, password, role, area, posizione) VALUES (?,?,?,?,?,?)",
                      ("admin", "Amministratore", hash_password("admin123"), "admin", "All", "Amministratore"))
        conn.commit()

        # Migrazione: elimina spazi accidentali in area/posizione, che impedivano
        # l'abbinamento corretto tra dipendenti e responsabile della stessa area
        c.execute("SELECT username, area, posizione FROM utenti")
        for row_username, row_area, row_posizione in c.fetchall():
            trimmed_area = row_area.strip() if isinstance(row_area, str) else row_area
            trimmed_posizione = row_posizione.strip() if isinstance(row_posizione, str) else row_posizione
            if trimmed_area != row_area or trimmed_posizione != row_posizione:
                c.execute("UPDATE utenti SET area=?, posizione=? WHERE username=?",
                          (trimmed_area, trimmed_posizione, row_username))
        conn.commit()

# Inizializza il database all'avvio
init_db()

# --- FUNZIONI HELPER ---

def get_current_datetime():
    """Restituisce l'ora attuale nel fuso orario corretto."""
    return datetime.datetime.now(TIMEZONE).replace(tzinfo=None)

TIMBRATURA_STALE_HOURS = 20  # oltre questa soglia una timbratura "aperta" è considerata dimenticata

def _parse_timbratura_timestamp(data_str, ora_str):
    """Converte (Data, Ora) di una riga della tabella timbrature in un datetime,
    tollerando formati leggermente diversi da quello standard "YYYY-MM-DD
    HH:MM:SS" (es. un'ora senza i secondi, o con microsecondi residui da un
    datetime.time.isoformat() quando microsecond != 0): un dato storico o
    anomalo non deve impedire di calcolare da quanto tempo è stata fatta.
    Restituisce None se il timestamp non è comunque interpretabile in nessun
    formato noto."""
    if not data_str or not ora_str:
        return None
    ora_str = str(ora_str).strip()
    for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.datetime.strptime(f"{data_str} {ora_str}", fmt)
        except (ValueError, TypeError):
            continue
    try:
        timestamp = pd.to_datetime(f"{data_str} {ora_str}", errors="coerce")
    except (ValueError, TypeError):
        return None
    if timestamp is None or pd.isna(timestamp):
        return None
    return timestamp.to_pydatetime() if hasattr(timestamp, "to_pydatetime") else timestamp

# Stato di timbratura di un dipendente (ultima timbratura, ultima fase, ultima pausa)
# letto con UNA sola query. La pagina Timbrature chiedeva le stesse informazioni più
# volte a ogni clic (ultima timbratura, "sono dentro?", "sono in pausa?", "c'è una fase
# aperta?", modalità di lavoro...), una query ciascuna: con un database remoto come
# Turso ogni query è un viaggio in rete. Durante UNA esecuzione dell'interfaccia
# (_STATO_TIMBRATURA_RUN_ATTIVO) la risposta viene ricordata; ogni nuova esecuzione
# riparte da zero e chi scrive una timbratura la svuota (vedi _svuota_stato_timbratura).
# Fuori dall'interfaccia (test, script) non ricorda nulla: legge sempre dal database.
_STATO_TIMBRATURA_RUN = {}
_STATO_TIMBRATURA_RUN_ATTIVO = False

def _svuota_stato_timbratura():
    _STATO_TIMBRATURA_RUN.clear()

def _stato_timbratura_utente(nome_dipendente):
    """{'ultima': riga|None, 'fase': riga|None, 'pausa': riga|None}: ultima timbratura
    in assoluto (id, Azione, Data, Ora, Luogo, Dettaglio_Trasferta), ultima di tipo
    Inizio/Fine fase (Azione, Commessa, Fase) e ultima di tipo Inizio/Fine Pausa
    (Azione)."""
    if _STATO_TIMBRATURA_RUN_ATTIVO and nome_dipendente in _STATO_TIMBRATURA_RUN:
        return _STATO_TIMBRATURA_RUN[nome_dipendente]
    ordine = "ORDER BY Data DESC, Ora DESC, id DESC LIMIT 1"
    with db_connect() as conn:
        c = conn.cursor()
        c.execute(f"""SELECT * FROM (SELECT 'ultima' AS k, id, Azione, Data, Ora, Luogo, Dettaglio_Trasferta, Commessa, Fase
                                      FROM timbrature WHERE Dipendente = ? {ordine})
                      UNION ALL
                      SELECT * FROM (SELECT 'fase' AS k, id, Azione, Data, Ora, Luogo, Dettaglio_Trasferta, Commessa, Fase
                                      FROM timbrature WHERE Dipendente = ? AND Azione IN ('Inizio fase', 'Fine fase') {ordine})
                      UNION ALL
                      SELECT * FROM (SELECT 'pausa' AS k, id, Azione, Data, Ora, Luogo, Dettaglio_Trasferta, Commessa, Fase
                                      FROM timbrature WHERE Dipendente = ? AND Azione IN ('Inizio Pausa', 'Fine Pausa') {ordine})""",
                  (nome_dipendente, nome_dipendente, nome_dipendente))
        righe = c.fetchall()
    stato = {"ultima": None, "fase": None, "pausa": None}
    for riga in righe:
        stato[riga[0]] = tuple(riga[1:])
    if _STATO_TIMBRATURA_RUN_ATTIVO:
        _STATO_TIMBRATURA_RUN[nome_dipendente] = stato
    return stato

def get_last_timbratura(nome_dipendente):
    """Recupera l'ultima timbratura registrata per un dipendente, a prescindere dal
    giorno in cui è stata fatta (così un turno che attraversa la mezzanotte non
    impedisce di registrare l'uscita). Se però l'ultima timbratura risale a più di
    TIMBRATURA_STALE_HOURS ore fa, viene considerata dimenticata/anomala e ignorata,
    per evitare che un dipendente rimanga bloccato a causa di una timbratura mancata
    nei giorni precedenti. Se il timestamp della riga non è interpretabile (dato
    malformato), viene trattato allo stesso modo di una timbratura troppo vecchia
    (ignorata, non bloccante), invece di essere considerato valido per sempre: un
    dato anomalo non deve poter eludere il controllo di anzianità e restare aperto
    all'infinito."""
    riga = _stato_timbratura_utente(nome_dipendente)["ultima"]
    if not riga:
        return None
    _id, azione, data_str, ora_str = riga[:4]
    ultimo_timestamp = _parse_timbratura_timestamp(data_str, ora_str)
    if ultimo_timestamp is None:
        return None
    ore_trascorse = (get_current_datetime() - ultimo_timestamp).total_seconds() / 3600
    if ore_trascorse > TIMBRATURA_STALE_HOURS:
        return None
    return azione

def is_clocked_in(nome_dipendente):
    """True se il dipendente ha fatto un Ingresso senza ancora la relativa
    Uscita, a prescindere da fasi/pause di mezzo (che NON contano come
    un'uscita). Rispetta la stessa soglia di 'dimenticanza' di
    get_last_timbratura (TIMBRATURA_STALE_HOURS)."""
    return get_last_timbratura(nome_dipendente) not in (None, "Uscita")

def get_fase_aperta(nome_dipendente):
    """Se il dipendente ha in questo momento una fase aperta, restituisce
    (Commessa, Fase) di quella fase; altrimenti None. 'Aperta' vuol dire che,
    tra le sole timbrature Inizio/Fine fase, l'ultima è stata un 'Inizio
    fase': una pausa pranzo di mezzo NON la chiude più (prima sì, per errore:
    segnalato da Marco - "se uno va in pausa pranzo e non chiude la fase si
    deve mantenere l'ultima fase che era stata timbrata"), cosi' 'CHIUDI FASE'
    dopo la pausa continua a chiudere quella giusta, senza dover ripartire
    dalla tendina Commessa/Fase. Se il dipendente risulta comunque non più
    "dentro" (Uscita fatta, o l'ultima timbratura è troppo vecchia - vedi
    is_clocked_in), la fase non è più considerata aperta."""
    if not is_clocked_in(nome_dipendente):
        return None
    riga = _stato_timbratura_utente(nome_dipendente)["fase"]
    if not riga or riga[1] != "Inizio fase":
        return None
    return (riga[6], riga[7])

def is_pausa_attiva(nome_dipendente):
    """True se il dipendente è in questo momento in pausa pranzo (tra le sole
    timbrature Inizio/Fine Pausa, l'ultima è stata un 'Inizio Pausa').
    Serve, insieme a get_fase_aperta, a rendere pausa e fase due stati
    indipendenti che possono essere aperti insieme (si può timbrare la pausa
    pranzo senza dover prima chiudere la fase in corso)."""
    if not is_clocked_in(nome_dipendente):
        return False
    riga = _stato_timbratura_utente(nome_dipendente)["pausa"]
    return bool(riga) and riga[1] == "Inizio Pausa"

def validate_timbratura(nome_dipendente, tipo_azione):
    """
    Valida se la timbratura è logica.
    Restituisce (valida: bool, messaggio: str, stato: str)
    """
    clocked_in = is_clocked_in(nome_dipendente)

    # Validazione Ingresso/Uscita
    if tipo_azione == "Ingresso":
        if clocked_in:
            return False, "❌ Hai già fatto un ingresso! Registra un'uscita prima di un nuovo ingresso.", "Anomalia"
        return True, "", "Valida"

    elif tipo_azione == "Uscita":
        if not clocked_in:
            return False, "❌ Non puoi registrare un'uscita senza aver fatto un ingresso!", "Anomalia"
        return True, "", "Valida"

    # Validazione Fasi - basata su get_fase_aperta (non più sul solo last_action),
    # cosi' una pausa pranzo timbrata a metà di una fase non fa perdere il
    # riferimento alla fase ancora aperta (vedi get_fase_aperta).
    elif tipo_azione == "Inizio fase":
        if not clocked_in:
            return False, "❌ Devi fare un INGRESSO prima di iniziare una fase!", "Anomalia"
        if get_fase_aperta(nome_dipendente) is not None:
            return False, "❌ Hai già iniziato una fase! Termina la fase attuale prima di iniziarne una nuova.", "Anomalia"
        return True, "", "Valida"

    elif tipo_azione == "Fine fase":
        if get_fase_aperta(nome_dipendente) is None:
            return False, "❌ Non puoi terminare una fase se non l'hai ancora iniziata!", "Anomalia"
        return True, "", "Valida"

    # Pausa Pranzo - indipendente dalla fase: si può timbrare anche con una
    # fase aperta, senza doverla chiudere prima (vedi is_pausa_attiva).
    elif tipo_azione == "Inizio Pausa":
        if not clocked_in:
            return False, "❌ Devi fare un ingresso prima della pausa.", "Anomalia"
        if is_pausa_attiva(nome_dipendente):
            return False, "❌ Sei già in pausa pranzo!", "Anomalia"
        return True, "", "Valida"
    
    elif tipo_azione == "Fine Pausa":
        if not is_pausa_attiva(nome_dipendente):
            return False, "❌ Non puoi terminare la pausa se non l'hai ancora iniziata!", "Anomalia"
        return True, "", "Valida"
    
    return True, "", "Valida"

def _config_invio(nome, default=""):
    """Valore di configurazione dell'invio email: prima variabile d'ambiente, poi Streamlit
    Secrets (su Streamlit Cloud i Secrets sono il posto giusto per la password)."""
    valore = os.getenv(nome)
    if valore:
        return valore
    try:
        valore = st.secrets.get(nome)
    except Exception:
        valore = None
    return str(valore) if valore else default

def _http_post(url, dati, intestazioni):
    """POST HTTP: restituisce (codice di stato, testo della risposta). Isolata in una funzione
    per poterla sostituire nei test."""
    richiesta = urllib.request.Request(url, data=dati, headers=intestazioni, method="POST")
    try:
        with urllib.request.urlopen(richiesta, timeout=20) as risposta:
            return risposta.status, risposta.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")

def _invia_via_graph(destinatari, oggetto, corpo, mittente, tenant, client_id, segreto):
    """Invio con Microsoft Graph (Microsoft 365 / Outlook) con un'app registrata: non usa la
    password della casella, quindi continua a funzionare quando Microsoft disattiva l'accesso
    SMTP con password. Serve il permesso applicativo Mail.Send per la casella mittente."""
    stato, testo = _http_post(
        f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token",
        urllib.parse.urlencode({"grant_type": "client_credentials", "client_id": client_id, "client_secret": segreto,
                                "scope": "https://graph.microsoft.com/.default"}).encode(),
        {"Content-Type": "application/x-www-form-urlencoded"})
    if stato != 200:
        raise RuntimeError(f"accesso a Microsoft 365 rifiutato (codice {stato}): controlla ID tenant, ID applicazione e segreto")
    token = json.loads(testo)["access_token"]
    messaggio = {"message": {"subject": oggetto, "body": {"contentType": "Text", "content": corpo},
                             "toRecipients": [{"emailAddress": {"address": d}} for d in destinatari]},
                 "saveToSentItems": True}
    stato, testo = _http_post(
        f"https://graph.microsoft.com/v1.0/users/{urllib.parse.quote(mittente)}/sendMail",
        json.dumps(messaggio).encode("utf-8"),
        {"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    if stato not in (200, 202):
        raise RuntimeError(f"Microsoft 365 non ha accettato l'email (codice {stato}): {testo[:200]}")

def send_email(destinatari, oggetto, corpo):
    """Invia una email a uno o più indirizzi (stringa o lista). Restituisce True se è
    partita. Se non riesce non interrompe la pagina: l'esito si mostra con notifica()
    (un messaggio scritto subito sparirebbe col ricaricamento che segue).
    Due modi, in base alla configurazione (variabili d'ambiente o Streamlit Secrets):
    - Microsoft Graph, se ci sono GRAPH_TENANT_ID, GRAPH_CLIENT_ID e GRAPH_CLIENT_SECRET
      (consigliato per Outlook / Microsoft 365);
    - altrimenti SMTP (di base smtp.office365.com, porta 587) con EMAIL_SENDER e EMAIL_PASSWORD."""
    if isinstance(destinatari, str):
        destinatari = [destinatari]
    destinatari = list(dict.fromkeys(d.strip() for d in destinatari if d and d.strip()))
    if not destinatari:
        return False
    try:
        EMAIL_SENDER = _config_invio("EMAIL_SENDER", "")
        tenant, client_id, segreto = (_config_invio("GRAPH_TENANT_ID"), _config_invio("GRAPH_CLIENT_ID"), _config_invio("GRAPH_CLIENT_SECRET"))
        if tenant and client_id and segreto:
            if not EMAIL_SENDER:
                raise RuntimeError("manca EMAIL_SENDER (la casella da cui partono le email)")
            _invia_via_graph(destinatari, oggetto, corpo, EMAIL_SENDER, tenant, client_id, segreto)
            return True

        SMTP_SERVER = _config_invio("SMTP_SERVER", "smtp.office365.com")
        SMTP_PORT = int(_config_invio("SMTP_PORT", "587"))
        EMAIL_PASSWORD = _config_invio("EMAIL_PASSWORD", "")
        if not EMAIL_SENDER or not EMAIL_PASSWORD:
            notifica("⚠️ Le email non sono ancora configurate (mittente e password, o app Microsoft 365, nei Secrets): la richiesta è salvata, ma nessuna email è partita. Avvisa l'amministratore.", "warning")
            return False

        msg = MIMEMultipart()
        msg['From'] = EMAIL_SENDER
        msg['To'] = ", ".join(destinatari)
        msg['Subject'] = oggetto
        msg.attach(MIMEText(corpo, 'plain', 'utf-8'))

        server = smtplib.SMTP(SMTP_SERVER, SMTP_PORT, timeout=20)
        try:
            server.starttls()
            server.login(EMAIL_SENDER, EMAIL_PASSWORD)
            server.send_message(msg, to_addrs=destinatari)
        finally:
            try:
                server.quit()
            except Exception:
                pass
        return True
    except Exception as e:
        notifica(f"⚠️ Email non inviata ({type(e).__name__}: {e}). La richiesta è comunque salvata.", "warning")
        return False

EMAIL_REGEX = re.compile(r"^[^@\s,;]+@[^@\s,;]+\.[^@\s,;]+$")
APPROVATORE_HR = "Risorse Umane"      # valore di Approvatore_Richiesto per le richieste ferie/permessi

def email_valida(indirizzo):
    """True se l'indirizzo è vuoto (campo facoltativo) o ha una forma plausibile."""
    indirizzo = (indirizzo or "").strip()
    return indirizzo == "" or bool(EMAIL_REGEX.match(indirizzo))

def aggiorna_email_utente(username, email):
    """Salva l'indirizzo email di un utente (lo può cambiare lui stesso dal Profilo).
    Restituisce (ok, errore)."""
    email = (email or "").strip()
    if not email_valida(email):
        return False, "L'indirizzo email non sembra valido (es. nome@azienda.com)."
    try:
        with db_connect() as conn:
            c = conn.cursor()
            c.execute("UPDATE utenti SET email=? WHERE username=?", (email, username))
            conn.commit()
    except Exception as e:
        return False, _errore_database_leggibile("salvare l'email", e)
    return True, ""

def get_email_utente(nome):
    """(nome, email) del dipendente con quel nome; email vuota se non impostata."""
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("SELECT nome, COALESCE(email,'') FROM utenti WHERE LOWER(TRIM(nome)) = LOWER(TRIM(?))", (nome,))
        riga = c.fetchone()
    return (riga[0], (riga[1] or "").strip()) if riga else (nome, "")

def _destinatari_da_query(query, params, escludi_nome=None):
    with db_connect() as conn:
        c = conn.cursor()
        c.execute(query, params)
        righe = c.fetchall()
    escludi = (escludi_nome or "").strip().lower()
    return [(n, (e or "").strip()) for n, e in righe if (n or "").strip().lower() != escludi]

def get_destinatari_admin(escludi_nome=None):
    """Amministratori [(nome, email)]: destinatari di riserva quando non c'è nessun altro."""
    return _destinatari_da_query("SELECT nome, COALESCE(email,'') FROM utenti WHERE LOWER(COALESCE(role,'')) = 'admin' ORDER BY nome", (), escludi_nome)

def get_destinatari_risorse_umane(escludi_nome=None):
    """Chi approva ferie e permessi: i dipendenti dell'area Amministrazione (Risorse Umane),
    senza il richiedente stesso. Se non ce n'è nessuno, gli amministratori."""
    destinatari = _destinatari_da_query(
        "SELECT nome, COALESCE(email,'') FROM utenti WHERE LOWER(TRIM(COALESCE(area,''))) = 'amministrazione' "
        "AND LOWER(COALESCE(role,'')) IN ('user','responsabile') ORDER BY nome", (), escludi_nome)
    return destinatari or get_destinatari_admin(escludi_nome)

def get_destinatari_responsabili_area(area, escludi_nome=None):
    """Responsabili del reparto indicato (chi approva le correzioni di timbratura), senza il
    richiedente. Se il reparto non ha un responsabile, gli amministratori."""
    destinatari = _destinatari_da_query(
        "SELECT nome, COALESCE(email,'') FROM utenti WHERE LOWER(COALESCE(role,'')) = 'responsabile' "
        "AND LOWER(TRIM(COALESCE(area,''))) = LOWER(TRIM(?)) ORDER BY nome", (area or "",), escludi_nome)
    return destinatari or get_destinatari_admin(escludi_nome)

def invia_email_a(destinatari, oggetto, corpo, in_app=None):
    """Invia a [(nome, email)] e segnala (con notifica) chi non ha un indirizzo. True se
    almeno una email è partita. 'in_app' = (titolo, testo, dove): la stessa comunicazione arriva
    anche come notifica nella campanella, anche a chi non ha l'email."""
    if in_app:
        crea_notifiche_app(destinatari, *in_app)
    senza = [n for n, e in destinatari if not e]
    if senza:
        notifica(f"✉️ Email non inviata a {', '.join(senza)}: manca l'indirizzo email (lo imposta l'amministratore in Utenti e password).", "warning")
    return send_email([e for _, e in destinatari if e], oggetto, corpo)

# --- CENTRO NOTIFICHE IN-APP (campanella) ---
# Le richieste (ferie, permessi, correzioni) e alcuni avvisi arrivano anche dentro l'app, oltre che
# per email: una campanella con il numero di notifiche non lette, nella barra laterale e in alto.
# La pagina si aggiorna da sola ogni 60 secondi (tranne mentre si compilano moduli), quindi una
# notifica nuova compare entro un minuto: non è una notifica "push" istantanea.
GIORNI_CONSERVAZIONE_NOTIFICHE = 60

def _nomi_destinatari(destinatari):
    """Nomi (senza doppioni) da [(nome, email)], [nome] o un solo nome."""
    if isinstance(destinatari, str):
        destinatari = [destinatari]
    nomi, visti = [], set()
    for d in destinatari or []:
        nome = _testo(d[0] if isinstance(d, (tuple, list)) else d)
        if nome and nome.casefold() not in visti:
            visti.add(nome.casefold())
            nomi.append(nome)
    return nomi

def crea_notifiche_app(destinatari, titolo, testo="", dove="", tipo="info"):
    """Aggiunge una notifica per ciascun destinatario. Non solleva mai errori: una notifica
    mancata non deve bloccare l'operazione che l'ha generata. Restituisce quante ne ha create."""
    nomi = _nomi_destinatari(destinatari)
    if not nomi:
        return 0
    adesso = get_current_datetime()
    try:
        with db_connect() as conn:
            c = conn.cursor()
            for nome in nomi:
                c.execute("INSERT INTO notifiche_app (destinatario, titolo, testo, dove, tipo, creata, letta) VALUES (?,?,?,?,?,?,0)",
                          (nome, _testo(titolo), str(testo or "").strip(), _testo(dove), tipo, adesso.strftime("%Y-%m-%d %H:%M:%S")))
            limite = (adesso - datetime.timedelta(days=GIORNI_CONSERVAZIONE_NOTIFICHE)).strftime("%Y-%m-%d %H:%M:%S")
            c.execute("DELETE FROM notifiche_app WHERE creata < ?", (limite,))
            conn.commit()
        conta_notifiche_non_lette.clear()
    except Exception:
        return 0
    return len(nomi)

@st.cache_data(ttl=20)
def conta_notifiche_non_lette(nome):
    try:
        with db_connect() as conn:
            c = conn.cursor()
            c.execute("SELECT COUNT(*) FROM notifiche_app WHERE LOWER(TRIM(destinatario)) = LOWER(TRIM(?)) AND letta = 0", (nome,))
            return int(c.fetchone()[0])
    except Exception:
        return 0

def get_notifiche_app(nome, limite=15):
    """Ultime notifiche del destinatario, le più recenti prima: [(id, titolo, testo, dove, creata, letta)]."""
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("""SELECT id, titolo, COALESCE(testo,''), COALESCE(dove,''), creata, letta FROM notifiche_app
                     WHERE LOWER(TRIM(destinatario)) = LOWER(TRIM(?)) ORDER BY id DESC LIMIT ?""", (nome, int(limite)))
        return c.fetchall()

def segna_notifiche_lette(nome, notifica_id=None):
    """Segna come lette tutte le notifiche del destinatario (o solo quella indicata)."""
    with db_connect() as conn:
        c = conn.cursor()
        if notifica_id is None:
            c.execute("UPDATE notifiche_app SET letta = 1 WHERE LOWER(TRIM(destinatario)) = LOWER(TRIM(?)) AND letta = 0", (nome,))
        else:
            c.execute("UPDATE notifiche_app SET letta = 1 WHERE id = ? AND LOWER(TRIM(destinatario)) = LOWER(TRIM(?))", (notifica_id, nome))
        conn.commit()
    conta_notifiche_non_lette.clear()

def _quando(creata):
    """'oggi 14:32', 'ieri 09:10' oppure '03/11 17:00'."""
    try:
        dt = datetime.datetime.strptime(str(creata)[:19], "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return str(creata)
    oggi = get_current_datetime().date()
    if dt.date() == oggi:
        return f"oggi {dt:%H:%M}"
    if dt.date() == oggi - datetime.timedelta(days=1):
        return f"ieri {dt:%H:%M}"
    return f"{dt:%d/%m %H:%M}"

def _segna_lette_callback(nome, notifica_id=None):
    segna_notifiche_lette(nome, notifica_id)

def render_notifiche_app(nome, key, contenitore, righe=None):
    """Elenco delle notifiche dentro 'contenitore' (un expander o un popover): quelle non lette
    in evidenza, con i pulsanti per segnarle come lette. 'righe' = risultato di get_notifiche_app."""
    with contenitore:
        if righe is None:
            righe = get_notifiche_app(nome)
        if not righe:
            st.caption("Nessuna notifica da leggere.")
            return
        for id_, titolo, testo, dove, creata, letta in righe:
            segno = "" if letta else "🔵 "
            st.markdown(f"{segno}**{titolo}**" + (f"  \n{testo}" if testo else "") + f"  \n<span style='opacity:.65;font-size:.85em'>{_quando(creata)}"
                        + (f" · vai a: {dove}" if dove and not letta else "") + "</span>", unsafe_allow_html=True)
            if not letta:
                st.button("✓ Letta", key=f"{key}_letta_{id_}", on_click=_segna_lette_callback, args=(nome, id_))
        if any(not r[5] for r in righe):
            st.button("Segna tutte come lette", key=f"{key}_tutte", on_click=_segna_lette_callback, args=(nome,))

def render_campanella(nome, colonna_alto=None):
    """Campanella nella barra laterale (come richiesto) e, se si passa 'colonna_alto', anche in alto
    accanto al saluto, perché dal telefono la barra laterale è chiusa. Senza notifiche non fa nessuna
    lettura del database oltre al conteggio (in cache 20 s). Restituisce quante ne ha da leggere."""
    n = conta_notifiche_non_lette(nome)
    righe = get_notifiche_app(nome) if n else []
    etichetta = f"🔔 Notifiche ({n})" if n else "🔔 Notifiche"
    render_notifiche_app(nome, "campanella_sb", st.sidebar.expander(etichetta, expanded=False), righe)
    if colonna_alto is not None:
        with colonna_alto:
            popover = getattr(st, "popover", None)
            contenitore = popover(f"🔔 {n}" if n else "🔔", use_container_width=True) if popover else st.expander(etichetta)
            render_notifiche_app(nome, "campanella_top", contenitore, righe)
    return n

# --- POSIZIONE DELLE TIMBRATURE (GPS) ---
# FACOLTATIVA e disattivata di default: la attiva l'amministratore in "Posizione timbrature".
# Quando è attiva, all'Ingresso e all'Uscita (solo lì) il dipendente può premere "Rileva posizione":
# il programma confronta le coordinate con la sede (modalità Vimek) o con l'impianto della
# trasferta in corso e SEGNALA chi risulta fuori zona. Non blocca mai la timbratura.
# Non c'è nessun tracciamento continuo: la posizione si legge solo quando si preme il pulsante.
# Il dato si cancella da solo dopo un numero di giorni impostabile.
# NB: in Italia la geolocalizzazione dei lavoratori è soggetta all'art. 4 dello Statuto dei
# Lavoratori (accordo sindacale o autorizzazione) e alla normativa privacy: da verificare con il
# consulente prima di attivarla.
GEO_PREDEFINITI = {"geo_attiva": "0", "geo_raggio_sede_m": "300", "geo_raggio_impianto_m": "500",
                   "geo_precisione_max_m": "300", "geo_conservazione_giorni": "90"}
AZIONI_CON_POSIZIONE = ("Ingresso", "Uscita")
GEO_VALIDITA_MINUTI = 15            # una posizione rilevata da più tempo non si usa
ESITI_POSIZIONE = ["Dentro", "Fuori zona", "Incerta", "Senza posizione"]

@st.cache_data(ttl=30)
def geo_config():
    """Impostazioni della verifica della posizione: {'attiva', 'raggio_sede', 'raggio_impianto', 'precisione_max', 'giorni'}."""
    try:
        with db_connect() as conn:
            c = conn.cursor()
            c.execute("SELECT chiave, valore FROM impostazioni_generali WHERE chiave LIKE 'geo_%'")
            valori = dict(c.fetchall())
    except Exception:
        valori = {}
    def numero(chiave):
        try:
            return float(valori.get(chiave, GEO_PREDEFINITI[chiave]))
        except (TypeError, ValueError):
            return float(GEO_PREDEFINITI[chiave])
    return {"attiva": str(valori.get("geo_attiva", "0")) == "1", "raggio_sede": numero("geo_raggio_sede_m"),
            "raggio_impianto": numero("geo_raggio_impianto_m"), "precisione_max": numero("geo_precisione_max_m"),
            "giorni": int(numero("geo_conservazione_giorni"))}

def salva_geo_config(attiva, raggio_sede, raggio_impianto, precisione_max, giorni):
    for chiave, valore in (("geo_attiva", "1" if attiva else "0"), ("geo_raggio_sede_m", raggio_sede), ("geo_raggio_impianto_m", raggio_impianto),
                           ("geo_precisione_max_m", precisione_max), ("geo_conservazione_giorni", giorni)):
        set_impostazione(chiave, valore)
    geo_config.clear()

def geolocalizzazione_disponibile():
    """True se il componente che legge il GPS del dispositivo (streamlit-geolocation) è installato."""
    modulo = _load_optional_dependency("streamlit_geolocation")
    return modulo is not None and hasattr(modulo, "streamlit_geolocation")

def normalizza_posizione(valore):
    """{'lat', 'lon', 'acc'} dal dizionario del componente GPS, oppure None se non c'è una posizione valida."""
    if not isinstance(valore, dict):
        return None
    try:
        lat, lon = float(valore.get("latitude")), float(valore.get("longitude"))
    except (TypeError, ValueError):
        return None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180) or (lat == 0 and lon == 0):
        return None
    try:
        acc = float(valore.get("accuracy")) if valore.get("accuracy") is not None else None
    except (TypeError, ValueError):
        acc = None
    return {"lat": lat, "lon": lon, "acc": acc}

def posizione_in_corso():
    """Posizione rilevata dall'utente in questa sessione, se ancora valida (vedi GEO_VALIDITA_MINUTI)."""
    pos = st.session_state.get("_posizione_gps")
    if not pos:
        return None
    if (get_current_datetime() - pos["ts"]).total_seconds() > GEO_VALIDITA_MINUTI * 60:
        return None
    return pos

def valuta_posizione(distanza_m, accuratezza_m, raggio_m, precisione_max_m):
    """'Dentro', 'Fuori zona' o 'Incerta' (la distanza dal punto è compatibile con l'imprecisione
    del GPS, oppure il GPS è troppo impreciso per dire)."""
    acc = float(accuratezza_m or 0)
    if distanza_m - acc > raggio_m:
        return "Fuori zona"
    if distanza_m <= raggio_m and acc <= precisione_max_m:
        return "Dentro"
    return "Incerta"

def riferimento_posizione(nome, luogo, data_iso, cfg):
    """(etichetta, lat, lon, raggio_m) del punto in cui il dipendente dovrebbe trovarsi, oppure None
    se non c'è nulla da controllare: modalità Vimek = sede aziendale; Trasferta = impianto della
    commessa della trasferta in corso (se ha le coordinate); Smart = nessun controllo."""
    if luogo == "Vimek":
        sede = get_sede_aziendale()
        if sede["lat"] is None or sede["lon"] is None:
            return None
        return "Sede aziendale", sede["lat"], sede["lon"], cfg["raggio_sede"]
    if luogo == "Trasferta":
        with db_connect() as conn:
            c = conn.cursor()
            c.execute("""SELECT commessa FROM trasferte WHERE LOWER(TRIM(dipendente)) = LOWER(TRIM(?)) AND data_inizio <= ? AND data_fine >= ?
                         AND COALESCE(commessa,'') <> '' ORDER BY id""", (nome, data_iso, data_iso))
            commesse = [r[0] for r in c.fetchall()]
        for commessa in commesse:
            impianto = get_dati_impianto(commessa)
            if impianto and impianto.get("lat") is not None:
                return f"Impianto {commessa}", impianto["lat"], impianto["lon"], cfg["raggio_impianto"]
    return None

def prepara_posizione_timbratura(nome, azione, luogo, data_iso, pos):
    """Dati da salvare sulla posizione di questa timbratura, oppure None se non va controllato nulla
    (verifica disattiva, azione diversa da Ingresso/Uscita, nessun punto di riferimento). Non solleva errori."""
    if azione not in AZIONI_CON_POSIZIONE:
        return None
    try:
        cfg = geo_config()
        if not cfg["attiva"]:
            return None
        rif = riferimento_posizione(nome, luogo, data_iso, cfg)
        if not rif:
            return None
        etichetta, lat, lon, raggio = rif
        if not pos:
            return {"lat": None, "lon": None, "acc": None, "riferimento": etichetta, "raggio": raggio, "distanza": None, "esito": "Senza posizione"}
        distanza = distanza_in_linea_d_aria_km(pos["lat"], pos["lon"], lat, lon) * 1000.0
        return {"lat": pos["lat"], "lon": pos["lon"], "acc": pos.get("acc"), "riferimento": etichetta, "raggio": raggio,
                "distanza": round(distanza, 1), "esito": valuta_posizione(distanza, pos.get("acc"), raggio, cfg["precisione_max"])}
    except Exception:
        return None

def elimina_posizioni_vecchie():
    giorni = geo_config()["giorni"]
    limite = (get_current_datetime().date() - datetime.timedelta(days=max(giorni, 1))).isoformat()
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("DELETE FROM posizioni_timbrature WHERE data < ?", (limite,))
        conn.commit()

def carica_posizioni_timbrature(da, a, dipendenti=None):
    """Posizioni rilevate tra due date (incluse), le più recenti prima; 'dipendenti' (lista di nomi) restringe l'elenco."""
    with db_connect() as conn:
        df = pd.read_sql("""SELECT data AS Data, ora AS Ora, dipendente AS Dipendente, azione AS Azione, luogo AS Luogo, esito AS Esito,
                                   riferimento AS Riferimento, distanza_m AS 'Distanza (m)', raggio_m AS 'Raggio (m)',
                                   accuratezza_m AS 'Precisione GPS (m)', lat, lon
                            FROM posizioni_timbrature WHERE data >= ? AND data <= ? ORDER BY data DESC, ora DESC, id DESC""",
                         conn, params=(da.isoformat(), a.isoformat()))
    if dipendenti is not None:
        df = df[df["Dipendente"].isin(list(dipendenti))]
    df["Mappa"] = [f"https://www.openstreetmap.org/?mlat={la}&mlon={lo}#map=17/{la}/{lo}" if pd.notna(la) and pd.notna(lo) else None
                   for la, lo in zip(df["lat"], df["lon"])]
    return df.drop(columns=["lat", "lon"]).reset_index(drop=True)

# --- PROMEMORIA "USCITA DIMENTICATA" ---
# Chi ha un turno ancora aperto la sera (dalle PROMEMORIA_USCITA_ORA) o il giorno dopo riceve una
# notifica nella campanella e, se ha l'email, un messaggio. Il controllo parte quando QUALCUNO apre
# l'app (al massimo ogni 15 minuti per tutti): l'app non ha un servizio che gira da solo, quindi se
# nessuno la apre dopo l'ora indicata il promemoria arriva alla prima apertura successiva.
PROMEMORIA_USCITA_ORA = 19
INTERVALLO_CONTROLLO_USCITE_MIN = 15

def controlla_uscite_dimenticate(adesso=None):
    """Manda il promemoria a chi non ha timbrato l'Uscita. Restituisce i nomi avvisati. Non solleva errori."""
    adesso = adesso or get_current_datetime()
    try:
        ultimo = get_impostazione("ultimo_controllo_uscite", "")
        try:
            if ultimo and (adesso - datetime.datetime.fromisoformat(ultimo)).total_seconds() < INTERVALLO_CONTROLLO_USCITE_MIN * 60:
                return []
        except ValueError:
            pass
        set_impostazione("ultimo_controllo_uscite", adesso.isoformat())
        da = (adesso.date() - datetime.timedelta(days=1)).isoformat()
        with db_connect() as conn:
            c = conn.cursor()
            c.execute("SELECT Dipendente, Azione, Data, Ora FROM timbrature WHERE Data >= ? ORDER BY Data, Ora, id", (da,))
            righe = c.fetchall()
        ultime = {}
        for dip, azione, data_str, ora_str in righe:
            ultime[dip] = (azione, data_str, ora_str)
        avvisati = []
        for dip, (azione, data_str, ora_str) in ultime.items():
            if azione == "Uscita":
                continue
            ts = _parse_timbratura_timestamp(data_str, ora_str)
            if ts is None:
                continue
            ieri_o_prima = ts.date() < adesso.date()
            if not (ieri_o_prima or adesso.hour >= PROMEMORIA_USCITA_ORA):
                continue
            with db_connect() as conn:
                c = conn.cursor()
                c.execute("""SELECT 1 FROM notifiche_app WHERE tipo = 'promemoria_uscita' AND LOWER(TRIM(destinatario)) = LOWER(TRIM(?))
                             AND creata >= ? LIMIT 1""", (dip, adesso.strftime("%Y-%m-%d") + " 00:00:00"))
                if c.fetchone():
                    continue
            quando = f"{ts:%d/%m} alle {ts:%H:%M}"
            testo = f"Il tuo ultimo turno risulta ancora aperto dalla timbratura del {quando}. Se hai finito, timbra l'Uscita; se è passato troppo tempo, chiedi una correzione."
            crea_notifiche_app([dip], "⏰ Hai dimenticato di timbrare l'uscita?", testo, "Timbra" if not ieri_o_prima else "Richiesta rettifica", "promemoria_uscita")
            email = get_email_utente(dip)[1]
            if email:
                try:
                    send_email([email], "⏰ Promemoria: uscita non timbrata", f"Ciao {dip},\n\n{testo}\n\nSistema Timbrature")
                except Exception:
                    pass
            avvisati.append(dip)
        return avvisati
    except Exception:
        return []

# --- VALORE DELLE COMMESSE E INDICATORI (BI) ---
def get_valori_commesse():
    """{commessa: valore in euro} per le commesse che hanno il valore compilato."""
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("SELECT nome, valore_euro FROM commesse WHERE valore_euro IS NOT NULL")
        return {n: float(v) for n, v in c.fetchall()}

def imposta_valore_commessa(commessa, valore):
    """Salva il valore (euro) di una commessa; valore None/vuoto lo toglie. Restituisce (ok, errore)."""
    if valore is not None:
        try:
            valore = float(valore)
        except (TypeError, ValueError):
            return False, "Il valore deve essere un numero."
        if valore < 0:
            return False, "Il valore non può essere negativo."
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("UPDATE commesse SET valore_euro = ? WHERE nome = ?", (valore, commessa))
        if c.rowcount == 0:
            return False, "Commessa non trovata."
        conn.commit()
    return True, ""

def calcola_marginalita_commesse(riepilogo_costi, valori):
    """Marginalità per commessa: unisce il riepilogo dei costi (get_riepilogo_costi_commesse) con il
    valore della commessa. Margine = Valore - costo reale totale (ore del personale x costo orario +
    costo delle trasferte); non comprende materiali, acquisti e costi generali. Margine previsto =
    Valore - costo ipotetico delle fasi (preventivo). Le commesse senza valore restano in elenco con
    margine vuoto."""
    colonne = ["Commessa", "Cliente", "Valore", "Costo_personale", "Costo_trasferte", "Costo_totale",
               "Margine", "Margine_%", "Costo_preventivo", "Margine_previsto"]
    if riepilogo_costi is None or riepilogo_costi.empty:
        return pd.DataFrame(columns=colonne)
    r = riepilogo_costi.copy()
    r["Valore"] = r["Commessa"].map(valori)
    r = r.rename(columns={"Costo_reale_fasi": "Costo_personale", "Costo_ipotetico_fasi": "Costo_preventivo"})
    r["Margine"] = r["Valore"] - r["Costo_totale"]
    r["Margine_%"] = (r["Margine"] / r["Valore"].where(r["Valore"] > 0) * 100).round(1)
    r["Margine_previsto"] = r["Valore"] - r["Costo_preventivo"]
    for col in ("Margine", "Margine_previsto"):
        r[col] = r[col].round(2)
    return r[colonne].sort_values("Margine_%", ascending=True, na_position="last").reset_index(drop=True)

def compute_sessioni_fasi(df):
    """Una riga per ogni sessione Inizio fase -> Fine fase: [Dipendente, Commessa, Fase, Area, Inizio, Ore]
    (ore nette della pausa pranzo, stessa logica dei costi). Serve ai trend di produttività."""
    colonne = ["Dipendente", "Commessa", "Fase", "Area", "Inizio", "Ore"]
    dfn = normalize_datetime(df)
    if dfn.empty:
        return pd.DataFrame(columns=colonne)
    dfn = dfn.copy()
    dfn["Area"] = dfn["Dipendente"].map(get_users_area_map()).fillna("Unknown")
    indice_pause = IndicePauseFasi(dfn)
    dfn = dfn[dfn["Azione"].isin(["Inizio fase", "Fine fase"])]
    mappa_orario_fine = get_users_orario_fine_map()
    ora_attuale = get_current_datetime()
    righe = []
    for (dip, commessa, fase, area), gruppo in dfn.groupby(["Dipendente", "Commessa", "Fase", "Area"]):
        if not commessa or not fase:
            continue
        for inizio, ore, _det in _sessioni_fase_con_fallback_dettaglio(gruppo.sort_values("Timestamp"), dip, mappa_orario_fine, ora_attuale, indice_pause):
            righe.append({"Dipendente": dip, "Commessa": commessa, "Fase": fase, "Area": area, "Inizio": inizio, "Ore": ore})
    return pd.DataFrame(righe, columns=colonne)

def compute_trend_produttivita(fasi_costi, sessioni):
    """Per mese e reparto: ore stimate vs ore effettive delle fasi COMPLETATE (il mese è quello dell'ultima
    sessione di lavoro della fase), con l'indice stimate/effettive (sopra 1 = più veloci del previsto).
    Restituisce [Mese, Area, Ore_stimate, Ore_effettive, Indice, Fasi]."""
    colonne = ["Mese", "Area", "Ore_stimate", "Ore_effettive", "Indice", "Fasi"]
    if fasi_costi is None or fasi_costi.empty or sessioni is None or sessioni.empty:
        return pd.DataFrame(columns=colonne)
    completate = fasi_costi[(fasi_costi["Stato"] == "Completata") & (fasi_costi["Ore_stimate"] > 0) & (fasi_costi["Ore_effettive"] > 0)]
    if completate.empty:
        return pd.DataFrame(columns=colonne)
    ultima = sessioni.groupby(["Commessa", "Fase", "Area"], as_index=False)["Inizio"].max()
    m = completate.merge(ultima, on=["Commessa", "Fase", "Area"], how="inner")
    if m.empty:
        return pd.DataFrame(columns=colonne)
    m["Mese"] = pd.to_datetime(m["Inizio"]).dt.strftime("%Y-%m")
    t = m.groupby(["Mese", "Area"], as_index=False).agg(Ore_stimate=("Ore_stimate", "sum"), Ore_effettive=("Ore_effettive", "sum"), Fasi=("Fase", "count"))
    t["Indice"] = (t["Ore_stimate"] / t["Ore_effettive"]).round(2)
    t["Ore_stimate"] = t["Ore_stimate"].round(1)
    t["Ore_effettive"] = t["Ore_effettive"].round(1)
    return t[colonne].sort_values(["Mese", "Area"]).reset_index(drop=True)

def render_rilevamento_posizione(luogo):
    """Pulsante 'Rileva posizione' sopra Ingresso/Uscita (solo se la verifica è attiva, la modalità
    è Vimek o Trasferta e il componente GPS è installato). Il browser chiede il permesso la prima volta
    e serve una connessione HTTPS. Non blocca nulla: senza posizione la timbratura passa e viene segnalata."""
    if luogo not in ("Vimek", "Trasferta"):
        return
    try:
        if not geo_config()["attiva"] or not geolocalizzazione_disponibile():
            return
        modulo = _load_optional_dependency("streamlit_geolocation")
        n = st.session_state.get("_geo_n", 0)
        st.caption("📍 Prima di timbrare Ingresso o Uscita premi «Rileva posizione»: serve a verificare dove timbri. "
                   "La posizione si legge solo quando premi il pulsante (nessun tracciamento) e la vedono solo il tuo responsabile e l'amministratore.")
        try:
            valore = modulo.streamlit_geolocation(key=f"geo_{n}")
        except TypeError:
            valore = modulo.streamlit_geolocation()
        pos = normalizza_posizione(valore)
        if pos:
            precedente = st.session_state.get("_posizione_gps")
            if precedente and (precedente["lat"], precedente["lon"]) == (pos["lat"], pos["lon"]):
                pos["ts"] = precedente["ts"]                           # stessa posizione: non rinnova la scadenza
            else:
                pos["ts"] = get_current_datetime()
            st.session_state["_posizione_gps"] = pos
        attuale = posizione_in_corso()
        if attuale:
            st.success("📍 Posizione rilevata" + (f" (precisione ±{attuale['acc']:.0f} m)" if attuale.get("acc") is not None else ""))
        else:
            st.session_state.pop("_posizione_gps", None)
            st.caption("Posizione non ancora rilevata.")
    except Exception:
        st.caption("📍 Non riesco a leggere la posizione di questo dispositivo: puoi timbrare lo stesso.")

def _colonna_link_mappa():
    try:
        try:
            return st.column_config.LinkColumn("Mappa", display_text="Apri mappa")
        except TypeError:
            return st.column_config.LinkColumn("Mappa")
    except Exception:
        return None

def render_posizioni_timbrature(user_info, key_prefix):
    """Pagina 'Posizione timbrature': l'amministratore attiva e configura la verifica; amministratore e
    responsabili (per il proprio reparto) vedono chi ha timbrato lontano dal luogo di lavoro, in
    modo impreciso o senza posizione. Non è un controllo disciplinare automatico: è una segnalazione."""
    st.subheader("📍 Dove si è timbrato")
    cfg = geo_config()
    e_admin = user_info.get("role") == "admin"
    if e_admin:
        with st.expander("⚙️ Impostazioni della verifica (solo amministratore)", expanded=not cfg["attiva"]):
            st.warning("In Italia la geolocalizzazione dei lavoratori richiede informativa privacy e, di norma, accordo sindacale o "
                       "autorizzazione dell'Ispettorato del Lavoro (art. 4 Statuto dei Lavoratori): verifica con il consulente del lavoro "
                       "prima di attivarla. La posizione si legge solo quando il dipendente preme «Rileva posizione», solo su Ingresso e Uscita, "
                       "e non blocca mai la timbratura.")
            if geolocalizzazione_disponibile():
                st.success("✅ Il componente per leggere il GPS è installato.")
            else:
                st.error("Il componente per leggere il GPS non è installato: aggiungi la riga `streamlit-geolocation` al file requirements.txt e riavvia l'app.")
            sede = get_sede_aziendale()
            if sede["lat"] is None:
                st.warning("La sede aziendale non ha coordinate: impostala in «Mappa impianti» altrimenti per le timbrature in sede non c'è nulla da confrontare.")
            attiva = st.checkbox("Attiva la verifica della posizione", value=cfg["attiva"], key=f"{key_prefix}_attiva")
            c1, c2, c3, c4 = st.columns(4)
            raggio_sede = c1.number_input("Raggio sede (m)", min_value=50.0, max_value=5000.0, step=50.0, value=float(cfg["raggio_sede"]), key=f"{key_prefix}_r_sede")
            raggio_imp = c2.number_input("Raggio impianto (m)", min_value=50.0, max_value=10000.0, step=50.0, value=float(cfg["raggio_impianto"]), key=f"{key_prefix}_r_imp")
            precisione = c3.number_input("Precisione GPS massima (m)", min_value=20.0, max_value=5000.0, step=20.0, value=float(cfg["precisione_max"]), key=f"{key_prefix}_prec",
                                         help="Se il GPS è meno preciso di così e la distanza non basta a dire che è fuori zona, l'esito è «Incerta».")
            giorni = c4.number_input("Conserva per (giorni)", min_value=7, max_value=730, step=1, value=int(cfg["giorni"]), key=f"{key_prefix}_giorni",
                                     help="Le posizioni più vecchie vengono cancellate automaticamente.")
            if st.button("💾 Salva impostazioni", key=f"{key_prefix}_salva_cfg"):
                salva_geo_config(attiva, float(raggio_sede or 300), float(raggio_imp or 500), float(precisione or 300), int(giorni or 90))
                notifica_e_ricarica("Impostazioni della posizione salvate.")
            st.caption("Cosa si controlla: in modalità «Vimek» la distanza dalla sede; in «Trasferta» la distanza dall'impianto della commessa della trasferta "
                       "(se l'impianto ha le coordinate); in «Smart» niente. Esiti: Dentro, Fuori zona, Incerta (GPS troppo impreciso), Senza posizione.")
    if not cfg["attiva"]:
        st.info("La verifica della posizione non è attiva: nessuna posizione viene rilevata." + ("" if e_admin else " La attiva l'amministratore."))
    try:
        elimina_posizioni_vecchie()
    except Exception:
        pass
    periodo = st.selectbox("Periodo", ["Ultimi 7 giorni", "Ultimi 30 giorni", "Ultimi 90 giorni"], key=f"{key_prefix}_periodo")
    giorni_periodo = {"Ultimi 7 giorni": 7, "Ultimi 30 giorni": 30, "Ultimi 90 giorni": 90}[periodo]
    oggi = datetime.date.today()
    nomi = None if e_admin else get_users_in_area(user_info.get("area"))
    df = carica_posizioni_timbrature(oggi - datetime.timedelta(days=giorni_periodo), oggi, nomi)
    if df.empty:
        st.info("Nessuna posizione registrata nel periodo.")
        return
    colonne = st.columns(len(ESITI_POSIZIONE))
    for col, esito in zip(colonne, ESITI_POSIZIONE):
        col.metric(esito, int((df["Esito"] == esito).sum()))
    scelti = st.multiselect("Mostra", ESITI_POSIZIONE, default=["Fuori zona", "Incerta", "Senza posizione"], key=f"{key_prefix}_esiti")
    vista = df[df["Esito"].isin(scelti)] if scelti else df
    if vista.empty:
        st.success("Nessuna timbratura da segnalare con questi filtri.")
        return
    config = {"Mappa": _colonna_link_mappa()} if _colonna_link_mappa() is not None else None
    st.dataframe(vista, use_container_width=True, hide_index=True, column_config=config)
    st.caption("Distanza in linea d'aria dal luogo in cui si doveva essere. La precisione del GPS di telefoni e computer varia: «Incerta» non significa un'irregolarità.")

def render_installa_app():
    """Istruzioni per mettere Timbra sulla schermata Home del telefono (apre il sito a schermo intero)."""
    with st.expander("📲 Usa Timbra come un'app sul telefono"):
        st.markdown(
            "Non serve scaricare nulla dallo store: basta aggiungere il sito alla schermata Home.\n\n"
            "**iPhone (Safari)**: apri Timbra, tocca il pulsante *Condividi* (il quadrato con la freccia) → *Aggiungi alla schermata Home* → *Aggiungi*.\n\n"
            "**Android (Chrome)**: apri Timbra, tocca i tre puntini in alto a destra → *Aggiungi a schermata Home* (o *Installa app*) → *Aggiungi*.\n\n"
            "Da quel momento hai l'icona di Timbra, che si apre a schermo intero. "
            "Le notifiche si vedono nella campanella 🔔 in alto quando apri l'app (non arrivano come notifiche del telefono).")

def _grafico_barre_doppie(dati, categoria, serie_a, serie_b, nome_a, nome_b, altezza=320):
    """Barre orizzontali sovrapposte: la prima serie larga e chiara, la seconda stretta e scura."""
    base = alt.Chart(dati).encode(y=alt.Y(f"{categoria}:N", sort=None, title=None))
    larga = base.mark_bar(size=22, color="#9db6d6").encode(x=alt.X(f"{serie_a}:Q", title=None), tooltip=[alt.Tooltip(f"{categoria}:N"), alt.Tooltip(f"{serie_a}:Q", title=nome_a, format=",.0f")])
    stretta = base.mark_bar(size=9, color="#0b2a4a").encode(x=alt.X(f"{serie_b}:Q"), tooltip=[alt.Tooltip(f"{categoria}:N"), alt.Tooltip(f"{serie_b}:Q", title=nome_b, format=",.0f")])
    return (larga + stretta).properties(height=max(altezza, 36 * len(dati)))

def _orario_su_giorno(giorno, testo):
    """Timestamp del giorno indicato all'ora 'HH:MM', oppure None se il testo non è un orario."""
    try:
        ore, minuti = str(testo).split(":")[:2]
        return pd.Timestamp(giorno) + pd.Timedelta(hours=int(ore), minutes=int(minuti))
    except (ValueError, TypeError):
        return None

def gantt_traccia_commessa_dati(storico, modo="giorni", ora_attuale=None):
    """Barre del Gantt 'chi ha lavorato sulla commessa', dalle sessioni di get_storico_attivita_commessa.
    modo='giorni': una barra larga un giorno per ogni dipendente e giorno lavorato (fasi e ore del giorno
    nel suggerimento); modo='ore': una barra per ogni sessione, dall'inizio alla fine (una sessione ancora
    aperta arriva fino a ora). Restituisce [Dipendente, Area, Dal, Al, Ore, Fasi, Sessioni] in ordine di tempo."""
    colonne = ["Dipendente", "Area", "Dal", "Al", "Ore", "Fasi", "Sessioni"]
    if storico is None or storico.empty:
        return pd.DataFrame(columns=colonne)
    ora_attuale = ora_attuale or get_current_datetime()
    righe = []
    for _, r in storico.iterrows():
        giorno = pd.Timestamp(r["Data"]).normalize()
        ore = float(r["Ore"]) if pd.notna(r["Ore"]) else 0.0
        if modo == "ore":
            inizio = _orario_su_giorno(giorno, r["Inizio"])
            if inizio is None:
                continue
            if str(r["Fine"]).startswith("("):
                fine = max(pd.Timestamp(ora_attuale), inizio)
            else:
                fine = _orario_su_giorno(giorno, r["Fine"])
                if fine is None:
                    fine = inizio
                elif fine <= inizio:
                    fine += pd.Timedelta(days=1)                      # turno a cavallo della mezzanotte
            fine = max(fine, inizio + pd.Timedelta(minutes=10))        # almeno 10 minuti, altrimenti la barra non si vede
            righe.append({"Dipendente": r["Dipendente"], "Area": r["Area"], "Dal": inizio, "Al": fine, "Ore": ore, "Fasi": r["Fase"], "Sessioni": 1})
        else:
            righe.append({"Dipendente": r["Dipendente"], "Area": r["Area"], "Dal": giorno, "Al": giorno + pd.Timedelta(days=1), "Ore": ore, "Fasi": r["Fase"], "Sessioni": 1})
    if not righe:
        return pd.DataFrame(columns=colonne)
    dati = pd.DataFrame(righe)
    if modo != "ore":
        dati = dati.groupby(["Dipendente", "Area", "Dal", "Al"], as_index=False).agg(
            Ore=("Ore", "sum"), Fasi=("Fasi", lambda x: ", ".join(sorted(set(map(str, x))))), Sessioni=("Sessioni", "sum"))
    dati["Ore"] = dati["Ore"].round(2)
    return dati[colonne].sort_values(["Dal", "Dipendente"]).reset_index(drop=True)

def colori_per_dipendenti(nomi):
    """(dominio, colori) per Altair: il colore che ciascun dipendente ha scelto nel profilo (o impostato
    dall'amministratore); #4fa8ff se non ne ha uno."""
    mappa = get_users_colors_map()
    nomi = list(nomi)
    return nomi, [mappa.get(n) or "#4fa8ff" for n in nomi]

def render_gantt_traccia_commessa(storico, key_prefix):
    """Gantt degli operatori che hanno lavorato su una commessa nel tempo: una riga per operatore, barre
    nel colore del suo profilo. 'Giorno per giorno' dà la visione d'insieme; 'Ora per ora' mostra le singole
    sessioni di un periodo scelto."""
    modo = st.radio("Dettaglio", ["📅 Giorno per giorno", "🕒 Ora per ora"], horizontal=True, key=f"{key_prefix}_gantt_modo")
    per_ore = modo.startswith("🕒")
    giorni_lavorati = pd.to_datetime(storico["Data"])
    primo, ultimo = giorni_lavorati.min().date(), giorni_lavorati.max().date()
    c1, c2, c3 = st.columns(3)
    c1.metric("Operatori", int(storico["Dipendente"].nunique()))
    c2.metric("Ore lavorate", f"{float(storico['Ore'].fillna(0).sum()):.1f}")
    c3.metric("Dal – al", f"{primo:%d/%m/%y} – {ultimo:%d/%m/%y}")
    if per_ore:
        da_default = max(primo, ultimo - datetime.timedelta(days=6))
        cc1, cc2 = st.columns(2)
        da = cc1.date_input("Dal", value=da_default, key=f"{key_prefix}_gantt_da") or da_default
        a = cc2.date_input("Al", value=ultimo, key=f"{key_prefix}_gantt_a") or ultimo
        storico = storico[(giorni_lavorati.dt.date >= da) & (giorni_lavorati.dt.date <= a)]
        if storico.empty:
            st.info("Nessuna sessione in questo periodo.")
            return
    dati = gantt_traccia_commessa_dati(storico, "ore" if per_ore else "giorni")
    if dati.empty:
        st.info("Nessuna sessione con orari da mostrare.")
        return
    ordine = list(dati.groupby("Dipendente")["Dal"].min().sort_values().index)
    dominio, colori = colori_per_dipendenti(ordine)
    asse = alt.Axis(format="%d/%m %H:%M", labelAngle=-30) if per_ore else alt.Axis(format="%d/%m", labelAngle=-30)
    grafico = alt.Chart(dati).mark_bar(cornerRadius=2, stroke="#0b2a4a", strokeWidth=0.4).encode(
        x=alt.X("Dal:T", title=None, axis=asse), x2="Al:T",
        y=alt.Y("Dipendente:N", sort=ordine, title=None),
        color=alt.Color("Dipendente:N", scale=alt.Scale(domain=dominio, range=colori), legend=None),
        tooltip=[alt.Tooltip("Dipendente:N"), alt.Tooltip("Area:N"), alt.Tooltip("Dal:T", format="%d/%m/%Y %H:%M" if per_ore else "%d/%m/%Y"),
                 alt.Tooltip("Ore:Q", format=".2f"), alt.Tooltip("Fasi:N"), alt.Tooltip("Sessioni:Q")]
    ).properties(height=max(120, 42 * len(ordine) + 50)).interactive(bind_y=False)
    st.altair_chart(grafico, use_container_width=True)
    st.caption("Il colore di ogni operatore è quello scelto nel suo Profilo. Passa il mouse su una barra per vedere fasi e ore." +
               (" Ogni barra è una sessione." if per_ore else " Ogni barra è un giorno in cui ha lavorato su questa commessa."))

def render_resoconto_commesse(df, key_prefix, area=None):
    """Pagina 'Resoconto Commesse': ore per dipendente (con scelta di reparto e dipendente), ore stimate vs
    effettive per fase, e traccia delle lavorazioni di una commessa con il Gantt degli operatori. 'area'
    restringe tutto a un reparto (vista del responsabile); None = tutta l'azienda (amministratore e area Costi)."""
    st.write("### 📊 Ore di Lavoro per Commessa" + (f" — Area {area}" if area else ""))
    col_i, col_f = st.columns(2)
    inizio = col_i.date_input("Inizio", value=datetime.date.today().replace(day=1), key=f"{key_prefix}_inizio") or datetime.date.today().replace(day=1)
    fine = col_f.date_input("Fine", value=datetime.date.today(), key=f"{key_prefix}_fine") or datetime.date.today()

    st.write("#### Per dipendente")
    if area:
        reparto = area
    else:
        reparto = st.selectbox("Reparto", get_area_names(), key=f"{key_prefix}_reparto")
    membri = get_users_in_area(reparto)
    scelta_dip = st.selectbox("Dipendente", ["Tutti i dipendenti"] + list(membri), key=f"{key_prefix}_dipendente_{reparto}")
    ore_commesse = compute_hours_by_commessa(df, inizio, fine)
    if not ore_commesse.empty:
        ore_commesse = ore_commesse[ore_commesse["Dipendente"].isin([scelta_dip] if scelta_dip != "Tutti i dipendenti" else list(membri))]
    if ore_commesse.empty:
        st.info("Nessun dato sulle commesse per questa scelta nel periodo." if membri else "Nessun dipendente in questo reparto.")
    else:
        m1, m2 = st.columns(2)
        m1.metric("Ore sulle commesse", f"{float(ore_commesse['Ore_lavorate'].sum()):.1f}")
        m2.metric("Commesse", int(ore_commesse["Commessa"].nunique()))
        st.dataframe(ore_commesse.sort_values(["Dipendente", "Ore_lavorate"], ascending=[True, False]), use_container_width=True, hide_index=True)
        per_commessa = ore_commesse.groupby("Commessa", as_index=False)["Ore_lavorate"].sum().sort_values("Ore_lavorate", ascending=False)
        st.altair_chart(alt.Chart(per_commessa).mark_bar().encode(
            x=alt.X("Ore_lavorate:Q", title="Ore"), y=alt.Y("Commessa:N", sort="-x", title=None),
            tooltip=["Commessa:N", alt.Tooltip("Ore_lavorate:Q", format=".2f")]).properties(height=max(120, 32 * len(per_commessa) + 40)), use_container_width=True)

    st.markdown("---")
    st.write("#### Per fase (ore stimate vs ore effettive)")
    st.caption("Le ore effettive sono tutte quelle timbrate sulla fase, dall'inizio della commessa: le ore stimate sono un totale per fase, "
               "quindi vanno confrontate con tutto il lavoro svolto e non solo con le date scelte sopra (valgono per 'Per dipendente').")
    commessa_filtro, nomi_filtrati_fase = selettore_commessa_filtrato(
        f"{key_prefix}_fase", key_commessa=f"{key_prefix}_commessa_filtro", etichetta="Commessa",
        opzioni_extra=("Tutte le commesse",), restituisci_nomi=True)
    produttivita_dettaglio, filtrata_fase = produttivita_commesse_filtrata(df, datetime.date.min, datetime.date.max, area, commessa_filtro, nomi_filtrati_fase)
    if produttivita_dettaglio.empty:
        if filtrata_fase:
            st.info("Nessuna fase da mostrare per le commesse che corrispondono ai filtri.")
        else:
            st.info("Nessuna fase con ore stimate configurata" + (" per il tuo reparto" if area else "") + ". Vai su 'Gestione Commesse' per crearle.")
    else:
        st.dataframe(produttivita_dettaglio, use_container_width=True)
        chart_data = produttivita_dettaglio.melt(id_vars=["Commessa", "Fase", "Area"], value_vars=["Ore_stimate", "Ore_effettive"], var_name="Tipo", value_name="Ore")
        st.altair_chart(alt.Chart(chart_data).mark_bar().encode(
            x=alt.X("Ore:Q"), y=alt.Y("Fase:N", sort="-x"), color=alt.Color("Tipo:N"), row=alt.Row("Commessa:N"),
            tooltip=["Commessa:N", "Fase:N", "Area:N", "Tipo:N", "Ore:Q"]).properties(height=30 * len(produttivita_dettaglio) + 60), use_container_width=True)

    st.markdown("---")
    st.write("#### 🔎 Traccia lavorazioni di una commessa (chi ha fatto cosa)")
    st.caption("Ogni sessione Inizio fase → Fine fase su questa commessa, per avere traccia di tutto il processo produttivo (non limitata al periodo scelto sopra)."
               + (" Qui vedi solo il lavoro del tuo reparto." if area else ""))
    if not get_commesse_names():
        st.info("Nessuna commessa configurata.")
        return
    commessa_traccia = selettore_commessa_filtrato(f"{key_prefix}_traccia", key_commessa=f"{key_prefix}_commessa_traccia", etichetta="Commessa")
    if commessa_traccia is None:
        return
    mostra_info_commessa(commessa_traccia)
    storico = get_storico_attivita_commessa(commessa_traccia, df)
    if area and not storico.empty:
        storico = storico[storico["Dipendente"].isin(get_users_in_area(area))]
    if storico.empty:
        st.info("Nessuna lavorazione registrata finora su questa commessa.")
        return
    st.markdown("**Gantt degli operatori**")
    render_gantt_traccia_commessa(storico, key_prefix)
    with st.expander("📋 Elenco delle sessioni", expanded=False):
        st.dataframe(storico, use_container_width=True, hide_index=True)

def render_colore_profilo(username, nome, key_prefix):
    """Scelta del proprio colore nel Profilo: è il colore con cui si compare nei Gantt e nei report."""
    attuale = get_user_color(nome) or "#4fa8ff"
    nuovo = st.color_picker("🎨 Il mio colore", value=attuale, key=f"{key_prefix}_colore_profilo",
                            help="È il colore delle tue barre nei Gantt (per esempio nella traccia delle lavorazioni di una commessa) e nei report.")
    if st.button("Salva il colore", key=f"{key_prefix}_colore_salva") and nuovo:
        if not re.fullmatch(r"#[0-9a-fA-F]{6}", str(nuovo)):
            st.error("Colore non valido.")
        else:
            with db_connect() as conn:
                c = conn.cursor()
                c.execute("UPDATE utenti SET colore=? WHERE username=?", (str(nuovo), username))
                conn.commit()
            notifica_e_ricarica("Colore salvato.")

def render_bi_commesse(df, key_prefix):
    """Pagina 'Margini e produttività': marginalità delle commesse (valore - costo reale) e produttività
    dei reparti (ore stimate vs effettive, anche come trend mensile). Riservata ad amministratore e area Costi."""
    st.subheader("📈 Marginalità e produttività")
    vista = st.radio("Cosa vuoi vedere?", ["💶 Marginalità delle commesse", "⏱️ Produttività dei reparti"], horizontal=True, key=f"{key_prefix}_vista")
    if vista.startswith("💶"):
        valori = get_valori_commesse()
        marg = calcola_marginalita_commesse(get_riepilogo_costi_commesse(df), valori)
        with st.expander("✏️ Imposta il valore (€) di una commessa", expanded=not valori):
            st.caption("Il valore è quanto la commessa è stata venduta: serve a calcolare il margine. È facoltativo e lo vedono solo amministratore e area Costi.")
            nomi = get_commesse_names()
            if nomi:
                scelta = st.selectbox("Commessa", nomi, key=f"{key_prefix}_valore_commessa")
                attuale = valori.get(scelta)
                col1, col2 = st.columns([3, 1])
                nuovo = col1.number_input("Valore della commessa (€)", min_value=0.0, step=1000.0, value=float(attuale or 0.0), key=f"{key_prefix}_valore_{scelta}")
                togli = col2.checkbox("Nessun valore", value=attuale is None, key=f"{key_prefix}_valore_nessuno_{scelta}")
                if st.button("💾 Salva valore", key=f"{key_prefix}_valore_salva"):
                    ok, errore = imposta_valore_commessa(scelta, None if togli else float(nuovo or 0.0))
                    if ok:
                        notifica_e_ricarica(f"Valore di {scelta} salvato.")
                    else:
                        st.error(errore)
        if marg.empty:
            st.info("Nessuna commessa configurata.")
            return
        con_valore = marg[marg["Valore"].notna() & (marg["Valore"] > 0)]
        if con_valore.empty:
            st.info("Nessuna commessa ha ancora il valore: impostalo qui sopra per vedere i margini.")
            st.dataframe(marg[["Commessa", "Cliente", "Costo_personale", "Costo_trasferte", "Costo_totale"]], use_container_width=True, hide_index=True)
            return
        valore_tot, costo_tot = float(con_valore["Valore"].sum()), float(con_valore["Costo_totale"].sum())
        c1, c2, c3, c4 = st.columns(4)
        c1.metric("Valore commesse", f"{valore_tot:,.0f} €".replace(",", "."))
        c2.metric("Costo reale", f"{costo_tot:,.0f} €".replace(",", "."))
        c3.metric("Margine", f"{valore_tot - costo_tot:,.0f} €".replace(",", "."))
        c4.metric("Margine %", f"{(valore_tot - costo_tot) / valore_tot * 100:.1f}%")
        senza = len(marg) - len(con_valore)
        if senza:
            st.caption(f"{senza} commesse senza valore non compaiono nei grafici e nei totali.")
        st.markdown("**Margine % per commessa**")
        dati_m = con_valore.assign(Segno=lambda d: d["Margine_%"].apply(lambda x: "Positivo" if x >= 0 else "Negativo"))
        st.altair_chart(alt.Chart(dati_m).mark_bar().encode(
            y=alt.Y("Commessa:N", sort=None, title=None), x=alt.X("Margine_%:Q", title="Margine %"),
            color=alt.Color("Segno:N", scale=alt.Scale(domain=["Positivo", "Negativo"], range=["#16a34a", "#dc2626"]), legend=None),
            tooltip=[alt.Tooltip("Commessa:N"), alt.Tooltip("Margine_%:Q", title="Margine %"), alt.Tooltip("Margine:Q", format=",.0f", title="Margine €")]
        ).properties(height=max(240, 30 * len(dati_m))), use_container_width=True)
        st.markdown("**Valore (barra larga chiara) e costo reale (barra stretta scura)**")
        st.altair_chart(_grafico_barre_doppie(con_valore, "Commessa", "Valore", "Costo_totale", "Valore €", "Costo reale €"), use_container_width=True)
        st.dataframe(con_valore, use_container_width=True, hide_index=True)
        st.caption("Costo reale = ore timbrate sulle fasi × costo orario (livello e categoria operaio/impiegato) + costi delle trasferte. Non comprende materiali, acquisti e costi generali: "
                   "il margine è quindi una stima per eccesso. «Margine previsto» usa le ore stimate delle fasi (preventivo).")
    else:
        fasi_costi = compute_costi_fasi_commessa(df)
        if fasi_costi.empty:
            st.info("Nessuna fase configurata.")
            return
        solo_complete = st.checkbox("Confronta solo le fasi completate", value=True, key=f"{key_prefix}_solo_complete",
                                    help="Una fase ancora aperta ha meno ore effettive di quelle che avrà: confrontarla con le ore stimate la farebbe sembrare troppo veloce.")
        base = fasi_costi[(fasi_costi["Ore_stimate"] > 0)]
        if solo_complete:
            base = base[base["Stato"] == "Completata"]
        per_area = base.groupby("Area", as_index=False).agg(Ore_stimate=("Ore_stimate", "sum"), Ore_effettive=("Ore_effettive", "sum"), Fasi=("Fase", "count"))
        if per_area.empty:
            st.info("Nessuna fase completata con ore stimate: appena ce ne sono compare il confronto.")
        else:
            per_area["Indice"] = (per_area["Ore_stimate"] / per_area["Ore_effettive"].where(per_area["Ore_effettive"] > 0)).round(2)
            st.markdown("**Ore stimate (barra larga chiara) e ore effettive (barra stretta scura) per reparto**")
            st.altair_chart(_grafico_barre_doppie(per_area, "Area", "Ore_stimate", "Ore_effettive", "Ore stimate", "Ore effettive"), use_container_width=True)
            st.dataframe(per_area.round(1), use_container_width=True, hide_index=True)
        sessioni = compute_sessioni_fasi(df)
        trend = compute_trend_produttivita(fasi_costi, sessioni)
        st.markdown("**Trend mensile dell'indice di produttività** (ore stimate ÷ ore effettive delle fasi completate: sopra 1 = più veloci del previsto)")
        if trend.empty:
            st.info("Il trend compare quando ci sono fasi completate con ore stimate e ore timbrate.")
        else:
            linee = alt.Chart(trend).mark_line(point=True).encode(x=alt.X("Mese:N", title=None), y=alt.Y("Indice:Q"), color="Area:N",
                                                                   tooltip=["Mese", "Area", "Ore_stimate", "Ore_effettive", "Indice", "Fasi"])
            riferimento = alt.Chart(pd.DataFrame({"y": [1.0]})).mark_rule(strokeDash=[4, 4], color="#6b7280").encode(y="y:Q")
            st.altair_chart((linee + riferimento).properties(height=300), use_container_width=True)
            st.dataframe(trend, use_container_width=True, hide_index=True)
        if not sessioni.empty:
            st.markdown("**Ore lavorate sulle fasi, per mese e reparto**")
            mensili = sessioni.assign(Mese=pd.to_datetime(sessioni["Inizio"]).dt.strftime("%Y-%m")).groupby(["Mese", "Area"], as_index=False)["Ore"].sum()
            st.altair_chart(alt.Chart(mensili).mark_bar().encode(x=alt.X("Mese:N", title=None), y=alt.Y("Ore:Q"), color="Area:N",
                                                                 tooltip=["Mese", "Area", alt.Tooltip("Ore:Q", format=".1f")]).properties(height=280), use_container_width=True)
        st.caption("Il mese di una fase completata è quello della sua ultima sessione di lavoro. Le ore effettive sono quelle timbrate con Inizio/Fine fase, nette della pausa pranzo.")

def generate_pdf_report(employee_name, period_start, period_end, df_timbrature, _df_requests=None, df_ore_fasi_commessa=None):
    """Genera un rapporto PDF professionale. df_ore_fasi_commessa (facoltativo, da
    compute_ore_fasi_per_commessa) è il dettaglio ore per fase raggruppato per
    commessa: se passato, il PDF mostra una tabella per commessa (con il totale ore e
    le sue fasi) invece dell'elenco grezzo delle timbrature (ingresso/uscita/pausa
    pranzo compresi) di df_timbrature, su richiesta esplicita di Marco perché quel
    dettaglio grezzo lo interessa poco: gli interessano le fasi lavorate e le
    commesse. Se df_ore_fasi_commessa non è passato (es. il report generale
    multi-dipendente dell'admin), il comportamento resta quello di sempre con
    l'elenco grezzo delle timbrature."""
    if not PDF_AVAILABLE:
        st.error("❌ Libreria ReportLab non installata. Installa con: pip install reportlab")
        return None
    
    try:
        buffer = BytesIO()
        doc = SimpleDocTemplate(buffer, pagesize=A4, topMargin=0.5*inch, bottomMargin=0.5*inch)
        story = []
        styles = getSampleStyleSheet()
        
        # Titolo (stesso blu Vimek e stesso logo usati nel sito)
        title_style = ParagraphStyle(
            'CustomTitle',
            parent=styles['Heading1'],
            fontSize=24,
            textColor=colors.HexColor(VIMEK_NAVY),
            spaceAfter=6,
            alignment=1
        )
        logo_pdf = _logo_reportlab_image()
        if logo_pdf is not None:
            intestazione_logo = Table([[logo_pdf, Paragraph("RAPPORTO TIMBRATURE", title_style)]],
                                       colWidths=[0.85 * inch, None])
            intestazione_logo.setStyle(TableStyle([
                ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
                ('ALIGN', (0, 0), (0, 0), 'LEFT'),
            ]))
            story.append(intestazione_logo)
        else:
            story.append(Paragraph("📊 RAPPORTO TIMBRATURE", title_style))
        story.append(Spacer(1, 0.2*inch))
        
        # Informazioni dipendente
        info_style = styles['Normal']
        story.append(Paragraph(f"<b>Dipendente:</b> {employee_name}", info_style))
        story.append(Paragraph(f"<b>Periodo:</b> {period_start.isoformat()} → {period_end.isoformat()}", info_style))
        story.append(Paragraph(f"<b>Data generazione:</b> {datetime.date.today().isoformat()}", info_style))
        story.append(Spacer(1, 0.3*inch))

        if df_ore_fasi_commessa is not None:
            # Vista richiesta da Marco: niente timbrature grezze di ingresso/uscita/
            # pausa pranzo, solo le fasi lavorate raggruppate per commessa, con il
            # totale ore di ciascuna commessa e, dentro, le sue fasi con le ore.
            if df_ore_fasi_commessa.empty:
                story.append(Paragraph("Nessuna fase lavorata nel periodo selezionato.", styles['Normal']))
            else:
                for commessa in df_ore_fasi_commessa["Commessa"].unique():
                    fasi_commessa_pdf = df_ore_fasi_commessa[df_ore_fasi_commessa["Commessa"] == commessa]
                    ore_totali_commessa = fasi_commessa_pdf["Ore"].sum()
                    story.append(Paragraph(f"<b>Commessa {commessa} — Totale: {ore_totali_commessa:.2f} h</b>", styles['Heading2']))
                    tabella_fasi_data = [["Fase", "Ore"]]
                    for _, riga_fase in fasi_commessa_pdf.iterrows():
                        tabella_fasi_data.append([str(riga_fase["Fase"])[:45], f"{riga_fase['Ore']:.2f} h"])
                    tabella_fasi = Table(tabella_fasi_data, colWidths=[4*inch, 1.5*inch])
                    tabella_fasi.setStyle(TableStyle([
                        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor(VIMEK_NAVY)),
                        ('TEXTCOLOR', (0, 0), (-1, 0), colors.whitesmoke),
                        ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
                        ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
                        ('FONTSIZE', (0, 0), (-1, 0), 9),
                        ('BOTTOMPADDING', (0, 0), (-1, 0), 8),
                        ('GRID', (0, 0), (-1, -1), 1, colors.HexColor('#c9d3dc')),
                        ('FONTSIZE', (0, 1), (-1, -1), 8),
                        ('BACKGROUND', (0, 1), (-1, -1), colors.HexColor('#eef3f8')),
                    ]))
                    story.append(tabella_fasi)
                    story.append(Spacer(1, 0.25*inch))
        elif not df_timbrature.empty:
            # Comportamento invariato per chi non passa df_ore_fasi_commessa (es. il
            # report generale multi-dipendente dell'admin): elenco grezzo timbrature.
            story.append(Paragraph("<b>Dettaglio Timbrature</b>", styles['Heading2']))

            # Se il report copre più dipendenti, aggiungi la colonna Dipendente e
            # colora ogni riga con il colore assegnato a quel dipendente, per
            # individuarli a colpo d'occhio.
            dipendenti_presenti = df_timbrature['Dipendente'].astype(str).unique().tolist() if 'Dipendente' in df_timbrature.columns else []
            multi_dipendente = len(dipendenti_presenti) > 1
            colori_dipendenti = get_users_colors_map() if multi_dipendente else {}

            intestazione = (["Dipendente"] if multi_dipendente else []) + ["Data", "Azione", "Luogo", "Ora", "Commessa"]
            table_data = [intestazione]
            for _, row in df_timbrature.iterrows():
                riga = []
                if multi_dipendente:
                    riga.append(str(row.get('Dipendente', '-'))[:18])
                riga += [
                    str(row.get('Data', '-'))[:10],
                    str(row.get('Azione', '-'))[:15],
                    str(row.get('Luogo', '-'))[:12],
                    str(row.get('Ora', '-'))[:8],
                    str(row.get('Commessa', '-'))[:15]
                ]
                table_data.append(riga)

            col_widths = ([1.1*inch] if multi_dipendente else []) + [1.1*inch, 1.2*inch, 1*inch, 0.8*inch, 1.4*inch]
            table = Table(table_data, colWidths=col_widths)
            stile_tabella = [
                ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor(VIMEK_NAVY)),
                ('TEXTCOLOR', (0, 0), (-1, 0), colors.whitesmoke),
                ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
                ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
                ('FONTSIZE', (0, 0), (-1, 0), 9),
                ('BOTTOMPADDING', (0, 0), (-1, 0), 8),
                ('GRID', (0, 0), (-1, -1), 1, colors.HexColor('#c9d3dc')),
                ('FONTSIZE', (0, 1), (-1, -1), 8),
            ]
            if multi_dipendente:
                for i, (_, row) in enumerate(df_timbrature.iterrows(), start=1):
                    colore_riga = colori_dipendenti.get(str(row.get('Dipendente', '')), '#f5f5dc')
                    stile_tabella.append(('BACKGROUND', (0, i), (-1, i), colors.HexColor(colore_riga)))
            else:
                stile_tabella.append(('BACKGROUND', (0, 1), (-1, -1), colors.HexColor('#eef3f8')))
            table.setStyle(TableStyle(stile_tabella))
            story.append(table)
            story.append(Spacer(1, 0.2*inch))

            if multi_dipendente:
                story.append(Paragraph("<b>Legenda dipendenti</b>", styles['Heading3']))
                for dip in sorted(dipendenti_presenti):
                    colore_dip = colori_dipendenti.get(dip, '#f5f5dc')
                    story.append(Paragraph(
                        f'<font backColor="{colore_dip}">&nbsp;&nbsp;&nbsp;&nbsp;</font>&nbsp; {dip}',
                        styles['Normal']
                    ))
                story.append(Spacer(1, 0.2*inch))

        doc.build(story)
        buffer.seek(0)
        return buffer
    except Exception as e:
        st.error(f"Errore nella generazione PDF: {e}")
        return None

def generate_pdf_cartellino_mensile(nome_dipendente, anno, mese, cartellino_df, totali, saldo):
    """Genera il PDF del cartellino mensile di un dipendente: una riga per ogni giorno
    (ingresso/uscita, pausa pranzo, luogo, ore ordinarie/straordinarie), seguita dai
    totali del mese e dal saldo ferie/permessi maturato. Non elenca più le commesse/
    fasi lavorate (vedi compute_cartellino_mensile: tolta su richiesta di Marco)."""
    if not PDF_AVAILABLE:
        st.error("❌ Libreria ReportLab non installata. Installa con: pip install reportlab")
        return None

    try:
        buffer = BytesIO()
        doc = SimpleDocTemplate(buffer, pagesize=landscape(A4), topMargin=0.4*inch, bottomMargin=0.4*inch)
        story = []
        styles = getSampleStyleSheet()

        title_style = ParagraphStyle('CartellinoTitle', parent=styles['Heading1'], fontSize=18,
                                      textColor=colors.HexColor(VIMEK_NAVY), spaceAfter=6, alignment=1)
        titolo_cartellino = f"CARTELLINO MENSILE — {calendar.month_name[mese].capitalize()} {anno}"
        logo_pdf = _logo_reportlab_image()
        if logo_pdf is not None:
            intestazione_logo = Table([[logo_pdf, Paragraph(titolo_cartellino, title_style)]],
                                       colWidths=[0.75 * inch, None])
            intestazione_logo.setStyle(TableStyle([
                ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
                ('ALIGN', (0, 0), (0, 0), 'LEFT'),
            ]))
            story.append(intestazione_logo)
        else:
            story.append(Paragraph(f"🗓️ {titolo_cartellino}", title_style))
        story.append(Spacer(1, 0.15*inch))

        info_style = styles['Normal']
        story.append(Paragraph(f"<b>Dipendente:</b> {nome_dipendente}", info_style))
        story.append(Paragraph(f"<b>Data generazione:</b> {datetime.date.today().isoformat()}", info_style))
        story.append(Spacer(1, 0.2*inch))

        if not cartellino_df.empty:
            intestazione = ["Giorno", "Ingresso", "Uscita", "Inizio\nPausa", "Fine\nPausa", "Dove", "Ore\nord.", "Ore\nstraord.", "Ore\nviaggio", "Ore\narrot.", "Ore per\nportale"]
            table_data = [intestazione]
            for _, row in cartellino_df.iterrows():
                table_data.append([
                    str(row.get("Giorno", "-")),
                    str(row.get("Ingresso", "-")),
                    str(row.get("Uscita", "-")),
                    str(row.get("Inizio Pausa", "-")),
                    str(row.get("Fine Pausa", "-")),
                    str(row.get("Dove", "-"))[:20],
                    str(row.get("Ore ordinarie", 0)),
                    str(row.get("Ore straordinarie", 0)),
                    str(row.get("Ore viaggio", 0)),
                    str(row.get("Ore Arrotondate", 0)),
                    str(row.get("Ore Per Portale", "0,00")),
                ])
            col_widths = [1.0*inch, 0.8*inch, 0.8*inch, 0.8*inch, 0.8*inch, 1.7*inch, 0.65*inch, 0.75*inch, 0.65*inch, 0.7*inch, 0.8*inch]
            table = Table(table_data, colWidths=col_widths, repeatRows=1)
            stile_tabella = [
                ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor(VIMEK_NAVY)),
                ('TEXTCOLOR', (0, 0), (-1, 0), colors.whitesmoke),
                ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
                ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
                ('FONTSIZE', (0, 0), (-1, 0), 8),
                ('FONTSIZE', (0, 1), (-1, -1), 7),
                ('BOTTOMPADDING', (0, 0), (-1, 0), 6),
                ('GRID', (0, 0), (-1, -1), 0.5, colors.HexColor('#c9d3dc')),
                ('BACKGROUND', (0, 1), (-1, -1), colors.HexColor('#eef3f8')),
            ]
            table.setStyle(TableStyle(stile_tabella))
            story.append(table)
            story.append(Spacer(1, 0.25*inch))

        if not cartellino_df.empty and cartellino_df["Inizio Pausa"].astype(str).str.contains("(auto)", regex=False).any():
            story.append(Paragraph("(auto) = pausa pranzo non timbrata: dedotta in automatico secondo l'orario di pausa abituale del dipendente.", info_style))
            story.append(Spacer(1, 0.1*inch))
        story.append(Paragraph("Ore arrot. = ore straordinarie arrotondate alla mezz'ora. Ore viaggio = ore di viaggio effettive delle trasferte, pagate come ore di lavoro e attribuite al primo giorno della trasferta. Ore per portale = ore totali del giorno (ordinarie + straordinarie arrotondate + viaggio arrotondate alla mezz'ora) nel formato del portale paghe, ore,minuti: 8,30 = 8 ore e 30 minuti.", info_style))
        story.append(Spacer(1, 0.1*inch))
        story.append(Paragraph("<b>Totali del mese</b>", styles['Heading2']))
        story.append(Paragraph(
            f"Giorni lavorati: {totali['giorni_lavorati']} &nbsp;|&nbsp; "
            f"Ore ordinarie: {totali['ore_ordinarie']:.2f}h &nbsp;|&nbsp; "
            f"Ore straordinarie: {totali['ore_straordinarie']:.2f}h &nbsp;|&nbsp; "
            f"Ore viaggio: {totali.get('ore_viaggio', 0.0):.2f}h &nbsp;|&nbsp; "
            f"Ore su commesse: {totali['ore_su_commesse']:.2f}h", info_style))
        story.append(Paragraph(
            f"Straordinari arrotondati: {totali['ore_straordinarie_arrotondate']:.2f}h &nbsp;|&nbsp; "
            f"Ore totali arrotondate: {totali['ore_totali_arrotondate']:.2f}h &nbsp;|&nbsp; "
            f"<b>Ore per portale: {totali['ore_per_portale']}</b>", info_style))
        story.append(Spacer(1, 0.15*inch))

        story.append(Paragraph("<b>Saldo ferie e permessi (maturati fino a questo mese)</b>", styles['Heading2']))
        story.append(Paragraph(f"Livello CCNL: {saldo['livello']}", info_style))
        story.append(Paragraph(
            f"Ferie: maturate {saldo['ferie_maturate']:.1f}gg — usate {saldo['ferie_usate']}gg — residue {saldo['ferie_residue']:.1f}gg", info_style))
        story.append(Paragraph(
            f"Permesso/ROL: maturate {saldo['permesso_maturate']:.1f}h — usate {saldo['permesso_usate']:.1f}h — residue {saldo['permesso_residue']:.1f}h", info_style))

        doc.build(story)
        buffer.seek(0)
        return buffer
    except Exception as e:
        st.error(f"Errore nella generazione PDF del cartellino: {e}")
        return None

# --- FINE CONFIGURAZIONE DATABASE ---

# --- IDENTITA' VISIVA VIMEK (logo, colori, font) -----------------------------------
# Stile grafico aziendale scelto da Marco tra tre template di confronto mostrati come
# mockup HTML (blu scuro Vimek + bianco, menu laterale scuro, font "Titillium Web" -
# alternativa gratuita dallo spirito simile all'Eurostile del logo aziendale). Tutto
# quello che segue e' solo CSS/HTML di presentazione: non tocca in alcun modo la logica
# dell'app, quindi puo' essere modificato o rimosso senza alcun impatto funzionale.
VIMEK_NAVY = "#052341"
VIMEK_NAVY_2 = "#0a3a63"
VIMEK_LOGO_BASE64 = (
    "iVBORw0KGgoAAAANSUhEUgAACcAAAAl4CAYAAABKkIZJAAABgmlDQ1BJQ0MgcHJvZmlsZQAAKM+VkTlIA0EYhT+jEhXFwhQigltEKwUvxFKiGAQFSSJ4Fe5uTBSya9iN2FgKtgELj8arsLHW1sJWEAQPEFsbK0UbkfWfjZAgRHBgmI838x4zbyBwkDEtt6obLDvnxKIRbXpmVgs+E6SNWnpAN93sRHw0QdnxcUuFWm+6VBb/Gw3JRdeECk14yMw6OeEF4YG1XFbxjnDIXNKTwqfCnY5cUPhe6UaBXxSnfQ6ozJCTiA0Lh4S1dAkbJWwuOZZwv3A4admSH5gucFLxumIrs2r+3FO9sH7RnoorXWYrUcaYYBINg1WWyZCjS1ZbFJeY7EfK+Ft8/6S4DHEtY4pjhBUsdN+P+oPf3bqpvt5CUn0Eqp88760dglvwlfe8z0PP+zqCyke4sIv+lQMYfBc9X9TC+9C4AWeXRc3YhvNNaH7I6o7uS5UyA6kUvJ7IN81A0zXUzRV6+9nn+A4S0tX4FezuQUdasufLvLumtLc/z/j9EfkGgh1yrdx1/okAAAAJcEhZcwAADsQAAA7EAZUrDhsAAAAHdElNRQfnBx8KBDlLMdKZAAD+IUlEQVR4XuzddXhY5d3/8W+aOrQUCsV9wGC4bdgYDNcBgyHDrVDaUlzqxaGUBnfosMHQAcPdHYoVl5YKdUkqkR/Jc2+/Pc+AQRs5J+f1uq5eOe877E/oknxyn5Ka7wQAAAAAAAAAAADkTIv0EQAAAAAAAAAAAHLFAA4AAAAAAAAAAIBcMoADAAAAAAAAAAAglwzgAAAAAAAAAAAAyCUDOAAAAAAAAAAAAHLJAA4AAAAAAAAAAIBcMoADAAAAAAAAAAAglwzgAAAAAAAAAAAAyCUDOAAAAAAAAAAAAHLJAA4AAAAAAAAAAIBcMoADAAAAAAAAAAAglwzgAAAAAAAAAAAAyCUDOAAAAAAAAAAAAHLJAA4AAAAAAAAAAIBcMoADAAAAAAAAAAAglwzgAAAAAAAAAAAAyCUDOAAAAAAAAAAAAHLJAA4AAAAAAAAAAIBcMoADAAAAAAAAAAAglwzgAAAAAAAAAAAAyCUDOAAAAAAAAAAAAHLJAA4AAAAAAAAAAIBcMoADAAAAAAAAAAAglwzgAAAAAAAAAAAAyCUDOAAAAAAAAAAAAHLJAA4AAAAAAAAAAIBcMoADAAAAAAAAAAAglwzgAAAAAAAAAAAAyCUDOAAAAAAAAAAAAHLJAA4AAAAAAAAAAIBcMoADAAAAAAAAAAAglwzgAAAAAAAAAAAAyCUDOAAAAAAAAAAAAHLJAA4AAAAAAAAAAIBcMoADAAAAAAAAAAAglwzgAAAAAAAAAAAAyCUDOAAAAAAAAAAAAHLJAA4AAAAAAAAAAIBcMoADAAAAAAAAAAAglwzgAAAAAAAAAAAAyCUDOAAAAAAAAAAAAHLJAA4AAAAAAAAAAIBcMoADAAAAAAAAAAAglwzgAAAAAAAAAAAAyCUDOAAAAAAAAAAAAHLJAA4AAAAAAAAAAIBcMoADAAAAAAAAAAAglwzgAAAAAAAAAAAAyCUDOAAAAAAAAAAAAHLJAA4AAAAAAAAAAIBcMoADAAAAAAAAAAAglwzgAAAAAAAAAAAAyCUDOAAAAAAAAAAAAHLJAA4AAAAAAAAAAIBcMoADAAAAAAAAAAAglwzgAAAAAAAAAAAAyCUDOAAAAAAAAAAAAHLJAA4AAAAAAAAAAIBcMoADAAAAAAAAAAAglwzgAAAAAAAAAAAAyCUDOAAAAAAAAAAAAHLJAA4AAAAAAAAAAIBcMoADAAAAAAAAAAAglwzgAAAAAAAAAAAAyCUDOAAAAAAAAAAAAHLJAA4AAAAAAAAAAIBcMoADAAAAAAAAAAAglwzgAAAAAAAAAAAAyCUDOAAAAAAAAAAAAHLJAA4AAAAAAAAAAIBcMoADAAAAAAAAAAAglwzgAAAAAAAAAAAAyCUDOAAAAAAAAAAAAHLJAA4AAAAAAAAAAIBcMoADAAAAAAAAAAAglwzgAAAAAAAAAAAAyCUDOAAAAAAAAAAAAHLJAA4AAAAAAAAAAIBcMoADAAAAAAAAAAAglwzgAAAAAAAAAAAAyCUDOAAAAAAAAAAAAHLJAA4AAAAAAAAAAIBcMoADAAAAAAAAAAAglwzgAAAAAAAAAAAAyCUDOAAAAAAAAAAAAHLJAA4AAAAAAAAAAIBcMoADAAAAAAAAAAAglwzgAAAAAAAAAAAAyCUDOAAAAAAAAAAAAHLJAA4AAAAAAAAAAIBcMoADAAAAAAAAAAAglwzgAAAAAAAAAAAAyCUDOAAAAAAAAAAAAHLJAA4AAAAAAAAAAIBcMoADAAAAAAAAAAAglwzgAAAAAAAAAAAAyCUDOAAAAAAAAAAAAHLJAA4AAAAAAAAAAIBcMoADAAAAAAAAAAAglwzgAAAAAAAAAAAAyCUDOAAAAAAAAAAAAHLJAA4AAAAAAAAAAIBcMoADAAAAAAAAAAAglwzgAAAAAAAAAAAAyCUDOAAAAAAAAAAAAHLJAA4AAAAAAAAAAIBcMoADAAAAAAAAAAAglwzgAAAAAAAAAAAAyCUDOAAAAAAAAAAAAHLJAA4AAAAAAAAAAIBcMoADAAAAAAAAAAAglwzgAAAAAAAAAAAAyCUDOAAAAAAAAAAAAHLJAA4AAAAAAAAAAIBcMoADAAAAAAAAAAAglwzgAAAAAAAAAAAAyCUDOAAAAAAAAAAAAHLJAA4AAAAAAAAAAIBcMoADAAAAAAAAAAAglwzgAAAAAAAAAAAAyCUDOAAAAAAAAAAAAHLJAA4AAAAAAAAAAIBcMoADAAAAAAAAAAAglwzgAAAAAAAAAAAAyCUDOAAAAAAAAAAAAHLJAA4AAAAAAAAAAIBcMoADAAAAAAAAAAAglwzgAAAAAAAAAAAAyCUDOAAAAAAAAAAAAHLJAA4AAAAAAAAAAIBcMoADAAAAAAAAAAAglwzgAAAAAAAAAAAAyCUDOAAAAAAAAAAAAHLJAA4AAAAAAAAAAIBcMoADAAAAAAAAAAAglwzgAAAAAAAAAAAAyCUDOAAAAAAAAAAAAHLJAA4AAAAAAAAAAIBcMoADAAAAAAAAAAAglwzgAAAAAAAAAAAAyCUDOAAAAAAAAAAAAHLJAA4AAAAAAAAAAIBcMoADAAAAAAAAAAAglwzgAAAAAAAAAAAAyCUDOAAAAAAAAAAAAHLJAA4AAAAAAAAAAIBcMoADAAAAAAAAAAAglwzgAAAAAAAAAAAAyCUDOAAAAAAAAAAAAHLJAA4AAAAAAAAAAIBcMoADAAAAAAAAAAAglwzgAAAAAAAAAAAAyCUDOAAAAAAAAAAAAHLJAA4AAAAAAAAAAIBcMoADAAAAAAAAAAAglwzgAAAAAAAAAAAAyCUDOAAAAAAAAAAAAHLJAA4AAAAAAAAAAIBcMoADAAAAAAAAAAAglwzgAAAAAAAAAAAAyCUDOAAAAAAAAAAAAHLJAA4AAAAAAAAAAIBcMoADAAAAAAAAAAAglwzgAAAAAAAAAAAAyCUDOAAAAAAAAAAAAHLJAA4AAAAAAAAAAIBcMoADAAAAAAAAAAAglwzgAAAAAAAAAAAAyCUDOAAAAAAAAAAAAHLJAA4AAAAAAAAAAIBcMoADAAAAAAAAAAAglwzgAAAAAAAAAAAAyCUDOAAAAAAAAAAAAHLJAA4AAAAAAAAAAIBcMoADAAAAAAAAAAAglwzgAAAAAAAAAAAAyCUDOAAAAAAAAAAAAHLJAA4AAAAAAAAAAIBcMoADAAAAAAAAAAAglwzgAAAAAAAAAAAAyCUDOAAAAAAAAAAAAHLJAA4AAAAAAAAAAIBcMoADAAAAAAAAAAAglwzgAAAAAAAAAAAAyCUDOAAAAAAAAAAAAHLJAA4AAAAAAAAAAIBcMoADAAAAAAAAAAAglwzgAAAAAAAAAAAAyCUDOAAAAAAAAAAAAHLJAA4AAAAAAAAAAIBcMoADAAAAAAAAAAAglwzgAAAAAAAAAAAAyCUDOAAAAAAAAAAAAHLJAA4AAAAAAAAAAIBcMoADAAAAAAAAAAAglwzgAAAAAAAAAAAAyCUDOAAAAAAAAAAAAHLJAA4AAAAAAAAAAIBcMoADAAAAAAAAAAAglwzgAAAAAAAAAAAAyCUDOAAAAAAAAAAAAHLJAA4AAAAAAAAAAIBcMoADAAAAAAAAAAAglwzgAAAAAAAAAAAAyCUDOAAAAAAAAAAAAHLJAA4AAAAAAAAAAIBcMoADAAAAAAAAAAAglwzgAAAAAAAAAAAAyCUDOAAAAAAAAAAAAHLJAA4AAAAAAAAAAIBcMoADAAAAAAAAAAAglwzgAAAAAAAAAAAAyCUDOAAAAAAAAAAAAHLJAA4AAAAAAAAAAIBcMoADAAAAAAAAAAAglwzgAAAAAAAAAAAAyCUDOAAAAAAAAAAAAHLJAA4AAAAAAAAAAIBcMoADAAAAAAAAAAAglwzgAAAAAAAAAAAAyCUDOAAAAAAAAAAAAHLJAA4AAAAAAAAAAIBcMoADAAAAAAAAAAAglwzgAAAAAAAAAAAAyCUDOAAAAAAAAAAAAHLJAA4AAAAAAAAAAIBcMoADAAAAAAAAAAAglwzgAAAAAAAAAAAAyCUDOAAAAAAAAAAAAHLJAA4AAAAAAAAAAIBcMoADAAAAAAAAAAAglwzgAAAAAAAAAAAAyCUDOAAAAAAAAAAAAHLJAA4AAAAAAAAAAIBcMoADAAAAAAAAAAAglwzgAAAAAAAAAAAAyCUDOAAAAAAAAAAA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SQAHAAAAAAAAAABAJgngAAAAAAAAAAAAyCQBHAAAAAAAAAAAAJkkgAMAAAAAAAAAACCTBHAAAAAAAAAAAABkkgAOAAAAAAAAAACATBLAAQAAAAAAAAAAkEkCOAAAAAAAAAAAADJJAAcAAAAAAAAAAEAmCeAAAAAAAAAAAADIJAEcAAAAAAAAAAAAmSSAAwAAAAAAAAAAIJMEcAAAAAAAAAAAAGSSAA4AAAAAAAAAAIBMEsABAAAAAAAAAACQSQI4AAAAAAAAAAAAMkkABwAAAAAAAAAAQCYJ4AAAAAAAAAAAAMgkARwAAAAAAAAAAACZJIADAAAAAAAAAAAgkwRwAAAAAAAAAAAAZJIADgAAAAAAAAAAgEwSwAEAAAAAAAAAAJBJAjgAAAAAAAAAAAAySQAHAAAAAAAAAABAJgngAAAAAAAAAAAAyCQBHAAAAAAAAAAAAJkkgAMAAAAAAAAAACCTBHAAAAAAAAAAAABkkgAOAAAAAAAAAACATBLAAQAAAAAAAAAAkEkCOAAAAAAAAAAAADJJAAcAAAAAAAAAAEAmCeAAAAAAAAAAAADIJAEcAAAAAAAAAAAAmSSAAwAAAAAAAAAAIJMEcAAAAAAAAAAAAGSSAA4AAAAAAAAAAIBMEsABAAAAAAAAAACQSQI4AAAAAAAAAAAAMkkABwAAAAAAAAAAQCYJ4AAAAAAAAAAAAMgkARwAAAAAAAAAAACZJIADAAAAAAAAAAAgkwRwAAAAAAAAAAAAZJIADgAAAAAAAAAAgEwSwAEAAAAAAAAAAJBJAjgAAAAAAAAAAAAySQAHAAAAAAAAAABAJgngAAAAAAAAAAAAyCQBHAAAAAAAAAAAAJkkgAMAAAAAAAAAACCTBHAAAAAAAAAAAABkkgAOAAAAAAAAAACATBLAAQAAAAAAAAAAkEkCOAAAAAAAAAAAADJJAAcAAAAAAAAAAEAmCeAAAAAAAAAAAADIJAEcAAAAAAAAAAAAmSSAAwAAAAAAAAAAIJMEcAAAAAAAAAAAAGSSAA4AAAAAAAAAAIBMEsABAAAAAAAAAACQSQI4AAAAAAAAAAAAMkkABwAAAAAAAAAAQCYJ4AAAAAAAAAAAAMgkARwAAAAAAAAAAACZJIADAAAAAAAAAAAgkwRwAAAAAAAAAAAAZJIADgAAAAAAAAAAgEwSwAEAAAAAAAAAAJBJAjgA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AAAAIJMEcAAAAAAAAAAAAGSSAA4AAAAAAAAAAIBMEsABAAAAAAAAAACQSQI4AAAAAAAAAAAAMkkABwAAAAAAAAAAQCYJ4AAAAAAAAAAAAMgkARwAAAAAAAAAAACZJIADAAAAAAAAAAAgkwRwAAAAAAAAAAAAZJIADgAAAAAAAAAAgEwSwAEAAAAAAAAAAJBJAjgAAAAAAAAAAAAySQAHAAAAAAAAAABAJgngAAAAAAAAAAAAyCQBHAAAAAAAAAAAAJkkgAMAAAAAAAAAACCTBHAAAAAAAAAAAABkkgAOAAAAAAAAAACATBLAAQAAAAAAAAAAkEkCOAAAAAAAAAAAADJJAAcAAAAAAAAAAEAmCeAAAAAAAAAAAADIJAEcAAAAAAAAAAAAmSSAAwAAAAAAAAAAIJMEcAAAAAAAAAAAAGSSAA4AAAAAAAAAAIBMEsABAAAAAAAAAACQSQI4AAAAAAAAAAAAMkkABwAAAAAAAAAAQCYJ4AAAAAAAAAAAAMgkARwAAAAAAAAAAACZJIADAAAAAAAAAAAgkwRwAAAAAAAAAAAAZJIADgAAAAAAAAAAgEwSwAEAAAAAAAAAAJBJAjgAAAAAAAAAAAAySQAHAAAAAAAAAABAJgngAAAAAAAAAAAAyCQBHAAAAAAAAAAAAJkkgAMAAAAAAAAAACCTBHAAAAAAAAAAAABkkgAOAAAAAAAAAACATBLAAQAAAAAAAAAAkEkCOAAAAAAAAAAAADJJAAcAAAAAAAAAAEAmCeAAAAAAAAAAAADIJAEcAAAAAAAAAAAAmSSAAwAAAAAAAAAAIJMEcAAAAAAAAAAAAGSSAA4AAAAAAAAAAIBMEsABAAAAAAAAAACQSQI4AAAAAAAAAAAAMkkABwAAAAAAAAAAQCYJ4AAAAAAAAAAAAMgkARwAAAAAAAAAAACZJIADAAAAAAAAAAAgkwRwAAAAAAAAAAAAZJIADgAAAAAAAAAAgEwSwAEAAAAAAAAAAJBJAjgAAAAAAAAAAAAySQAHAAAAAAAAAABAJgngAAAAAAAAAAAAyCQBHAAAAAAAAAAAAJkkgAMAAAAAAAAAACCTBHAAAAAAAAAAAABkkgAOAAAAAAAAAACATBLAAQAAAAAAAAAAkEkCOAAAAAAAAAAAADJJAAcAAAAAAAAAAEAmCeAAAAAAAAAAAADIJAEcAAAAAAAAAAAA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4AAAAAAAAAAAAEglATgAAAAAAAAAAABSSQAOAAAAAAAAAACAVBKAAwAAAAAAAAAAIJUE4AAAAAAAAAAAAEglATgAAAAAAAAAAABSSQAOAAAAAAAAAACAVBKAAwAAAAAAAAAAIJUE4AAAAAAAAAAAAEglATgAAAAAAAAAAABSSQAOAAAAAAAAAACAVBKAAwAAAAAAAAAAIJUE4AAAAAAAAAAAAEglATgAAAAAAAAAAABSSQAOAAAAAAAAAACAVBKAAwAAAAAAAAAAIJUE4AAAAAAAAAAAAEglATgAAAAAAAAAAABSSQAOAAAAAAAAAACAVBKAAwAAAAAAAAAAIJUE4AAAAAAAAAAAAEglATgAAAAAAAAAAABSSQAOAAAAAAAAAACAVBKAAwAAAAAAAAAAIJUE4AAAAAAAAAAAAEglATgAAAAAAAAAAABSSQAOAAAAAAAAAACAVBKAAwAAAAAAAAAAIJUE4AAAAAAAAAAAAEglATgAAAAAAAAAAABSSQAOAAAAAAAAAACAVBKAAwAAAAAAAAAAIJUE4AAAAAAAAAAAAEglATgAAAAAAAAAAABSSQAOAAAAAAAAAACAVBKAAwAAAAAAAAAAIJUE4AAAAAAAAAAAAEglATgAAAAAAAAAAABSSQAOAAAAAAAAAACAVBKAAwAAAAAAAAAAIJUE4AAAAAAAAAAAAEglATgAAAAAAAAAAABSSQAOAAAAAAAAAACAVBKAAwAAAAAAAAAAIJUE4AAAAAAAAAAAAEglATgAAAAAAAAAAABSSQAOAAAAAAAAAACAVBKAAwAAAAAAAAAAIJUE4AAAAAAAAAAAAEglATgAAAAAAAAAAABSSQAOAAAAAAAAAACAVBKAAwAAAAAAAAAAIJUE4AAAAAAAAAAAAEglATgAAAAAAAAAAABSSQAOAAAAAAAAAACAVBKAAwAAAAAAAAAAIJUE4AAAAAAAAAAAAEglATgAAAAAAAAAAABSSQAOAAAAAAAAAACAVBKAAwAAAAAAAAAAIJUE4AAAAAAAAAAAAEglATgAAAAAAAAAAABSSQAOAAAAAAAAAACAVBKAAwAAAAAAAAAAIJUE4AAAAAAAAAAAAEglATgAAAAAAAAAAABSSQAOAAAAAAAAAACAVBKAAwAAAAAAAAAAIJUE4AAAAAAAAAAAAEglATgAAAAAAAAAAABSSQAOAAAAAAAAAACAVBKAAwAAAAAAAAAAIJUE4AAAAAAAAAAAAEglATgAAAAAAAAAAABSSQAOAAAAAAAAAACAVBKAAwAAAAAAAAAAIJUE4AAAAAAAAAAAAEglATgAAAAAAAAAAABSSQAOAAAAAAAAAACAVBKAAwAAAAAAAAAAIJUE4AAAAAAAAAAAAEglATgAAAAAAAAAAABSSQAOAAAAAAAAAACAVBKAAwAAAAAAAAAAIJUE4AAAAAAAAAAAAEglATgAAAAAAAAAAABSSQAOAAAAAAAAAACAVBKAAwAAAAAAAAAAIJUE4AAAAAAAAAAAAEglATgAAAAAAAAAAABSSQAOAAAAAAAAAACAVBKAAwAAAAAAAAAAIJUE4AAAAAAAAAAAAEglATgAAAAAAAAAAABSSQAOAAAAAAAAAACAVBKAAwAAAAAAAAAAIJUE4AAAAAAAAAAAAEglATgAAAAAAAAAAABSSQAOAAAAAAAAAACAVBKAAwAAAAAAAAAAIJUE4AAAAAAAAAAAAEglATgAAAAAAAAAAABSSQAOAAAAAAAAAACAVBKAAwAAAAAAAAAAIJUE4AAAAAAAAAAAAEglATgAAAAAAAAAAABSSQAOAAAAAAAAAACAVBKAAwAAAAAAAAAAIJUE4AAAAAAAAAAAAEglATgAAAAAAAAAAABSSQAOAAAAAAAAAACAVBKAAwAAAAAAAAAAIJUE4AAAAAAAAAAAAEglATgAAAAAAAAAAABSSQAOAAAAAAAAAACAVBKAAwAAAAAAAAAAIJUE4AAAAAAAAAAAAEglATgAAAAAAAAAAABSSQAOAAAAAAAAAACAVBKAAwAAAAAAAAAAIJUE4AAAAAAAAAAAAEglATgAAAAAAAAAAABSSQAOAAAAAAAAAACAVBKAAwAAAAAAAAAAIJUE4AAAAAAAAAAAAEglATgAAAAAAAAAAABSSQAOAAAAAAAAAACAVBKAAwAAAAAAAAAAIJUE4AAAAAAAAAAAAEglATgAAAAAAAAAAABSSQAOAAAAAAAAAACAVBKAAwAAAAAAAAAAIJUE4AAAAAAAAAAAAEglATgAAAAAAAAAAABSSQAOAAAAAAAAAACAVBKAAwAAAAAAAAAAIJUE4AAAAAAAAAAAAEglATgAAAAAAAAAAABSSQAOAAAAAAAAAACAVBKAAwAAAAAAAAAAIJUE4AAAAAAAAAAAAEglATgAAAAAAAAAAABSSQAOAAAAAAAAAACAVBKAAwAAAAAAAAAAIJUE4AAAAAAAAAAAAEglATgAAAAAAAAAAABSSQAOAAAAAAAAAACAVBKAAwAAAAAAAAAAIJUE4AAAAAAAAAAAAEglATgAAAAAAAAAAABSSQAOAAAAAAAAAACAVBKAAwAAAAAAAAAAIJUE4AAAAAAAAAAAAEglATgAAAAAAAAAAABSSQAOAAAAAAAAAACAVBKAAwAAAAAAAAAAIJUE4AAAAAAAAAAAAEglATgAAAAAAAAAAABSSQAOAAAAAAAAAACAVBKAAwAAAAAAAAAAIJUE4AAAAAAAAAAAAEglATgAAAAAAAAAAABSSQAOAAAAAAAAAACAVBKAAwAAAAAAAAAAIJUE4AAAAAAAAAAAAEglATgAAAAAAAAAAABSSQAOAAAAAAAAAACAVBKAAwAAAAAAAAAAIJUE4AAAAAAAAAAAAEglATgAAAAAAAAAAABSKOL/B1LIMem+rxtEAAAAAElFTkSuQmCC"
)


def _inject_stile_vimek():
    """Inietta lo stile grafico aziendale Vimek: font Titillium Web, menu laterale blu
    scuro con testo chiaro, pulsanti e schede (metriche) in stile "card" moderno."""
    st.markdown(f"""
    <style>
    @import url('https://fonts.googleapis.com/css2?family=Titillium+Web:wght@300;400;600;700;900&display=swap');
    html, body, [class*="css"] {{
        font-family: 'Titillium Web', sans-serif;
    }}
    h1, h2, h3 {{
        color: {VIMEK_NAVY};
    }}

    /* Menu laterale blu scuro, come nel template scelto */
    section[data-testid="stSidebar"] {{
        background-color: {VIMEK_NAVY};
    }}
    section[data-testid="stSidebar"] * {{
        color: #eaf1f8 !important;
    }}
    section[data-testid="stSidebar"] hr {{
        border-color: rgba(255,255,255,.15);
    }}
    section[data-testid="stSidebar"] .stButton>button {{
        background-color: rgba(255,255,255,.12);
        border: 1px solid rgba(255,255,255,.35);
    }}
    section[data-testid="stSidebar"] .stButton>button:hover {{
        background-color: rgba(255,255,255,.22);
    }}

    /* Pulsanti nell'area principale */
    .stButton>button, .stDownloadButton>button, .stFormSubmitButton>button {{
        background-color: {VIMEK_NAVY};
        color: #fff;
        border: none;
        border-radius: 8px;
        font-weight: 600;
    }}
    .stButton>button:hover, .stDownloadButton>button:hover, .stFormSubmitButton>button:hover {{
        background-color: {VIMEK_NAVY_2};
        color: #fff;
    }}

    /* Pulsante principale di un modulo (salvataggio): verde, ben distinto dagli altri */
    .stButton>button[kind="primary"], .stFormSubmitButton>button[kind="primary"] {{
        background-color: #1f9d55;
    }}
    .stButton>button[kind="primary"]:hover, .stFormSubmitButton>button[kind="primary"]:hover {{
        background-color: #17803f;
    }}

    /* Schede metriche in stile "card" */
    div[data-testid="stMetric"] {{
        background: #fff;
        border: 1px solid #eef1f4;
        border-radius: 12px;
        padding: 14px 16px;
        box-shadow: 0 1px 3px rgba(20,30,45,.08);
    }}

    /* Menu di navigazione in alto. Con st.pills lo stile è già quello giusto: qui si
       ritoccano solo dimensioni e colori. Per le versioni di Streamlit senza st.pills i
       radio orizzontali preceduti da un marcatore (.navsezioni-marker / .navpagine-marker)
       vengono resi a pulsanti arrotondati. */
    div[data-testid="stPills"] button, div[data-testid="stSegmentedControl"] button {{
        font-size: 1rem;
    }}
    div[data-testid="stPills"] button[aria-checked="true"], div[data-testid="stPills"] button[aria-pressed="true"],
    div[data-testid="stPills"] button[kind="pillsActive"] {{
        background-color: {VIMEK_NAVY} !important;
        border-color: {VIMEK_NAVY} !important;
        color: #fff !important;
    }}
    div[data-testid="stPills"] button[aria-checked="true"] *, div[data-testid="stPills"] button[aria-pressed="true"] *,
    div[data-testid="stPills"] button[kind="pillsActive"] * {{
        color: #fff !important;
    }}
    div[data-testid="stElementContainer"]:has(.navsezioni-marker), div[data-testid="stElementContainer"]:has(.navpagine-marker),
    .element-container:has(.navsezioni-marker), .element-container:has(.navpagine-marker) {{ display: none; }}
    div[data-testid="stElementContainer"]:has(.navsezioni-marker) + div[data-testid="stElementContainer"] div[role="radiogroup"],
    div[data-testid="stElementContainer"]:has(.navpagine-marker) + div[data-testid="stElementContainer"] div[role="radiogroup"],
    .element-container:has(.navsezioni-marker) + .element-container div[role="radiogroup"],
    .element-container:has(.navpagine-marker) + .element-container div[role="radiogroup"] {{
        gap: 8px;
        flex-wrap: wrap;
    }}
    div[data-testid="stElementContainer"]:has(.navsezioni-marker) + div[data-testid="stElementContainer"] div[role="radiogroup"] > label,
    div[data-testid="stElementContainer"]:has(.navpagine-marker) + div[data-testid="stElementContainer"] div[role="radiogroup"] > label,
    .element-container:has(.navsezioni-marker) + .element-container div[role="radiogroup"] > label,
    .element-container:has(.navpagine-marker) + .element-container div[role="radiogroup"] > label {{
        background: #eef3f8;
        border: 1px solid #d5dfea;
        border-radius: 999px;
        padding: 6px 14px;
        margin: 0;
        cursor: pointer;
    }}
    div[data-testid="stElementContainer"]:has(.navsezioni-marker) + div[data-testid="stElementContainer"] div[role="radiogroup"] > label > div:first-child,
    div[data-testid="stElementContainer"]:has(.navpagine-marker) + div[data-testid="stElementContainer"] div[role="radiogroup"] > label > div:first-child,
    .element-container:has(.navsezioni-marker) + .element-container div[role="radiogroup"] > label > div:first-child,
    .element-container:has(.navpagine-marker) + .element-container div[role="radiogroup"] > label > div:first-child {{
        display: none;
    }}
    div[data-testid="stElementContainer"]:has(.navsezioni-marker) + div[data-testid="stElementContainer"] div[role="radiogroup"] > label:has(input:checked),
    div[data-testid="stElementContainer"]:has(.navpagine-marker) + div[data-testid="stElementContainer"] div[role="radiogroup"] > label:has(input:checked),
    .element-container:has(.navsezioni-marker) + .element-container div[role="radiogroup"] > label:has(input:checked),
    .element-container:has(.navpagine-marker) + .element-container div[role="radiogroup"] > label:has(input:checked) {{
        background: {VIMEK_NAVY};
        border-color: {VIMEK_NAVY};
    }}
    div[data-testid="stElementContainer"]:has(.navsezioni-marker) + div[data-testid="stElementContainer"] div[role="radiogroup"] > label:has(input:checked) *,
    div[data-testid="stElementContainer"]:has(.navpagine-marker) + div[data-testid="stElementContainer"] div[role="radiogroup"] > label:has(input:checked) *,
    .element-container:has(.navsezioni-marker) + .element-container div[role="radiogroup"] > label:has(input:checked) *,
    .element-container:has(.navpagine-marker) + .element-container div[role="radiogroup"] > label:has(input:checked) * {{
        color: #fff !important;
        font-weight: 600;
    }}

    /* Menu laterale: riquadri a scomparsa come quello delle Notifiche, pagine come pulsanti con il
       testo allineato a sinistra, pagina attiva in bianco. Titoli di gruppo piccoli e maiuscoli. */
    section[data-testid="stSidebar"] div[data-testid="stVerticalBlock"] {{
        gap: .4rem;
    }}
    section[data-testid="stSidebar"] .navv-titolo {{
        display: block;
        color: #8fa8c8 !important;
        font-size: .72rem;
        font-weight: 700;
        letter-spacing: .1em;
        text-transform: uppercase;
        line-height: 1.3;
        padding: .8rem 0 .1rem .3rem;
    }}
    /* Intestazione dei riquadri: sempre sfondo scuro e testo chiaro, anche al passaggio del mouse
       (di base Streamlit la rende chiara e il testo chiaro diventa illeggibile). */
    section[data-testid="stSidebar"] [data-testid="stExpander"] summary,
    section[data-testid="stSidebar"] [data-testid="stExpander"] details[open] > summary {{
        background-color: transparent !important;
    }}
    section[data-testid="stSidebar"] [data-testid="stExpander"] summary:hover,
    section[data-testid="stSidebar"] [data-testid="stExpander"] summary:focus,
    section[data-testid="stSidebar"] [data-testid="stExpander"] summary:active {{
        background-color: rgba(255,255,255,.16) !important;
    }}
    section[data-testid="stSidebar"] [data-testid="stExpander"] summary:hover *,
    section[data-testid="stSidebar"] [data-testid="stExpander"] summary:focus *,
    section[data-testid="stSidebar"] [data-testid="stExpander"] summary:active * {{
        color: #ffffff !important;
    }}
    section[data-testid="stSidebar"] .stButton>button,
    section[data-testid="stSidebar"] .stButton>button > div,
    section[data-testid="stSidebar"] .stButton>button p {{
        justify-content: flex-start !important;
        text-align: left !important;
    }}
    section[data-testid="stSidebar"] .stButton>button > div {{
        width: 100%;
    }}
    section[data-testid="stSidebar"] [data-testid="stExpander"] .stButton>button {{
        background-color: transparent;
        border-color: transparent;
    }}
    section[data-testid="stSidebar"] [data-testid="stExpander"] .stButton>button:hover {{
        background-color: rgba(255,255,255,.14);
    }}
    section[data-testid="stSidebar"] .stButton>button[kind="primary"],
    section[data-testid="stSidebar"] button[data-testid="stBaseButton-primary"],
    section[data-testid="stSidebar"] [data-testid="stExpander"] .stButton>button[kind="primary"] {{
        background-color: #ffffff;
        border-color: #ffffff;
    }}
    section[data-testid="stSidebar"] .stButton>button[kind="primary"] *,
    section[data-testid="stSidebar"] button[data-testid="stBaseButton-primary"] * {{
        color: {VIMEK_NAVY} !important;
        font-weight: 700;
    }}
    /* La pagina attiva resta bianca con testo blu anche al passaggio del mouse. */
    section[data-testid="stSidebar"] .stButton>button[kind="primary"]:hover,
    section[data-testid="stSidebar"] .stButton>button[kind="primary"]:focus,
    section[data-testid="stSidebar"] [data-testid="stExpander"] .stButton>button[kind="primary"]:hover,
    section[data-testid="stSidebar"] [data-testid="stExpander"] .stButton>button[kind="primary"]:focus,
    section[data-testid="stSidebar"] button[data-testid="stBaseButton-primary"]:hover,
    section[data-testid="stSidebar"] button[data-testid="stBaseButton-primary"]:focus {{
        background-color: #ffffff !important;
        border-color: #ffffff !important;
    }}
    /* Le altre voci: al passaggio del mouse un velo chiaro, testo sempre bianco. */
    section[data-testid="stSidebar"] .stButton>button[kind="secondary"]:hover,
    section[data-testid="stSidebar"] .stButton>button[kind="secondary"]:focus,
    section[data-testid="stSidebar"] button[data-testid="stBaseButton-secondary"]:hover,
    section[data-testid="stSidebar"] button[data-testid="stBaseButton-secondary"]:focus {{
        background-color: rgba(255,255,255,.2) !important;
        border-color: rgba(255,255,255,.35) !important;
    }}
    section[data-testid="stSidebar"] .stButton>button[kind="secondary"]:hover *,
    section[data-testid="stSidebar"] button[data-testid="stBaseButton-secondary"]:hover * {{
        color: #ffffff !important;
    }}

    /* Telefono: margini ridotti, pulsanti e campi comodi da toccare col dito */
    @media (max-width: 640px) {{
        div[data-testid="stMainBlockContainer"], .block-container {{
            padding: 1rem .75rem 4rem .75rem !important;
        }}
        .stButton>button, .stDownloadButton>button, .stFormSubmitButton>button {{
            min-height: 3rem;
            font-size: 1.05rem;
        }}
        div[data-testid="stPills"] button {{ min-height: 2.6rem; }}
        h1 {{ font-size: 1.6rem !important; }}
        h2, h3 {{ font-size: 1.25rem !important; }}
        div[data-testid="stMetric"] {{ padding: 10px 12px; }}
        .vimek-logo-header img {{ height: 34px; }}
    }}

    .vimek-logo-header {{
        display: flex;
        align-items: center;
        gap: 12px;
        margin-bottom: 10px;
    }}
    .vimek-logo-header img {{
        height: 42px;
    }}
    .vimek-logo-header span {{
        font-weight: 800;
        letter-spacing: .06em;
        font-size: 19px;
        color: {VIMEK_NAVY};
    }}
    </style>
    """, unsafe_allow_html=True)


def _render_logo_header(container=None, centrato=False):
    """Mostra il logo Vimek con la scritta 'VIMEK' a fianco. Se 'container' e'
    st.sidebar viene mostrato nel menu laterale (diventa bianco grazie allo stile
    sopra), altrimenti nell'area principale (rimane blu scuro)."""
    if container is None:
        container = st
    allineamento = "justify-content:center;" if centrato else ""
    container.markdown(f"""
    <div class="vimek-logo-header" style="{allineamento}">
        <img src="data:image/png;base64,{VIMEK_LOGO_BASE64}">
        <span>VIMEK</span>
    </div>
    """, unsafe_allow_html=True)


def _logo_reportlab_image(altezza=0.5 * inch if PDF_AVAILABLE else None):
    """Restituisce il logo Vimek come immagine ReportLab pronta per l'intestazione dei
    PDF (stessa immagine usata nel sito), mantenendone le proporzioni originali.
    Se ReportLab non e' disponibile restituisce None e i PDF vengono generati senza
    immagine (solo con il titolo colorato in blu Vimek)."""
    if not PDF_AVAILABLE or Image is None:
        return None
    try:
        logo_bytes = base64.b64decode(VIMEK_LOGO_BASE64)
        larghezza_px, altezza_px = 2496, 2424
        if PIL_AVAILABLE:
            try:
                larghezza_px, altezza_px = PIL_Image.open(BytesIO(logo_bytes)).size
            except Exception:
                pass
        larghezza = altezza * (larghezza_px / altezza_px)
        return Image(BytesIO(logo_bytes), width=larghezza, height=altezza)
    except Exception:
        return None
# --- FINE IDENTITA' VISIVA VIMEK ----------------------------------------------------

st.set_page_config(page_title="Timbra - Vimek", page_icon="🏢", layout="wide")
_inject_stile_vimek()

# Collegamento con l'app Collaudi (file collaudi_link.py accanto a Timbra.py). Se il file manca,
# Timbra funziona esattamente come prima, senza la voce Collaudi.
_ERRORI_LINK = {}
try:
    import collaudi_link
except Exception as _e_link:  # noqa: BLE001
    collaudi_link = None
    _ERRORI_LINK["collaudi_link.py"] = f"{type(_e_link).__name__}: {_e_link}"

# Collegamento con l'app Ordini materiale (file ordini_link.py accanto a Timbra.py). Se il file manca,
# Timbra funziona esattamente come prima, senza la voce Ordini materiale.
try:
    import ordini_link
except Exception as _e_link:  # noqa: BLE001
    ordini_link = None
    _ERRORI_LINK["ordini_link.py"] = f"{type(_e_link).__name__}: {_e_link}"

EXPECTED_COLS = ["Data", "Dipendente", "Ora", "Azione", "Luogo", "Dettaglio Trasferta", "Commessa", "Fase", "Dettaglio Fase", "Ruolo"]
REQUESTS_COLS = ["ID", "Dipendente", "Tipo", "Data_inizio", "Data_fine", "Ore_permesso", "Motivo", "Stato", "Data_richiesta", "Approvatore_Richiesto"]

def init_session():
    if "logged_in" not in st.session_state:
        st.session_state.logged_in = False
    if "username" not in st.session_state:
        st.session_state.username = ""
    if "role" not in st.session_state:
        st.session_state.role = ""

init_session()

# --- FUNZIONI DATABASE UTENTI IN TEMPO REALE ---

def login(username, password):
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("SELECT role, password FROM utenti WHERE username=?", (username,))
        row = c.fetchone()
        if not row:
            return False
        role, stored_password = row

        if verify_password(password, stored_password):
            autenticato = True
        elif is_legacy_plaintext_password(stored_password) and stored_password == password:
            # Password salvata in chiaro da una versione precedente: aggiorna
            # automaticamente all'hash sicuro al primo login riuscito.
            c.execute("UPDATE utenti SET password=? WHERE username=?", (hash_password(password), username))
            conn.commit()
            autenticato = True
        else:
            autenticato = False

        if autenticato:
            st.session_state.logged_in = True
            st.session_state.username = username
            st.session_state.role = role
            return True
    return False

def logout():
    st.session_state.logged_in = False
    st.session_state.username = ""
    st.session_state.role = ""

def get_user_info():
    if not st.session_state.logged_in:
        return None
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("SELECT nome, password, role, area, posizione FROM utenti WHERE username=?", (st.session_state.username,))
        row = c.fetchone()
        if row:
            return {"name": row[0], "password": row[1], "role": row[2], "area": row[3], "position": row[4]}
    return None

def is_supported_user_role(role_value):
    return str(role_value or "").strip().lower() in {"user", "responsabile"}

def get_user_names():
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("SELECT nome FROM utenti WHERE LOWER(COALESCE(role, '')) IN ('user', 'responsabile') ORDER BY nome")
        return [row[0] for row in c.fetchall()]

def get_user_area_by_name(name):
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("SELECT area FROM utenti WHERE nome=?", (name,))
        row = c.fetchone()
        return row[0] if row else "Unknown"

def get_users_area_map():
    """Mappa {nome_dipendente: area}, per abbinare l'area a più dipendenti in blocco
    (una sola query invece di una per dipendente/riga). Da preferire a
    get_user_area_by_name() ogni volta che serve l'area di più dipendenti insieme
    (es. dentro un .apply() su una colonna): con un database locale una query in più
    non si notava, ma con un database remoto come Turso ogni query è un giro di rete,
    e farne una per riga può rendere una pagina molto lenta."""
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("SELECT nome, area FROM utenti")
        return {row[0]: (row[1] or "Unknown") for row in c.fetchall()}

def get_users_livello_map():
    """Mappa {nome_dipendente: livello}, stesso motivo di get_users_area_map()."""
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("SELECT nome, livello FROM utenti")
        return {row[0]: (row[1] or "") for row in c.fetchall()}

def get_users_livello_categoria_map():
    """Mappa {nome_dipendente: (livello, categoria)}, per il costo orario (livello + categoria)."""
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("SELECT nome, livello, categoria FROM utenti")
        return {row[0]: ((row[1] or ""), categoria_valida(row[2])) for row in c.fetchall()}

def get_livelli_costo_orario_map():
    """Mappa {(livello, categoria): costo_orario}, stesso motivo di get_users_area_map(): da usare
    insieme a get_users_livello_categoria_map() invece di chiamare get_costo_orario_per_livello()
    per ogni dipendente in un ciclo o in un .apply()."""
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("SELECT livello, costo_orario, costo_orario_operaio FROM livelli_ferie_permessi")
        mappa = {}
        for livello, costo_impiegato, costo_operaio in c.fetchall():
            if costo_impiegato is not None:
                mappa[(livello, "Impiegato")] = float(costo_impiegato)
            if costo_operaio is not None:
                mappa[(livello, "Operaio")] = float(costo_operaio)
            elif costo_impiegato is not None:
                mappa[(livello, "Operaio")] = float(costo_impiegato)
        return mappa

def get_users_distanza_map():
    """Mappa {nome_dipendente: distanza_km}, stesso motivo di get_users_area_map(): da
    usare al posto di get_distanza_km_utente() quando serve la distanza di più
    dipendenti insieme (es. nel calcolo CO2 evitata della sezione Sostenibilità)."""
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("SELECT nome, distanza_km FROM utenti")
        risultato = {}
        for nome, distanza in c.fetchall():
            try:
                risultato[nome] = float(distanza) if distanza is not None else 0.0
            except (TypeError, ValueError):
                risultato[nome] = 0.0
        return risultato

def _parse_orario_fine_giornata(valore):
    """Converte il valore salvato in DB (stringa "HH:MM") in un datetime.time:
    DEFAULT_ORARIO_FINE_GIORNATA_TIME se non impostato o non valido."""
    if valore:
        try:
            return datetime.datetime.strptime(valore, "%H:%M").time()
        except (TypeError, ValueError):
            pass
    return DEFAULT_ORARIO_FINE_GIORNATA_TIME

def get_users_orario_fine_map():
    """Mappa {nome_dipendente: datetime.time} dell'orario di fine giornata (turno
    tipo) impostato da ciascun dipendente in 'Area Personale', stesso motivo di
    get_users_area_map(): usata da compute_costi_fasi_commessa per chiudere
    automaticamente una fase la cui Fine è stata dimenticata, invece di chiamare
    get_orario_fine_giornata_utente() dipendente per dipendente."""
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("SELECT nome, orario_fine_giornata FROM utenti")
        return {nome: _parse_orario_fine_giornata(valore) for nome, valore in c.fetchall()}

@st.cache_data(ttl=30)
def get_area_names():
    """In cache per lo stesso motivo di get_commesse_names(): invalidata con
    .clear() quando si crea/elimina un utente da 'Gestione Utenti DB'."""
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("SELECT DISTINCT area FROM utenti WHERE area != 'All' ORDER BY area")
        return ["Tutte le aree"] + [row[0] for row in c.fetchall()]

@st.cache_data(ttl=30)
def get_users_in_area(area):
    """In cache per lo stesso motivo di get_commesse_names(): invalidata con
    .clear() quando si crea/elimina un utente da 'Gestione Utenti DB'."""
    with db_connect() as conn:
        c = conn.cursor()
        if area == "Tutte le aree":
            c.execute("SELECT nome FROM utenti WHERE LOWER(COALESCE(role, '')) IN ('user', 'responsabile') ORDER BY nome")
        else:
            c.execute("SELECT nome FROM utenti WHERE LOWER(COALESCE(role, '')) IN ('user', 'responsabile') AND area=? ORDER BY nome", (area,))
        return [row[0] for row in c.fetchall()]

def prepare_registro_for_export(df, selected_user=None, start_date=None, end_date=None):
    if df is None or df.empty:
        return df.copy() if df is not None else pd.DataFrame(columns=EXPECTED_COLS)

    df_export = df.copy()
    if "Data" in df_export.columns:
        df_export["Data"] = pd.to_datetime(df_export["Data"], errors="coerce").dt.strftime("%Y-%m-%d")

    if isinstance(selected_user, (list, tuple, set)):
        if selected_user:
            df_export = df_export[df_export["Dipendente"].isin(list(selected_user))]
    elif selected_user not in (None, "", "Tutti"):
        df_export = df_export[df_export["Dipendente"] == selected_user]
    if start_date is not None and end_date is not None:
        data_series = pd.to_datetime(df_export["Data"], errors="coerce").dt.date
        df_export = df_export[(data_series >= pd.Timestamp(start_date).date()) & (data_series <= pd.Timestamp(end_date).date())]

    if not df_export.empty:
        sort_cols = [col for col in ["Dipendente", "Data", "Ora"] if col in df_export.columns]
        if sort_cols:
            df_export = df_export.sort_values(by=sort_cols, kind="mergesort")
    return df_export


def get_fasi_area(area=None, posizione=None):
    fallback = []
    position_text = (posizione or "").lower()
    if any(keyword in position_text for keyword in ["programmat", "svilupp", "developer"]):
        fallback = ["Sviluppo", "Messa in servizio", "Assistenza", "Ricambio", "Altro"]
    elif any(keyword in position_text for keyword in ["tecnico", "service", "manutenz", "install"]):
        fallback = ["Messa in servizio", "Assistenza", "Ricambio", "Sviluppo", "Altro"]
    else:
        fallback = ["Lavoro ordinario", "Assistenza", "Ricambio", "Altro"]

    if not area:
        return fallback

    with db_connect() as conn:
        c = conn.cursor()
        c.execute("SELECT fase FROM fasi_area WHERE area=? ORDER BY fase", (area,))
        rows = [row[0] for row in c.fetchall()]
    return rows if rows else fallback


def aggiungi_fase_area(area, fase):
    if not area or not fase:
        return False
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("INSERT OR IGNORE INTO fasi_area (area, fase) VALUES (?, ?)", (area, fase.strip()))
        conn.commit()
    _tutte_le_voci_fasi_area.clear()
    return True


def rimuovi_fase_area(area, fase):
    if not area or not fase:
        return False
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("DELETE FROM fasi_area WHERE area=? AND fase=?", (area, fase))
        conn.commit()
    _tutte_le_voci_fasi_area.clear()
    return True

# --- ATTIVITÀ DI REPARTO (non legate a una commessa) ---
# Elenco per reparto nella tabella fasi_area. Il confronto del reparto non distingue
# maiuscole/minuscole né spazi (vedi _stesso_reparto).

@st.cache_resource
def _precarica_attivita_reparto(versione_elenchi):
    """Carica gli elenchi di partenza (ATTIVITA_REPARTO_PREDEFINITE) dei reparti che non
    sono ancora stati precaricati: UNA volta sola per reparto, perché il marcatore
    (tabella attivita_reparto_precompilate) evita che le voci tolte dall'utente
    ricompaiano. Non sta in init_db: init_db è in cache e, se il suo codice non cambia,
    non rigira dopo un aggiornamento, per cui un reparto aggiunto agli elenchi di
    partenza non verrebbe mai caricato. Qui la cache è legata alla 'versione' degli
    elenchi, quindi si riesegue ogni volta che gli elenchi di partenza cambiano."""
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("CREATE TABLE IF NOT EXISTS attivita_reparto_precompilate (area TEXT PRIMARY KEY)")
        for area_pre, attivita_pre in ATTIVITA_REPARTO_PREDEFINITE.items():
            c.execute("SELECT 1 FROM attivita_reparto_precompilate WHERE area=?", (area_pre,))
            if c.fetchone() is None:
                for voce in attivita_pre:
                    c.execute("INSERT OR IGNORE INTO fasi_area (area, fase) VALUES (?, ?)", (area_pre, voce))
                c.execute("INSERT INTO attivita_reparto_precompilate (area) VALUES (?)", (area_pre,))
        conn.commit()
    _tutte_le_voci_fasi_area.clear()
    return True

@st.cache_data(ttl=30)
def _tutte_le_voci_fasi_area():
    """Tutte le coppie (reparto, voce) della tabella fasi_area, in cache per 30 secondi
    (si invalida con .clear() quando le voci cambiano): leggerla a ogni clic costava un
    viaggio in rete."""
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("SELECT area, fase FROM fasi_area")
        return [(area_db, fase) for area_db, fase in c.fetchall()]

def get_attivita_reparto(area):
    """Attività fisse del reparto (ordinate, senza duplicati); lista vuota se il
    reparto non ne ha: in quel caso i suoi utenti usano 'Varie'."""
    _precarica_attivita_reparto(repr(sorted((a, tuple(v)) for a, v in ATTIVITA_REPARTO_PREDEFINITE.items())))
    if not (area or "").strip():
        return []
    voci = {}
    for area_db, fase in _tutte_le_voci_fasi_area():
        if _stesso_reparto(area_db, area) and (fase or "").strip():
            voci.setdefault(fase.strip().casefold(), fase.strip())
    return sorted(voci.values(), key=str.casefold)

def aggiungi_attivita_reparto(area, attivita):
    """Aggiunge un'attività all'elenco del reparto. Restituisce (ok, messaggio_errore)."""
    area = (area or "").strip()
    attivita = (attivita or "").strip()
    if not area:
        return False, "Seleziona un reparto."
    if not attivita:
        return False, "Il nome dell'attività è obbligatorio."
    if attivita.casefold() in {n.casefold() for n in (ATTIVITA_VARIE, ATTIVITA_REPARTO, *FASI_VIRTUALI_COMMESSA)}:
        return False, f"'{attivita}' è un nome riservato: scegline un altro."
    if attivita.casefold() in [a.casefold() for a in get_attivita_reparto(area)]:
        return False, f"L'attività '{attivita}' esiste già per il reparto {area}."
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("INSERT OR IGNORE INTO fasi_area (area, fase) VALUES (?, ?)", (area, attivita))
        conn.commit()
    _tutte_le_voci_fasi_area.clear()
    return True, ""

def rimuovi_attivita_reparto(area, attivita):
    """Toglie un'attività dall'elenco del reparto (le timbrature già fatte restano e
    compaiono ancora nelle statistiche). Restituisce (ok, messaggio_errore)."""
    if not (area or "").strip() or not (attivita or "").strip():
        return False, "Reparto e attività sono obbligatori."
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("SELECT id, area, fase FROM fasi_area")
        ids = [id_ for id_, area_db, fase in c.fetchall()
               if _stesso_reparto(area_db, area) and (fase or "").strip().casefold() == attivita.strip().casefold()]
        for id_ in ids:
            c.execute("DELETE FROM fasi_area WHERE id=?", (id_,))
        conn.commit()
    _tutte_le_voci_fasi_area.clear()
    return (True, "") if ids else (False, "Attività non trovata.")

def render_gestione_attivita_reparto(key_prefix, scope_area=None):
    """Elenco delle attività fisse di un reparto, con aggiunta e rimozione. Con
    scope_area (responsabile) il reparto è fisso; senza (admin) si sceglie."""
    st.markdown("**📋 Elenco attività del reparto**")
    if scope_area:
        area_sel = scope_area
        st.caption(f"Stai gestendo le attività del reparto **{area_sel}**.")
    else:
        aree = [a for a in get_area_names() if a != "Tutte le aree"]
        if not aree:
            st.info("Nessun reparto disponibile: crea prima un utente con un'area.")
            return None
        area_sel = st.selectbox("Reparto", aree, key=f"{key_prefix}_att_area_gestione")
    attivita = get_attivita_reparto(area_sel)
    st.caption("Sono le attività che gli utenti del reparto possono timbrare quando non lavorano su una commessa. Senza attività fisse usano 'Varie'.")
    if attivita:
        st.dataframe(pd.DataFrame({"Attività": attivita}), use_container_width=True)
    else:
        st.info("Nessuna attività fissa per questo reparto: i suoi utenti timbrano 'Varie'.")
    col_add, col_del = st.columns(2)
    with col_add:
        nuova = st.text_input("Nuova attività", key=f"{key_prefix}_att_nuova_{_chiave_reparto(area_sel)}")
        if st.button("➕ Aggiungi attività", key=f"{key_prefix}_att_btn_add_{_chiave_reparto(area_sel)}"):
            ok, errore = aggiungi_attivita_reparto(area_sel, nuova)
            if ok:
                notifica_e_ricarica(f"Attività '{nuova.strip()}' aggiunta.")
            else:
                st.error(errore)
    with col_del:
        if attivita:
            da_togliere = st.selectbox("Attività da rimuovere", attivita, key=f"{key_prefix}_att_sel_del_{_chiave_reparto(area_sel)}")
            if st.button("🗑️ Rimuovi attività", key=f"{key_prefix}_att_btn_del_{_chiave_reparto(area_sel)}"):
                ok, errore = rimuovi_attivita_reparto(area_sel, da_togliere)
                if ok:
                    notifica_e_ricarica(f"Attività '{da_togliere}' rimossa (le timbrature già fatte restano).")
                else:
                    st.error(errore)
    return area_sel

# --- FUNZIONI COMMESSE E FASI PER COMMESSA ---
# Le commesse le crea solo l'admin. Le fasi al loro interno sono sempre legate a
# UNA commessa e UNA area con delle ore stimate obbligatorie: l'admin può gestirle
# per qualsiasi area, i responsabili solo per la propria. Sono queste ore stimate
# la base del calcolo di produttività (ore stimate / ore effettive lavorate).
# Ogni commessa ha anche una priorità e uno stato (ciclo di vita: Da iniziare -> In
# corso -> eventualmente In pausa -> Completata), e ogni fase può avere un operatore
# assegnato: chi vede cosa nella tendina di timbratura dipende da questi due dati.

PRIORITA_COMMESSA_DISPONIBILI = ["Bassa", "Media", "Alta"]
STATI_COMMESSA_DISPONIBILI = ["Da iniziare", "In corso", "In pausa", "Completata"]

@st.cache_data(ttl=30)
def get_mappa_macro_fase_reparto():
    """Mappa {macro_fase: reparto}, una voce per ognuna delle MACRO_FASI_DISPONIBILI
    (reparto vuoto finché l'admin non lo configura). Decide sia quale reparto viene
    impostato in automatico quando si crea una fase di quella macro-fase, sia quindi
    chi potrà timbrarci/cambiarne lo stato."""
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("SELECT macro_fase, reparto FROM macro_fase_reparto")
        mappa = {row[0]: (row[1] or "") for row in c.fetchall()}
    # Se una macro-fase manca ancora nella tabella (es. aggiunta di recente a
    # MACRO_FASI_DISPONIBILI su un database esistente), la mostriamo comunque come
    # non mappata invece di farla sparire dalla UI.
    for macro_fase in MACRO_FASI_DISPONIBILI:
        mappa.setdefault(macro_fase, "")
    return mappa

def imposta_reparto_macro_fase(macro_fase, reparto):
    """Configura (o azzera, passando stringa vuota) il reparto corrispondente a una
    macro-fase. Restituisce (ok, messaggio_errore)."""
    if macro_fase not in MACRO_FASI_DISPONIBILI:
        return False, "Macro-fase non valida."
    with db_connect() as conn:
        c = conn.cursor()
        # La riga esiste già per ognuna delle MACRO_FASI_DISPONIBILI (creata da
        # init_db() con reparto vuoto): un semplice UPDATE basta, con INSERT OR
        # IGNORE come rete di sicurezza per un database inizializzato prima
        # dell'aggiunta di questa macro-fase.
        c.execute("INSERT OR IGNORE INTO macro_fase_reparto (macro_fase, reparto) VALUES (?, '')", (macro_fase,))
        c.execute("UPDATE macro_fase_reparto SET reparto=? WHERE macro_fase=?", ((reparto or "").strip(), macro_fase))
        conn.commit()
    get_mappa_macro_fase_reparto.clear()
    return True, ""

@st.cache_data(ttl=30)
def get_commesse_names():
    """Elenco di tutte le commesse esistenti, in ordine alfabetico. Come
    carica_dati_db(), viene tenuta in cache per 30 secondi (e invalidata subito dopo
    ogni creazione/eliminazione con .clear()): sulla pagina "Gestione Commesse" questa
    funzione veniva altrimenti richiamata ad ogni singola interazione (ogni carattere
    digitato in un campo fa ripartire l'intero script Streamlit), e con un database
    remoto come Turso ogni chiamata è un giro di rete: la pagina risultava lenta e
    sembrava "aggiornarsi di continuo" a ogni digitazione."""
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("SELECT nome FROM commesse ORDER BY nome")
        return [row[0] for row in c.fetchall()]

@st.cache_data(ttl=30)
def get_anni_produzione_disponibili():
    """Anni di produzione già usati in almeno una commessa, dal più recente al più
    vecchio: per il filtro 'Anno di produzione' della pagina Costi (fasi e
    trasferte), utile a chi si occupa di fatturazione. In cache per lo stesso motivo
    di get_commesse_names(): invalidata da crea_commessa/aggiorna_anagrafica_commessa
    (qualunque funzione tocchi anno_produzione)."""
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("SELECT DISTINCT anno_produzione FROM commesse WHERE anno_produzione IS NOT NULL ORDER BY anno_produzione DESC")
        return [row[0] for row in c.fetchall()]

@st.cache_data(ttl=30)
def get_fase_names_disponibili():
    """Nomi distinti di fase già usati in almeno una commessa, in ordine alfabetico:
    per il filtro 'Fase' della pagina Costi. In cache per lo stesso motivo di
    get_commesse_names(): invalidata da aggiungi_fase_commessa/elimina_fase_commessa."""
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("SELECT DISTINCT fase FROM fasi_commessa ORDER BY fase")
        return [row[0] for row in c.fetchall()]

@st.cache_data(ttl=30)
def get_commesse_dettaglio():
    """Tutte le commesse con la loro anagrafica completa (inclusi priorità e stato),
    per la vista d'insieme dell'admin. In cache per lo stesso motivo di
    get_commesse_names()."""
    with db_connect() as conn:
        return pd.read_sql(
            "SELECT nome AS Nome, cliente AS Cliente, tipologia_impianto AS 'Tipologia impianto', "
            "anno_produzione AS 'Anno produzione', paese AS Paese, priorita AS Priorità, stato AS Stato, "
            "descrizione AS Descrizione FROM commesse ORDER BY nome", conn)

def crea_commessa(nome, descrizione, creata_da, cliente="", tipologia_impianto="", anno_produzione=None, paese="", priorita="Media",
                  indirizzo_impianto="", nome_impianto=""):
    """Crea una nuova commessa (solo admin), con la sua anagrafica (cliente, tipologia
    impianto, anno di produzione, paese di installazione) e una priorità. Una
    commessa nasce sempre con stato 'Da iniziare': da questo momento lo stato si
    calcola sempre in automatico dagli stati delle sue fasi (vedi
    ricalcola_stato_commessa()), man mano che il lavoro procede: l'admin non lo
    imposta più a mano. Restituisce (ok, messaggio_errore)."""
    nome = (nome or "").strip()
    if not nome:
        return False, "Il nome della commessa è obbligatorio."
    if nome.casefold() in (ATTIVITA_VARIE.casefold(), ATTIVITA_REPARTO.casefold()):
        return False, f"'{nome}' è un nome riservato alle attività non legate a una commessa: scegline un altro."
    if priorita not in PRIORITA_COMMESSA_DISPONIBILI:
        priorita = "Media"
    with db_connect() as conn:
        c = conn.cursor()
        try:
            c.execute("""INSERT INTO commesse (nome, descrizione, cliente, tipologia_impianto, anno_produzione, paese,
                                                 priorita, stato, creata_da, data_creazione, indirizzo_impianto, nome_impianto)
                         VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                      (nome, (descrizione or "").strip(), (cliente or "").strip(), (tipologia_impianto or "").strip(),
                       int(anno_produzione) if anno_produzione else None, (paese or "").strip(),
                       priorita, "Da iniziare", creata_da, datetime.date.today().isoformat(),
                       (indirizzo_impianto or "").strip(), (nome_impianto or "").strip()))
            conn.commit()
            get_commesse_names.clear()
            get_commesse_dettaglio.clear()
            get_anni_produzione_disponibili.clear()
            return True, ""
        except db_error_classes("IntegrityError"):
            return False, "Esiste già una commessa con questo nome."

def aggiorna_priorita_commessa(nome, priorita):
    """Cambia la priorità di una commessa già esistente (solo admin): la priorità
    resta una decisione manuale, a differenza dello stato (Da iniziare/In corso/In
    pausa/Completata), che dalla versione con le macro-fasi per reparto si calcola
    sempre in automatico dagli stati delle sue fasi (vedi ricalcola_stato_commessa()) e
    non si imposta più a mano qui. Restituisce (ok, messaggio_errore)."""
    if priorita not in PRIORITA_COMMESSA_DISPONIBILI:
        return False, f"Priorità non valida. Valori ammessi: {', '.join(PRIORITA_COMMESSA_DISPONIBILI)}."
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("UPDATE commesse SET priorita=? WHERE nome=?", (priorita, nome))
        righe_modificate = c.rowcount
        conn.commit()
    if righe_modificate == 0:
        return False, "Commessa non trovata."
    get_commesse_dettaglio.clear()
    return True, ""

def aggiorna_data_inizio_lavori_commessa(nome, data_inizio_lavori):
    """Imposta (o svuota, passando None/stringa vuota) la data di inizio lavori di
    una commessa: è il punto di partenza da cui il Gantt teorico calcola in automatico
    quando dovrebbe iniziare/finire ogni fase (vedi compute_gantt_teorico_commessa).
    Restituisce (ok, messaggio_errore)."""
    data_inizio_lavori = (data_inizio_lavori or "").strip() or None
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("UPDATE commesse SET data_inizio_lavori=? WHERE nome=?", (data_inizio_lavori, nome))
        righe_modificate = c.rowcount
        conn.commit()
    if righe_modificate == 0:
        return False, "Commessa non trovata."
    get_commesse_dettaglio.clear()
    return True, ""

def get_data_inizio_lavori_commessa(commessa):
    """Data di inizio lavori di una commessa (stringa ISO, o None se non ancora
    impostata)."""
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("SELECT data_inizio_lavori FROM commesse WHERE nome=?", (commessa,))
        row = c.fetchone()
        return row[0] if row and row[0] else None

def get_scadenze_macro_fase(commessa):
    """Scadenze (date di termine previste) impostate per le macro-fasi di questa
    commessa, come {macro_fase: 'YYYY-MM-DD'}. Solo le macro-fasi con una scadenza
    esplicitamente impostata compaiono nel dizionario."""
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("SELECT macro_fase, data_fine_prevista FROM scadenze_macro_fase WHERE commessa=?", (commessa,))
        return {macro_fase: data for macro_fase, data in c.fetchall()}

def imposta_scadenza_macro_fase(commessa, macro_fase, data_fine_prevista):
    """Imposta (o rimuove, passando None/stringa vuota) la data di termine prevista
    per una macro-fase di una commessa. Restituisce (ok, messaggio_errore)."""
    if not commessa or not macro_fase:
        return False, "Commessa e macro-fase sono obbligatorie."
    data_fine_prevista = (data_fine_prevista or "").strip()
    with db_connect() as conn:
        c = conn.cursor()
        if data_fine_prevista:
            c.execute("""INSERT INTO scadenze_macro_fase (commessa, macro_fase, data_fine_prevista) VALUES (?,?,?)
                         ON CONFLICT(commessa, macro_fase) DO UPDATE SET data_fine_prevista=excluded.data_fine_prevista""",
                      (commessa, macro_fase, data_fine_prevista))
        else:
            c.execute("DELETE FROM scadenze_macro_fase WHERE commessa=? AND macro_fase=?", (commessa, macro_fase))
        conn.commit()
    return True, ""

def _chiave_reparto(area):
    return (area or "").strip().casefold()

def get_date_inizio_reparti(commessa):
    """Date di inizio lavori impostate per reparto su questa commessa, come
    {reparto_normalizzato: 'YYYY-MM-DD'} (chiave in minuscolo e senza spazi
    superflui, vedi _stesso_reparto). Solo i reparti con una data esplicita."""
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("SELECT area, data_inizio FROM pianificazione_reparto WHERE commessa=?", (commessa,))
        return {_chiave_reparto(area): data for area, data in c.fetchall()}

def imposta_data_inizio_reparto(commessa, area, data_inizio):
    """Imposta (o rimuove, passando None/stringa vuota) la data di inizio lavori di un
    reparto su una commessa. Senza data il reparto parte dalla data di inizio lavori
    della commessa. Restituisce (ok, messaggio_errore)."""
    if not commessa or not (area or "").strip():
        return False, "Commessa e reparto sono obbligatori."
    area = area.strip()
    data_inizio = (data_inizio or "").strip()
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("DELETE FROM pianificazione_reparto WHERE commessa=? AND lower(trim(area))=?", (commessa, _chiave_reparto(area)))
        if data_inizio:
            c.execute("INSERT INTO pianificazione_reparto (commessa, area, data_inizio) VALUES (?,?,?)", (commessa, area, data_inizio))
        conn.commit()
    return True, ""

def get_scadenze_macro_fase_reparti(commessa):
    """Scadenze per macro-fase impostate dai reparti su questa commessa, come
    {(reparto_normalizzato, macro_fase): 'YYYY-MM-DD'}."""
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("SELECT area, macro_fase, data_fine_prevista FROM scadenze_macro_fase_reparto WHERE commessa=?", (commessa,))
        return {(_chiave_reparto(area), macro_fase): data for area, macro_fase, data in c.fetchall()}

def imposta_scadenza_macro_fase_reparto(commessa, area, macro_fase, data_fine_prevista):
    """Imposta (o rimuove, passando None/stringa vuota) la scadenza di una macro-fase
    per un reparto su una commessa. Restituisce (ok, messaggio_errore)."""
    if not commessa or not (area or "").strip() or not macro_fase:
        return False, "Commessa, reparto e macro-fase sono obbligatori."
    area = area.strip()
    data_fine_prevista = (data_fine_prevista or "").strip()
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("DELETE FROM scadenze_macro_fase_reparto WHERE commessa=? AND lower(trim(area))=? AND macro_fase=?",
                  (commessa, _chiave_reparto(area), macro_fase))
        if data_fine_prevista:
            c.execute("INSERT INTO scadenze_macro_fase_reparto (commessa, area, macro_fase, data_fine_prevista) VALUES (?,?,?,?)",
                      (commessa, area, macro_fase, data_fine_prevista))
        conn.commit()
    return True, ""

def _aggrega_stati_fasi(stati):
    """Applica a un elenco di stati di fase la regola concordata con Marco per
    calcolare uno stato riassuntivo: Completata se TUTTI gli stati sono Completata;
    altrimenti In pausa se ALMENO UNO è In pausa; altrimenti In corso se ALMENO UNO è
    In corso o Completata; altrimenti (nessuno stato, o tutti 'Da iniziare') Da
    iniziare. Usata sia per lo stato dell'intera commessa (ricalcola_stato_commessa,
    su tutte le sue fasi) sia per riassumere lo stato di un sottoinsieme di fasi, es.
    quelle di una singola macro-fase per i tag colorati di 'Le mie Commesse'."""
    stati = [s or "Da iniziare" for s in stati]
    if not stati:
        return "Da iniziare"
    if all(s == "Completata" for s in stati):
        return "Completata"
    if any(s == "In pausa" for s in stati):
        return "In pausa"
    if any(s in ("In corso", "Completata") for s in stati):
        return "In corso"
    return "Da iniziare"

def ricalcola_stato_commessa(commessa):
    """Ricalcola e salva lo stato della commessa a partire dagli stati delle sue
    fasi, di qualsiasi reparto (vedi _aggrega_stati_fasi per la regola esatta). Va
    richiamata dopo ogni cambio di stato/aggiunta/eliminazione di una fase (vedi
    aggiorna_stato_fase, aggiungi_fase_commessa, elimina_fase_commessa): è così, e
    non con una scelta manuale dell'admin, che la commessa riflette il reale
    avanzamento del lavoro. Restituisce il nuovo stato salvato."""
    fasi = get_fasi_commessa(commessa)
    nuovo_stato = _aggrega_stati_fasi(row[6] for row in fasi)
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("UPDATE commesse SET stato=? WHERE nome=?", (nuovo_stato, commessa))
        conn.commit()
    get_commesse_dettaglio.clear()
    return nuovo_stato

def elimina_commessa(nome):
    """Elimina una commessa e tutte le fasi (di ogni area) configurate al suo interno."""
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("DELETE FROM fasi_commessa WHERE commessa=?", (nome,))
        c.execute("DELETE FROM scadenze_macro_fase WHERE commessa=?", (nome,))
        c.execute("DELETE FROM pianificazione_reparto WHERE commessa=?", (nome,))
        c.execute("DELETE FROM scadenze_macro_fase_reparto WHERE commessa=?", (nome,))
        c.execute("DELETE FROM commesse WHERE nome=?", (nome,))
        conn.commit()
    get_commesse_names.clear()
    get_commesse_dettaglio.clear()
    get_fasi_commessa.clear()

# --- FUNZIONI TEMPLATE FASI (MACCHINE STANDARD) ---
# Una "tipologia impianto" con almeno una riga in template_fasi è considerata
# "standard": le sue fasi/ore per reparto si possono copiare automaticamente su
# una nuova commessa invece di inserirle a mano. Le tipologie senza template
# restano "su misura": le fasi si aggiungono manualmente come prima.

@st.cache_data(ttl=30)
def get_tipologie_standard():
    """Elenco delle tipologie di impianto che hanno un template (almeno una fase
    configurata). In cache per lo stesso motivo di get_commesse_names()."""
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("SELECT DISTINCT tipologia FROM template_fasi ORDER BY tipologia")
        return [row[0] for row in c.fetchall()]

@st.cache_data(ttl=30)
def get_template_fasi(tipologia, area=None):
    """Fasi del template di una tipologia (eventualmente filtrate per area), con ore stimate.
    Restituisce tuple (id, fase, area, ore_stimate). In cache per lo stesso motivo di
    get_commesse_names()."""
    with db_connect() as conn:
        c = conn.cursor()
        if area and area != "Tutte le aree":
            c.execute("SELECT id, fase, area, ore_stimate FROM template_fasi WHERE tipologia=? AND area=? ORDER BY fase", (tipologia, area))
        else:
            c.execute("SELECT id, fase, area, ore_stimate FROM template_fasi WHERE tipologia=? ORDER BY area, fase", (tipologia,))
        return c.fetchall()

def aggiungi_template_fase(tipologia, area, fase, ore_stimate, creata_da):
    """Aggiunge una fase al template di una tipologia, per una specifica area, con ore
    stimate obbligatorie (> 0). Restituisce (ok, messaggio_errore)."""
    tipologia = (tipologia or "").strip()
    area = (area or "").strip()
    fase = (fase or "").strip()
    if not tipologia or not area or not fase:
        return False, "Tipologia, area e fase sono tutte obbligatorie."
    try:
        ore_stimate = float(ore_stimate)
    except (TypeError, ValueError):
        return False, "Le ore stimate sono obbligatorie e devono essere un numero."
    if ore_stimate <= 0:
        return False, "Le ore stimate sono obbligatorie e devono essere maggiori di zero."
    with db_connect() as conn:
        c = conn.cursor()
        try:
            c.execute("INSERT INTO template_fasi (tipologia, area, fase, ore_stimate, creata_da, data_creazione) VALUES (?,?,?,?,?,?)",
                      (tipologia, area, fase, ore_stimate, creata_da, datetime.date.today().isoformat()))
            conn.commit()
            get_tipologie_standard.clear()
            get_template_fasi.clear()
            return True, ""
        except db_error_classes("IntegrityError"):
            return False, "Questa fase esiste già nel template di questa tipologia/area."

def aggiorna_ore_template_fase(template_id, ore_stimate):
    try:
        ore_stimate = float(ore_stimate)
    except (TypeError, ValueError):
        return False, "Le ore stimate devono essere un numero."
    if ore_stimate <= 0:
        return False, "Le ore stimate devono essere maggiori di zero."
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("UPDATE template_fasi SET ore_stimate=? WHERE id=?", (ore_stimate, template_id))
        conn.commit()
    get_template_fasi.clear()
    return True, ""

def elimina_template_fase(template_id):
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("DELETE FROM template_fasi WHERE id=?", (template_id,))
        conn.commit()
    get_tipologie_standard.clear()
    get_template_fasi.clear()

def applica_template_a_commessa(tipologia, commessa, creata_da):
    """Copia tutte le fasi del template di una tipologia (per ogni area configurata)
    sulla commessa indicata. Non sovrascrive fasi già esistenti sulla commessa (usa
    INSERT OR IGNORE). Restituisce il numero di fasi effettivamente copiate.
    NOTA: il sistema dei template è ancora basato sulla vecchia coppia (tipologia,
    area) e non sulle macro-fasi: le fasi copiate da qui nascono quindi senza
    macro-fase (mostrate come 'Altro' in 'Le mie Commesse') e con stato 'Da
    iniziare'. Se in futuro serve anche qui la macro-fase, va esteso template_fasi
    allo stesso modo di fasi_commessa."""
    righe_template = get_template_fasi(tipologia)
    if not righe_template:
        return 0
    copiate = 0
    with db_connect() as conn:
        c = conn.cursor()
        for _id, fase, area, ore_stimate in righe_template:
            c.execute("""INSERT OR IGNORE INTO fasi_commessa (commessa, area, fase, ore_stimate, creata_da, data_creazione)
                         VALUES (?,?,?,?,?,?)""",
                      (commessa, area, fase, ore_stimate, creata_da, datetime.date.today().isoformat()))
            if c.rowcount:
                copiate += 1
        conn.commit()
    if copiate:
        get_fasi_commessa.clear()
        ricalcola_stato_commessa(commessa)
    return copiate

def render_gestione_template_fasi(scope_area=None, attore=""):
    """UI di gestione dei template fasi/ore per tipologia di impianto (macchine standard).
    Se scope_area è impostata (caso responsabile), l'area è fissa: il responsabile può
    definire il template solo per il proprio reparto. L'admin può scegliere qualsiasi area."""
    st.subheader("🏭 Template fasi per macchine standard")
    st.caption("Definisci qui le fasi/ore tipiche di una tipologia di impianto: quando si crea una nuova commessa di questa tipologia, si possono copiare automaticamente invece di inserirle a mano.")

    tipologie_esistenti = get_tipologie_standard()
    modalita_tipologia = st.radio("Tipologia", ["Esistente", "Nuova"], horizontal=True, key=f"template_tipologia_mode_{scope_area}") if tipologie_esistenti else "Nuova"
    if modalita_tipologia == "Esistente" and tipologie_esistenti:
        tipologia_sel = st.selectbox("Seleziona tipologia", options=tipologie_esistenti, key=f"template_tipologia_select_{scope_area}")
    else:
        tipologia_sel = st.text_input("Nome nuova tipologia", key=f"template_tipologia_new_{scope_area}").strip()

    if not tipologia_sel:
        st.info("Indica una tipologia per gestirne il template.")
        return

    if scope_area:
        area_sel = scope_area
        st.caption(f"Stai gestendo il template per il reparto **{area_sel}**.")
    else:
        aree_disponibili = [a for a in get_area_names() if a != "Tutte le aree"]
        if not aree_disponibili:
            st.info("Nessuna area disponibile: crea prima un utente con un'area.")
            return
        area_sel = st.selectbox("Area", options=aree_disponibili, key=f"template_area_select_{scope_area}")

    fasi_template = get_template_fasi(tipologia_sel, area=area_sel)
    if fasi_template:
        st.dataframe(pd.DataFrame(fasi_template, columns=["ID", "Fase", "Area", "Ore stimate"]), use_container_width=True)
    else:
        st.info("Nessuna fase nel template per questa combinazione tipologia/area.")

    col_add, col_edit = st.columns(2)
    with col_add:
        st.markdown("**Aggiungi fase al template**")
        nuova_fase_t = st.text_input("Nome fase", key=f"nuova_fase_template_{tipologia_sel}_{area_sel}")
        nuove_ore_t = st.number_input("Ore stimate", min_value=0.0, step=0.5, key=f"nuove_ore_template_{tipologia_sel}_{area_sel}")
        if st.button("➕ Aggiungi al template", key=f"btn_add_template_{tipologia_sel}_{area_sel}"):
            ok, errore = aggiungi_template_fase(tipologia_sel, area_sel, nuova_fase_t, nuove_ore_t, attore)
            if ok:
                notifica_e_ricarica(f"Fase '{nuova_fase_t.strip()}' aggiunta al template.")
            else:
                st.error(errore)

    with col_edit:
        if fasi_template:
            st.markdown("**Modifica / elimina fase del template**")
            opzioni_template = {f"{row[1]} ({row[3]:g}h)": row[0] for row in fasi_template}
            fase_template_label = st.selectbox("Fase", options=list(opzioni_template.keys()), key=f"template_modifica_{tipologia_sel}_{area_sel}")
            template_id_sel = opzioni_template[fase_template_label]
            nuove_ore_modifica_t = st.number_input("Nuove ore stimate", min_value=0.0, step=0.5, key=f"ore_modifica_template_{template_id_sel}")
            col_mod1, col_mod2 = st.columns(2)
            with col_mod1:
                if st.button("💾 Aggiorna ore", key=f"btn_update_template_{template_id_sel}"):
                    ok, errore = aggiorna_ore_template_fase(template_id_sel, nuove_ore_modifica_t)
                    if ok:
                        notifica_e_ricarica("Ore stimate aggiornate.")
                    else:
                        st.error(errore)
            with col_mod2:
                if st.button("🗑️ Elimina dal template", key=f"btn_delete_template_{template_id_sel}"):
                    elimina_template_fase(template_id_sel)
                    notifica_e_ricarica("Fase eliminata dal template.")

@st.cache_data(ttl=30)
def _fasi_di_tutte_le_commesse():
    """Fasi di TUTTE le commesse in un'unica query, {commessa: [(id, fase, area,
    ore_stimate, operatore_assegnato, macro_fase, stato), ...]}. Prima ogni commessa
    aveva la sua query (e la sua cache): con un database remoto, aprire una tendina o
    una pagina che passa in rassegna più commesse costava un viaggio in rete ciascuna.
    In cache per 30 secondi; si invalida con get_fasi_commessa.clear() (vedi sotto),
    come prima."""
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("SELECT commessa, id, fase, area, ore_stimate, operatore_assegnato, macro_fase, stato FROM fasi_commessa ORDER BY commessa, area, fase")
        fasi = {}
        for commessa, id_, fase, area_, ore, operatore, macro_fase, stato in c.fetchall():
            fasi.setdefault(commessa, []).append((id_, fase, area_, ore, operatore or "", macro_fase or "", stato or "Da iniziare"))
    return fasi

def get_fasi_commessa(commessa, area=None):
    """Fasi configurate per una commessa (eventualmente filtrate per area), con ore
    stimate, operatore assegnato (stringa vuota se non ancora assegnata a nessuno),
    macro-fase e stato. Restituisce tuple (id, fase, area, ore_stimate,
    operatore_assegnato, macro_fase, stato): i primi 5 campi sono nella stessa
    posizione di prima (retrocompatibile con il codice che li usa per indice), gli
    ultimi due sono stati aggiunti in coda. In cache per lo stesso motivo di
    get_commesse_names(): invalidata con .clear() da ogni funzione che
    aggiunge/modifica/elimina una fase, il suo operatore assegnato o il suo stato
    (get_fasi_commessa.clear è l'invalidazione della cache in blocco, vedi sotto)."""
    fasi = _fasi_di_tutte_le_commesse().get(commessa, [])
    if area and area != "Tutte le aree":
        area_norm = str(area).strip().casefold()
        return sorted((f for f in fasi if str(f[2] or "").strip().casefold() == area_norm), key=lambda f: str(f[1]).encode("utf-8"))
    return sorted(fasi, key=lambda f: (str(f[2] or "").encode("utf-8"), str(f[1]).encode("utf-8")))

get_fasi_commessa.clear = _fasi_di_tutte_le_commesse.clear

def get_fasi_per_commessa_e_area(commessa, area):
    """Solo i nomi delle fasi disponibili per la tendina di timbratura (Inizio fase),
    a prescindere da chi è l'operatore assegnato: usata dove non interessa filtrare
    per operatore (es. per etichettare un report intervento)."""
    if not commessa or not area:
        return []
    return [row[1] for row in get_fasi_commessa(commessa, area=area)]

def get_commesse_assegnate_a_operatore(dipendente, area):
    """Commesse su cui un operatore può avviare una fase nel proprio reparto:
    quelle 'Da iniziare' o 'In corso' (le 'In pausa'/'Completate' non si avviano) che
    hanno, in quel reparto, almeno una fase assegnata a lui oppure non ancora
    assegnata a nessuno (per non nascondere lavoro non ancora assegnato). Ordinate
    per priorità (Alta prima), poi per nome."""
    if not dipendente or not area:
        return []
    ordine_priorita = {"Alta": 0, "Media": 1, "Bassa": 2}
    # Dai dati già in cache (commesse e fasi), senza query proprie: era una JOIN fatta
    # a ogni clic sulla pagina Timbrature.
    area_norm = str(area).strip().casefold()
    dipendente_norm = str(dipendente or "").strip()
    fasi_per_commessa = _fasi_di_tutte_le_commesse()
    dettaglio = get_commesse_dettaglio()
    righe = []
    for nome, stato, priorita in zip(dettaglio["Nome"], dettaglio["Stato"], dettaglio["Priorità"]):
        if stato not in ("Da iniziare", "In corso"):
            continue
        if any(str(f[2] or "").strip().casefold() == area_norm and (not f[4].strip() or f[4].strip() == dipendente_norm)
               for f in fasi_per_commessa.get(nome, [])):
            righe.append((nome, priorita if isinstance(priorita, str) else None))
    righe.sort(key=lambda r: (ordine_priorita.get(r[1], 1), r[0]))
    return [nome for nome, _priorita in righe]

def get_fasi_assegnate_a_operatore(commessa, area, dipendente):
    """Fasi di una commessa/area disponibili per l'avvio da parte di questo
    operatore: quelle assegnate a lui, oppure non ancora assegnate a nessuno."""
    if not commessa or not area:
        return []
    dipendente_normalizzato = (dipendente or "").strip()
    return [row[1] for row in get_fasi_commessa(commessa, area=area)
            if not row[4] or row[4].strip() == dipendente_normalizzato]

def aggiungi_fase_commessa(commessa, macro_fase, fase, ore_stimate, creata_da, operatore_assegnato=""):
    """Aggiunge una sottofase a una commessa, dentro una delle MACRO_FASI_DISPONIBILI
    (es. "Sviluppo Software"), con ore stimate obbligatorie (> 0) e un operatore
    assegnato facoltativo (lasciando vuoto, la fase resta visibile a tutto il
    reparto). Il reparto non si sceglie più a mano: è quello mappato per questa
    macro-fase (vedi get_mappa_macro_fase_reparto/imposta_reparto_macro_fase); se la
    macro-fase non è ancora mappata a nessun reparto, la fase non si può creare. La
    fase nasce sempre con stato 'Da iniziare': lo stato NON si sceglie qui, lo
    imposterà l'operatore man mano che lavora (vedi aggiorna_stato_fase).
    Restituisce (ok, messaggio_errore)."""
    commessa = (commessa or "").strip()
    fase = (fase or "").strip()
    if not commessa or not macro_fase or not fase:
        return False, "Commessa, macro-fase e fase sono tutte obbligatorie."
    if macro_fase not in MACRO_FASI_DISPONIBILI:
        return False, "Macro-fase non valida."
    area = get_mappa_macro_fase_reparto().get(macro_fase, "")
    if not area:
        return False, (f"La macro-fase '{macro_fase}' non è ancora collegata a nessun reparto: "
                        "configurala prima in 'Mappatura macro-fasi/reparti'.")
    try:
        ore_stimate = float(ore_stimate)
    except (TypeError, ValueError):
        return False, "Le ore stimate sono obbligatorie e devono essere un numero."
    if ore_stimate <= 0:
        return False, "Le ore stimate sono obbligatorie e devono essere maggiori di zero."
    with db_connect() as conn:
        c = conn.cursor()
        try:
            c.execute("""INSERT INTO fasi_commessa (commessa, area, fase, ore_stimate, creata_da, data_creazione, operatore_assegnato, macro_fase, stato)
                         VALUES (?,?,?,?,?,?,?,?,?)""",
                      (commessa, area, fase, ore_stimate, creata_da, datetime.date.today().isoformat(),
                       (operatore_assegnato or "").strip(), macro_fase, "Da iniziare"))
            conn.commit()
            get_fasi_commessa.clear()
            get_fase_names_disponibili.clear()
            ricalcola_stato_commessa(commessa)
            return True, ""
        except db_error_classes("IntegrityError"):
            return False, "Questa fase esiste già per questa commessa e area."

def aggiorna_ore_stimate_fase(fase_id, ore_stimate):
    """Modifica le ore stimate di una fase già esistente. Restituisce (ok, messaggio_errore)."""
    try:
        ore_stimate = float(ore_stimate)
    except (TypeError, ValueError):
        return False, "Le ore stimate devono essere un numero."
    if ore_stimate <= 0:
        return False, "Le ore stimate devono essere maggiori di zero."
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("UPDATE fasi_commessa SET ore_stimate=? WHERE id=?", (ore_stimate, fase_id))
        conn.commit()
    get_fasi_commessa.clear()
    return True, ""

def aggiorna_operatore_fase(fase_id, operatore_assegnato):
    """Assegna (o rimuove, passando stringa vuota) l'operatore responsabile di una
    fase già esistente: da quel momento la fase compare solo a lui nella tendina di
    timbratura del suo reparto (finché non viene riassegnata o svuotata)."""
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("UPDATE fasi_commessa SET operatore_assegnato=? WHERE id=?", ((operatore_assegnato or "").strip(), fase_id))
        conn.commit()
    get_fasi_commessa.clear()
    return True, ""

def elimina_fase_commessa(fase_id):
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("SELECT commessa FROM fasi_commessa WHERE id=?", (fase_id,))
        row = c.fetchone()
        c.execute("DELETE FROM fasi_commessa WHERE id=?", (fase_id,))
        conn.commit()
    get_fasi_commessa.clear()
    get_fase_names_disponibili.clear()
    if row:
        ricalcola_stato_commessa(row[0])

def _stesso_reparto(area_a, area_b):
    """Confronto fra due nomi di reparto tollerante a maiuscole/minuscole e spazi
    superflui ('Costi', 'costi' e ' Costi ' sono lo stesso reparto). Il nome del
    reparto viene digitato a mano in punti diversi dell'app (creazione utente in
    'Gestione Utenti DB', mappatura macro-fase/reparto in 'Gestione Commesse'): una
    incoerenza di maiuscole o spazi tra questi due punti non deve nascondere
    silenziosamente le attività a un utente, come invece succedeva con un confronto
    esatto."""
    return (area_a or "").strip().casefold() == (area_b or "").strip().casefold()

def puo_modificare_stato_fase(area_fase, operatore_fase, dipendente, area_dipendente):
    """Vero se un dipendente del reparto area_dipendente può cambiare lo stato di una
    fase del reparto area_fase, assegnata (o meno) a operatore_fase: stessa regola già
    usata per la timbratura (l'assegnatario, o chiunque nel reparto se la fase non è
    assegnata a nessuno). Usata sia per decidere cosa mostrare come modificabile in UI
    (su dati eventualmente in cache), sia dentro aggiorna_stato_fase() con una lettura
    fresca dal database, come controllo definitivo."""
    if not _stesso_reparto(area_fase, area_dipendente):
        return False
    operatore_fase = (operatore_fase or "").strip()
    if not operatore_fase:
        return True
    return operatore_fase == (dipendente or "").strip()

def aggiorna_stato_fase(fase_id, nuovo_stato, dipendente, area_dipendente):
    """Cambia lo stato di una fase (Da iniziare/In corso/In pausa/Completata): solo
    l'operatore a cui è assegnata (o chiunque nel reparto competente se la fase non è
    assegnata a nessuno) può farlo, con lo stesso controllo di
    puo_modificare_stato_fase() ma su una lettura fresca dal database (non sulla
    cache), per non basare un controllo di permesso su un dato potenzialmente
    stantio. Ricalcola anche lo stato della commessa (vedi ricalcola_stato_commessa),
    perché è così, e non con una scelta manuale dell'admin, che la commessa riflette
    l'avanzamento reale del lavoro. Restituisce (ok, messaggio_errore)."""
    if nuovo_stato not in STATI_COMMESSA_DISPONIBILI:
        return False, f"Stato non valido. Valori ammessi: {', '.join(STATI_COMMESSA_DISPONIBILI)}."
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("SELECT commessa, area, operatore_assegnato FROM fasi_commessa WHERE id=?", (fase_id,))
        row = c.fetchone()
        if not row:
            return False, "Fase non trovata."
        commessa, area_fase, operatore_fase = row
        if not puo_modificare_stato_fase(area_fase, operatore_fase, dipendente, area_dipendente):
            return False, "Non hai i permessi per cambiare lo stato di questa fase: non è del tuo reparto, o è assegnata a un altro operatore."
        c.execute("UPDATE fasi_commessa SET stato=? WHERE id=?", (nuovo_stato, fase_id))
        conn.commit()
    get_fasi_commessa.clear()
    ricalcola_stato_commessa(commessa)
    return True, ""

def get_attivita_assegnate_dipendente(dipendente, area):
    """Le fasi assegnate esplicitamente a questo dipendente nel proprio reparto, con
    cliente/priorità/stato della commessa a cui appartengono: per la pagina
    personale 'Le mie Commesse' (cosa devo fare, cosa è in pausa, cosa ho già
    completato). A differenza di get_commesse_assegnate_a_operatore, qui NON sono
    incluse le fasi non assegnate a nessuno: questa è la lista di ciò che è
    esplicitamente suo, non di ciò che potrebbe prendere in mano."""
    if not dipendente or not area:
        return pd.DataFrame(columns=["Commessa", "Cliente", "Tipologia impianto", "Fase", "Priorità", "Stato", "Ore stimate"])
    with db_connect() as conn:
        df = pd.read_sql("""SELECT f.commessa AS Commessa, co.cliente AS Cliente,
                                    co.tipologia_impianto AS 'Tipologia impianto', f.fase AS Fase,
                                    co.priorita AS Priorità, co.stato AS Stato, f.ore_stimate AS 'Ore stimate'
                             FROM fasi_commessa f JOIN commesse co ON co.nome = f.commessa
                             WHERE LOWER(TRIM(f.area)) = LOWER(TRIM(?)) AND TRIM(f.operatore_assegnato) = TRIM(?)""", conn, params=(area, dipendente or ""))
    if df.empty:
        return df
    ordine_priorita = {"Alta": 0, "Media": 1, "Bassa": 2}
    df["_ordine"] = df["Priorità"].map(ordine_priorita).fillna(1)
    df = df.sort_values(["_ordine", "Commessa", "Fase"]).drop(columns=["_ordine"]).reset_index(drop=True)
    return df

def get_commesse_con_fasi_assegnate(dipendente, area):
    """Elenco delle COMMESSE (una riga per commessa, non per fase) in cui questo
    dipendente ha almeno una fase assegnata nel proprio reparto, con Cliente,
    Priorità e Stato: usata per le schede di 'Le mie Commesse', dove la commessa (non
    la singola fase) è il contenitore principale. Si appoggia a
    get_attivita_assegnate_dipendente() per sapere quali commesse includere, ma
    restituisce una riga per commessa invece che una per fase."""
    attivita = get_attivita_assegnate_dipendente(dipendente, area)
    if attivita.empty:
        return pd.DataFrame(columns=["Commessa", "Cliente", "Tipologia impianto", "Priorità", "Stato"])
    riepilogo = attivita.drop_duplicates(subset=["Commessa"])[["Commessa", "Cliente", "Tipologia impianto", "Priorità", "Stato"]].reset_index(drop=True)
    ordine_priorita = {"Alta": 0, "Media": 1, "Bassa": 2}
    riepilogo["_ordine"] = riepilogo["Priorità"].map(ordine_priorita).fillna(1)
    riepilogo = riepilogo.sort_values(["_ordine", "Commessa"]).drop(columns=["_ordine"]).reset_index(drop=True)
    return riepilogo

def get_storico_attivita_commessa(commessa, df):
    """Traccia cronologica di 'chi ha fatto cosa' su una commessa: ogni sessione di
    lavoro su una fase (Inizio fase -> Fine fase), con dipendente, reparto, giorno,
    orario di inizio/fine e durata. Usa le timbrature già caricate (df) invece di
    interrogare di nuovo il database.
    Una Fine fase dimenticata non lascia la sessione 'in corso' per sempre: come nei costi
    (vedi _sessioni_fase_con_fallback_dettaglio) la sessione si chiude all'Uscita di quel giorno,
    anche se è stata aggiunta dopo con una correzione approvata, oppure a fine giornata se non c'è
    nemmeno quella; la colonna Nota lo dice. Resta '(in corso)' solo la fase aperta da poco."""
    colonne = ["Dipendente", "Area", "Fase", "Data", "Inizio", "Fine", "Ore", "Nota"]
    if not commessa or df is None or df.empty:
        return pd.DataFrame(columns=colonne)
    dfn = normalize_datetime(df)
    indice_pause = IndicePauseFasi(dfn)  # prima di restringere alle sole righe fase (contiene anche le Uscite)
    dfn = dfn[(dfn["Commessa"] == commessa) & (dfn["Azione"].isin(["Inizio fase", "Fine fase"]))]
    if dfn.empty:
        return pd.DataFrame(columns=colonne)
    mappa_aree = get_users_area_map()
    mappa_orario_fine = get_users_orario_fine_map()
    ora_attuale = get_current_datetime()
    righe = []

    def _riga(dip, fase, inizio_ts, fine_ts, nota=""):
        ore = None
        if fine_ts is not None and fine_ts > inizio_ts:
            ore = round(indice_pause.ore_nette(dip, inizio_ts, fine_ts), 2)
        righe.append({
            "Dipendente": dip, "Area": mappa_aree.get(dip, "Unknown"), "Fase": fase, "Data": inizio_ts.date(),
            "Inizio": inizio_ts.strftime("%H:%M"),
            "Fine": fine_ts.strftime("%H:%M") if fine_ts is not None else "(in corso)",
            "Ore": ore, "Nota": nota})

    def _chiudi_automatico(dip, fase, inizio_ts):
        fine_ts = _chiudi_timestamp_con_fallback(inizio_ts, None, dip, mappa_orario_fine, indice_pause)
        uscita = indice_pause.uscita_dopo(dip, inizio_ts)
        nota = "Fine fase dimenticata: chiusa all'uscita" if uscita is not None else "Fine fase dimenticata: chiusa a fine giornata"
        _riga(dip, fase, inizio_ts, fine_ts if fine_ts > inizio_ts else None, nota)

    for (dip, fase), gruppo in dfn.groupby(["Dipendente", "Fase"]):
        inizio_pendente = None
        for _, riga in gruppo.sort_values("Timestamp").iterrows():
            if pd.isna(riga["Timestamp"]):
                continue
            if riga["Azione"] == "Inizio fase":
                if inizio_pendente is not None:
                    _chiudi_automatico(dip, fase, inizio_pendente)
                inizio_pendente = riga["Timestamp"]
            elif inizio_pendente is not None:          # Fine fase
                if riga["Timestamp"].date() == inizio_pendente.date():
                    _riga(dip, fase, inizio_pendente, riga["Timestamp"] if riga["Timestamp"] > inizio_pendente else None)
                else:                                   # arriva un altro giorno: quella di ieri è stata dimenticata
                    _chiudi_automatico(dip, fase, inizio_pendente)
                inizio_pendente = None
        if inizio_pendente is not None:
            if ((ora_attuale - inizio_pendente).total_seconds() / 3600 > TIMBRATURA_STALE_HOURS
                    or indice_pause.uscita_dopo(dip, inizio_pendente) is not None):      # è già uscito: la fase non può essere ancora aperta
                _chiudi_automatico(dip, fase, inizio_pendente)
            else:
                _riga(dip, fase, inizio_pendente, None)      # davvero ancora aperta: "(in corso)"
    if not righe:
        return pd.DataFrame(columns=colonne)
    return pd.DataFrame(righe)[colonne].sort_values(["Data", "Inizio"]).reset_index(drop=True)

# --- FUNZIONI PIANIFICAZIONE / GANTT COMMESSE ---
# Calcolano due Gantt per commessa (vedi render_pianificazione_commessa più avanti):
# - "teorico": calcolato da zero (data di inizio lavori + ore stimate di ogni fase,
#   8 ore/giorno per operatore), saltando sabati/domeniche, festività italiane e le
#   ferie/permessi già approvati dell'operatore assegnato;
# - "effettivo": preso direttamente dalle timbrature reali (Inizio fase/Fine fase),
#   senza alcuna assunzione di calendario.

def _pasqua(anno):
    """Data della domenica di Pasqua per l'anno indicato (calendario gregoriano,
    algoritmo di Meeus/Jones/Butcher): serve per calcolare Pasquetta (Lunedì
    dell'Angelo), l'unica festività nazionale italiana mobile."""
    a = anno % 19
    b = anno // 100
    c = anno % 100
    d = b // 4
    e = b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i = c // 4
    k = c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    mese = (h + l - 7 * m + 114) // 31
    giorno = ((h + l - 7 * m + 114) % 31) + 1
    return datetime.date(anno, mese, giorno)

def festivita_italiane(anno):
    """Festività nazionali italiane (fisse + Pasquetta) per l'anno indicato, usate dal
    Gantt teorico per non pianificare lavoro in quei giorni. Non include eventuali
    festività patronali locali, che variano da comune a comune."""
    pasquetta = _pasqua(anno) + datetime.timedelta(days=1)
    return {
        datetime.date(anno, 1, 1), datetime.date(anno, 1, 6), pasquetta,
        datetime.date(anno, 4, 25), datetime.date(anno, 5, 1), datetime.date(anno, 6, 2),
        datetime.date(anno, 8, 15), datetime.date(anno, 11, 1), datetime.date(anno, 12, 8),
        datetime.date(anno, 12, 25), datetime.date(anno, 12, 26),
    }

@st.cache_data(ttl=30)
def get_mappa_assenze_approvate():
    """Ore bloccate per (dipendente, giorno) dalle richieste di ferie/permessi già
    approvate: una Ferie blocca l'intera giornata (8 ore), un Permesso blocca solo le
    ore richieste quel giorno. Usata dal Gantt teorico per non pianificare lavoro nei
    giorni in cui un operatore è (o sarà) assente. In cache per lo stesso motivo di
    carica_dati_db(): invalidata da aggiorna_stato_richiesta() quando una richiesta
    viene approvata/rifiutata."""
    mappa = {}
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("SELECT Dipendente, Tipo, Data_inizio, Data_fine, Ore_permesso FROM richieste WHERE Stato = 'Approvato'")
        righe = c.fetchall()
    for dipendente, tipo, data_inizio, data_fine, ore_permesso in righe:
        dipendente = (dipendente or "").strip()
        if not dipendente or not data_inizio:
            continue
        try:
            d_inizio = datetime.date.fromisoformat(str(data_inizio)[:10])
        except ValueError:
            continue
        try:
            d_fine = datetime.date.fromisoformat(str(data_fine)[:10]) if data_fine else d_inizio
        except ValueError:
            d_fine = d_inizio
        if d_fine < d_inizio:
            d_fine = d_inizio
        if tipo == "Permesso":
            try:
                ore = float(ore_permesso)
            except (TypeError, ValueError):
                ore = 8.0
            chiave = (dipendente, d_inizio)
            mappa[chiave] = min(8.0, mappa.get(chiave, 0.0) + max(ore, 0.0))
        else:  # Ferie (o altro tipo non gestito esplicitamente): blocca l'intera giornata
            giorno = d_inizio
            while giorno <= d_fine:
                mappa[(dipendente, giorno)] = 8.0
                giorno += datetime.timedelta(days=1)
    return mappa

def _ore_disponibili_operatore(dipendente, giorno, mappa_assenze, cache_festivita):
    """Ore lavorabili da un operatore in un giorno specifico: 0 se sabato/domenica o
    festività italiana, altrimenti 8 meno le eventuali ore già bloccate da
    ferie/permessi approvati quel giorno (mai sotto zero). Per una fase non ancora
    assegnata a nessuno (dipendente vuoto) contano solo weekend/festività, dato che
    non c'è una persona specifica di cui controllare le assenze."""
    if giorno.weekday() >= 5:  # 5=sabato, 6=domenica
        return 0.0
    anno = giorno.year
    if anno not in cache_festivita:
        cache_festivita[anno] = festivita_italiane(anno)
    if giorno in cache_festivita[anno]:
        return 0.0
    ore_bloccate = mappa_assenze.get(((dipendente or "").strip(), giorno), 0.0)
    return max(8.0 - ore_bloccate, 0.0)

def _avanza_fase_teorica(data_inizio, ore_da_coprire, dipendente, mappa_assenze, cache_festivita):
    """A partire da data_inizio, avanza giorno per giorno (saltando i giorni non
    lavorativi per quel dipendente, vedi _ore_disponibili_operatore) finché non sono
    state coperte ore_da_coprire ore a un massimo di 8 ore/giorno. Restituisce
    (data_inizio_effettiva, data_fine): la prima è il primo giorno lavorativo utile a
    partire da data_inizio (può differire da data_inizio se cade di sabato, domenica,
    festivo o giorno di assenza), la seconda è il giorno in cui le ore si esauriscono."""
    giorno = data_inizio
    ore_rimanenti = max(float(ore_da_coprire or 0), 0.0)
    data_inizio_effettiva = None
    ultimo_giorno_lavorato = None
    for _ in range(3660):  # ~10 anni di margine di sicurezza contro loop infiniti
        ore_oggi = _ore_disponibili_operatore(dipendente, giorno, mappa_assenze, cache_festivita)
        if ore_oggi > 0:
            if data_inizio_effettiva is None:
                data_inizio_effettiva = giorno
            ultimo_giorno_lavorato = giorno
            ore_rimanenti -= ore_oggi
            if ore_rimanenti <= 0:
                break
        giorno += datetime.timedelta(days=1)
    if data_inizio_effettiva is None:
        data_inizio_effettiva = giorno
    if ultimo_giorno_lavorato is None:
        ultimo_giorno_lavorato = data_inizio_effettiva
    return data_inizio_effettiva, ultimo_giorno_lavorato

def _carica_dati_pianificazione_tutte_le_commesse():
    """Date di inizio lavori, date di inizio per reparto e fasi di TUTTE le commesse in
    sole 3 query, per i Gantt d'insieme: prima ogni commessa faceva le sue query una
    per una (con un database remoto come Turso ogni query è un viaggio in rete, quindi
    con molte commesse il Gantt d'insieme impiegava decine di secondi). Restituisce
    (inizi_lavori, inizi_reparto, fasi): {commessa: data}, {commessa: {reparto: data}},
    {commessa: [fasi]} con le stesse strutture di get_data_inizio_lavori_commessa,
    get_date_inizio_reparti e get_fasi_commessa."""
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("SELECT nome, data_inizio_lavori FROM commesse")
        inizi_lavori = {nome: data for nome, data in c.fetchall() if data}
        c.execute("SELECT commessa, area, data_inizio FROM pianificazione_reparto")
        inizi_reparto = {}
        for commessa, area, data in c.fetchall():
            inizi_reparto.setdefault(commessa, {})[_chiave_reparto(area)] = data
        c.execute("SELECT commessa, id, fase, area, ore_stimate, operatore_assegnato, macro_fase, stato FROM fasi_commessa ORDER BY commessa, area, fase")
        fasi = {}
        for commessa, id_, fase, area_, ore, operatore, macro_fase, stato in c.fetchall():
            fasi.setdefault(commessa, []).append((id_, fase, area_, ore, operatore or "", macro_fase or "", stato or "Da iniziare"))
    return inizi_lavori, inizi_reparto, fasi

def compute_gantt_teorico_commessa(commessa, dati_precaricati=None, mappa_assenze=None):
    """Gantt teorico di una commessa: per ogni fase, la finestra Inizio-Fine prevista
    calcolata da zero (non da dati reali). Le fasi assegnate allo stesso operatore si
    susseguono nell'ordine di MACRO_FASI_DISPONIBILI (poi di creazione): fasi di
    operatori diversi procedono invece in parallelo, tutte a partire dalla data di
    inizio lavori della commessa. Le fasi non assegnate a nessuno si susseguono a loro
    volta, una "catena" per reparto (non potendo sapere chi le farà, si assume che sul
    reparto lavori una persona alla volta su queste). Restituisce (df, messaggio): df è
    vuoto con un messaggio esplicativo se manca la data di inizio lavori o la commessa
    non ha ancora fasi. dati_precaricati (uso interno dei Gantt d'insieme) è l'esito di
    _carica_dati_pianificazione_tutte_le_commesse(): evita le query per singola commessa."""
    colonne = ["Fase", "Macro-fase", "Area", "Operatore", "Stato", "Inizio", "Fine", "Ore stimate"]
    if dati_precaricati is not None:
        tutti_inizi_lavori, tutti_inizi_reparto, tutte_fasi = dati_precaricati
        data_inizio_lavori = tutti_inizi_lavori.get(commessa)
        inizi_reparto = dict(tutti_inizi_reparto.get(commessa, {}))
    else:
        data_inizio_lavori = get_data_inizio_lavori_commessa(commessa)
        inizi_reparto = get_date_inizio_reparti(commessa)
    if not data_inizio_lavori and not inizi_reparto:
        return pd.DataFrame(columns=colonne), "Imposta prima una data di inizio lavori per questa commessa (o per almeno un reparto)."
    try:
        data_inizio_lavori = datetime.date.fromisoformat(str(data_inizio_lavori)[:10]) if data_inizio_lavori else None
        inizi_reparto = {k: datetime.date.fromisoformat(str(v)[:10]) for k, v in inizi_reparto.items()}
    except ValueError:
        return pd.DataFrame(columns=colonne), "Data di inizio lavori non valida."
    fasi = tutte_fasi.get(commessa, []) if dati_precaricati is not None else get_fasi_commessa(commessa)
    if not fasi:
        return pd.DataFrame(columns=colonne), "Questa commessa non ha ancora fasi."
    ordine_macro_fase = {mf: i for i, mf in enumerate(MACRO_FASI_DISPONIBILI)}
    catene = {}
    for id_, fase, area, ore, operatore, macro_fase, stato in fasi:
        operatore_norm = (operatore or "").strip()
        chiave_catena = (area, operatore_norm) if operatore_norm else (area, "__non_assegnato__")
        catene.setdefault(chiave_catena, []).append((id_, fase, area, ore, operatore_norm, macro_fase, stato))
    if mappa_assenze is None:
        mappa_assenze = get_mappa_assenze_approvate()
    cache_festivita = {}
    righe = []
    for fasi_catena in catene.values():
        fasi_catena.sort(key=lambda r: (ordine_macro_fase.get(r[5], len(MACRO_FASI_DISPONIBILI)), r[0]))
        # Il reparto parte dalla sua data di inizio, se l'ha impostata; altrimenti
        # da quella della commessa. Senza nessuna delle due la catena non si calcola.
        cursore = inizi_reparto.get(_chiave_reparto(fasi_catena[0][2])) or data_inizio_lavori
        if cursore is None:
            continue
        for id_, fase, area_fase, ore, operatore_norm, macro_fase, stato in fasi_catena:
            inizio_eff, fine_eff = _avanza_fase_teorica(cursore, ore, operatore_norm, mappa_assenze, cache_festivita)
            righe.append({
                "Fase": fase, "Macro-fase": macro_fase or "Altro", "Area": area_fase,
                "Operatore": operatore_norm or "Non assegnato", "Stato": stato,
                "Inizio": inizio_eff, "Fine": fine_eff, "Ore stimate": ore,
            })
            cursore = fine_eff + datetime.timedelta(days=1)
    df = pd.DataFrame(righe, columns=colonne)
    if df.empty:
        return df, "Questa commessa non ha ancora fasi."
    return df.sort_values(["Inizio", "Macro-fase", "Fase"]).reset_index(drop=True), ""

def reparti_senza_data_inizio(commessa):
    """Reparti con fasi su questa commessa che NON compaiono nel Gantt teorico perché
    non hanno una data di inizio propria e la commessa non ne ha una."""
    if get_data_inizio_lavori_commessa(commessa):
        return []
    inizi = get_date_inizio_reparti(commessa)
    return sorted({row[2] for row in get_fasi_commessa(commessa) if _chiave_reparto(row[2]) not in inizi})

def confronta_scadenze_reparti(gantt_teorico, scadenze_reparti):
    """Per ogni scadenza di reparto (vedi get_scadenze_macro_fase_reparti) confronta la
    data prevista con la fine teorica delle fasi di quel reparto e macro-fase:
    [Reparto, Macro-fase, Scadenza, Fine teorica, Esito]. Esito 'In linea' se la fine
    teorica non supera la scadenza, altrimenti 'In ritardo di N giorni'; 'n.d.' se il
    Gantt teorico non ha fasi per quella combinazione."""
    colonne = ["Reparto", "Macro-fase", "Scadenza", "Fine teorica", "Esito"]
    righe = []
    for (area_norm, macro_fase), scadenza in sorted(scadenze_reparti.items()):
        try:
            scad = datetime.date.fromisoformat(str(scadenza)[:10])
        except ValueError:
            continue
        nome_area, fine_teorica = area_norm, None
        if gantt_teorico is not None and not gantt_teorico.empty:
            sel = gantt_teorico[(gantt_teorico["Area"].map(_chiave_reparto) == area_norm)
                                & (gantt_teorico["Macro-fase"] == macro_fase)]
            if not sel.empty:
                nome_area = sel.iloc[0]["Area"]
                fine_teorica = max(sel["Fine"])
        if fine_teorica is None:
            esito = "n.d."
        elif fine_teorica <= scad:
            esito = "In linea"
        else:
            esito = f"In ritardo di {(fine_teorica - scad).days} giorni"
        righe.append({"Reparto": nome_area, "Macro-fase": macro_fase, "Scadenza": scad,
                      "Fine teorica": fine_teorica if fine_teorica is not None else "-", "Esito": esito})
    return pd.DataFrame(righe, columns=colonne)

def compute_gantt_effettivo_commessa(commessa, df, df_normalizzato=None, fasi=None):
    """Gantt effettivo di una commessa: per ogni fase su cui è stata registrata almeno
    una timbratura 'Inizio fase', la finestra dal primo giorno lavorato all'ultimo
    (preso direttamente dalle timbrature reali: qui le ore lavorate in un giorno
    possono anche superare le 8, a differenza del Gantt teorico). Una fase il cui stato
    non è 'Completata' viene mostrata come ancora in corso, con la finestra estesa fino
    a oggi. Le fasi non ancora iniziate non compaiono.
    df_normalizzato e fasi (uso interno dei Gantt d'insieme) sono le timbrature già
    normalizzate con normalize_datetime e le fasi già caricate: evitano di rielaborare
    tutto lo storico e di rifare le query per ogni commessa."""
    colonne = ["Fase", "Macro-fase", "Area", "Operatore", "Stato", "Inizio", "Fine", "In corso", "Ore stimate"]
    if not commessa:
        return pd.DataFrame(columns=colonne)
    if fasi is None:
        fasi = get_fasi_commessa(commessa)
    if not fasi:
        return pd.DataFrame(columns=colonne)
    info_fasi = {fase: (area, ore, (operatore or "").strip(), macro_fase or "Altro", stato)
                 for _id, fase, area, ore, operatore, macro_fase, stato in fasi}
    if df_normalizzato is not None:
        dfn = df_normalizzato
        if dfn.empty:
            return pd.DataFrame(columns=colonne)
    else:
        if df is None or df.empty:
            return pd.DataFrame(columns=colonne)
        dfn = normalize_datetime(df)
    dfn = dfn[(dfn["Commessa"] == commessa) & (dfn["Azione"].isin(["Inizio fase", "Fine fase"]))]
    dfn_inizio = dfn[dfn["Azione"] == "Inizio fase"]
    dfn_fine = dfn[dfn["Azione"] == "Fine fase"]
    if dfn_inizio.empty:
        return pd.DataFrame(columns=colonne)
    righe = []
    for fase, gruppo in dfn_inizio.groupby("Fase"):
        if fase not in info_fasi:
            continue
        area, ore, operatore, macro_fase, stato = info_fasi[fase]
        inizi = gruppo["Timestamp"].dropna()
        if inizi.empty:
            continue
        data_inizio = inizi.min().date()
        fini = dfn_fine[dfn_fine["Fase"] == fase]["Timestamp"].dropna()
        data_fine_reale = fini.max().date() if not fini.empty else None
        in_corso = stato != "Completata"
        if in_corso:
            data_fine_visualizzata = max(data_fine_reale, datetime.date.today()) if data_fine_reale else datetime.date.today()
        else:
            data_fine_visualizzata = data_fine_reale or data_inizio
        righe.append({
            "Fase": fase, "Macro-fase": macro_fase, "Area": area, "Operatore": operatore or "Non assegnato",
            "Stato": stato, "Inizio": data_inizio, "Fine": data_fine_visualizzata, "In corso": in_corso, "Ore stimate": ore,
        })
    dfr = pd.DataFrame(righe, columns=colonne)
    if dfr.empty:
        return dfr
    return dfr.sort_values(["Inizio", "Macro-fase", "Fase"]).reset_index(drop=True)

def compute_gantt_teorico_tutte_commesse():
    """Vista d'insieme del Gantt teorico: una riga per COMMESSA (non per singola
    fase come compute_gantt_teorico_commessa), con l'intervallo Inizio-Fine
    complessivo ottenuto dal Gantt teorico di ciascuna - richiesta di Marco:
    prima si poteva vedere il Gantt teorico solo di una commessa alla volta,
    non tutte insieme. Le commesse senza data di inizio lavori o senza fasi
    (per cui compute_gantt_teorico_commessa non calcola nulla) non compaiono
    qui: restano comunque consultabili singolarmente, con il relativo
    messaggio esplicativo."""
    dettaglio = get_commesse_dettaglio()
    mappa_stato = dict(zip(dettaglio["Nome"], dettaglio["Stato"])) if not dettaglio.empty else {}
    mappa_cliente = dict(zip(dettaglio["Nome"], dettaglio["Cliente"])) if not dettaglio.empty else {}
    righe = []
    dati_precaricati = _carica_dati_pianificazione_tutte_le_commesse()
    mappa_assenze = get_mappa_assenze_approvate()
    for commessa in get_commesse_names():
        gantt, _ = compute_gantt_teorico_commessa(commessa, dati_precaricati, mappa_assenze)
        if gantt.empty:
            continue
        righe.append({
            "Commessa": commessa, "Cliente": (mappa_cliente.get(commessa) or "").strip(),
            "Stato": mappa_stato.get(commessa) or "-",
            # "Numero fasi" e non "N. fasi": il punto nel nome di un campo viene letto
            # da Vega-Lite come campo annidato, e nel suggerimento sul grafico il valore
            # compariva come NaN.
            "Inizio": gantt["Inizio"].min(), "Fine": gantt["Fine"].max(), "Numero fasi": len(gantt),
        })
    colonne = ["Commessa", "Cliente", "Stato", "Inizio", "Fine", "Numero fasi"]
    if not righe:
        return pd.DataFrame(columns=colonne)
    return pd.DataFrame(righe, columns=colonne).sort_values("Inizio").reset_index(drop=True)

def compute_gantt_effettivo_tutte_commesse(df):
    """Vista d'insieme del Gantt effettivo: una riga per COMMESSA (non per
    singola fase come compute_gantt_effettivo_commessa), con l'intervallo
    Inizio-Fine complessivo ottenuto dalle timbrature reali di ciascuna.
    'In corso' è True se almeno una delle sue fasi lavorate risulta ancora in
    corso. Le commesse senza alcuna fase ancora iniziata non compaiono qui."""
    dettaglio = get_commesse_dettaglio()
    mappa_stato = dict(zip(dettaglio["Nome"], dettaglio["Stato"])) if not dettaglio.empty else {}
    mappa_cliente = dict(zip(dettaglio["Nome"], dettaglio["Cliente"])) if not dettaglio.empty else {}
    righe = []
    # Normalizzazione delle timbrature fatta UNA volta sola (prima veniva rifatta su
    # tutto lo storico per ogni commessa) e fasi caricate in blocco.
    _, _, tutte_fasi = _carica_dati_pianificazione_tutte_le_commesse()
    per_commessa = {}
    if df is not None and not df.empty:
        dfn_tutto = normalize_datetime(df)
        dfn_tutto = dfn_tutto[dfn_tutto["Azione"].isin(["Inizio fase", "Fine fase"])]
        per_commessa = {nome: g for nome, g in dfn_tutto.groupby("Commessa")}
    for commessa in get_commesse_names():
        if commessa not in per_commessa:
            continue
        gantt = compute_gantt_effettivo_commessa(commessa, df, df_normalizzato=per_commessa[commessa],
                                                 fasi=tutte_fasi.get(commessa, []))
        if gantt.empty:
            continue
        righe.append({
            "Commessa": commessa, "Cliente": (mappa_cliente.get(commessa) or "").strip(),
            "Stato": mappa_stato.get(commessa) or "-",
            "Inizio": gantt["Inizio"].min(), "Fine": gantt["Fine"].max(),
            "In corso": bool(gantt["In corso"].any()), "Fasi lavorate": len(gantt),
        })
    colonne = ["Commessa", "Cliente", "Stato", "Inizio", "Fine", "In corso", "Fasi lavorate"]
    if not righe:
        return pd.DataFrame(columns=colonne)
    return pd.DataFrame(righe, columns=colonne).sort_values("Inizio").reset_index(drop=True)

def render_gestione_fasi_commessa(scope_area=None, allow_create_commessa=False, attore=""):
    """UI di gestione fasi/ore-stimate per commessa. Se scope_area è impostata
    (caso responsabile), l'area è fissa e non modificabile: il responsabile può
    gestire fasi solo per il proprio reparto. Se allow_create_commessa è True
    (caso admin), consente anche di creare/eliminare commesse e di scegliere
    qualsiasi area."""
    if allow_create_commessa:
        avviso_impianto = st.session_state.pop("_avviso_impianto", None)
        if avviso_impianto:
            (st.success if avviso_impianto[1] else st.warning)(avviso_impianto[0])
        st.subheader("🏗️ Crea nuova commessa")
        nuovo_nome = st.text_input("Nome commessa", key="nuova_commessa_nome")
        nuovo_cliente = st.text_input("Cliente", key="nuova_commessa_cliente")

        tipologie_esistenti_cc = get_tipologie_standard()
        modalita_tipologia_cc = st.radio(
            "Tipologia impianto", ["Esistente (standard)", "Nuova / su misura"],
            horizontal=True, key="nuova_commessa_tipologia_mode"
        ) if tipologie_esistenti_cc else "Nuova / su misura"
        if modalita_tipologia_cc == "Esistente (standard)" and tipologie_esistenti_cc:
            nuova_tipologia = st.selectbox("Seleziona tipologia", options=tipologie_esistenti_cc, key="nuova_commessa_tipologia_select")
        else:
            nuova_tipologia = st.text_input("Nome tipologia impianto", key="nuova_commessa_tipologia_new").strip()

        col_anno, col_paese = st.columns(2)
        with col_anno:
            nuovo_anno = st.number_input("Anno di produzione", min_value=2000, max_value=datetime.date.today().year + 5, value=datetime.date.today().year, step=1, key="nuova_commessa_anno")
        with col_paese:
            nuovo_paese = st.text_input("Paese di installazione", key="nuova_commessa_paese")

        nuovo_nome_impianto = st.text_input("Nome dell'impianto (opzionale)", key="nuova_commessa_nome_impianto",
                                            placeholder="es. Linea surgelazione stabilimento 2")
        nuovo_indirizzo_impianto = st.text_input("Indirizzo dello stabilimento (opzionale: via, città, Stato)", key="nuova_commessa_indirizzo_impianto",
                                                 help="Serve per la mappa degli impianti e per compilare in automatico indirizzo e distanza quando si programma una trasferta.")
        nuova_priorita = st.selectbox("Priorità", options=PRIORITA_COMMESSA_DISPONIBILI,
                                       index=PRIORITA_COMMESSA_DISPONIBILI.index("Media"), key="nuova_commessa_priorita")
        nuova_descrizione = st.text_area("Descrizione (opzionale)", key="nuova_commessa_descrizione")

        ha_template_cc = bool(nuova_tipologia) and nuova_tipologia in tipologie_esistenti_cc
        applica_template_cc = st.checkbox(
            f"Applica alla creazione il template fasi standard di '{nuova_tipologia}'" if ha_template_cc else "Applica template fasi standard (nessun template trovato per questa tipologia)",
            value=ha_template_cc, disabled=not ha_template_cc, key="nuova_commessa_applica_template"
        )

        if st.button("Crea commessa", key="btn_crea_commessa"):
            ok, errore = crea_commessa(
                nuovo_nome, nuova_descrizione, attore,
                cliente=nuovo_cliente, tipologia_impianto=nuova_tipologia, anno_produzione=nuovo_anno, paese=nuovo_paese,
                priorita=nuova_priorita, indirizzo_impianto=nuovo_indirizzo_impianto, nome_impianto=nuovo_nome_impianto
            )
            if ok:
                nome_creata = nuovo_nome.strip()
                notifica(f"Commessa '{nome_creata}' creata.")
                if (nuovo_indirizzo_impianto or "").strip():
                    # Localizzazione "al meglio": se il servizio delle mappe non risponde la commessa resta creata
                    # e l'impianto si localizza poi dalla pagina Mappa impianti.
                    esito_ok, esito_msg = aggiorna_impianto_commessa(nome_creata, nuovo_indirizzo_impianto, nuovo_nome_impianto)
                    # la pagina si ricarica subito dopo: l'esito si mostra al giro successivo
                    st.session_state["_avviso_impianto"] = (f"Commessa '{nome_creata}': {esito_msg}", esito_ok and "non è stato localizzato" not in esito_msg and "non calcolata" not in esito_msg and "APPROSSIMATA" not in esito_msg)
                if applica_template_cc and ha_template_cc:
                    n_copiate = applica_template_a_commessa(nuova_tipologia, nome_creata, attore)
                    if n_copiate:
                        notifica(f"Applicate {n_copiate} fasi dal template '{nuova_tipologia}'.")
                    else:
                        notifica("Nessuna fase copiata dal template (era vuoto).", "info")
                st.rerun()
            else:
                st.error(errore)
        st.markdown("---")

        st.subheader("📋 Elenco commesse")
        commesse_dettaglio = get_commesse_dettaglio()
        if commesse_dettaglio.empty:
            st.info("Nessuna commessa ancora creata.")
        else:
            st.dataframe(evidenzia_stato_e_priorita_commesse(commesse_dettaglio), use_container_width=True)
            st.caption("Lo Stato non si imposta più a mano: si calcola in automatico dagli stati delle fasi (Completata solo quando tutte le fasi sono Completate, In pausa se almeno una fase è in pausa, ecc. - vedi più sotto).")

            st.markdown("**Aggiorna priorità**")
            commessa_priorita_sel = st.selectbox("Commessa", options=get_commesse_names(), key="commessa_priorita_select")
            riga_commessa_sel = commesse_dettaglio[commesse_dettaglio["Nome"] == commessa_priorita_sel].iloc[0]
            nuova_priorita_commessa = st.selectbox("Priorità", options=PRIORITA_COMMESSA_DISPONIBILI,
                                                    index=PRIORITA_COMMESSA_DISPONIBILI.index(riga_commessa_sel["Priorità"]) if riga_commessa_sel["Priorità"] in PRIORITA_COMMESSA_DISPONIBILI else 1,
                                                    key=f"commessa_priorita_{commessa_priorita_sel}")
            if st.button("💾 Salva priorità", key=f"btn_priorita_commessa_{commessa_priorita_sel}"):
                ok, errore = aggiorna_priorita_commessa(commessa_priorita_sel, nuova_priorita_commessa)
                if ok:
                    notifica_e_ricarica(f"Priorità di '{commessa_priorita_sel}' aggiornata a {nuova_priorita_commessa}.")
                else:
                    st.error(errore)
        st.markdown("---")

        render_mappatura_macro_fasi_reparti()
        st.markdown("---")

    commesse = get_commesse_names()
    st.subheader("🧩 Fasi per commessa")
    if not commesse:
        st.info("Nessuna commessa ancora creata." if not allow_create_commessa else "Crea prima una commessa qui sopra.")
        return

    commessa_sel = selettore_commessa_filtrato("fase_commessa", key_commessa="fase_commessa_select")
    if not commessa_sel:
        return
    mostra_info_commessa(commessa_sel)

    mappa_macro_reparto = get_mappa_macro_fase_reparto()
    if allow_create_commessa:
        macro_fasi_disponibili_qui = MACRO_FASI_DISPONIBILI
    else:
        # Il responsabile può gestire solo le macro-fasi mappate sul proprio reparto:
        # se ne mappasse una diversa vedrebbe/creerebbe fasi fuori dalla propria area.
        macro_fasi_disponibili_qui = [mf for mf, reparto in mappa_macro_reparto.items() if _stesso_reparto(reparto, scope_area)]
        if not macro_fasi_disponibili_qui:
            st.info(f"Nessuna macro-fase è ancora collegata al reparto '{scope_area}': chiedi all'admin di configurarla in 'Mappatura macro-fasi/reparti'.")
            return
        st.caption(f"Stai gestendo le fasi del reparto **{scope_area}** per questa commessa.")

    macro_fase_sel = st.selectbox("Macro-fase", options=macro_fasi_disponibili_qui, key=f"fase_commessa_macro_select_{commessa_sel}")
    area_sel = mappa_macro_reparto.get(macro_fase_sel, "")
    if allow_create_commessa:
        if area_sel:
            st.caption(f"Reparto collegato a questa macro-fase: **{area_sel}**.")
        else:
            st.warning(f"La macro-fase '{macro_fase_sel}' non è ancora collegata a nessun reparto: configurala qui sopra in 'Mappatura macro-fasi/reparti' prima di aggiungere sottofasi.")

    fasi_esistenti = [row for row in get_fasi_commessa(commessa_sel, area=area_sel) if row[5] == macro_fase_sel] if area_sel else []
    if fasi_esistenti:
        fasi_esistenti_df = pd.DataFrame(fasi_esistenti, columns=["ID", "Fase", "Area", "Ore stimate", "Operatore assegnato", "Macro-fase", "Stato"])
        fasi_esistenti_df["Operatore assegnato"] = fasi_esistenti_df["Operatore assegnato"].replace("", "(nessuno: visibile a tutto il reparto)")
        st.dataframe(fasi_esistenti_df[["ID", "Fase", "Stato", "Ore stimate", "Operatore assegnato"]], use_container_width=True)
    elif area_sel:
        st.info("Nessuna sottofase configurata per questa macro-fase su questa commessa.")

    operatori_area_sel = get_users_in_area(area_sel) if area_sel else []
    opzioni_operatore_fase = ["(nessuno: visibile a tutto il reparto)"] + operatori_area_sel

    col_add, col_edit = st.columns(2)
    with col_add:
        st.markdown("**Aggiungi sottofase**")
        nuova_fase = st.text_input("Nome sottofase", key=f"nuova_fase_{commessa_sel}_{macro_fase_sel}",
                                    disabled=not area_sel)
        nuove_ore = st.number_input("Ore stimate", min_value=0.0, step=0.5, key=f"nuove_ore_{commessa_sel}_{macro_fase_sel}",
                                     disabled=not area_sel)
        nuovo_operatore_fase = st.selectbox("Operatore assegnato (opzionale)", options=opzioni_operatore_fase,
                                             key=f"nuovo_operatore_{commessa_sel}_{macro_fase_sel}", disabled=not area_sel)
        if st.button("➕ Aggiungi sottofase", key=f"btn_add_fase_{commessa_sel}_{macro_fase_sel}", disabled=not area_sel):
            operatore_da_salvare = "" if nuovo_operatore_fase == "(nessuno: visibile a tutto il reparto)" else nuovo_operatore_fase
            ok, errore = aggiungi_fase_commessa(commessa_sel, macro_fase_sel, nuova_fase, nuove_ore, attore, operatore_assegnato=operatore_da_salvare)
            if ok:
                notifica_e_ricarica(f"Sottofase '{nuova_fase.strip()}' aggiunta.")
            else:
                st.error(errore)

    with col_edit:
        if fasi_esistenti:
            st.markdown("**Modifica / elimina sottofase**")
            opzioni_fase = {f"{row[1]} ({row[3]:g}h) - {row[6]}": row[0] for row in fasi_esistenti}
            fase_scelta_label = st.selectbox("Sottofase", options=list(opzioni_fase.keys()), key=f"fase_modifica_{commessa_sel}_{macro_fase_sel}")
            fase_id_scelta = opzioni_fase[fase_scelta_label]
            operatore_attuale_fase = next((row[4] for row in fasi_esistenti if row[0] == fase_id_scelta), "")
            nuove_ore_modifica = st.number_input("Nuove ore stimate", min_value=0.0, step=0.5, key=f"ore_modifica_{fase_id_scelta}")
            operatore_modifica_fase = st.selectbox(
                "Operatore assegnato", options=opzioni_operatore_fase,
                index=opzioni_operatore_fase.index(operatore_attuale_fase) if operatore_attuale_fase in opzioni_operatore_fase else 0,
                key=f"operatore_modifica_{fase_id_scelta}")
            col_mod1, col_mod2, col_mod3 = st.columns(3)
            with col_mod1:
                if st.button("💾 Aggiorna ore", key=f"btn_update_fase_{fase_id_scelta}"):
                    ok, errore = aggiorna_ore_stimate_fase(fase_id_scelta, nuove_ore_modifica)
                    if ok:
                        notifica_e_ricarica("Ore stimate aggiornate.")
                    else:
                        st.error(errore)
            with col_mod2:
                if st.button("👤 Aggiorna operatore", key=f"btn_update_operatore_fase_{fase_id_scelta}"):
                    operatore_da_salvare_mod = "" if operatore_modifica_fase == "(nessuno: visibile a tutto il reparto)" else operatore_modifica_fase
                    aggiorna_operatore_fase(fase_id_scelta, operatore_da_salvare_mod)
                    notifica_e_ricarica("Operatore assegnato aggiornato.")
            with col_mod3:
                if st.button("🗑️ Elimina sottofase", key=f"btn_delete_fase_{fase_id_scelta}"):
                    elimina_fase_commessa(fase_id_scelta)
                    notifica_e_ricarica("Sottofase eliminata.")
            st.caption("Lo stato della sottofase (Da iniziare/In corso/In pausa/Completata) lo imposta l'operatore stesso da 'Le mie Commesse', non l'admin da qui.")

    if allow_create_commessa:
        st.markdown("---")
        st.subheader("🗑️ Elimina commessa")
        st.caption("Elimina la commessa e tutte le fasi configurate per ogni area al suo interno.")
        commessa_da_eliminare = st.selectbox("Commessa da eliminare", options=commesse, key="commessa_delete_select")
        if st.button("Elimina definitivamente la commessa"):
            elimina_commessa(commessa_da_eliminare)
            notifica_e_ricarica(f"Commessa '{commessa_da_eliminare}' eliminata.")

def render_mappatura_macro_fasi_reparti():
    """UI admin per collegare ogni macro-fase (Progettazione Meccanica, ...) a un
    reparto preciso: finché una macro-fase non è collegata, non si possono creare
    sottofasi al suo interno (vedi aggiungi_fase_commessa). Salva subito a ogni
    cambio, senza un pulsante di conferma separato."""
    st.markdown("**🗺️ Mappatura macro-fasi / reparti**")
    st.caption("Ogni macro-fase del processo produttivo corrisponde a un reparto preciso: è quel reparto a stabilire chi può lavorare (timbrare, cambiare lo stato) sulle sue sottofasi. Configurala una volta sola (o quando cambiano i reparti in azienda).")
    aree_disponibili = [a for a in get_area_names() if a != "Tutte le aree"]
    if not aree_disponibili:
        st.info("Nessun reparto disponibile: crea prima un utente con un'area in 'Gestione Utenti DB'.")
        return
    mappa_attuale = get_mappa_macro_fase_reparto()
    opzioni_reparto = ["(non ancora collegata)"] + aree_disponibili
    for macro_fase in MACRO_FASI_DISPONIBILI:
        reparto_attuale = mappa_attuale.get(macro_fase, "")
        col_nome, col_scelta = st.columns([2, 2])
        with col_nome:
            st.write(macro_fase)
        with col_scelta:
            scelta = st.selectbox(
                f"Reparto per {macro_fase}", options=opzioni_reparto,
                index=opzioni_reparto.index(reparto_attuale) if reparto_attuale in opzioni_reparto else 0,
                key=f"macro_fase_reparto_{macro_fase}",
            )
        nuovo_reparto = "" if scelta == "(non ancora collegata)" else scelta
        if nuovo_reparto != reparto_attuale:
            ok, errore = imposta_reparto_macro_fase(macro_fase, nuovo_reparto)
            if ok:
                st.rerun()
            else:
                st.error(errore)

# --- FUNZIONI DATABASE TIMBRATURE/RICHIESTE ---

@st.cache_data(ttl=30)
def carica_dati_db():
    """Carica tutte le timbrature. È la lettura dal database più pesante e più
    frequente di tutta l'app (viene fatta ad ogni pagina, per ogni utente): con un
    database locale non aveva costi, ma con un database remoto come Turso rifarla ad
    ogni singolo clic (anche solo per cambiare una tendina) è molto lento. La cache la
    tiene in memoria per 30 secondi invece di rileggerla ogni volta; le funzioni che
    scrivono nuove timbrature (registra_orario, approva_rettifica) chiamano
    carica_dati_db.clear() subito dopo, cosi' chi ha appena timbrato vede subito il
    proprio aggiornamento invece di aspettare la scadenza della cache."""
    with db_connect() as conn:
        df = pd.read_sql("SELECT Data, Dipendente, Ora, Azione, Luogo, Dettaglio_Trasferta, Commessa, Fase, Dettaglio_Fase, Ruolo FROM timbrature", conn)
    if df.empty:
        return pd.DataFrame(columns=EXPECTED_COLS)
    df = df.rename(columns={"Dettaglio_Trasferta": "Dettaglio Trasferta", "Dettaglio_Fase": "Dettaglio Fase"})
    return df

def carica_timbrature_utente_giorno(nome_dipendente, giorno):
    """Timbrature di un solo dipendente in un solo giorno, con le stesse colonne di
    carica_dati_db(): è tutto ciò che serve alla tabella "Le tue timbrature di oggi",
    che prima si ricavava dall'intero storico di tutti i dipendenti."""
    with db_connect() as conn:
        df = pd.read_sql("SELECT Data, Dipendente, Ora, Azione, Luogo, Dettaglio_Trasferta, Commessa, Fase, Dettaglio_Fase, Ruolo FROM timbrature WHERE Dipendente = ? AND Data = ? ORDER BY id",
                         conn, params=(nome_dipendente, giorno.isoformat()))
    if df.empty:
        return pd.DataFrame(columns=EXPECTED_COLS)
    return df.rename(columns={"Dettaglio_Trasferta": "Dettaglio Trasferta", "Dettaglio_Fase": "Dettaglio Fase"})

def registra_orario(nome_dipendente, tipo_azione, luogo_lavoro, dettaglio, commessa="", fase="", dettaglio_fase="", ruolo=""):
    # Validazione timbratura
    valida, messaggio, stato = validate_timbratura(nome_dipendente, tipo_azione)

    if not valida:
        st.error(messaggio)
        return False

    # Se si registra un'Uscita mentre è ancora aperta una fase (l'ultima azione
    # valida è "Inizio fase" senza il relativo "Fine fase"), chiudila automaticamente
    # all'orario dell'uscita: altrimenti la fase resterebbe aperta indefinitamente e
    # le sue ore non verrebbero mai conteggiate nelle statistiche di produttività.
    fase_da_chiudere = get_fase_aperta(nome_dipendente) if tipo_azione == "Uscita" else None

    # Orario con fuso corretto
    ora_attuale = get_current_datetime()
    data_str = ora_attuale.strftime("%Y-%m-%d")
    ora_str = ora_attuale.strftime("%H:%M:%S")

    if luogo_lavoro != "Trasferta":
        dettaglio = "-"
    if tipo_azione not in ["Inizio fase", "Fine fase"]:
        commessa = ""; fase = ""; dettaglio_fase = ""

    # Posizione GPS (solo Ingresso/Uscita e solo se la verifica è attiva): non blocca mai la timbratura.
    posizione = prepara_posizione_timbratura(nome_dipendente, tipo_azione, luogo_lavoro, data_str, posizione_in_corso())
    with db_connect() as conn:
        c = conn.cursor()
        if fase_da_chiudere:
            commessa_chiusura, fase_chiusura = fase_da_chiudere
            c.execute('''INSERT INTO timbrature (Data, Dipendente, Ora, Azione, Luogo, Dettaglio_Trasferta, Commessa, Fase, Dettaglio_Fase, Ruolo, Stato)
                         VALUES (?,?,?,?,?,?,?,?,?,?,?)''',
                      (data_str, nome_dipendente, ora_str, "Fine fase", luogo_lavoro, dettaglio, commessa_chiusura, fase_chiusura, "", ruolo, "Valida"))
        c.execute('''INSERT INTO timbrature (Data, Dipendente, Ora, Azione, Luogo, Dettaglio_Trasferta, Commessa, Fase, Dettaglio_Fase, Ruolo, Stato)
                     VALUES (?,?,?,?,?,?,?,?,?,?,?)''',
                  (data_str, nome_dipendente, ora_str, tipo_azione, luogo_lavoro, dettaglio, commessa, fase, dettaglio_fase, ruolo, stato))
        id_timbratura = c.lastrowid
        if posizione:
            try:
                c.execute('''INSERT INTO posizioni_timbrature (timbratura_id, dipendente, data, ora, azione, luogo, lat, lon, accuratezza_m, riferimento, raggio_m, distanza_m, esito)
                             VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                          (id_timbratura, nome_dipendente, data_str, ora_str, tipo_azione, luogo_lavoro, posizione["lat"], posizione["lon"], posizione["acc"],
                           posizione["riferimento"], posizione["raggio"], posizione["distanza"], posizione["esito"]))
            except Exception:
                posizione = None
        conn.commit()
    if tipo_azione in AZIONI_CON_POSIZIONE:
        st.session_state.pop("_posizione_gps", None)
        st.session_state["_geo_n"] = st.session_state.get("_geo_n", 0) + 1    # il prossimo rilevamento riparte da zero
    if posizione and posizione["esito"] == "Fuori zona":
        crea_notifiche_app(get_destinatari_responsabili_area(get_area_utente(nome_dipendente), escludi_nome=nome_dipendente),
                           f"📍 {nome_dipendente}: {tipo_azione.lower()} fuori zona",
                           f"{posizione['distanza']:.0f} m da: {posizione['riferimento']} (raggio {posizione['raggio']:.0f} m)", "Posizione timbrature", "geo")
    if posizione and posizione["esito"] != "Dentro":
        notifica({"Fuori zona": "📍 La posizione risulta lontana dal luogo di lavoro: la timbratura è registrata e viene segnalata al responsabile.",
                  "Incerta": "📍 Posizione poco precisa: la timbratura è registrata.",
                  "Senza posizione": "📍 Timbratura registrata senza posizione (la prossima volta premi «Rileva posizione»)."}[posizione["esito"]], "warning")
    carica_dati_db.clear()  # la nuova timbratura deve essere visibile subito, non solo dopo la cache
    _svuota_stato_timbratura()

    if fase_da_chiudere:
        notifica(f"🧩 La fase '{fase_da_chiudere[1]}' su '{fase_da_chiudere[0]}' era ancora aperta: chiusa automaticamente con l'uscita.", "info")
    if tipo_azione in ["Inizio fase", "Fine fase"]:
        notifica(f"🧩 {tipo_azione} registrato per {nome_dipendente} - Fase: {fase or '-'} - Commessa: {commessa or '-'} - alle {ora_str}!")
    elif tipo_azione in ["Inizio Pausa", "Fine Pausa"]:
        notifica(f"☕ {tipo_azione} registrato per {nome_dipendente} - alle {ora_str}!")
    else:
        notifica(f"📌 {tipo_azione} registrato per {nome_dipendente} ({luogo_lavoro}) - Commessa: {commessa} - alle {ora_str}!")
    st.rerun()
    return True

def carica_richieste():
    with db_connect() as conn:
        df = pd.read_sql("SELECT * FROM richieste", conn)
    return df if not df.empty else pd.DataFrame(columns=REQUESTS_COLS)

def _descrizione_richiesta(tipo, data_inizio, data_fine, ore_permesso):
    """Riga di testo con il periodo richiesto, per le email."""
    inizio, fine = str(data_inizio), str(data_fine)
    if str(tipo).lower().startswith("permess"):
        ore = f" ({ore_permesso} ore)" if str(ore_permesso or "").strip() else ""
        return f"il {inizio}{ore}" if inizio == fine else f"dal {inizio} al {fine}{ore}"
    return f"il {inizio}" if inizio == fine else f"dal {inizio} al {fine}"

def salva_richiesta(dipendente, tipo, data_inizio, data_fine, ore_permesso, motivo, ruolo_richiedente="user"):
    """Salva una richiesta di ferie/permesso. Le richieste le approva Risorse Umane (chi fa
    parte dell'area Amministrazione; l'amministratore può sempre farlo). Partono due email:
    una a Risorse Umane con la richiesta da approvare e una al richiedente come conferma di
    ricezione; l'esito arriverà poi a lui con aggiorna_stato_richiesta."""
    request_id = str(int(datetime.datetime.now().timestamp() * 1000))
    ore_str = str(ore_permesso) if ore_permesso else ""
    oggi_str = datetime.date.today().isoformat()

    with db_connect() as conn:
        c = conn.cursor()
        c.execute("""INSERT INTO richieste 
                     (ID, Dipendente, Tipo, Data_inizio, Data_fine, Ore_permesso, Motivo, Stato, Data_richiesta, Approvatore_Richiesto) 
                     VALUES (?,?,?,?,?,?,?,?,?,?)""",
                  (request_id, dipendente, tipo, data_inizio.isoformat(), data_fine.isoformat(),
                   ore_str, motivo, "In attesa", oggi_str, APPROVATORE_HR))
        conn.commit()

    periodo = _descrizione_richiesta(tipo, data_inizio.isoformat(), data_fine.isoformat(), ore_str)
    # 1) email a Risorse Umane: richiesta da approvare
    corpo_hr = f"""Ciao,

{dipendente} ha chiesto {tipo.lower()} {periodo}.

Dettagli:
- Dipendente: {dipendente}
- Tipo: {tipo}
- Data inizio: {data_inizio.isoformat()}
- Data fine: {data_fine.isoformat()}
- Ore (se permesso): {ore_str or '-'}
- Motivo: {motivo or '-'}

Per approvarla o rifiutarla apri Timbra e vai su Risorse umane → Ferie e permessi da approvare.

Cordiali saluti,
Sistema Timbrature
"""
    invia_email_a(get_destinatari_risorse_umane(escludi_nome=dipendente), f"📋 Nuova richiesta di {tipo.lower()} da {dipendente}", corpo_hr,
                  in_app=(f"Nuova richiesta di {tipo.lower()} da {dipendente}", _descrizione_richiesta(tipo, data_inizio, data_fine, ore_permesso), "Richieste ferie/permessi", "richiesta"))
    # 2) email di conferma di ricezione al richiedente
    corpo_dip = f"""Ciao {dipendente},

abbiamo ricevuto la tua richiesta di {tipo.lower()} {periodo}.
È ora in attesa di approvazione da parte di Risorse Umane: riceverai un'altra email con l'esito.

Cordiali saluti,
Sistema Timbrature
"""
    invia_email_a([get_email_utente(dipendente)], f"📨 Richiesta di {tipo.lower()} ricevuta", corpo_dip)

    notifica("✅ Richiesta inviata correttamente. È in attesa di approvazione di Risorse Umane: la vedi nell'elenco qui sotto.")

def aggiorna_stato_richiesta(request_id, stato, deciso_da=""):
    """Approva o rifiuta una richiesta di ferie/permesso e avvisa il richiedente con una email."""
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("SELECT Dipendente, Tipo, Data_inizio, Data_fine, Ore_permesso FROM richieste WHERE ID = ?", (str(request_id),))
        row = c.fetchone()
        c.execute("UPDATE richieste SET Stato = ? WHERE ID = ?", (stato, str(request_id)))
        conn.commit()
    get_mappa_assenze_approvate.clear()

    if row:
        dipendente, tipo_richiesta, data_inizio, data_fine, ore_permesso = row
        emoji = "✅" if stato == "Approvato" else "❌"
        esito = "approvata" if stato == "Approvato" else "rifiutata"
        periodo = _descrizione_richiesta(tipo_richiesta, data_inizio, data_fine, ore_permesso)
        corpo = f"""Ciao {dipendente},

la tua richiesta di {str(tipo_richiesta).lower()} {periodo} è stata {esito}{f' da {deciso_da}' if deciso_da else ''}.

Dettagli:
- Tipo: {tipo_richiesta}
- Dal: {data_inizio}
- Al: {data_fine}
- Esito: {stato}

Cordiali saluti,
Risorse Umane - Sistema Timbrature
"""
        invia_email_a([get_email_utente(dipendente)], f"{emoji} {tipo_richiesta}: richiesta {esito}", corpo,
                      in_app=(f"{emoji} La tua richiesta di {str(tipo_richiesta).lower()} è stata {esito}", periodo, "Richiesta ferie/permessi", "esito"))

# --- FUNZIONI RETTIFICHE TIMBRATURE ---
# Le correzioni di timbratura le approva il responsabile del reparto del dipendente (se il
# richiedente è lui stesso il responsabile, o il reparto non ne ha uno, l'amministratore).

def get_area_utente(nome):
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("SELECT COALESCE(area,'') FROM utenti WHERE LOWER(TRIM(nome)) = LOWER(TRIM(?))", (nome,))
        riga = c.fetchone()
    return (riga[0] or "").strip() if riga else ""

AZIONI_FASE = ("Inizio fase", "Fine fase")

def render_selettore_fase_rettifica(azione, area, key_prefix):
    """Per una correzione di 'Inizio fase' / 'Fine fase' chiede anche su cosa si lavorava
    (commessa e fase, oppure attività di reparto, oppure Varie), perché la timbratura che
    verrà registrata li contenga. Restituisce (commessa, fase); ('', '') per le altre azioni
    o se non si è scelto nulla di valido."""
    if azione not in AZIONI_FASE:
        return "", ""
    st.markdown("**Su cosa lavoravi?**")
    tipo = st.radio("Tipo di attività", ["Commessa", "Attività di reparto", "Varie"], horizontal=True, key=f"{key_prefix}_rett_tipo")
    if tipo == "Varie":
        return ATTIVITA_VARIE, ATTIVITA_VARIE
    if tipo == "Attività di reparto":
        attivita = get_attivita_reparto(area)
        if not attivita:
            st.info("Il tuo reparto non ha attività fisse: scegli Commessa o Varie.")
            return "", ""
        return ATTIVITA_REPARTO, st.selectbox("Attività", attivita, key=f"{key_prefix}_rett_attivita")
    if not get_commesse_names():
        st.info("Nessuna commessa configurata.")
        return "", ""
    commessa = selettore_commessa_filtrato(f"{key_prefix}_rett", key_commessa=f"{key_prefix}_rett_commessa", etichetta="Commessa")
    if not commessa:
        return "", ""
    fasi = list(dict.fromkeys(get_fasi_per_commessa_e_area(commessa, area) + fasi_virtuali_per_reparto(area)))
    if not fasi:
        fasi = list(dict.fromkeys(f[1] for f in get_fasi_commessa(commessa)))
    if not fasi:
        st.info("Questa commessa non ha fasi configurate.")
        return "", ""
    return commessa, st.selectbox("Fase", fasi, key=f"{key_prefix}_rett_fase")

def salva_richiesta_rettifica(dipendente, azione, data_prevista, ora_prevista, motivo, commessa="", fase=""):
    """Salva una richiesta di correzione timbratura e avvisa per email il responsabile del
    reparto (che deve approvarla); al richiedente arriva una conferma di ricezione. Per le
    correzioni di fase servono anche commessa e fase (vedi render_selettore_fase_rettifica)."""
    if azione in AZIONI_FASE and not (commessa and fase):
        notifica("Per correggere un inizio o una fine fase indica la commessa e la fase.", "error")
        return False
    rettifica_id = str(int(datetime.datetime.now().timestamp() * 1000))
    oggi_str = datetime.date.today().isoformat()
    destinatari = get_destinatari_responsabili_area(get_area_utente(dipendente), escludi_nome=dipendente)
    approvatore = destinatari[0][0] if destinatari else "admin"
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("""INSERT INTO rettifiche 
                     (ID, Dipendente, Azione, Data_prevista, Ora_prevista, Motivo, Stato, Data_richiesta, Approvatore_Richiesto, Commessa, Fase)
                     VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                  (rettifica_id, dipendente, azione, data_prevista.isoformat(), ora_prevista, motivo, "In attesa", oggi_str, approvatore, commessa or "", fase or ""))
        conn.commit()

    corpo_resp = f"""Ciao,

{dipendente} ha chiesto una correzione di timbratura.

Dettagli:
- Dipendente: {dipendente}
- Azione da registrare: {azione}{f" ({commessa} → {fase})" if commessa else ""}
- Data: {data_prevista.isoformat()}
- Ora: {ora_prevista}
- Motivo: {motivo or '-'}

Per approvarla o rifiutarla apri Timbra → Il mio team → Presenze team → Correzioni da approvare.

Cordiali saluti,
Sistema Timbrature
"""
    invia_email_a(destinatari, f"📝 Richiesta di correzione timbratura da {dipendente}", corpo_resp,
                  in_app=(f"Correzione di timbratura da approvare: {dipendente}", f"{azione} del {data_prevista.isoformat()} alle {ora_prevista}", "Rettifiche timbrature", "richiesta"))
    corpo_dip = f"""Ciao {dipendente},

abbiamo ricevuto la tua richiesta di correzione: {azione}{f" ({commessa} → {fase})" if commessa else ""} del {data_prevista.isoformat()} alle {ora_prevista}.
È in attesa di approvazione del tuo responsabile: riceverai un'altra email con l'esito.

Cordiali saluti,
Sistema Timbrature
"""
    invia_email_a([get_email_utente(dipendente)], "📨 Richiesta di correzione timbratura ricevuta", corpo_dip)
    notifica("📝 Richiesta di correzione inviata. Resta in attesa di approvazione del tuo responsabile: la vedi nell'elenco qui sotto.")
    return True

def carica_rettifiche():
    """Carica tutte le richieste di rettifica."""
    with db_connect() as conn:
        df = pd.read_sql("SELECT * FROM rettifiche", conn)
    return df if not df.empty else pd.DataFrame(columns=["ID", "Dipendente", "Azione", "Data_prevista", "Ora_prevista", "Motivo", "Stato", "Data_richiesta", "Approvato_da", "Approvatore_Richiesto", "Commessa", "Fase"])

def rettifiche_da_approvare(rettifiche, user_info, dipendenti_area=None):
    """Correzioni in attesa che questo utente può approvare: l'amministratore le vede tutte;
    il responsabile quelle del proprio reparto o a lui indirizzate, mai le proprie."""
    if rettifiche.empty:
        return rettifiche
    in_attesa = rettifiche[rettifiche["Stato"] == "In attesa"]
    if user_info["role"] == "admin":
        return in_attesa
    mio_nome = user_info["name"]
    membri = set(dipendenti_area or [])
    indirizzate = in_attesa["Approvatore_Richiesto"].fillna("") == mio_nome if "Approvatore_Richiesto" in in_attesa.columns else False
    return in_attesa[((in_attesa["Dipendente"].isin(membri)) | indirizzate) & (in_attesa["Dipendente"] != mio_nome)]

def approva_rettifica(rettifica_id, admin_username):
    """Approva una rettifica, registra la timbratura e avvisa il dipendente per email."""
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("SELECT Dipendente, Azione, Data_prevista, Ora_prevista, COALESCE(Commessa,''), COALESCE(Fase,''), Stato FROM rettifiche WHERE ID = ?", (rettifica_id,))
        row = c.fetchone()
        if not row:
            notifica("Rettifica non trovata.", "error")
            return False
        
        dipendente, azione, data_prevista, ora_prevista, commessa_rett, fase_rett, stato_attuale = row
        if stato_attuale != "In attesa":
            notifica("Questa correzione è già stata decisa.", "warning")
            return False
        if (admin_username or "").strip().casefold() == (dipendente or "").strip().casefold():
            notifica("Non puoi approvare una tua correzione: la deve approvare un'altra persona.", "error")
            return False
        
        # Registra la timbratura (con commessa e fase per le correzioni di fase)
        c.execute("""INSERT INTO timbrature 
                     (Data, Dipendente, Ora, Azione, Luogo, Dettaglio_Trasferta, Commessa, Fase, Dettaglio_Fase, Ruolo, Stato)
                     VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                  (data_prevista, dipendente, ora_prevista, azione, "Rettifica", "-", commessa_rett, fase_rett, "", "", "Rettificata"))
        
        # Aggiorna lo stato della rettifica
        c.execute("UPDATE rettifiche SET Stato = ?, Approvato_da = ? WHERE ID = ?",
                  ("Approvato", admin_username, rettifica_id))
        conn.commit()
    carica_dati_db.clear()  # è stata aggiunta una nuova timbratura (quella rettificata)
    _svuota_stato_timbratura()

    corpo = f"""Ciao {dipendente},

la tua richiesta di correzione è stata approvata.

Dettagli:
- Azione: {azione}{f" ({commessa_rett} → {fase_rett})" if commessa_rett else ""}
- Data: {data_prevista}
- Ora: {ora_prevista}
- Approvata da: {admin_username}

La timbratura è stata registrata nel sistema.

Cordiali saluti,
Sistema Timbrature
"""
    invia_email_a([get_email_utente(dipendente)], "✅ Correzione timbratura approvata", corpo,
                  in_app=("✅ Correzione timbratura approvata", f"{azione} del {data_prevista} alle {ora_prevista}", "", "esito"))
    notifica("✅ Correzione approvata e timbratura registrata.")
    return True

def rifiuta_rettifica(rettifica_id, deciso_da=""):
    """Rifiuta una rettifica e avvisa il dipendente per email."""
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("SELECT Dipendente, Azione, Data_prevista, Ora_prevista, Stato FROM rettifiche WHERE ID = ?", (rettifica_id,))
        riga_db = c.fetchone()
        if not riga_db or riga_db[4] != "In attesa":
            notifica("Questa correzione è già stata decisa (o non esiste più).", "warning")
            return
        if (deciso_da or "").strip().casefold() == (riga_db[0] or "").strip().casefold():
            notifica("Non puoi decidere su una tua correzione: la deve decidere un'altra persona.", "error")
            return
        row = riga_db[:4]
        c.execute("UPDATE rettifiche SET Stato = ?, Approvato_da = ? WHERE ID = ?", ("Rifiutato", deciso_da or None, rettifica_id))
        conn.commit()
    if row:
        dipendente, azione, data_prevista, ora_prevista = row
        corpo = f"""Ciao {dipendente},

la tua richiesta di correzione è stata rifiutata{f' da {deciso_da}' if deciso_da else ''}.

Dettagli:
- Azione: {azione}
- Data: {data_prevista}
- Ora: {ora_prevista}

Per chiarimenti parla con il tuo responsabile.

Cordiali saluti,
Sistema Timbrature
"""
        invia_email_a([get_email_utente(dipendente)], "❌ Correzione timbratura rifiutata", corpo,
                      in_app=("❌ Correzione timbratura rifiutata", f"{azione} del {data_prevista} alle {ora_prevista}", "", "esito"))
    notifica("❌ Correzione rifiutata.")

# --- FUNZIONI TRASFERTE SERVICE E REPORT INTERVENTI ---
# Chi programma le trasferte: l'amministratore, oppure chiunque abbia l'area
# "Service" impostata sul proprio utente (indipendentemente dal ruolo). Chi compila
# il report dell'intervento (testo + foto): il dipendente stesso, per una propria
# trasferta già programmata. La vista "Disponibilità Team" (chi è in sede/trasferta/
# ferie) è visibile ad amministratore e responsabili di reparto.

def is_area_service(area):
    """Vero se l'area indicata è (senza distinguere maiuscole/minuscole o spazi) l'area
    Service, usata per sbloccare la programmazione trasferte a chiunque ne faccia parte."""
    return str(area or "").strip().lower() == "service"

def is_area_costi(area):
    """Vero se l'area indicata è l'area Costi, sullo stesso modello di
    is_area_service: sblocca la pagina 'Costi' (costo delle fasi e delle
    trasferte per commessa) a chiunque ne faccia parte, oltre che all'admin. Come
    per il Service, sarà l'admin a creare i dipendenti (responsabile e utenti
    semplici) con questa area, quando saranno pronti."""
    return str(area or "").strip().lower() == "costi"

def is_area_amministrazione(area):
    """Vero se l'area indicata è l'area Amministrazione (senza distinguere maiuscole/
    minuscole o spazi), sullo stesso modello di is_area_service/is_area_costi:
    sblocca la pagina 'Cartellini dipendenti' (i cartellini mensili di tutti i
    dipendenti, da mandare allo studio esterno che prepara le buste paga) a
    chiunque ne faccia parte, oltre che all'admin."""
    return str(area or "").strip().lower() == "amministrazione"

MEZZI_TRASPORTO_DISPONIBILI = ["Auto", "Treno", "Aereo", "Auto a noleggio"]

def get_cliente_commessa(commessa):
    """Cliente associato a una commessa (l'anagrafica cliente si inserisce solo in
    'Gestione Commesse': qui si ricava, non si reinserisce a mano)."""
    if not commessa:
        return ""
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("SELECT cliente FROM commesse WHERE nome = ?", (commessa,))
        row = c.fetchone()
        return row[0] or "" if row else ""

def get_paese_commessa(commessa):
    """Paese di installazione di una commessa, usato solo come suggerimento di
    partenza per il campo 'Stato' della trasferta (resta comunque modificabile,
    perché la trasferta potrebbe non essere nel paese della commessa)."""
    if not commessa:
        return ""
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("SELECT paese FROM commesse WHERE nome = ?", (commessa,))
        row = c.fetchone()
        return row[0] or "" if row else ""

def get_cliente_e_tipologia_commessa(commessa):
    """Cliente e tipologia impianto di una commessa in un'unica query: usata nella
    schermata di timbratura per mostrare all'operatore, appena sceglie la
    commessa, su quale cliente/impianto sta per timbrare (richiesto da Marco per
    evitare errori quando si lavora su più commesse simili)."""
    if not commessa:
        return "", ""
    dettaglio = get_commesse_dettaglio()    # già in cache: nessuna query per ogni commessa scelta
    riga = dettaglio[dettaglio["Nome"] == commessa]
    if riga.empty:
        return "", ""
    cliente, tipologia = riga.iloc[0]["Cliente"], riga.iloc[0]["Tipologia impianto"]
    return (cliente if isinstance(cliente, str) else "") or "", (tipologia if isinstance(tipologia, str) else "") or ""

def mostra_info_commessa(commessa):
    """Mostra cliente e tipologia impianto della commessa appena scelta in una
    tendina (timbratura, gestione fasi, traccia lavorazioni...), cosi' non serve
    ricordarli a memoria o andare a controllarli altrove."""
    if not commessa:
        return
    cliente, tipologia = get_cliente_e_tipologia_commessa(commessa)
    if cliente or tipologia:
        dettagli = " · ".join(filter(None, [f"Cliente: {cliente}" if cliente else "", f"Impianto: {tipologia}" if tipologia else ""]))
        st.caption(f"ℹ️ {dettagli}")

OPZIONE_TUTTI_I_CLIENTI = "Tutti i clienti"
OPZIONE_SENZA_CLIENTE = "(senza cliente)"

def get_mappa_cliente_commesse():
    """Mappa {nome_commessa: cliente} di tutte le commesse (stringa vuota se il
    cliente non è stato inserito in 'Gestione Commesse')."""
    dettaglio = get_commesse_dettaglio()    # già in cache
    return {nome: (cliente.strip() if isinstance(cliente, str) else "")
            for nome, cliente in zip(dettaglio["Nome"], dettaglio["Cliente"])}

def clienti_delle_commesse(commesse, mappa_cliente):
    """Clienti distinti (in ordine alfabetico, senza distinguere maiuscole) delle
    commesse indicate, più OPZIONE_SENZA_CLIENTE in fondo se qualcuna non ha un
    cliente."""
    clienti = sorted({mappa_cliente.get(c, "") for c in commesse} - {""}, key=str.lower)
    if any(not mappa_cliente.get(c, "") for c in commesse):
        clienti.append(OPZIONE_SENZA_CLIENTE)
    return clienti

def filtra_commesse_per_cliente(commesse, cliente, mappa_cliente):
    """Le sole commesse del cliente scelto (stesso ordine di partenza); con
    OPZIONE_TUTTI_I_CLIENTI (o nessuna scelta) restituisce tutte le commesse,
    con OPZIONE_SENZA_CLIENTE quelle che non hanno un cliente."""
    if not cliente or cliente == OPZIONE_TUTTI_I_CLIENTI:
        return list(commesse)
    if cliente == OPZIONE_SENZA_CLIENTE:
        return [c for c in commesse if not mappa_cliente.get(c, "")]
    return [c for c in commesse if mappa_cliente.get(c, "") == cliente]

def selettore_commessa_con_filtro_cliente(commesse, etichetta_commessa, key_prefix_widget):
    """Tendina Commessa con, sopra, un filtro per Cliente (quando almeno una delle
    commesse ha un cliente), per non perdersi in un lungo elenco di commesse. Nelle
    voci della tendina il cliente è mostrato accanto al nome. Restituisce la
    commessa scelta (None se il filtro non lascia nessuna commessa)."""
    mappa_cliente = get_mappa_cliente_commesse()
    clienti = clienti_delle_commesse(commesse, mappa_cliente)
    cliente_scelto = OPZIONE_TUTTI_I_CLIENTI
    if any(c != OPZIONE_SENZA_CLIENTE for c in clienti):
        cliente_scelto = st.selectbox("🏢 Cliente", [OPZIONE_TUTTI_I_CLIENTI] + clienti,
                                      key=f"{key_prefix_widget}_cliente")
    commesse_filtrate = filtra_commesse_per_cliente(commesse, cliente_scelto, mappa_cliente)
    if not commesse_filtrate:
        st.warning("Nessuna commessa per il cliente selezionato.")
        return None
    return st.selectbox(etichetta_commessa, commesse_filtrate,
                        format_func=lambda c: f"{c} — {mappa_cliente[c]}" if mappa_cliente.get(c) else c,
                        key=f"{key_prefix_widget}_commessa")

OPZIONE_TUTTI = "Tutti"

def filtra_commesse_dettaglio(dettaglio, testo="", cliente=None, anno=None, stato=None, priorita=None, tipologia=None):
    """Nomi delle commesse (stesso ordine di 'dettaglio', vedi get_commesse_dettaglio)
    che rispettano TUTTI i filtri indicati. Un filtro vuoto o OPZIONE_TUTTI non
    limita nulla. 'testo' cerca (senza distinguere maiuscole) dentro nome e cliente;
    cliente accetta anche OPZIONE_SENZA_CLIENTE."""
    if dettaglio is None or dettaglio.empty:
        return []
    d = dettaglio
    mask = pd.Series(True, index=d.index)
    testo = (testo or "").strip().casefold()
    if testo:
        mask &= d.apply(lambda r: testo in f"{r['Nome']} {r['Cliente'] or ''}".casefold(), axis=1)
    clienti = d["Cliente"].fillna("").astype(str).str.strip()
    if cliente and cliente not in (OPZIONE_TUTTI, OPZIONE_TUTTI_I_CLIENTI):
        mask &= (clienti == "") if cliente == OPZIONE_SENZA_CLIENTE else (clienti == cliente)
    if anno and anno != OPZIONE_TUTTI:
        mask &= d["Anno produzione"].map(lambda a: "" if pd.isna(a) else str(int(a))) == str(anno)
    if stato and stato != OPZIONE_TUTTI:
        mask &= d["Stato"].fillna("").astype(str) == stato
    if priorita and priorita != OPZIONE_TUTTI:
        mask &= d["Priorità"].fillna("").astype(str) == priorita
    if tipologia and tipologia != OPZIONE_TUTTI:
        mask &= d["Tipologia impianto"].fillna("").astype(str).str.strip() == tipologia
    return list(d.loc[mask, "Nome"])

def selettore_commessa_filtrato(key_prefix, key_commessa, etichetta="Commessa", opzioni_extra=(), restituisci_nomi=False, valore_iniziale=None):
    """Tendina Commessa preceduta da filtri (ricerca libera su nome/cliente, Cliente,
    Anno di produzione, Stato, Priorità, Tipologia impianto) per ritrovare in fretta
    una commessa quando ce ne sono molte. Le voci mostrano 'nome — cliente'.
    opzioni_extra (es. 'Tutte le commesse') compaiono sempre in testa alla tendina,
    qualunque filtro sia attivo. Restituisce la voce scelta, oppure None se non resta
    nessuna commessa (e nessuna opzione extra).
    Con restituisci_nomi=True restituisce invece la coppia (voce scelta, nomi): 'nomi'
    è la lista delle commesse che rispettano i filtri attivi, oppure None quando nessun
    filtro restringe l'elenco. Serve a chi, scegliendo un'opzione extra come 'Tutte le
    commesse', vuole comunque limitarsi alle commesse filtrate (es. di un cliente).
    valore_iniziale: commessa da preselezionare (es. quella già salvata in una trasferta
    che si sta modificando) quando rientra tra quelle che passano i filtri."""
    def _esito(scelta, nomi_filtrati):
        return (scelta, nomi_filtrati) if restituisci_nomi else scelta
    dettaglio = get_commesse_dettaglio()
    if dettaglio is None or dettaglio.empty:
        return _esito(opzioni_extra[0] if opzioni_extra else None, None)
    anni = sorted({str(int(a)) for a in dettaglio["Anno produzione"].dropna()}, reverse=True)
    clienti = clienti_delle_commesse(list(dettaglio["Nome"]), dict(zip(dettaglio["Nome"], dettaglio["Cliente"].fillna("").astype(str).str.strip())))
    stati = [x for x in STATI_COMMESSA_DISPONIBILI if x in set(dettaglio["Stato"].fillna(""))]
    priorita_presenti = [x for x in PRIORITA_COMMESSA_DISPONIBILI if x in set(dettaglio["Priorità"].fillna(""))]
    tipologie = sorted({str(t).strip() for t in dettaglio["Tipologia impianto"].dropna() if str(t).strip()}, key=str.lower)
    st.markdown("🔎 **Filtra le commesse**")
    c1, c2, c3 = st.columns(3)
    with c1:
        testo = st.text_input("Cerca (nome o cliente)", key=f"{key_prefix}_f_testo")
    with c2:
        cliente = st.selectbox("🏢 Cliente", [OPZIONE_TUTTI] + clienti, key=f"{key_prefix}_f_cliente")
    with c3:
        anno = st.selectbox("📅 Anno produzione", [OPZIONE_TUTTI] + anni, key=f"{key_prefix}_f_anno")
    c4, c5, c6 = st.columns(3)
    with c4:
        stato = st.selectbox("Stato", [OPZIONE_TUTTI] + stati, key=f"{key_prefix}_f_stato")
    with c5:
        priorita = st.selectbox("Priorità", [OPZIONE_TUTTI] + priorita_presenti, key=f"{key_prefix}_f_priorita")
    with c6:
        tipologia = st.selectbox("Tipologia impianto", [OPZIONE_TUTTI] + tipologie, key=f"{key_prefix}_f_tipologia")
    nomi = filtra_commesse_dettaglio(dettaglio, testo, cliente, anno, stato, priorita, tipologia)
    nomi_attivi = nomi if len(nomi) < len(dettaglio) else None
    if not nomi and not opzioni_extra:
        st.warning("Nessuna commessa corrisponde ai filtri selezionati.")
        return _esito(None, nomi_attivi)
    if not nomi:
        st.warning("Nessuna commessa corrisponde ai filtri selezionati.")
    elif len(nomi) < len(dettaglio):
        st.caption(f"{len(nomi)} commesse su {len(dettaglio)} corrispondono ai filtri.")
    mappa_cliente = dict(zip(dettaglio["Nome"], dettaglio["Cliente"].fillna("").astype(str).str.strip()))
    opzioni_finali = list(opzioni_extra) + nomi
    indice = opzioni_finali.index(valore_iniziale) if valore_iniziale in opzioni_finali else 0
    scelta = st.selectbox(etichetta, opzioni_finali, index=indice,
                          format_func=lambda c: f"{c} — {mappa_cliente[c]}" if mappa_cliente.get(c) else c,
                          key=key_commessa)
    return _esito(scelta, nomi_attivi)

def produttivita_commesse_filtrata(df, start, end, area_filter, scelta, nomi_filtrati):
    """compute_produttivita_commesse limitato alla commessa scelta oppure, con 'Tutte le
    commesse', alle commesse che rispettano i filtri del selettore (es. di un cliente).
    Restituisce (tabella, filtrata): 'filtrata' è True se l'elenco è stato ristretto dai
    filtri, per scegliere il messaggio giusto quando la tabella è vuota."""
    filtro_nome, solo_commesse = commesse_da_considerare(scelta, nomi_filtrati)
    tabella = compute_produttivita_commesse(df, start, end, area_filter=area_filter, commessa_filter=filtro_nome)
    if solo_commesse is not None and not tabella.empty:
        tabella = tabella[tabella["Commessa"].isin(solo_commesse)]
    return tabella, solo_commesse is not None

def commesse_da_considerare(scelta, nomi_filtrati, opzioni_extra=("Tutte le commesse",)):
    """Dato l'esito di selettore_commessa_filtrato(restituisci_nomi=True), restituisce
    (commessa_filter, elenco_commesse): commessa_filter va passato a
    compute_produttivita_commesse (None = nessun limite per nome), elenco_commesse è la
    lista di commesse a cui limitare ulteriormente i risultati (None = nessun limite).
    Con una commessa precisa si usa solo quella; con 'Tutte le commesse' si usano le
    commesse che rispettano i filtri (es. tutte quelle di un cliente)."""
    if scelta is None:
        return None, []
    if scelta in opzioni_extra:
        return None, (list(nomi_filtrati) if nomi_filtrati is not None else None)
    return scelta, None

LUOGHI_LAVORO = ["Vimek", "Smart", "Trasferta"]

def get_luogo_corrente_timbratura(nome_dipendente):
    """Modalità di lavoro (luogo, dove_trasferta) da proporre per la PROSSIMA
    timbratura, più una 'firma' che cambia a ogni nuova timbratura. Si ricava
    dall'ultima timbratura del dipendente, se è di oggi oppure appartiene a un turno
    ancora aperto (anche a cavallo della mezzanotte, con la stessa soglia di
    get_last_timbratura): così Uscita, pause e fasi restano nella modalità scelta
    all'Ingresso per tutta la giornata, anche se la pagina viene ricaricata o la
    sessione riparte (prima il selettore tornava a 'Vimek' e l'Uscita di una
    trasferta veniva registrata come 'Vimek'). Senza timbrature recenti: 'Vimek'."""
    predefinito = ("Vimek", "", "nessuna")
    row = _stato_timbratura_utente(nome_dipendente)["ultima"]
    if not row:
        return predefinito
    id_, azione, data_str, ora_str, luogo, dettaglio = row[:6]
    ts = _parse_timbratura_timestamp(data_str, ora_str)
    if ts is None:
        return predefinito
    adesso = get_current_datetime()
    turno_aperto = azione != "Uscita" and (adesso - ts).total_seconds() / 3600 <= TIMBRATURA_STALE_HOURS
    if ts.date() != adesso.date() and not turno_aperto:
        return predefinito
    luogo = str(luogo or "").strip()
    if luogo not in LUOGHI_LAVORO:
        return predefinito
    dove = ""
    if luogo == "Trasferta" and dettaglio is not None and str(dettaglio).strip() not in ("", "-", "nan", "None"):
        dove = str(dettaglio).strip()
    return luogo, dove, str(id_)

def render_selettore_luogo(nome_dipendente, key_prefix):
    """Selettore 'Modalità di lavoro' (+ 'Dove?' per la trasferta) delle pagine
    Timbrature. All'inizio e dopo ogni timbratura si riallinea all'ultima modalità
    usata (vedi get_luogo_corrente_timbratura); in mezzo, la scelta dell'utente non
    viene toccata. Restituisce (luogo, dove_trasferta)."""
    luogo_pred, dove_pred, firma = get_luogo_corrente_timbratura(nome_dipendente)
    k_luogo, k_dove, k_firma = f"{key_prefix}_luogo_lavoro", f"{key_prefix}_luogo_dove", f"{key_prefix}_luogo_firma"
    if st.session_state.get(k_firma) != firma:
        st.session_state[k_luogo] = luogo_pred
        st.session_state[k_dove] = dove_pred
        st.session_state[k_firma] = firma
    luogo = st.radio("Modalità di lavoro:", LUOGHI_LAVORO, horizontal=True, key=k_luogo)
    dove = st.text_input("📍 Dove?", key=k_dove) if luogo == "Trasferta" else ""
    render_rilevamento_posizione(luogo)
    return luogo, dove

def render_sezione_fase_lavorativa(dipendente_scelto, user_info, luogo_scelto, dove_trasferta, key_prefix):
    """Blocco '🧩 Fase Lavorativa' della pagina Timbrature, condiviso tra la vista
    del responsabile (quando timbra per sé stesso) e quella dell'utente
    semplice - erano due copie identiche. Oltre alle commesse/fasi assegnate al
    dipendente nel suo reparto, offre le attività fisse del reparto (vedi
    ATTIVITA_REPARTO, se il reparto ne ha) e sempre anche l'opzione 'Varie', per chi
    deve timbrare un'attività che non riguarda nessuna commessa (vedi
    ATTIVITA_VARIE): in quel caso Commessa e Fase diventano entrambe 'Varie' e
    si può aggiungere una breve descrizione libera facoltativa (salvata in
    Dettaglio Fase, colonna già esistente ma finora inutilizzata)."""
    st.subheader("🧩 Fase Lavorativa")
    fase_aperta = get_fase_aperta(dipendente_scelto)
    if fase_aperta:
        st.info(f"Fase attualmente aperta: **{fase_aperta[0]} → {fase_aperta[1]}**")

    # Tipo di lavoro: commessa, attività fissa del proprio reparto (solo se il reparto
    # ne ha), assistenza su una qualsiasi commessa, oppure 'Varie'. Un selettore unico
    # (prima erano due caselle) perché le scelte si escludono a vicenda.
    attivita_reparto = get_attivita_reparto(user_info.get("area"))
    TIPO_COMMESSA, TIPO_REPARTO = "🏗️ Commessa", "🗂️ Attività di reparto"
    TIPO_VARIE = "🔧 Varie"
    fasi_virtuali = fasi_virtuali_per_reparto(user_info.get("area"))
    etichetta_virtuale = {FASI_VIRTUALI_COMMESSA[f][0]: f for f in fasi_virtuali}   # etichetta -> fase
    opzioni_tipo = [TIPO_COMMESSA] + ([TIPO_REPARTO] if attivita_reparto else []) + list(etichetta_virtuale) + [TIPO_VARIE]
    chiave_tipo = f"{key_prefix}_tipo_attivita_timbra"
    if st.session_state.get(chiave_tipo) not in opzioni_tipo:
        st.session_state.pop(chiave_tipo, None)  # scelta non più disponibile (es. elenco del reparto svuotato)
    tipo_lavoro = st.radio("Su cosa lavori?", opzioni_tipo, horizontal=True, key=chiave_tipo)
    e_varie = tipo_lavoro == TIPO_VARIE
    fase_virtuale = etichetta_virtuale.get(tipo_lavoro)   # Assistenza / Ricambi / Manuali, oppure None
    e_reparto = tipo_lavoro == TIPO_REPARTO
    dettaglio_fase = ""
    if e_varie:
        commessa_scelta, fase_scelta = ATTIVITA_VARIE, ATTIVITA_VARIE
        st.caption("Per attività non legate a una commessa e non presenti nell'elenco del tuo reparto.")
        dettaglio_fase = st.text_input("Cosa stai facendo? (facoltativo)", key=f"{key_prefix}_varie_dettaglio_timbra")
    elif e_reparto:
        commessa_scelta = ATTIVITA_REPARTO
        fase_scelta = st.selectbox("Attività", attivita_reparto, key=f"{key_prefix}_attivita_reparto_timbra")
        dettaglio_fase = st.text_input("Note (facoltative)", key=f"{key_prefix}_attivita_reparto_dettaglio_timbra")
    elif fase_virtuale:
        # Qualsiasi commessa esistente, a prescindere da stato, reparto e
        # assegnazione delle sue fasi: la fase è sempre quella virtuale scelta
        # (FASE_ASSISTENZA, FASE_RICAMBI o FASE_MANUALI).
        commesse_virtuale = get_commesse_names()
        slug = fase_virtuale.casefold()
        if not commesse_virtuale:
            st.warning(f"Nessuna commessa esistente su cui timbrare '{fase_virtuale}'.")
            commessa_scelta, fase_scelta = None, None
        else:
            commessa_scelta = selettore_commessa_con_filtro_cliente(
                commesse_virtuale, FASI_VIRTUALI_COMMESSA[fase_virtuale][1], f"{key_prefix}_{slug}_timbra")
            mostra_info_commessa(commessa_scelta)
            fase_scelta = fase_virtuale if commessa_scelta else None
            dettaglio_fase = st.text_input("Cosa stai facendo? (facoltativo)", key=f"{key_prefix}_{slug}_dettaglio_timbra")
    else:
        # Solo le commesse 'Da iniziare'/'In corso' che hanno, nel suo reparto,
        # almeno una fase assegnata a lui o non ancora assegnata a nessuno:
        # ordinate per priorità, cosi' si vede subito cosa prendere in mano prima.
        commesse_disponibili = get_commesse_assegnate_a_operatore(dipendente_scelto, user_info["area"])
        if not commesse_disponibili:
            st.warning("Nessuna commessa disponibile per il tuo reparto al momento. Chiedi all'admin di crearne una o di assegnartela.")
            commessa_scelta, fase_scelta = None, None
        else:
            commessa_scelta = selettore_commessa_con_filtro_cliente(
                commesse_disponibili, "🏗️ Commessa", f"{key_prefix}_timbra")
            mostra_info_commessa(commessa_scelta)
            fasi_disponibili = get_fasi_assegnate_a_operatore(commessa_scelta, user_info["area"], dipendente_scelto) if commessa_scelta else []
            if not commessa_scelta:
                fase_scelta = None
            elif not fasi_disponibili:
                st.warning(f"Nessuna fase disponibile per te su '{commessa_scelta}' nel tuo reparto. Chiedi al tuo responsabile di aggiungerla.")
                fase_scelta = None
            else:
                fase_scelta = st.selectbox("Fase", fasi_disponibili, key=f"{key_prefix}_fase_timbra")

    # Fase - disabilitata se non c'è un ingresso attivo, se si è già in pausa
    # pranzo (prima va chiusa quella), se c'è già una fase aperta, o se manca
    # una commessa/fase valida. 'Chiudi fase' invece dipende solo dal fatto che
    # ce ne sia una aperta (get_fase_aperta): resta disponibile anche durante o
    # dopo una pausa pranzo timbrata senza aver chiuso la fase.
    fase_enabled = (is_clocked_in(dipendente_scelto) and not is_pausa_attiva(dipendente_scelto)
                     and fase_aperta is None and bool(commessa_scelta) and bool(fase_scelta))
    fine_fase_enabled = fase_aperta is not None

    col3, col4 = st.columns(2)
    if col3.button("▶️ AVVIA FASE", use_container_width=True, disabled=not fase_enabled, help="Registra inizio fase", key=f"{key_prefix}_btn_avvia_fase"):
        registra_orario(dipendente_scelto, "Inizio fase", luogo_scelto, dove_trasferta, commessa_scelta, fase_scelta, dettaglio_fase)
    if col4.button("⏹️ CHIUDI FASE", use_container_width=True, disabled=not fine_fase_enabled, help="Registra fine fase", key=f"{key_prefix}_btn_chiudi_fase"):
        commessa_chiudi, fase_chiudi = fase_aperta
        registra_orario(dipendente_scelto, "Fine fase", luogo_scelto, dove_trasferta, commessa_chiudi, fase_chiudi)

# --- VIAGGIO DELLA TRASFERTA: STIMA TEORICA E ORE EFFETTIVE ---
# La stima usa servizi gratuiti di OpenStreetMap, senza chiavi: Nominatim per trasformare
# un indirizzo in coordinate e il server pubblico di OSRM per il percorso in auto. Sono
# servizi pubblici con limiti di uso corretto (Nominatim: al massimo una richiesta al
# secondo, con un nome applicazione riconoscibile), adatti all'uso interno di un'azienda.
# Il percorso è in AUTO e NON tiene conto di traffico né dell'orario di partenza: per
# treno o aereo, o se il tempo reale previsto è diverso, le ore si correggono a mano.
URL_NOMINATIM = "https://nominatim.openstreetmap.org/search"
URL_OSRM = "https://router.project-osrm.org/route/v1/driving"
USER_AGENT_VIAGGI = "Timbra-Vimek/1.0 (gestionale interno trasferte)"
ORE_MAX_VIAGGIO = 200.0
_PAUSA_NOMINATIM_SECONDI = 1.1

class ErroreViaggio(Exception):
    """Errore comprensibile (da mostrare all'utente) nel calcolo del viaggio."""

class ErroreNessunPercorso(ErroreViaggio):
    """I due punti esistono ma non c'è un percorso in auto (es. servono traghetto o aereo)."""

def _scarica_json(url):
    """GET di un indirizzo che risponde in JSON (sostituibile nei test)."""
    richiesta = urllib.request.Request(url, headers={"User-Agent": USER_AGENT_VIAGGI, "Accept": "application/json"})
    with urllib.request.urlopen(richiesta, timeout=12) as risposta:
        return json.loads(risposta.read().decode("utf-8"))

_FETCH_JSON = _scarica_json

def _chiedi_json(url):
    try:
        return _FETCH_JSON(url)
    except Exception as e:
        raise ErroreViaggio(f"Servizio di calcolo percorso non raggiungibile ({type(e).__name__}). Riprova tra poco oppure inserisci le ore a mano.")

_ABBREVIAZIONI_INDIRIZZO = [
    (r"\bstr\.?(?=\s)", "Strada"), (r"\bv\.le\b|\bvle\b", "Viale"), (r"\bp\.?\s?zza\b|\bp\.za\b", "Piazza"),
    (r"\bc\.so\b", "Corso"), (r"\bloc\.(?=\s)", "Località"), (r"\bfraz\.(?=\s)", "Frazione"), (r"\bv\.(?=\s)", "Via"),
]

# Nomi italiani (e sigle) dei Paesi più comuni -> nome inglese, che Nominatim riconosce sempre.
_PAESI_IN_INGLESE = {
    "stati uniti": "United States", "stati uniti d'america": "United States", "usa": "United States", "u.s.a.": "United States",
    "us": "United States", "united states": "United States", "united states of america": "United States",
    "regno unito": "United Kingdom", "gran bretagna": "United Kingdom", "uk": "United Kingdom", "united kingdom": "United Kingdom",
    "germania": "Germany", "francia": "France", "spagna": "Spain", "svizzera": "Switzerland", "austria": "Austria",
    "polonia": "Poland", "paesi bassi": "Netherlands", "olanda": "Netherlands", "belgio": "Belgium", "portogallo": "Portugal",
    "grecia": "Greece", "turchia": "Turkey", "cina": "China", "giappone": "Japan", "messico": "Mexico", "brasile": "Brazil",
    "canada": "Canada", "irlanda": "Ireland", "svezia": "Sweden", "norvegia": "Norway", "danimarca": "Denmark", "finlandia": "Finland",
    "romania": "Romania", "ungheria": "Hungary", "repubblica ceca": "Czechia", "slovenia": "Slovenia", "croazia": "Croatia",
    "india": "India", "australia": "Australia", "arabia saudita": "Saudi Arabia", "emirati arabi uniti": "United Arab Emirates",
    "egitto": "Egypt", "marocco": "Morocco", "tunisia": "Tunisia", "sudafrica": "South Africa", "argentina": "Argentina", "cile": "Chile",
}

def _paese_dell_indirizzo(parti):
    """Nome inglese del Paese scritto come ultima parte dell'indirizzo ('Stati Uniti' -> 'United States'),
    oppure None se l'ultima parte non è un Paese noto."""
    if not parti:
        return None
    return _PAESI_IN_INGLESE.get(parti[-1].strip().rstrip(".").casefold()) or _PAESI_IN_INGLESE.get(parti[-1].strip().casefold())

def varianti_indirizzo(testo):
    """Versioni sempre meno precise di un indirizzo, da provare in ordine finché Nominatim ne
    trova una: [(testo, approssimata)]. Le prime correggono ciò che spesso non viene
    riconosciuto (abbreviazioni come 'Str.', frazioni tra parentesi, lettera dopo il numero
    civico, Italia sottintesa); le ultime tolgono il civico e poi la via, e danno quindi una
    posizione APPROSSIMATA (via o località)."""
    originale = " ".join(str(testo or "").split())
    if not originale:
        return []
    pulito = re.sub(r"\([^)]*\)", " ", originale)                        # "(Mezzavia)": frazioni tra parentesi
    for pattern, sostituzione in _ABBREVIAZIONI_INDIRIZZO:
        pulito = re.sub(pattern, sostituzione, pulito, flags=re.IGNORECASE)
    # civico "110A", "3/B", "5 B," (una sola lettera) -> numero; ma NON "1187 E 156th St", dove la lettera è
    # una direzione (East/West/North/South) che fa parte del nome della via
    pulito = re.sub(r"\b(\d+)[/\-]?[A-Za-z]\b(?!\.)", r"\1", pulito)
    pulito = re.sub(r"\b(\d+)\s[/\-]?\s?[A-Za-z]\b(?=\s*(?:,|$))", r"\1", pulito)
    pulito = " ".join(pulito.replace(" ,", ",").split())
    parti = [p.strip() for p in pulito.split(",") if p.strip()]
    paese_en = _paese_dell_indirizzo(parti)
    if paese_en:                                                          # "Stati Uniti" -> "United States" (lo riconosce sempre)
        parti[-1] = paese_en
        pulito = ", ".join(parti)
    estero = bool(paese_en) or bool(re.search(r"\b[A-Z]{2}\s+\d{5}(?:-\d{4})?\b", pulito))     # "NY 10474": CAP americano
    italia = bool(re.search(r"\b\d{5}\b", pulito)) and not estero and not re.search(r"italia|italy|deutschland|france|españa|schweiz|österreich", pulito, re.IGNORECASE)
    def con_italia(t_):
        if italia:
            return f"{t_}, Italia"
        if paese_en and t_ and paese_en.casefold() not in t_.casefold():   # le varianti accorciate non devono perdere il Paese
            return f"{t_}, {paese_en}"
        return t_
    senza_cap = " ".join(re.sub(r"\b\d{5}\b", " ", pulito).split()).replace(" ,", ",")
    parti_senza_civico = [p for p in parti if not re.fullmatch(r"\d+\s?[/\-]?\s?[A-Za-z]?", p)]
    via = parti_senza_civico[0] if parti_senza_civico else ""
    via_senza_civico = re.sub(r"[\s,]+\d+\s?[/\-]?\s?[A-Za-z]?$", "", via)             # "Via Roma 1" -> "Via Roma"
    via_senza_civico = re.sub(r"^\d+\s+(?=\D)", "", via_senza_civico)                # formato americano "1187 E 156th St" -> "E 156th St"
    resto = parti_senza_civico[1:]
    cap = re.search(r"\b\d{5}\b", pulito)
    candidati = [
        (originale, False), (con_italia(pulito), False), (con_italia(senza_cap), False),
        (con_italia(", ".join([via_senza_civico] + resto)), True),             # senza numero civico
        (con_italia(f"{via_senza_civico}, {cap.group(0)}" if via_senza_civico and cap else ""), True),   # via + CAP
        (con_italia(", ".join(resto)), True),                                  # solo località (e CAP)
        (con_italia(cap.group(0)) if cap and (italia or paese_en) else "", True),   # solo CAP (solo se il Paese è noto)
    ]
    # Una variante approssimata deve restare una località: un nome solo (es. soltanto "Italia")
    # porterebbe al centro del Paese, peggio di non trovare nulla.
    candidati = [(t_, appr) for t_, appr in candidati if not appr or re.search(r"\b\d{5}\b", t_) or t_.count(",") >= 1]
    visti, risultato = set(), []
    for t_, approssimata in candidati:
        chiave = t_.strip().casefold()
        if chiave and chiave not in visti:
            visti.add(chiave)
            risultato.append((t_.strip(), approssimata))
    return risultato

def _attese_da_indirizzo(testo):
    """(prime due cifre del CAP, sigla della provincia) scritte nell'indirizzo, oppure None
    se non ci sono: servono a scartare un risultato che cade in un altro posto."""
    t_ = str(testo or "")
    cap = re.search(r"\b(\d{5})\b", t_)
    provincia = re.search(r"(?<![A-Za-z])([A-Z]{2})\s*$", t_.strip())
    return (cap.group(1)[:2] if cap else None), (provincia.group(1) if provincia and provincia.group(1) not in ("IT", "DE", "FR", "ES", "UK") else None)

def _risultato_coerente(risultato, cap2, provincia):
    """False se il risultato di Nominatim è in un'altra provincia o ha un CAP di un'altra
    zona rispetto a quelli scritti nell'indirizzo (es. una 'Via Cristoforo Colombo' di Roma
    per un indirizzo in provincia di Bergamo). Se il risultato non riporta questi dati non
    si può controllare e si accetta."""
    indirizzo = (risultato or {}).get("address") or {}
    if provincia:
        iso = str(indirizzo.get("ISO3166-2-lvl6") or "").upper()
        if iso.startswith("IT-") and iso[3:] != provincia.upper():
            return False
    if cap2:
        cap_trovato = re.search(r"\d{5}", str(indirizzo.get("postcode") or ""))
        if cap_trovato and cap_trovato.group(0)[:2] != cap2:
            return False
    return True

@st.cache_data(ttl=86400)
def geocodifica_indirizzo(testo):
    """(latitudine, longitudine, nome trovato, approssimata, testo usato) di un indirizzo, oppure
    None se non trovato. Se l'indirizzo scritto non viene riconosciuto prova versioni via via
    più semplici (vedi varianti_indirizzo): 'approssimata' è True se si è dovuto togliere il
    numero civico o la via. Il risultato resta in cache un giorno (anche per rispettare i limiti
    di Nominatim); un errore di rete NON viene messo in cache."""
    varianti = varianti_indirizzo(testo)
    cap2, provincia = _attese_da_indirizzo(testo)
    for numero, (variante, approssimata) in enumerate(varianti):
        if numero and _PAUSA_NOMINATIM_SECONDI:
            time.sleep(_PAUSA_NOMINATIM_SECONDI)      # Nominatim: massimo una richiesta al secondo
        dati = _chiedi_json(f"{URL_NOMINATIM}?q={urllib.parse.quote(variante)}&format=jsonv2&limit=1&addressdetails=1")
        if not dati:
            continue
        if not _risultato_coerente(dati[0], cap2, provincia):
            continue                                  # trovato altrove (altra provincia o CAP): non è il posto giusto
        try:
            return float(dati[0]["lat"]), float(dati[0]["lon"]), str(dati[0].get("display_name") or variante), approssimata, variante
        except (KeyError, ValueError, TypeError, IndexError):
            raise ErroreViaggio("Risposta inattesa dal servizio degli indirizzi.")
    return None

def calcola_percorso_auto(lat1, lon1, lat2, lon2):
    """(km, ore) del percorso in auto più veloce tra due punti."""
    dati = _chiedi_json(f"{URL_OSRM}/{lon1:.6f},{lat1:.6f};{lon2:.6f},{lat2:.6f}?overview=false")
    try:
        if dati.get("code") != "Ok":
            raise ErroreNessunPercorso("Nessun percorso in auto trovato tra i due punti (es. servono traghetto o aereo): inserisci le ore a mano.")
        percorso = dati["routes"][0]
        return float(percorso["distance"]) / 1000.0, float(percorso["duration"]) / 3600.0
    except (KeyError, ValueError, TypeError, IndexError):
        raise ErroreViaggio("Risposta inattesa dal servizio dei percorsi.")

def giorni_di_viaggio(partenza_dt, ore_andata):
    """Giorni di calendario toccati dal viaggio di andata (1 se si arriva lo stesso
    giorno della partenza). Senza partenza indicata: giorni 'pieni' stimati a 8 ore al giorno."""
    if partenza_dt is None:
        return max(1, math.ceil(float(ore_andata or 0) / 8.0))
    arrivo = partenza_dt + datetime.timedelta(hours=float(ore_andata or 0))
    return (arrivo.date() - partenza_dt.date()).days + 1

def formatta_durata(ore):
    """5.5 -> '5 h 30 min'."""
    minuti = int(round(float(ore or 0) * 60))
    return f"{minuti // 60} h {minuti % 60:02d} min"

def stima_viaggio(partenza, destinazione, partenza_dt=None, andata_ritorno=True):
    """Stima teorica del viaggio in auto. Restituisce un dizionario con km, ore di
    andata, ore totali (raddoppiate se andata e ritorno), arrivo previsto, giorni e
    le coordinate dei due punti. Solleva ErroreViaggio se un indirizzo non si trova o
    il servizio non risponde."""
    if not (partenza or "").strip():
        raise ErroreViaggio("Indica il punto di partenza.")
    if not (destinazione or "").strip():
        raise ErroreViaggio("Indica la destinazione (o compila Indirizzo e Stato della trasferta).")
    punto_a = geocodifica_indirizzo(partenza)
    if punto_a is None:
        raise ErroreViaggio(f"Punto di partenza non trovato: '{partenza}'. Prova con via, città e Stato.")
    if _PAUSA_NOMINATIM_SECONDI:
        time.sleep(_PAUSA_NOMINATIM_SECONDI)     # Nominatim: massimo una richiesta al secondo
    punto_b = geocodifica_indirizzo(destinazione)
    if punto_b is None:
        raise ErroreViaggio(f"Destinazione non trovata: '{destinazione}'. Prova con via, città e Stato.")
    km, ore_andata = calcola_percorso_auto(punto_a[0], punto_a[1], punto_b[0], punto_b[1])
    return {
        "km": round(km, 1), "ore_andata": round(ore_andata, 2),
        "ore_totali": round(ore_andata * (2 if andata_ritorno else 1), 2),
        "andata_ritorno": bool(andata_ritorno),
        "arrivo": (partenza_dt + datetime.timedelta(hours=ore_andata)) if partenza_dt else None,
        "giorni": giorni_di_viaggio(partenza_dt, ore_andata),
        "da": punto_a, "a": punto_b,
    }

def url_google_maps(partenza, destinazione):
    """Link per aprire il percorso su Google Maps (solo un collegamento: nessuna chiave
    né costi, serve a controllare il percorso e a vedere il traffico previsto)."""
    return ("https://www.google.com/maps/dir/?api=1&travelmode=driving"
            f"&origin={urllib.parse.quote_plus(partenza or '')}&destination={urllib.parse.quote_plus(destinazione or '')}")

# --- IMPIANTI: indirizzo dello stabilimento, mappa e distanza dalla sede ---
# Ogni commessa può avere l'indirizzo dello stabilimento dove si trova l'impianto. Da lì
# si ricavano le coordinate (OpenStreetMap) per la mappa e, UNA SOLA VOLTA, la distanza e il
# tempo in auto dalla sede aziendale: restano salvati sulla commessa e si ricalcolano solo
# se cambiano l'indirizzo dell'impianto o quello della sede, così programmando un intervento
# non serve rifare ogni volta il calcolo.
# Suggerimento del mezzo: soglie ORIENTATIVE sul tempo di viaggio in auto (solo andata),
# da adattare alle abitudini dell'azienda. Non conosce orari di treni e voli né i prezzi.
SOGLIA_VIAGGIO_AUTO_ORE = 6.0     # fino a qui conviene l'auto
SOGLIA_VIAGGIO_AEREO_ORE = 10.0   # oltre qui conviene l'aereo; nel mezzo auto o treno
CHIAVE_SEDE_INDIRIZZO, CHIAVE_SEDE_LAT, CHIAVE_SEDE_LON = "sede_indirizzo", "sede_lat", "sede_lon"

def get_impostazione(chiave, default=""):
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("SELECT valore FROM impostazioni_generali WHERE chiave = ?", (chiave,))
        riga = c.fetchone()
    return riga[0] if riga and riga[0] is not None else default

def set_impostazione(chiave, valore):
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("INSERT OR REPLACE INTO impostazioni_generali (chiave, valore) VALUES (?, ?)", (chiave, str(valore)))
        conn.commit()

def get_sede_aziendale():
    """{'indirizzo', 'lat', 'lon'} della sede aziendale (punto di partenza dei viaggi);
    indirizzo vuoto e coordinate None se non è ancora stata impostata."""
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("SELECT chiave, valore FROM impostazioni_generali WHERE chiave IN (?,?,?)",
                  (CHIAVE_SEDE_INDIRIZZO, CHIAVE_SEDE_LAT, CHIAVE_SEDE_LON))
        valori = dict(c.fetchall())
    try:
        lat, lon = float(valori.get(CHIAVE_SEDE_LAT)), float(valori.get(CHIAVE_SEDE_LON))
    except (TypeError, ValueError):
        lat = lon = None
    return {"indirizzo": (valori.get(CHIAVE_SEDE_INDIRIZZO) or "").strip(), "lat": lat, "lon": lon}

def imposta_sede_aziendale(indirizzo):
    """Salva l'indirizzo della sede (trovandone le coordinate) e azzera le distanze già
    calcolate delle commesse, che si rifaranno da sole la prossima volta che servono.
    Restituisce (ok, messaggio)."""
    indirizzo = (indirizzo or "").strip()
    if not indirizzo:
        return False, "Scrivi l'indirizzo della sede."
    try:
        punto = geocodifica_indirizzo(indirizzo)
    except ErroreViaggio as e:
        return False, str(e)
    if punto is None:
        return False, f"Indirizzo non trovato: '{indirizzo}'. Prova con via, città e Stato."
    set_impostazione(CHIAVE_SEDE_INDIRIZZO, indirizzo)
    set_impostazione(CHIAVE_SEDE_LAT, punto[0])
    set_impostazione(CHIAVE_SEDE_LON, punto[1])
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("UPDATE commesse SET dist_sede_km=NULL, dist_sede_ore=NULL, dist_sede_rif=NULL, dist_sede_percorso=NULL")
        conn.commit()
    get_commesse_dettaglio.clear()
    if punto[3]:
        return True, (f"Sede salvata con posizione APPROSSIMATA: l'indirizzo esatto non è stato riconosciuto, ho usato '{punto[4]}'. "
                      "Le distanze sono quindi indicative. Le distanze degli impianti si ricalcolano da sole quando servono.")
    return True, "Sede salvata. Le distanze degli impianti si ricalcolano da sole quando servono."

def distanza_in_linea_d_aria_km(lat1, lon1, lat2, lon2):
    """Distanza in linea retta (formula di haversine), in km."""
    r = 6371.0088
    f1, f2 = math.radians(lat1), math.radians(lat2)
    df, dl = math.radians(lat2 - lat1), math.radians(lon2 - lon1)
    a = math.sin(df / 2) ** 2 + math.cos(f1) * math.cos(f2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))

def suggerisci_mezzo(ore_andata, percorso_auto=True):
    """(mezzo suggerito, motivo) in base al tempo di viaggio in auto dell'andata. Se non
    esiste un percorso in auto (mare in mezzo) suggerisce l'aereo."""
    if not percorso_auto or ore_andata is None:
        return "Aereo", "Non c'è un percorso in auto: serve l'aereo (e un'auto a noleggio per muoversi sul posto)."
    ore = float(ore_andata)
    if ore <= SOGLIA_VIAGGIO_AUTO_ORE:
        return "Auto", f"{formatta_durata(ore)} in auto all'andata: conviene l'auto."
    if ore <= SOGLIA_VIAGGIO_AEREO_ORE:
        return "Auto o Treno", f"{formatta_durata(ore)} in auto all'andata: valuta auto (con più giorni) o treno."
    return "Aereo", f"{formatta_durata(ore)} in auto all'andata: conviene l'aereo, con auto a noleggio sul posto."

# --- CONSIGLIO DEL MEZZO (con durata del volo) E DATI DI VOLO / NOLEGGIO ---
# Il consiglio parte dalla distanza in LINEA D'ARIA tra la sede e la destinazione: oltre
# SOGLIA_AEREO_KM_LINEA il viaggio in auto non è proponibile (anche se la strada esistesse).
# La durata del volo è una stima: velocità media e margine per decollo e atterraggio.
SOGLIA_AEREO_KM_LINEA = 1500.0
VELOCITA_MEDIA_VOLO_KMH = 800.0
MARGINE_VOLO_ORE = 0.5
ORE_SCALO_MIN, ORE_SCALO_MAX = 2.0, 4.0           # in più, se il volo non è diretto
ORE_AEROPORTI_PORTA_A_PORTA = 4.0                 # check-in, controlli, bagagli e trasferimenti

def _km_it(km):
    return f"{float(km):,.0f}".replace(",", ".")

def stima_ore_volo(km_aria):
    """Durata indicativa di un volo diretto per quella distanza in linea d'aria, in ore
    (arrotondata al quarto d'ora)."""
    return round((float(km_aria) / VELOCITA_MEDIA_VOLO_KMH + MARGINE_VOLO_ORE) * 4) / 4

def consiglia_mezzi(km_aria, ore_auto=None, percorso_auto=True):
    """Consiglio sul modo di raggiungere la destinazione: dizionario con 'mezzi' (da
    selezionare), 'principale', 'motivo', 'km_aria', 'ore_volo' (solo se si consiglia
    l'aereo) e 'ore_auto'. Per l'aereo consiglia anche l'auto a noleggio, che serve per
    muoversi sul posto."""
    km_aria = float(km_aria)
    esito = {"km_aria": km_aria, "ore_auto": ore_auto, "ore_volo": None}
    def aereo(inizio):
        volo = stima_ore_volo(km_aria)
        esito.update(mezzi=["Aereo", "Auto a noleggio"], principale="Aereo", ore_volo=volo, motivo=(
            f"{inizio} Volo diretto stimato: circa {formatta_durata(volo)} (con scalo di solito tra "
            f"{formatta_durata(volo + ORE_SCALO_MIN)} e {formatta_durata(volo + ORE_SCALO_MAX)}); "
            f"contando aeroporti e trasferimenti, porta a porta circa {formatta_durata(volo + ORE_AEROPORTI_PORTA_A_PORTA)}. "
            "Sul posto serve un'auto a noleggio per muoversi."))
        return esito
    if percorso_auto is False or percorso_auto == 0:
        return aereo(f"Fino a destinazione ({_km_it(km_aria)} km in linea d'aria) non c'è un percorso in auto.")
    stimato = ore_auto is None
    ore = float(ore_auto) if not stimato else km_aria * 1.3 / 75.0
    if km_aria >= SOGLIA_AEREO_KM_LINEA or ore > SOGLIA_VIAGGIO_AEREO_ORE:
        return aereo(f"La destinazione è a circa {_km_it(km_aria)} km in linea d'aria"
                     + ("." if stimato else f" ({formatta_durata(ore)} in auto all'andata)."))
    durata = f"{formatta_durata(ore)} in auto all'andata{' (stima)' if stimato else ''}"
    if ore <= SOGLIA_VIAGGIO_AUTO_ORE:
        esito.update(mezzi=["Auto"], principale="Auto", motivo=f"{durata}: conviene l'auto.")
    else:
        esito.update(mezzi=["Auto"], principale="Auto", motivo=f"{durata}: valuta l'auto (con più giorni) oppure il treno.")
    return esito

def calcola_consiglio_mezzi(destinazione, sede, impianto=None, destinazione_e_impianto=False):
    """Consiglio del mezzo (vedi consiglia_mezzi) per andare dalla sede alla destinazione.
    Usa le coordinate già salvate sull'impianto se la destinazione è il suo indirizzo,
    altrimenti localizza il testo con OpenStreetMap. Solleva ErroreViaggio se non è possibile."""
    if not (destinazione or "").strip():
        raise ErroreViaggio("Indica lo Stato o l'indirizzo della trasferta.")
    if sede.get("lat") is None or sede.get("lon") is None:
        raise ErroreViaggio("La sede aziendale non è impostata (o non è stata localizzata): si imposta in 'Mappa impianti'.")
    dati_noti = None
    if destinazione_e_impianto and impianto and impianto.get("lat") is not None:
        lat, lon = impianto["lat"], impianto["lon"]
    else:
        punto = geocodifica_indirizzo(destinazione)
        if punto is None:
            raise ErroreViaggio(f"Non trovo '{destinazione}' sulla mappa: scrivi anche città e Stato.")
        lat, lon = punto[0], punto[1]
    km_aria = distanza_in_linea_d_aria_km(sede["lat"], sede["lon"], lat, lon)
    if km_aria >= SOGLIA_AEREO_KM_LINEA:
        return consiglia_mezzi(km_aria)                     # troppo lontano per l'auto: niente calcolo del percorso
    ore_auto, percorso = None, True
    if destinazione_e_impianto and impianto and impianto.get("commessa"):
        dati_noti = assicura_distanza_sede(impianto["commessa"])
    if dati_noti and distanza_sede_valida(dati_noti, sede):
        percorso = bool(dati_noti["percorso"])
        ore_auto = float(dati_noti["ore"]) if percorso and dati_noti.get("ore") is not None else None
    else:
        try:
            ore_auto = calcola_percorso_auto(sede["lat"], sede["lon"], lat, lon)[1]
        except ErroreNessunPercorso:
            percorso = False
        except ErroreViaggio:
            ore_auto = None                                  # servizio dei percorsi non raggiungibile: stima dalla distanza
    return consiglia_mezzi(km_aria, ore_auto, percorso)

_ORA_REGEX = re.compile(r"^([01]?\d|2[0-3]):[0-5]\d$")

def _testo(valore):
    return " ".join(str(valore or "").split())

def _data_breve(data_iso, ora=""):
    try:
        giorno = datetime.date.fromisoformat(str(data_iso)[:10]).strftime("%d/%m")
    except ValueError:
        giorno = ""
    return " ".join(x for x in (giorno, _testo(ora)) if x)

CAMPI_TRATTA_VOLO = ("compagnia", "numero", "da", "a", "partenza_data", "partenza_ora", "arrivo_data", "arrivo_ora")

def _pulisci_tratta(t):
    return {k: _testo((t or {}).get(k)) for k in CAMPI_TRATTA_VOLO}

def pulisci_dati_volo(d):
    """Dati di volo con i testi ripuliti: {'da_prenotare', 'prenotazione', 'andata': {...}, 'ritorno': {...} | None}."""
    d = d or {}
    ritorno = _pulisci_tratta(d.get("ritorno")) if d.get("ritorno") else None
    if ritorno and not any(v for k, v in ritorno.items() if k not in ("partenza_data", "arrivo_data")) and not (ritorno["partenza_data"] and ritorno["partenza_ora"]):
        ritorno = None                       # tratta di ritorno rimasta vuota
    return {"da_prenotare": bool(d.get("da_prenotare")), "prenotazione": _testo(d.get("prenotazione")),
            "andata": _pulisci_tratta(d.get("andata")), "ritorno": ritorno}

def volo_ha_dati(d):
    """True se per il volo è stato scritto qualcosa di utile (compagnia, numero, aeroporti o prenotazione)."""
    d = pulisci_dati_volo(d)
    a = d["andata"]
    return bool(d["prenotazione"] or a["compagnia"] or a["numero"] or a["da"] or a["a"])

def valida_dati_volo(d):
    """(ok, errore) dei dati di volo: serve almeno qualcosa del volo di andata, oppure
    'da prenotare'; gli orari devono essere nel formato ore:minuti."""
    if not d:
        return True, ""
    d = pulisci_dati_volo(d)
    if d["da_prenotare"]:
        return True, ""
    if not volo_ha_dati(d):
        return False, "Per il volo indica almeno il numero (o la compagnia, o gli aeroporti) oppure spunta «Volo ancora da prenotare»."
    for nome, t in (("andata", d["andata"]), ("ritorno", d["ritorno"])):
        for campo in ("partenza_ora", "arrivo_ora"):
            if t and t[campo] and not _ORA_REGEX.match(t[campo]):
                return False, f"Orario del volo di {nome} non valido ('{t[campo]}'): scrivilo come ore:minuti, per esempio 09:45."
    return True, ""

def _riassunto_tratta(t):
    if not t:
        return ""
    volo = " ".join(x for x in (t["compagnia"], t["numero"]) if x)
    rotta = "→".join(x for x in (t["da"], t["a"]) if x)
    p, a = _data_breve(t["partenza_data"], t["partenza_ora"]), _data_breve(t["arrivo_data"], t["arrivo_ora"])
    orari = f"{p} → {a}" if (p and a) else (f"partenza {p}" if p else (f"arrivo {a}" if a else ""))
    return " · ".join(x for x in (volo, rotta, orari) if x)

def riassunto_volo(d):
    """Testo breve dei dati di volo (per l'elenco delle trasferte); vuoto se non c'è nulla."""
    if not d:
        return ""
    d = pulisci_dati_volo(d)
    if d["da_prenotare"]:
        return "Da prenotare"
    parti = [_riassunto_tratta(d["andata"])]
    if d["ritorno"]:
        parti.append("Ritorno: " + _riassunto_tratta(d["ritorno"]))
    if d["prenotazione"]:
        parti.append(f"Pren. {d['prenotazione']}")
    return " | ".join(x for x in parti if x and x != "Ritorno: ")

def pulisci_dati_noleggio(d):
    d = d or {}
    campi = ("agenzia", "prenotazione", "ritiro_luogo", "ritiro_data", "ritiro_ora", "riconsegna_luogo", "riconsegna_data", "riconsegna_ora", "note")
    return {"da_prenotare": bool(d.get("da_prenotare")), **{k: _testo(d.get(k)) for k in campi}}

def valida_dati_noleggio(d):
    if not d:
        return True, ""
    d = pulisci_dati_noleggio(d)
    for campo, nome in (("ritiro_ora", "ritiro"), ("riconsegna_ora", "riconsegna")):
        if d[campo] and not _ORA_REGEX.match(d[campo]):
            return False, f"Orario di {nome} dell'auto a noleggio non valido ('{d[campo]}'): scrivilo come ore:minuti, per esempio 09:45."
    return True, ""

def riassunto_noleggio(d):
    """Testo breve dei dati dell'auto a noleggio (colonna 'Note noleggio' dell'elenco)."""
    if not d:
        return ""
    d = pulisci_dati_noleggio(d)
    if d["da_prenotare"]:
        return "Da prenotare" + (f" · {d['note']}" if d["note"] else "")
    ritiro = " ".join(x for x in (d["ritiro_luogo"], _data_breve(d["ritiro_data"], d["ritiro_ora"])) if x)
    riconsegna = " ".join(x for x in (d["riconsegna_luogo"], _data_breve(d["riconsegna_data"], d["riconsegna_ora"])) if x)
    parti = [d["agenzia"], f"Pren. {d['prenotazione']}" if d["prenotazione"] else "", f"ritiro: {ritiro}" if ritiro else "",
             f"riconsegna: {riconsegna}" if riconsegna else "", d["note"]]
    return " · ".join(x for x in parti if x)

def _json_dati(d):
    return json.dumps(d, ensure_ascii=False) if d else ""

def _leggi_json_dati(testo):
    try:
        d = json.loads(testo) if testo else None
    except (TypeError, ValueError):
        return None
    return d if isinstance(d, dict) else None

def nome_impianto_predefinito(tipologia, cliente):
    """Nome proposto per un impianto quando non ne è stato scritto uno: tipo di impianto e
    cliente presi dalla commessa (es. 'Forno - Panificio Rossi'). Vuoto se mancano entrambi."""
    return " - ".join(x for x in ((tipologia or "").strip(), (cliente or "").strip()) if x)

def get_dati_impianto(commessa):
    """Dati dell'impianto di una commessa (nome, tipo, cliente, indirizzo, coordinate e
    distanza dalla sede già calcolata) oppure None se la commessa non esiste."""
    if not commessa:
        return None
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("""SELECT nome, nome_impianto, tipologia_impianto, cliente, indirizzo_impianto, paese, lat, lon,
                            dist_sede_km, dist_sede_ore, dist_sede_rif, dist_sede_percorso, anno_produzione, stato, descrizione
                     FROM commesse WHERE nome = ?""", (commessa,))
        r = c.fetchone()
    if not r:
        return None
    return {"commessa": r[0], "nome_impianto": (r[1] or "").strip(), "tipologia": (r[2] or "").strip(), "cliente": (r[3] or "").strip(),
            "indirizzo": (r[4] or "").strip(), "paese": (r[5] or "").strip(), "lat": r[6], "lon": r[7],
            "km": r[8], "ore": r[9], "rif": r[10], "percorso": r[11],
            "anno": r[12], "stato": (r[13] or "").strip(), "descrizione": (r[14] or "").strip()}

def localizza_commessa(commessa):
    """Trova le coordinate dell'indirizzo dell'impianto e le salva sulla commessa (azzerando
    la distanza dalla sede, da ricalcolare). Solleva ErroreViaggio se l'indirizzo non si
    trova o il servizio non risponde; restituisce (lat, lon)."""
    dati = get_dati_impianto(commessa)
    if not dati or not dati["indirizzo"]:
        raise ErroreViaggio("Questa commessa non ha l'indirizzo dell'impianto.")
    testo = dati["indirizzo"] if not dati["paese"] or dati["paese"].casefold() in dati["indirizzo"].casefold() else f"{dati['indirizzo']}, {dati['paese']}"
    punto = geocodifica_indirizzo(testo)
    if punto is None:
        raise ErroreViaggio(f"Indirizzo non trovato: '{testo}'. Prova con via, città e Stato.")
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("""UPDATE commesse SET lat=?, lon=?, dist_sede_km=NULL, dist_sede_ore=NULL, dist_sede_rif=NULL, dist_sede_percorso=NULL
                     WHERE nome=?""", (punto[0], punto[1], commessa))
        conn.commit()
    get_commesse_dettaglio.clear()
    localizza_commessa.approssimata = punto[4] if punto[3] else ""      # letta da aggiorna_impianto_commessa
    return punto[0], punto[1]

def calcola_distanza_sede_commessa(commessa):
    """Calcola (una volta) e salva sulla commessa la distanza e il tempo in auto dalla sede
    aziendale all'impianto. Se non c'è un percorso in auto lo registra (percorso = 0).
    Solleva ErroreViaggio se mancano sede o coordinate o il servizio non risponde."""
    sede = get_sede_aziendale()
    if sede["lat"] is None:
        raise ErroreViaggio("La sede aziendale non è ancora impostata.")
    dati = get_dati_impianto(commessa)
    if not dati or dati["lat"] is None:
        raise ErroreViaggio("L'impianto non ha ancora una posizione.")
    try:
        km, ore = calcola_percorso_auto(sede["lat"], sede["lon"], dati["lat"], dati["lon"])
        percorso = 1
    except ErroreNessunPercorso:
        km = ore = None
        percorso = 0
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("UPDATE commesse SET dist_sede_km=?, dist_sede_ore=?, dist_sede_rif=?, dist_sede_percorso=? WHERE nome=?",
                  (round(km, 1) if km is not None else None, round(ore, 2) if ore is not None else None, sede["indirizzo"], percorso, commessa))
        conn.commit()
    return get_dati_impianto(commessa)

def distanza_sede_valida(dati, sede=None):
    """True se la distanza salvata sulla commessa è stata calcolata per la sede attuale."""
    sede = sede or get_sede_aziendale()
    return bool(dati) and dati["percorso"] is not None and bool(sede["indirizzo"]) and dati["rif"] == sede["indirizzo"]

def assicura_distanza_sede(commessa):
    """Dati dell'impianto con la distanza dalla sede: usa quella già salvata e la calcola
    solo se manca (o se la sede è cambiata). Se non si può calcolare restituisce i dati
    così come sono (senza distanza), senza errori."""
    dati = get_dati_impianto(commessa)
    if not dati or dati["lat"] is None or distanza_sede_valida(dati):
        return dati
    try:
        return calcola_distanza_sede_commessa(commessa)
    except ErroreViaggio:
        return dati

def aggiorna_impianto_commessa(commessa, indirizzo, nome_impianto="", calcola_distanza=True):
    """Salva nome e indirizzo dell'impianto di una commessa e li localizza (coordinate e
    distanza dalla sede). Il testo si salva sempre, anche se il servizio delle mappe non
    risponde. Restituisce (ok, messaggio)."""
    if not commessa:
        return False, "Seleziona una commessa."
    indirizzo = (indirizzo or "").strip()
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("""UPDATE commesse SET nome_impianto=?, indirizzo_impianto=?, lat=NULL, lon=NULL,
                            dist_sede_km=NULL, dist_sede_ore=NULL, dist_sede_rif=NULL, dist_sede_percorso=NULL WHERE nome=?""",
                  ((nome_impianto or "").strip(), indirizzo, commessa))
        trovata = c.rowcount
        conn.commit()
    get_commesse_dettaglio.clear()
    if not trovata:
        return False, "Commessa non trovata."
    if not indirizzo:
        return True, "Salvato (senza indirizzo: l'impianto non comparirà sulla mappa)."
    try:
        localizza_commessa(commessa)
    except ErroreViaggio as e:
        return True, f"Salvato, ma l'impianto non è stato localizzato: {e}"
    avviso = (f" Posizione APPROSSIMATA: l'indirizzo esatto non è stato riconosciuto, ho usato '{localizza_commessa.approssimata}'."
              if getattr(localizza_commessa, "approssimata", "") else "")
    if not calcola_distanza:
        return True, "Impianto salvato e localizzato." + avviso
    try:
        dati = calcola_distanza_sede_commessa(commessa)
    except ErroreViaggio as e:
        return True, f"Impianto salvato e localizzato. Distanza dalla sede non calcolata: {e}" + avviso
    if dati["percorso"] == 0:
        return True, "Impianto salvato e localizzato. Dalla sede non c'è un percorso in auto: servirà l'aereo." + avviso
    return True, f"Impianto salvato e localizzato: {dati['km']:.0f} km, {formatta_durata(dati['ore'])} in auto dalla sede." + avviso

def get_impianti_mappa(oggi=None):
    """Una riga per commessa (con indirizzo) con i dati dell'impianto e, se ci sono, gli
    operatori in trasferta oggi su quella commessa o con trasferta programmata. Poche query in blocco."""
    oggi = oggi or datetime.date.today()
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("""SELECT nome, nome_impianto, tipologia_impianto, cliente, indirizzo_impianto, paese, lat, lon,
                            dist_sede_km, dist_sede_ore, dist_sede_rif, dist_sede_percorso, stato FROM commesse
                     WHERE COALESCE(indirizzo_impianto,'') <> '' ORDER BY nome""")
        commesse = c.fetchall()
        c.execute("""SELECT commessa, dipendente, data_inizio, data_fine FROM trasferte
                     WHERE data_fine >= ? AND COALESCE(commessa,'') <> '' ORDER BY data_inizio, id""", (oggi.isoformat(),))
        trasferte = {}
        for commessa, dip, di, df_ in c.fetchall():
            trasferte.setdefault(commessa, []).append((dip, str(di)[:10], str(df_)[:10]))
    righe = []
    for (nome, nome_imp, tipo, cliente, indirizzo, paese, lat, lon, km, ore, rif, percorso, stato) in commesse:
        tr = trasferte.get(nome, [])
        in_corso = [t_ for t_ in tr if t_[1] <= oggi.isoformat()]
        if in_corso:
            situazione = "In trasferta ora"
        elif tr:
            situazione = "Trasferta programmata"
        else:
            situazione = "Nessuna trasferta"
        righe.append({
            "commessa": nome, "nome_impianto": (nome_imp or "").strip(), "tipologia": (tipo or "").strip(), "cliente": (cliente or "").strip(),
            "indirizzo": (indirizzo or "").strip(), "paese": (paese or "").strip(), "lat": lat, "lon": lon,
            "km": km, "ore": ore, "percorso": percorso, "rif": rif, "stato_commessa": stato or "", "situazione": situazione,
            "operatori": ", ".join(sorted({t_[0] for t_ in (in_corso or tr)})),
            "periodo": (f"{(in_corso or tr)[0][1]} → {(in_corso or tr)[0][2]}" if tr else ""),
        })
    return pd.DataFrame(righe, columns=["commessa", "nome_impianto", "tipologia", "cliente", "indirizzo", "paese", "lat", "lon", "km", "ore",
                                         "percorso", "rif", "stato_commessa", "situazione", "operatori", "periodo"])

COLORI_MAPPA_IMPIANTI = {"In trasferta ora": [220, 38, 38, 220], "Trasferta programmata": [217, 119, 6, 220], "Nessuna trasferta": [37, 99, 235, 200]}

def disegna_mappa_impianti(impianti, semplice=False):
    """Mappa con un puntino per impianto; passandoci sopra compaiono numero commessa, nome e
    tipo dell'impianto, cliente, indirizzo (e chi è in trasferta). Usa pydeck (incluso con
    Streamlit); se non disponibile ripiega sulla mappa semplice, senza le descrizioni.
    semplice=True è la versione illustrativa per tutti i dipendenti: un solo colore e nel
    suggerimento niente indirizzo né trasferte (chi è dove)."""
    punti = impianti[impianti["lat"].notna() & impianti["lon"].notna()].copy()
    if punti.empty:
        return False
    if semplice:
        punti["colore"] = [COLORI_MAPPA_IMPIANTI["Nessuna trasferta"]] * len(punti)
        punti["indirizzo"] = ""
        punti["situazione"], punti["operatori"] = "", ""
    else:
        punti["colore"] = punti["situazione"].map(lambda x: COLORI_MAPPA_IMPIANTI.get(x, COLORI_MAPPA_IMPIANTI["Nessuna trasferta"]))
    punti["titolo"] = punti.apply(lambda r: f"Commessa {r['commessa']}", axis=1)
    punti["impianto"] = punti.apply(lambda r: r["nome_impianto"] or nome_impianto_predefinito(r["tipologia"], r["cliente"]) or "-", axis=1)
    punti["tipo"] = punti["tipologia"].replace("", "-")
    punti["trasferta_txt"] = punti.apply(lambda r: (f"{r['situazione']}: {r['operatori']}" if r["operatori"] else r["situazione"]), axis=1)
    html_tooltip = ("<b>{titolo}</b><br/>{impianto}<br/>Tipo: {tipo}<br/>Cliente: {cliente}" if semplice else
                    "<b>{titolo}</b><br/>{impianto}<br/>Tipo: {tipo}<br/>Cliente: {cliente}<br/>{indirizzo}<br/><i>{trasferta_txt}</i>")
    try:
        import pydeck as pdk
        dati = punti[["lat", "lon", "colore", "titolo", "impianto", "tipo", "cliente", "indirizzo", "trasferta_txt"]].copy()
        strato = pdk.Layer("ScatterplotLayer", data=dati, get_position=["lon", "lat"], get_fill_color="colore",
                           get_line_color=[255, 255, 255, 255], line_width_min_pixels=1, stroked=True,
                           get_radius=4000, radius_min_pixels=7, radius_max_pixels=16, pickable=True)
        lat_c, lon_c = float(dati["lat"].mean()), float(dati["lon"].mean())
        if len(dati) == 1:
            zoom = 9
        else:
            ampiezza = max(float(dati["lat"].max() - dati["lat"].min()), float(dati["lon"].max() - dati["lon"].min()), 0.01)
            zoom = max(1.0, min(10.0, math.log2(360.0 / ampiezza) - 0.5))
        tooltip = {"html": html_tooltip,
                   "style": {"backgroundColor": "#0f2a4a", "color": "white", "fontSize": "13px"}}
        mappa = pdk.Deck(layers=[strato], initial_view_state=pdk.ViewState(latitude=lat_c, longitude=lon_c, zoom=zoom, pitch=0), tooltip=tooltip)
        st.pydeck_chart(mappa, use_container_width=True)
    except Exception:
        st.map(punti[["lat", "lon"]])
        st.caption("Mappa semplice (senza descrizioni al passaggio del mouse): il componente delle mappe avanzate non è disponibile.")
    return True

def render_mappa_impianti_vista(key_prefix):
    """Mappa illustrativa degli impianti per TUTTI i dipendenti (menu delle commesse): solo i
    puntini con numero commessa, nome e tipo di impianto e cliente al passaggio del mouse.
    Niente trasferte, operatori, distanze né indirizzi, e nessuna modifica."""
    st.subheader("🗺️ Mappa impianti")
    impianti = get_impianti_mappa()
    impianti = impianti[impianti["lat"].notna()] if not impianti.empty else impianti
    if impianti.empty:
        st.info("Nessun impianto è ancora stato posizionato sulla mappa.")
        return
    col1, col2 = st.columns(2)
    with col1:
        f_cliente = st.selectbox("Cliente", ["Tutti"] + sorted({x for x in impianti["cliente"] if x}), key=f"{key_prefix}_vista_cliente")
    with col2:
        f_tipo = st.selectbox("Tipo di impianto", ["Tutti"] + sorted({x for x in impianti["tipologia"] if x}), key=f"{key_prefix}_vista_tipo")
    if f_cliente != "Tutti":
        impianti = impianti[impianti["cliente"] == f_cliente]
    if f_tipo != "Tutti":
        impianti = impianti[impianti["tipologia"] == f_tipo]
    st.caption(f"{len(impianti)} impianti · passa il mouse su un puntino per vedere commessa, impianto, tipo e cliente.")
    disegna_mappa_impianti(impianti, semplice=True)

def render_mappa_impianti(key_prefix, puo_impostare_sede=False):
    """Pagina 'Mappa impianti': dove si trovano gli impianti (uno per commessa con
    indirizzo), con colori per chi è in trasferta; elenco con distanza e mezzo suggerito;
    inserimento/correzione dell'indirizzo di un impianto; impostazione della sede."""
    st.subheader("🗺️ Mappa impianti")
    sede = get_sede_aziendale()
    impianti = get_impianti_mappa()
    if impianti.empty:
        st.info("Nessun impianto ha ancora un indirizzo. Scrivilo qui sotto (o alla creazione della commessa) e comparirà sulla mappa.")
    else:
        col_f1, col_f2, col_f3 = st.columns(3)
        clienti = sorted({x for x in impianti["cliente"] if x})
        tipi = sorted({x for x in impianti["tipologia"] if x})
        with col_f1:
            f_cliente = st.selectbox("Cliente", ["Tutti"] + clienti, key=f"{key_prefix}_mappa_cliente")
        with col_f2:
            f_tipo = st.selectbox("Tipo di impianto", ["Tutti"] + tipi, key=f"{key_prefix}_mappa_tipo")
        with col_f3:
            f_sit = st.selectbox("Situazione", ["Tutti"] + list(COLORI_MAPPA_IMPIANTI.keys()), key=f"{key_prefix}_mappa_situazione")
        vista = impianti
        if f_cliente != "Tutti":
            vista = vista[vista["cliente"] == f_cliente]
        if f_tipo != "Tutti":
            vista = vista[vista["tipologia"] == f_tipo]
        if f_sit != "Tutti":
            vista = vista[vista["situazione"] == f_sit]
        localizzati = vista[vista["lat"].notna()]
        c1, c2, c3 = st.columns(3)
        c1.metric("Impianti sulla mappa", len(localizzati))
        c2.metric("In trasferta ora", int((vista["situazione"] == "In trasferta ora").sum()))
        c3.metric("Senza posizione", int(vista["lat"].isna().sum()))
        if not disegna_mappa_impianti(vista):
            st.warning("Nessun impianto di questa selezione ha ancora una posizione: usa 'Localizza' qui sotto.")
        else:
            st.caption("🔴 trasferta in corso · 🟠 trasferta programmata · 🔵 nessuna trasferta — passa il mouse su un puntino per i dettagli.")
        righe = []
        for _, r in vista.iterrows():
            if r["percorso"] == 1 and r["km"] is not None and pd.notna(r["km"]):
                mezzo = suggerisci_mezzo(r["ore"], True)[0]
                dist = f"{r['km']:.0f} km · {formatta_durata(r['ore'])}"
            elif r["percorso"] == 0:
                mezzo, dist = suggerisci_mezzo(None, False)[0], "nessun percorso in auto"
            else:
                mezzo, dist = "", "da calcolare"
            righe.append({"Commessa": r["commessa"], "Impianto": r["nome_impianto"] or nome_impianto_predefinito(r["tipologia"], r["cliente"]), "Tipo": r["tipologia"], "Cliente": r["cliente"],
                          "Indirizzo": r["indirizzo"], "Dalla sede (auto)": dist, "Mezzo suggerito": mezzo,
                          "Trasferte": (f"{r['situazione']}: {r['operatori']} ({r['periodo']})" if r["operatori"] else r["situazione"]),
                          "Posizione": "✅" if pd.notna(r["lat"]) else "❌ da localizzare"})
        if righe:
            with st.expander(f"📋 Elenco impianti ({len(righe)})", expanded=False):
                st.dataframe(pd.DataFrame(righe), use_container_width=True, hide_index=True)
                st.caption("Il mezzo suggerito si basa solo sul tempo di viaggio in auto (soglie "
                           f"{SOGLIA_VIAGGIO_AUTO_ORE:.0f} h e {SOGLIA_VIAGGIO_AEREO_ORE:.0f} h): non conosce orari di treni e voli né prezzi.")

    mancanti = impianti[impianti["lat"].isna()] if not impianti.empty else impianti
    senza_distanza = impianti[impianti["lat"].notna() & impianti["percorso"].isna()] if not impianti.empty else impianti
    if not mancanti.empty or (not senza_distanza.empty and sede["lat"] is not None):
        st.markdown("**Completa le posizioni**")
        if not mancanti.empty:
            st.caption(f"{len(mancanti)} impianti hanno l'indirizzo ma non ancora la posizione sulla mappa.")
        if st.button("📍 Localizza e calcola le distanze mancanti", key=f"{key_prefix}_mappa_localizza_tutti"):
            barra = st.progress(0.0)
            esiti = []
            da_localizzare = set(mancanti["commessa"])
            da_fare = list(mancanti["commessa"]) + list(senza_distanza["commessa"])
            for i, nome in enumerate(da_fare):
                try:
                    if nome in da_localizzare:
                        localizza_commessa(nome)
                        time.sleep(_PAUSA_NOMINATIM_SECONDI or 0)
                    if get_sede_aziendale()["lat"] is not None:
                        calcola_distanza_sede_commessa(nome)
                except ErroreViaggio as e:
                    esiti.append(f"{nome}: {e}")
                barra.progress((i + 1) / len(da_fare))
            if esiti:
                st.warning("Non completati:\n\n" + "\n\n".join(esiti))
            else:
                notifica_e_ricarica("Localizzazione e distanze completate.")

    st.markdown("---")
    st.markdown("**Indirizzo dell'impianto di una commessa**")
    st.caption("Serve per la mappa e per compilare in automatico indirizzo e distanza quando si programma una trasferta.")
    commessa_imp = selettore_commessa_filtrato(f"{key_prefix}_mappa_imp", key_commessa=f"{key_prefix}_mappa_imp_commessa", etichetta="Commessa")
    if commessa_imp:
        dati = get_dati_impianto(commessa_imp) or {}
        # Dati già presenti nella tabella delle commesse, mostrati qui per non doverli riscrivere
        riga_commessa = " · ".join(x for x in (
            f"Cliente: {dati['cliente']}" if dati.get("cliente") else "", f"Tipo: {dati['tipologia']}" if dati.get("tipologia") else "",
            f"Anno: {dati['anno']}" if dati.get("anno") else "", f"Paese: {dati['paese']}" if dati.get("paese") else "",
            f"Stato: {dati['stato']}" if dati.get("stato") else "") if x)
        if riga_commessa:
            st.info(f"📋 Dalla commessa {commessa_imp} — {riga_commessa}")
        if dati.get("descrizione"):
            st.caption(f"Descrizione commessa: {dati['descrizione']}")
        nome_proposto = dati.get("nome_impianto") or nome_impianto_predefinito(dati.get("tipologia"), dati.get("cliente"))
        nome_imp_in = st.text_input("Nome dell'impianto", value=nome_proposto, key=f"{key_prefix}_mappa_imp_nome_{commessa_imp}",
                                    help="Se non l'hai ancora scritto è proposto dalla commessa (tipo di impianto e cliente): modificalo se serve.")
        indirizzo_in = st.text_input(f"Indirizzo dello stabilimento (via, città, {dati.get('paese') or 'Stato'})", value=dati.get("indirizzo", ""),
                                     key=f"{key_prefix}_mappa_imp_indirizzo_{commessa_imp}",
                                     help="Il Paese della commessa si aggiunge da solo alla ricerca se non lo scrivi.")
        if dati.get("lat") is not None:
            st.caption(f"📍 Posizione trovata: {dati['lat']:.4f}, {dati['lon']:.4f}"
                       + (f" · {dati['km']:.0f} km, {formatta_durata(dati['ore'])} in auto dalla sede" if distanza_sede_valida(dati) and dati.get('percorso') == 1 else ""))
        if st.button("💾 Salva e localizza", key=f"{key_prefix}_mappa_imp_salva"):
            ok, msg = aggiorna_impianto_commessa(commessa_imp, indirizzo_in, nome_imp_in)
            if not ok:
                st.error(msg)
            elif "non è stato localizzato" in msg or "non calcolata" in msg or "senza indirizzo" in msg or "APPROSSIMATA" in msg:
                st.warning(msg)
            else:
                st.success(msg)

    st.markdown("---")
    st.markdown("**Sede aziendale (punto di partenza dei viaggi)**")
    if sede["indirizzo"]:
        st.caption(f"Sede attuale: {sede['indirizzo']}" + ("" if sede["lat"] is not None else " (posizione non trovata)"))
    else:
        st.warning("La sede aziendale non è impostata: senza non si possono calcolare le distanze degli impianti." +
                   ("" if puo_impostare_sede else " Chiedi all'amministratore di impostarla."))
    if puo_impostare_sede:
        nuova_sede = st.text_input("Indirizzo della sede", value=sede["indirizzo"], key=f"{key_prefix}_mappa_sede")
        if st.button("💾 Salva sede", key=f"{key_prefix}_mappa_sede_salva"):
            ok, msg = imposta_sede_aziendale(nuova_sede)
            (st.warning if ok and "APPROSSIMATA" in msg else (st.success if ok else st.error))(msg)

def valida_viaggio(viaggio):
    """Controllo dei dati di viaggio prima del salvataggio. Restituisce (ok, errore)."""
    if not viaggio:
        return True, ""
    try:
        ore = float(viaggio.get("ore_teoriche") or 0)
        km = float(viaggio.get("km") or 0)
    except (TypeError, ValueError):
        return False, "Le ore di viaggio previste devono essere un numero."
    if ore < 0 or km < 0:
        return False, "Ore e chilometri di viaggio non possono essere negativi."
    if ore > ORE_MAX_VIAGGIO:
        return False, f"Le ore di viaggio previste sembrano troppe (massimo {ORE_MAX_VIAGGIO:.0f})."
    return True, ""

def _scrivi_viaggio(cursore, trasferta_id, viaggio):
    """Salva (o azzera, se viaggio è vuoto) la parte 'viaggio previsto' di una trasferta.
    Le ore effettive non si toccano mai da qui. Il flag 'da pagare' (le ore effettive si
    aggiungono al cartellino) è indipendente dalla stima: può esserci senza ore previste."""
    da_pagare = 1 if (viaggio and viaggio.get("da_pagare")) else 0
    cursore.execute("UPDATE trasferte SET viaggio_da_pagare=? WHERE id=?", (da_pagare, trasferta_id))
    _svuota_cache_ore_viaggio()
    if viaggio and float(viaggio.get("ore_teoriche") or 0) > 0:
        pdt = viaggio.get("partenza_dt")
        cursore.execute("""UPDATE trasferte SET viaggio_partenza=?, viaggio_destinazione=?, viaggio_partenza_dt=?, viaggio_km=?,
                                  viaggio_ore_andata=?, viaggio_andata_ritorno=?, viaggio_ore_teoriche=? WHERE id=?""",
                        (str(viaggio.get("partenza") or "").strip(), str(viaggio.get("destinazione") or "").strip(),
                         pdt.isoformat(timespec="minutes") if hasattr(pdt, "isoformat") else (pdt or None),
                         float(viaggio.get("km") or 0), float(viaggio.get("ore_andata") or 0),
                         1 if viaggio.get("andata_ritorno", True) else 0, float(viaggio["ore_teoriche"]), trasferta_id))
    else:
        cursore.execute("""UPDATE trasferte SET viaggio_partenza=NULL, viaggio_destinazione=NULL, viaggio_partenza_dt=NULL, viaggio_km=NULL,
                                  viaggio_ore_andata=NULL, viaggio_andata_ritorno=1, viaggio_ore_teoriche=NULL WHERE id=?""", (trasferta_id,))

@st.cache_data(ttl=30)
def get_ore_viaggio_da_pagare_mese(anno, mese):
    """{(dipendente, giorno): ore} delle ore di viaggio EFFETTIVE da aggiungere al
    cartellino nel mese indicato: solo le trasferte con l'opzione 'da pagare' attiva e
    con le ore effettive già indicate dall'operatore. Tutte le ore di una trasferta sono
    attribuite al suo PRIMO giorno (scelta di Marco), quindi il mese è quello di
    data_inizio. Una sola query per tutti i dipendenti, in cache 30 secondi."""
    primo = datetime.date(anno, mese, 1).isoformat()
    ultimo = datetime.date(anno, mese, calendar.monthrange(anno, mese)[1]).isoformat()
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("""SELECT dipendente, data_inizio, viaggio_ore_effettive FROM trasferte
                     WHERE viaggio_da_pagare = 1 AND viaggio_ore_effettive > 0 AND data_inizio >= ? AND data_inizio <= ?""", (primo, ultimo))
        righe = c.fetchall()
    mappa = {}
    for dipendente, data_inizio, ore in righe:
        try:
            giorno = datetime.date.fromisoformat(str(data_inizio)[:10])
        except ValueError:
            continue
        mappa[(dipendente, giorno)] = round(mappa.get((dipendente, giorno), 0.0) + float(ore), 2)
    return mappa

def _svuota_cache_ore_viaggio():
    get_ore_viaggio_da_pagare_mese.clear()

def imposta_ore_viaggio_effettive(trasferta_id, dipendente, ore):
    """Registra sulla trasferta le ore di viaggio effettive (totale, andata e ritorno)
    indicate dall'operatore. Vale per qualsiasi trasferta dell'operatore, anche già
    conclusa o con rapporto già consegnato (recupero retroattivo). Restituisce (ok, errore)."""
    try:
        ore = float(ore)
    except (TypeError, ValueError):
        return False, "Le ore di viaggio devono essere un numero."
    if ore <= 0 or ore > ORE_MAX_VIAGGIO:
        return False, f"Le ore di viaggio devono essere maggiori di zero e al massimo {ORE_MAX_VIAGGIO:.0f}."
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("UPDATE trasferte SET viaggio_ore_effettive=?, viaggio_ore_effettive_il=? WHERE id=? AND dipendente=?",
                  (round(ore, 2), datetime.date.today().isoformat(), trasferta_id, dipendente))
        modificate = c.rowcount
        conn.commit()
    _svuota_cache_ore_viaggio()
    if modificate == 0:
        return False, "Trasferta non trovata tra le tue."
    return True, ""

def get_trasferte_senza_ore_viaggio(dipendente):
    """Trasferte dell'operatore con almeno un report intervento già consegnato ma senza
    ore di viaggio effettive: servono a completare a posteriori i rapporti passati."""
    with db_connect() as conn:
        return pd.read_sql("""SELECT t.id AS ID, t.data_inizio AS Dal, t.data_fine AS Al, t.cliente AS Cliente,
                                     t.viaggio_ore_teoriche AS 'Ore viaggio previste'
                              FROM trasferte t
                              WHERE t.dipendente = ? AND t.viaggio_ore_effettive IS NULL
                                AND EXISTS (SELECT 1 FROM report_interventi r WHERE r.trasferta_id = t.id)
                              ORDER BY t.data_inizio DESC, t.id DESC""", conn, params=(dipendente,))

def render_stima_viaggio(key_prefix, iniziale=None, destinazione_trasferta="", data_default=None, impianto=None):
    """Blocco 'Viaggio previsto' del modulo trasferta: punto di partenza, destinazione,
    giorno e ora di partenza, andata e ritorno; calcola km, ore, arrivo e giorni, mostra
    la mappa e un link a Google Maps, e lascia correggere a mano le ore totali (per
    treno, aereo o stime diverse). Restituisce il dizionario da salvare con la trasferta
    (vedi crea_trasferta/aggiorna_trasferta) oppure None se non c'è nessun viaggio previsto.
    'impianto' (facoltativo, da get_dati_impianto) è l'impianto della commessa scelta: se la
    destinazione è proprio l'indirizzo dell'impianto e si parte dalla sede aziendale, la
    distanza già salvata sulla commessa viene usata senza ricalcolarla."""
    iniziale = iniziale or {}
    sede = get_sede_aziendale()
    st.markdown("**🧭 Viaggio previsto (stima teorica)**")
    st.caption("Percorso in auto da OpenStreetMap, senza traffico né orari: per treno, aereo o un tempo diverso correggi le ore a mano. "
               "Le ore effettive le indica l'operatore nel report della trasferta.")
    k = f"{key_prefix}_viaggio"
    col_a, col_b = st.columns(2)
    with col_a:
        partenza = st.text_input("📍 Punto di partenza", value=iniziale.get("partenza", "") or sede["indirizzo"], key=f"{k}_partenza",
                                 placeholder="es. Via ..., Borgoricco, Italia")
    with col_b:
        destinazione_scritta = st.text_input("🏁 Destinazione", value=iniziale.get("destinazione", ""), key=f"{k}_destinazione",
                                             placeholder="vuoto = Indirizzo e Stato della trasferta")
    destinazione = (destinazione_scritta or "").strip() or (destinazione_trasferta or "").strip()
    pdt_iniziale = iniziale.get("partenza_dt")
    col_c, col_d, col_e = st.columns(3)
    with col_c:
        giorno_partenza = st.date_input("📅 Giorno di partenza", value=(pdt_iniziale.date() if pdt_iniziale else (data_default or datetime.date.today())), key=f"{k}_giorno")
    with col_d:
        ora_partenza = st.time_input("🕕 Ora di partenza", value=(pdt_iniziale.time() if pdt_iniziale else datetime.time(6, 0)), key=f"{k}_ora")
    with col_e:
        andata_ritorno = st.checkbox("Andata e ritorno", value=bool(iniziale.get("andata_ritorno", True)), key=f"{k}_ar")
    partenza_dt = datetime.datetime.combine(giorno_partenza, ora_partenza) if giorno_partenza and ora_partenza else None

    chiave_stima, chiave_ver = f"{k}_stima", f"{k}_ver"
    # Partenza = sede e destinazione = indirizzo dell'impianto della commessa: distanza già nota.
    dati_noti = None
    if (impianto and impianto.get("lat") is not None and sede["lat"] is not None and not (destinazione_scritta or "").strip()
            and partenza.strip().casefold() == sede["indirizzo"].casefold()):
        dati_noti = assicura_distanza_sede(impianto["commessa"])
        if not (dati_noti and distanza_sede_valida(dati_noti, sede)):
            dati_noti = None
    if dati_noti and dati_noti["percorso"] == 1:
        st.caption(f"📌 Distanza dalla sede già calcolata per questo impianto: **{dati_noti['km']:.0f} km**, "
                   f"**{formatta_durata(dati_noti['ore'])}** in auto all'andata (nessun nuovo calcolo necessario).")
    elif dati_noti and dati_noti["percorso"] == 0:
        st.caption("📌 Dalla sede a questo impianto non c'è un percorso in auto.")
    if st.button("🧭 Calcola tempo di viaggio", key=f"{k}_calcola"):
        try:
            if dati_noti and dati_noti["percorso"] == 1:
                ore_a = float(dati_noti["ore"])
                st.session_state[chiave_stima] = {
                    "km": float(dati_noti["km"]), "ore_andata": ore_a, "ore_totali": round(ore_a * (2 if andata_ritorno else 1), 2),
                    "andata_ritorno": bool(andata_ritorno),
                    "arrivo": (partenza_dt + datetime.timedelta(hours=ore_a)) if partenza_dt else None,
                    "giorni": giorni_di_viaggio(partenza_dt, ore_a),
                    "da": (sede["lat"], sede["lon"]), "a": (dati_noti["lat"], dati_noti["lon"]),
                }
            elif dati_noti and dati_noti["percorso"] == 0:
                raise ErroreNessunPercorso("Nessun percorso in auto trovato tra la sede e l'impianto (servono traghetto o aereo): inserisci le ore a mano.")
            else:
                st.session_state[chiave_stima] = stima_viaggio(partenza, destinazione, partenza_dt, andata_ritorno)
            st.session_state[chiave_ver] = st.session_state.get(chiave_ver, 0) + 1
        except ErroreViaggio as e:
            st.session_state.pop(chiave_stima, None)
            st.error(str(e))
            if isinstance(e, ErroreNessunPercorso):
                st.info(f"💡 Mezzo suggerito: **{suggerisci_mezzo(None, False)[0]}** — {suggerisci_mezzo(None, False)[1]}")
    stima = st.session_state.get(chiave_stima)
    if stima:
        col1, col2, col3, col4 = st.columns(4)
        col1.metric("Distanza", f"{stima['km']:.0f} km")
        col2.metric("Andata", formatta_durata(stima["ore_andata"]))
        col3.metric("Totale", formatta_durata(stima["ore_totali"]))
        col4.metric("Giorni di viaggio", stima["giorni"])
        if stima["arrivo"]:
            st.caption(f"Arrivo previsto all'andata: {stima['arrivo'].strftime('%d/%m/%Y %H:%M')}")
        mezzo_sugg, motivo_sugg = suggerisci_mezzo(stima["ore_andata"], True)
        st.info(f"💡 Mezzo suggerito: **{mezzo_sugg}** — {motivo_sugg}")
        try:
            st.map(pd.DataFrame({"lat": [stima["da"][0], stima["a"][0]], "lon": [stima["da"][1], stima["a"][1]]}))
        except Exception:
            pass
    if partenza.strip() and destinazione:
        st.markdown(f"[🗺️ Apri il percorso su Google Maps]({url_google_maps(partenza, destinazione)})")

    da_pagare = st.checkbox("💶 Aggiungi le ore di viaggio effettive al cartellino (pagate come ore di lavoro)",
                            value=bool(iniziale.get("da_pagare", False)), key=f"{k}_da_pagare",
                            help="Spunta se l'operatore NON timbra durante il viaggio: le ore indicate nel report vengono aggiunte al cartellino, tutte nel primo giorno della trasferta. "
                                 "Se invece timbra Ingresso/Uscita anche in viaggio, lascia vuoto: sono già nelle ore timbrate e contarle di nuovo le pagherebbe due volte.")
    # Ore totali modificabili: la chiave cambia a ogni nuovo calcolo, così il campo si riallinea al valore calcolato.
    valore_ore = stima["ore_totali"] if stima else float(iniziale.get("ore_teoriche") or 0.0)
    ore_totali = st.number_input("Ore di viaggio previste (totale, modificabili)", min_value=0.0, max_value=ORE_MAX_VIAGGIO, step=0.25,
                                 value=float(valore_ore), key=f"{k}_ore_{st.session_state.get(chiave_ver, 0)}")
    if (not ore_totali or ore_totali <= 0) and not da_pagare:
        return None
    return {
        "partenza": partenza.strip(), "destinazione": destinazione, "partenza_dt": partenza_dt,
        "km": stima["km"] if stima else float(iniziale.get("km") or 0.0),
        "ore_andata": stima["ore_andata"] if stima else float(iniziale.get("ore_andata") or 0.0),
        "andata_ritorno": andata_ritorno, "ore_teoriche": float(ore_totali or 0.0), "da_pagare": bool(da_pagare),
    }

def valida_trasferta(dipendente, data_inizio, data_fine, commessa, mezzi_selezionati, dettaglio_auto, dettaglio_treno, dettaglio_aereo):
    """Validazione dati di una trasferta prima del salvataggio. Restituisce (ok, errore)."""
    if not dipendente:
        return False, "Seleziona un operatore."
    if not commessa:
        return False, "Seleziona la commessa su cui si baserà la trasferta (serve a determinare il cliente)."
    if data_fine < data_inizio:
        return False, "La data di fine trasferta non può essere precedente alla data di inizio."
    if not mezzi_selezionati:
        return False, "Seleziona almeno un mezzo di trasporto."
    if "Auto" in mezzi_selezionati and not str(dettaglio_auto or "").strip():
        return False, "Inserisci la targa dell'auto."
    if "Treno" in mezzi_selezionati and not str(dettaglio_treno or "").strip():
        return False, "Inserisci il numero del treno."
    if "Aereo" in mezzi_selezionati and not str(dettaglio_aereo or "").strip():
        return False, "Inserisci i dati del volo (almeno il numero) oppure spunta «Volo ancora da prenotare»."
    return True, ""

def _errore_database_leggibile(azione, e):
    """Messaggio da mostrare (invece di far andare in errore l'intera pagina) quando il
    database rifiuta un'operazione: tipo e testo dell'errore, così si capisce la causa."""
    testo = " ".join(str(e).split())[:300]
    return f"Impossibile {azione}: errore del database ({type(e).__name__}: {testo}). Riprova; se si ripete segnala questo messaggio."

def _dati_volo_noleggio_per_salvataggio(mezzi, dati_volo, dati_noleggio, dettaglio_aereo, dettaglio_noleggio):
    """Se ci sono dati strutturati (e il mezzo è selezionato) il riassunto prende il posto del
    testo libero; se il mezzo non è selezionato i dati non si salvano."""
    if "Aereo" not in mezzi:
        dati_volo = None
    elif dati_volo is not None:
        dati_volo = pulisci_dati_volo(dati_volo)
        dettaglio_aereo = riassunto_volo(dati_volo)
    if "Auto a noleggio" not in mezzi:
        dati_noleggio = None
    elif dati_noleggio is not None:
        dati_noleggio = pulisci_dati_noleggio(dati_noleggio)
        dettaglio_noleggio = riassunto_noleggio(dati_noleggio)
    return dati_volo, dati_noleggio, dettaglio_aereo, dettaglio_noleggio

def crea_trasferta(dipendente, data_inizio, data_fine, commessa, stato, indirizzo, albergo, mezzi_selezionati,
                    dettaglio_auto, auto_propria, dettaglio_treno, dettaglio_aereo, dettaglio_auto_noleggio,
                    note, creata_da, viaggio=None, dati_volo=None, dati_noleggio=None):
    """Programma una nuova trasferta per un operatore, su una commessa (da cui si
    ricava il cliente), con uno o più mezzi di trasporto insieme (es. aereo per
    arrivare + auto a noleggio per muoversi sul posto). 'viaggio' (facoltativo) è il
    viaggio previsto, vedi render_stima_viaggio. 'dati_volo' e 'dati_noleggio' (facoltativi) sono i
    dati strutturati di volo e auto a noleggio: se presenti il riassunto sostituisce il testo
    libero. Restituisce (ok, errore)."""
    dati_volo, dati_noleggio, dettaglio_aereo, dettaglio_auto_noleggio = _dati_volo_noleggio_per_salvataggio(
        mezzi_selezionati, dati_volo, dati_noleggio, dettaglio_aereo, dettaglio_auto_noleggio)
    ok, errore = valida_trasferta(dipendente, data_inizio, data_fine, commessa, mezzi_selezionati,
                                   dettaglio_auto, dettaglio_treno, dettaglio_aereo)
    if not ok:
        return False, errore
    for controllo in (valida_dati_volo(dati_volo), valida_dati_noleggio(dati_noleggio), valida_viaggio(viaggio)):
        if not controllo[0]:
            return False, controllo[1]
    try:
        cliente = get_cliente_commessa(commessa)
    except Exception as e:
        return False, _errore_database_leggibile("salvare la trasferta", e)
    valori = {
        "dipendente": dipendente, "data_inizio": data_inizio.isoformat(), "data_fine": data_fine.isoformat(),
        "commessa": commessa, "cliente": cliente,
        "stato": str(stato or "").strip(), "indirizzo": str(indirizzo or "").strip(), "albergo": str(albergo or "").strip(),
        "mezzi": ",".join(mezzi_selezionati),
        "dettaglio_auto": str(dettaglio_auto or "").strip() if "Auto" in mezzi_selezionati else "",
        "auto_propria": 1 if (auto_propria and "Auto" in mezzi_selezionati) else 0,
        "dettaglio_treno": str(dettaglio_treno or "").strip() if "Treno" in mezzi_selezionati else "",
        "dettaglio_aereo": str(dettaglio_aereo or "").strip() if "Aereo" in mezzi_selezionati else "",
        "dettaglio_auto_noleggio": str(dettaglio_auto_noleggio or "").strip() if "Auto a noleggio" in mezzi_selezionati else "",
        "dati_volo": _json_dati(dati_volo), "dati_noleggio": _json_dati(dati_noleggio),
        "note": str(note or "").strip(), "creata_da": creata_da, "data_creazione": datetime.date.today().isoformat(),
    }
    # Colonne vecchie: un database creato con una versione precedente del programma ha
    # ancora le colonne 'mezzo', 'dettaglio_mezzo', 'cliente_luogo', e 'mezzo' può essere
    # NOT NULL senza valore predefinito (SQLite non permette di togliere il vincolo): in
    # quel caso l'INSERT fallisce con "NOT NULL constraint failed: trasferte.mezzo".
    # Quando succede si riprova compilando anche quella colonna (mezzo = i mezzi scelti,
    # le altre vuote), senza dover modificare la tabella.
    legacy_noti = {"mezzo": valori["mezzi"], "dettaglio_mezzo": "", "cliente_luogo": cliente or ""}
    ultimo_errore = None
    for _tentativo in range(6):
        try:
            with db_connect() as conn:
                c = conn.cursor()
                colonne = list(valori.keys())
                c.execute(f"INSERT INTO trasferte ({', '.join(colonne)}) VALUES ({', '.join('?' * len(colonne))})",
                          tuple(valori[col] for col in colonne))
                if viaggio:
                    _scrivi_viaggio(c, c.lastrowid, viaggio)
                conn.commit()
            return True, ""
        except Exception as e:
            ultimo_errore = e
            m = re.search(r"NOT NULL constraint failed: trasferte\.(\w+)", str(e))
            if not m or m.group(1) in valori:
                break
            valori[m.group(1)] = legacy_noti.get(m.group(1), "")   # colonna vecchia obbligatoria: la compila e riprova
    return False, _errore_database_leggibile("salvare la trasferta", ultimo_errore)

def get_trasferte_dettaglio():
    """Tutte le trasferte programmate, più recenti prima, per la tabella riassuntiva
    di chi gestisce l'area Service."""
    with db_connect() as conn:
        df = pd.read_sql("""SELECT id AS ID, dipendente AS Dipendente, data_inizio AS Dal, data_fine AS Al,
                                    commessa AS Commessa, cliente AS Cliente, stato AS Stato, indirizzo AS Indirizzo,
                                    albergo AS Albergo, mezzi AS Mezzi, dettaglio_auto AS Targa,
                                    CASE WHEN auto_propria=1 THEN 'Sì' ELSE 'No' END AS 'Auto propria',
                                    dettaglio_treno AS 'Numero treno', dettaglio_aereo AS 'Volo',
                                    dettaglio_auto_noleggio AS 'Auto a noleggio', note AS Note, creata_da AS 'Programmata da',
                                    (SELECT COUNT(*) FROM report_interventi r WHERE r.trasferta_id = trasferte.id) AS 'Rapporti ricevuti',
                                    viaggio_partenza AS 'Viaggio da', viaggio_ore_teoriche AS 'Ore viaggio previste',
                                    viaggio_ore_effettive AS 'Ore viaggio effettive',
                                    CASE WHEN viaggio_da_pagare=1 THEN 'Sì' ELSE 'No' END AS 'Viaggio nel cartellino'
                             FROM trasferte ORDER BY data_inizio DESC, id DESC""", conn)
    for col in ("Ore viaggio previste", "Ore viaggio effettive"):
        df[col] = pd.to_numeric(df[col], errors="coerce")      # colonna tutta vuota = oggetti None: la rende numerica
    df["Scostamento viaggio (h)"] = (df["Ore viaggio effettive"] - df["Ore viaggio previste"]).round(2)
    return df

@st.cache_data(ttl=60)
def ha_trasferte(dipendente):
    """True se il dipendente ha almeno una trasferta programmata (anche passata): serve a
    mostrare la voce 'Rapporto di intervento' solo a chi può averne bisogno. In cache 60 s."""
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("SELECT 1 FROM trasferte WHERE LOWER(TRIM(dipendente)) = LOWER(TRIM(?)) LIMIT 1", (dipendente,))
        return c.fetchone() is not None

def get_trasferte_dipendente(dipendente):
    """Trasferte di un singolo dipendente (per la tendina del report intervento),
    più recenti prima. Include anche l'indirizzo, così il report intervento può
    precompilare da sola il campo 'Cliente/Luogo' invece di farlo riscrivere a mano."""
    with db_connect() as conn:
        df = pd.read_sql("""SELECT id AS ID, data_inizio AS Dal, data_fine AS Al, cliente AS Cliente, stato AS Stato,
                                    indirizzo AS Indirizzo, viaggio_ore_teoriche AS 'Ore viaggio previste',
                                    viaggio_ore_effettive AS 'Ore viaggio effettive'
                             FROM trasferte WHERE LOWER(TRIM(dipendente)) = LOWER(TRIM(?)) ORDER BY data_inizio DESC, id DESC""",
                          conn, params=(dipendente,))
    for col in ("Ore viaggio previste", "Ore viaggio effettive"):
        df[col] = pd.to_numeric(df[col], errors="coerce")
    return df


def get_trasferta_by_id(trasferta_id):
    """Tutti i dati grezzi di una trasferta (per precompilare il modulo di modifica
    con i valori attualmente salvati). Restituisce un dizionario, oppure None se
    l'id non esiste."""
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("""SELECT dipendente, data_inizio, data_fine, commessa, stato, indirizzo, albergo, mezzi,
                            dettaglio_auto, auto_propria, dettaglio_treno, dettaglio_aereo, dettaglio_auto_noleggio, note,
                            viaggio_partenza, viaggio_destinazione, viaggio_partenza_dt, viaggio_km, viaggio_ore_andata,
                            viaggio_andata_ritorno, viaggio_ore_teoriche, viaggio_ore_effettive, viaggio_da_pagare,
                            dati_volo, dati_noleggio
                     FROM trasferte WHERE id = ?""", (trasferta_id,))
        riga = c.fetchone()
    if not riga:
        return None
    (dipendente, data_inizio, data_fine, commessa, stato, indirizzo, albergo, mezzi,
     dettaglio_auto, auto_propria, dettaglio_treno, dettaglio_aereo, dettaglio_auto_noleggio, note,
     v_partenza, v_destinazione, v_partenza_dt, v_km, v_ore_andata, v_ar, v_ore_teoriche, v_ore_effettive, v_da_pagare,
     json_volo, json_noleggio) = riga
    try:
        v_dt = datetime.datetime.fromisoformat(str(v_partenza_dt)) if v_partenza_dt else None
    except ValueError:
        v_dt = None
    return {
        "viaggio": ({"partenza": v_partenza or "", "destinazione": v_destinazione or "", "partenza_dt": v_dt,
                     "km": v_km or 0.0, "ore_andata": v_ore_andata or 0.0, "andata_ritorno": bool(v_ar) if v_ar is not None else True,
                     "ore_teoriche": v_ore_teoriche or 0.0, "da_pagare": bool(v_da_pagare)} if (v_ore_teoriche or v_da_pagare) else None),
        "ore_viaggio_effettive": v_ore_effettive,
        "dipendente": dipendente,
        "data_inizio": datetime.date.fromisoformat(str(data_inizio)[:10]),
        "data_fine": datetime.date.fromisoformat(str(data_fine)[:10]),
        "commessa": commessa or "",
        "stato": stato or "",
        "indirizzo": indirizzo or "",
        "albergo": albergo or "",
        "mezzi": [m for m in (mezzi or "").split(",") if m],
        "dettaglio_auto": dettaglio_auto or "",
        "auto_propria": bool(auto_propria),
        "dettaglio_treno": dettaglio_treno or "",
        "dettaglio_aereo": dettaglio_aereo or "",
        "dettaglio_auto_noleggio": dettaglio_auto_noleggio or "",
        "dati_volo": _leggi_json_dati(json_volo),
        "dati_noleggio": _leggi_json_dati(json_noleggio),
        "note": note or "",
    }


def aggiorna_trasferta(trasferta_id, dipendente, data_inizio, data_fine, commessa, stato, indirizzo, albergo,
                        mezzi_selezionati, dettaglio_auto, auto_propria, dettaglio_treno, dettaglio_aereo,
                        dettaglio_auto_noleggio, note, viaggio="invariato", dati_volo=None, dati_noleggio=None):
    """Modifica una trasferta già programmata, ad esempio per correggere un errore di
    data, indirizzo, albergo o mezzo scoperto dopo la creazione. A differenza della
    cancellazione, la modifica è permessa anche se la trasferta ha già un report
    intervento collegato (il report resta comunque associato tramite l'id). Il
    dipendente non è modificabile da qui: se serve cambiare operatore conviene
    eliminare la trasferta (se non ha ancora un report collegato) e ricrearla.
    Restituisce (ok, errore)."""
    dati_volo, dati_noleggio, dettaglio_aereo, dettaglio_auto_noleggio = _dati_volo_noleggio_per_salvataggio(
        mezzi_selezionati, dati_volo, dati_noleggio, dettaglio_aereo, dettaglio_auto_noleggio)
    ok, errore = valida_trasferta(dipendente, data_inizio, data_fine, commessa, mezzi_selezionati,
                                   dettaglio_auto, dettaglio_treno, dettaglio_aereo)
    if not ok:
        return False, errore
    for controllo in (valida_dati_volo(dati_volo), valida_dati_noleggio(dati_noleggio)):
        if not controllo[0]:
            return False, controllo[1]
    if viaggio != "invariato":
        ok, errore = valida_viaggio(viaggio)
        if not ok:
            return False, errore
    try:
        cliente = get_cliente_commessa(commessa)
        with db_connect() as conn:
            c = conn.cursor()
            c.execute("""UPDATE trasferte SET data_inizio=?, data_fine=?, commessa=?, cliente=?, stato=?, indirizzo=?,
                                albergo=?, mezzi=?, dettaglio_auto=?, auto_propria=?, dettaglio_treno=?, dettaglio_aereo=?,
                                dettaglio_auto_noleggio=?, dati_volo=?, dati_noleggio=?, note=? WHERE id=?""",
                      (data_inizio.isoformat(), data_fine.isoformat(), commessa, cliente,
                       str(stato or "").strip(), str(indirizzo or "").strip(), str(albergo or "").strip(),
                       ",".join(mezzi_selezionati),
                       str(dettaglio_auto or "").strip() if "Auto" in mezzi_selezionati else "",
                       1 if (auto_propria and "Auto" in mezzi_selezionati) else 0,
                       str(dettaglio_treno or "").strip() if "Treno" in mezzi_selezionati else "",
                       str(dettaglio_aereo or "").strip() if "Aereo" in mezzi_selezionati else "",
                       str(dettaglio_auto_noleggio or "").strip() if "Auto a noleggio" in mezzi_selezionati else "",
                       _json_dati(dati_volo), _json_dati(dati_noleggio),
                       str(note or "").strip(), trasferta_id))
            righe_modificate = c.rowcount
            _svuota_cache_ore_viaggio()          # la data di inizio potrebbe essere cambiata
            if righe_modificate and viaggio != "invariato":     # None = nessun viaggio previsto (azzera la stima)
                _scrivi_viaggio(c, trasferta_id, viaggio)
            conn.commit()
    except Exception as e:
        return False, _errore_database_leggibile("modificare la trasferta", e)
    if righe_modificate == 0:
        return False, "Trasferta non trovata (potrebbe essere stata eliminata nel frattempo)."
    return True, ""

def elimina_trasferta(trasferta_id):
    """Elimina una trasferta programmata, ma solo se non ha già un report intervento
    collegato (altrimenti chiede di eliminare prima quello). Restituisce (ok, errore)."""
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("SELECT COUNT(*) FROM report_interventi WHERE trasferta_id = ?", (trasferta_id,))
        if c.fetchone()[0] > 0:
            return False, "Questa trasferta ha già un report intervento collegato: elimina prima quello."
        c.execute("DELETE FROM trasferte WHERE id = ?", (trasferta_id,))
        conn.commit()
    _svuota_cache_ore_viaggio()
    return True, ""

def aggiorna_costi_trasferta(trasferta_id, costo_alloggio, costo_trasporto):
    """Aggiorna il costo di alloggio e trasporto di una trasferta già programmata
    (inserito a mano da chi gestisce l'area Costi): il costo del personale non si
    imposta qui, si calcola sempre in automatico dalle ore effettivamente
    lavorate nel periodo della trasferta - vedi get_costi_trasferte. Restituisce
    (ok, errore)."""
    try:
        costo_alloggio = float(costo_alloggio)
        costo_trasporto = float(costo_trasporto)
    except (TypeError, ValueError):
        return False, "Costo alloggio e costo trasporto devono essere numeri."
    if costo_alloggio < 0 or costo_trasporto < 0:
        return False, "I costi non possono essere negativi."
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("UPDATE trasferte SET costo_alloggio=?, costo_trasporto=? WHERE id=?",
                  (costo_alloggio, costo_trasporto, trasferta_id))
        righe_modificate = c.rowcount
        conn.commit()
    if righe_modificate == 0:
        return False, "Trasferta non trovata (potrebbe essere stata eliminata nel frattempo)."
    return True, ""

def comprimi_immagine_upload(uploaded_file, max_dimensione=1600, qualita=80):
    """Ridimensiona e comprime una foto caricata (JPEG) prima di salvarla nel
    database, per non appesantirlo troppo: soprattutto su un database esterno come
    Turso, foto non compresse potrebbero esaurire rapidamente lo spazio disponibile."""
    if not PIL_AVAILABLE:
        return uploaded_file.getvalue()
    immagine = PIL_Image.open(uploaded_file)
    if immagine.mode not in ("RGB",):
        immagine = immagine.convert("RGB")
    larghezza, altezza = immagine.size
    lato_massimo = max(larghezza, altezza)
    if lato_massimo > max_dimensione:
        fattore = max_dimensione / lato_massimo
        immagine = immagine.resize((int(larghezza * fattore), int(altezza * fattore)))
    buffer_immagine = BytesIO()
    immagine.save(buffer_immagine, format="JPEG", quality=qualita)
    return buffer_immagine.getvalue()

def calcola_ore_lavorate_periodo(df, dipendente, data_inizio, data_fine):
    """Ore effettivamente lavorate da un dipendente tra data_inizio e data_fine
    (estremi inclusi), calcolate dalle sue timbrature reali (coppie Ingresso/Uscita)
    invece di farle inserire a mano nel report intervento."""
    giornaliero = compute_daily_work(df)
    if giornaliero.empty:
        return 0.0
    filtrato = giornaliero[(giornaliero["Dipendente"] == dipendente) &
                            (giornaliero["Data"] >= data_inizio) & (giornaliero["Data"] <= data_fine)]
    return round(float(filtrato["Ore_lavorate"].sum()), 2) if not filtrato.empty else 0.0

def salva_report_intervento(trasferta_id, dipendente, cliente_luogo, descrizione, ore_lavoro, commessa, fase, foto_caricate, data_intervento=None, ore_viaggio=None):
    """Salva il report di un intervento (testo + eventuali foto compresse) per una
    trasferta del dipendente. Le ore di lavoro sono calcolate dal chiamante dalle
    timbrature reali (vedi calcola_ore_lavorate_periodo), non inserite a mano. Se
    viene indicato un giorno dell'intervento, deve rientrare nel periodo Dal/Al della
    trasferta selezionata: altrimenti le ore calcolate finirebbero per riferirsi a un
    giorno che non c'entra nulla con quella trasferta. ore_viaggio (facoltativo) sono le
    ore di viaggio effettive di tutta la trasferta (andata e ritorno): se indicate (>0)
    vengono salvate anche sulla trasferta. Restituisce (ok, errore)."""
    if not descrizione or not str(descrizione).strip():
        return False, "Inserisci una descrizione del lavoro svolto."
    if ore_viaggio:
        try:
            if not (0 < float(ore_viaggio) <= ORE_MAX_VIAGGIO):
                raise ValueError
        except (TypeError, ValueError):
            return False, f"Le ore di viaggio devono essere maggiori di zero e al massimo {ORE_MAX_VIAGGIO:.0f}."
    with db_connect() as conn:
        c = conn.cursor()
        if data_intervento is not None:
            data_intervento_iso = data_intervento.isoformat() if hasattr(data_intervento, "isoformat") else str(data_intervento)
            c.execute("SELECT data_inizio, data_fine FROM trasferte WHERE id = ?", (trasferta_id,))
            riga_trasferta = c.fetchone()
            if riga_trasferta:
                data_inizio_trasferta, data_fine_trasferta = riga_trasferta
                if data_intervento_iso < data_inizio_trasferta or data_intervento_iso > data_fine_trasferta:
                    return False, (f"Il giorno dell'intervento ({data_intervento_iso}) deve rientrare nel periodo della "
                                   f"trasferta selezionata ({data_inizio_trasferta} → {data_fine_trasferta}).")
        c.execute("""INSERT INTO report_interventi
                     (trasferta_id, dipendente, cliente_luogo, descrizione, ore_lavoro, commessa, fase, data_intervento, data_creazione, ore_viaggio)
                     VALUES (?,?,?,?,?,?,?,?,?,?)""",
                  (trasferta_id, dipendente, str(cliente_luogo or "").strip(), str(descrizione).strip(),
                   float(ore_lavoro) if ore_lavoro else 0.0, commessa, fase,
                   data_intervento.isoformat() if hasattr(data_intervento, "isoformat") else data_intervento,
                   datetime.date.today().isoformat(), round(float(ore_viaggio), 2) if ore_viaggio else None))
        report_id = c.lastrowid
        if ore_viaggio:
            c.execute("UPDATE trasferte SET viaggio_ore_effettive=?, viaggio_ore_effettive_il=? WHERE id=?",
                      (round(float(ore_viaggio), 2), datetime.date.today().isoformat(), trasferta_id))
            _svuota_cache_ore_viaggio()
        oggi_str = datetime.date.today().isoformat()
        for foto in (foto_caricate or []):
            dati_foto = comprimi_immagine_upload(foto)
            c.execute("INSERT INTO report_interventi_foto (report_id, nome_file, foto, data_caricamento) VALUES (?,?,?,?)",
                      (report_id, foto.name, dati_foto, oggi_str))
        conn.commit()
    return True, ""

def get_report_interventi_dettaglio(dipendente=None, area=None):
    """Report interventi (con dati della trasferta collegata e numero di foto
    allegate), filtrabili per dipendente o per area."""
    query = """SELECT r.id AS ID, r.dipendente AS Dipendente, t.data_inizio AS 'Trasferta dal', t.data_fine AS 'Trasferta al',
                      r.cliente_luogo AS 'Cliente/Luogo', r.descrizione AS Descrizione, r.data_intervento AS 'Giorno intervento',
                      r.ore_lavoro AS 'Ore lavoro', r.commessa AS Commessa, r.fase AS Fase, r.data_creazione AS 'Data report',
                      (SELECT COUNT(*) FROM report_interventi_foto f WHERE f.report_id = r.id) AS 'N. foto'
               FROM report_interventi r LEFT JOIN trasferte t ON r.trasferta_id = t.id"""
    condizioni, parametri = [], []
    if dipendente:
        condizioni.append("LOWER(TRIM(r.dipendente)) = LOWER(TRIM(?))")      # tollera maiuscole/spazi diversi nel nome
        parametri.append(dipendente)
    if area and area != "Tutte le aree":
        mappa_aree = get_users_area_map()
        dipendenti_area = [nome for nome, area_nome in mappa_aree.items() if area_nome == area]
        if not dipendenti_area:
            return pd.DataFrame(columns=["ID", "Dipendente", "Trasferta dal", "Trasferta al", "Cliente/Luogo",
                                          "Descrizione", "Giorno intervento", "Ore lavoro", "Commessa", "Fase", "Data report", "N. foto"])
        condizioni.append(f"r.dipendente IN ({','.join('?' for _ in dipendenti_area)})")
        parametri.extend(dipendenti_area)
    if condizioni:
        query += " WHERE " + " AND ".join(condizioni)
    query += " ORDER BY r.data_creazione DESC, r.id DESC"
    with db_connect() as conn:
        df = pd.read_sql(query, conn, params=tuple(parametri))
    return df

def get_report_interventi_completi(ids):
    """Dati completi dei report con gli id indicati (testo intero, dettagli della trasferta
    collegata, ore di viaggio), nello stesso ordine di 'ids'. Senza foto: quelle si caricano a
    parte (get_foto_report) solo quando servono. Una sola query."""
    ids = [int(i) for i in ids]
    if not ids:
        return []
    with db_connect() as conn:
        c = conn.cursor()
        c.execute(f"""SELECT r.id, r.dipendente, r.cliente_luogo, r.descrizione, r.ore_lavoro, r.commessa, r.fase, r.data_intervento,
                             r.data_creazione, r.ore_viaggio, t.data_inizio, t.data_fine, t.commessa, t.cliente, t.stato, t.indirizzo,
                             t.albergo, t.mezzi, t.viaggio_ore_teoriche, t.viaggio_ore_effettive
                      FROM report_interventi r LEFT JOIN trasferte t ON r.trasferta_id = t.id
                      WHERE r.id IN ({','.join('?' for _ in ids)})""", tuple(ids))
        righe = {r[0]: r for r in c.fetchall()}
    chiavi = ["id", "dipendente", "cliente_luogo", "descrizione", "ore_lavoro", "commessa", "fase", "giorno", "data_report", "ore_viaggio_report",
              "trasferta_dal", "trasferta_al", "trasferta_commessa", "cliente", "stato", "indirizzo", "albergo", "mezzi",
              "viaggio_previsto", "viaggio_effettivo"]
    return [dict(zip(chiavi, righe[i])) for i in ids if i in righe]

def _riepilogo_report(r):
    """Coppie (etichetta, valore) leggibili con i dati principali di un report completo."""
    def v(x):
        return "" if x is None or (isinstance(x, float) and x != x) else str(x).strip()
    luogo = v(r.get("cliente_luogo"))
    trasferta = f"dal {v(r['trasferta_dal'])} al {v(r['trasferta_al'])}" if v(r.get("trasferta_dal")) else ""
    commessa = v(r.get("commessa")) or v(r.get("trasferta_commessa"))
    righe = [
        ("Dipendente", v(r.get("dipendente"))),
        ("Giorno dell'intervento", v(r.get("giorno")) or v(r.get("data_report"))),
        ("Cliente / luogo", luogo or v(r.get("cliente"))),
        ("Commessa", commessa + (f" - fase {v(r.get('fase'))}" if v(r.get("fase")) else "")),
        ("Trasferta", trasferta),
        ("Stato / indirizzo", ", ".join(x for x in (v(r.get("indirizzo")), v(r.get("stato"))) if x)),
        ("Albergo", v(r.get("albergo"))),
        ("Mezzi", v(r.get("mezzi")).replace(",", ", ")),
        ("Ore di lavoro", f"{float(r['ore_lavoro']):.2f} h" if r.get("ore_lavoro") else ""),
        ("Ore di viaggio effettive", formatta_durata(r["viaggio_effettivo"]) if r.get("viaggio_effettivo") else ""),
        ("Ore di viaggio previste", formatta_durata(r["viaggio_previsto"]) if r.get("viaggio_previsto") else ""),
        ("Report inviato il", v(r.get("data_report"))),
    ]
    return [(e, val) for e, val in righe if val]

def generate_pdf_report_interventi(report_completi, sottotitolo="", con_foto=True):
    """PDF dei report intervento indicati (uno per pagina, con tutti i dati, la descrizione
    per intero e le foto allegate). Restituisce i byte del PDF oppure None se ReportLab
    non è disponibile."""
    if not PDF_AVAILABLE:
        return None
    from xml.sax.saxutils import escape as _esc
    from reportlab.platypus import KeepTogether

    def testo(t):
        pulito = _esc(str(t or "")).encode("cp1252", "replace").decode("cp1252")     # i font base del PDF non hanno tutti i simboli
        return pulito.replace("\r", "").replace("\n", "<br/>")

    buffer = BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=A4, topMargin=0.6 * inch, bottomMargin=0.7 * inch,
                            leftMargin=0.7 * inch, rightMargin=0.7 * inch, title="Report interventi")
    stili = getSampleStyleSheet()
    titolo_st = ParagraphStyle("TitoloRep", parent=stili["Heading1"], fontSize=20, textColor=colors.HexColor(VIMEK_NAVY), spaceAfter=4)
    h2 = ParagraphStyle("H2Rep", parent=stili["Heading2"], fontSize=14, textColor=colors.HexColor(VIMEK_NAVY), spaceBefore=6, spaceAfter=6)
    h3 = ParagraphStyle("H3Rep", parent=stili["Heading3"], keepWithNext=1, fontSize=11, textColor=colors.HexColor(VIMEK_NAVY), spaceBefore=10, spaceAfter=4)
    corpo = ParagraphStyle("CorpoRep", parent=stili["Normal"], fontSize=10, leading=14)
    piccolo = ParagraphStyle("PiccoloRep", parent=stili["Normal"], fontSize=8, textColor=colors.grey)
    story = []
    logo = _logo_reportlab_image()
    intestazione = Paragraph("REPORT INTERVENTI", titolo_st)
    if logo is not None:
        t_int = Table([[logo, intestazione]], colWidths=[0.85 * inch, None])
        t_int.setStyle(TableStyle([('VALIGN', (0, 0), (-1, -1), 'MIDDLE')]))
        story.append(t_int)
    else:
        story.append(intestazione)
    story.append(Paragraph(testo(sottotitolo or f"{len(report_completi)} report"), piccolo))
    story.append(Paragraph(f"Generato il {datetime.date.today().strftime('%d/%m/%Y')}", piccolo))
    story.append(Spacer(1, 0.15 * inch))

    for i, r in enumerate(report_completi):
        if i > 0:
            story.append(PageBreak())
        story.append(Paragraph(f"Report intervento n. {r['id']}", h2))
        dati = [[Paragraph(f"<b>{testo(e)}</b>", corpo), Paragraph(testo(val), corpo)] for e, val in _riepilogo_report(r)]
        if dati:
            tab = Table(dati, colWidths=[1.9 * inch, 4.9 * inch])
            tab.setStyle(TableStyle([
                ('GRID', (0, 0), (-1, -1), 0.4, colors.HexColor("#c7d2e0")),
                ('BACKGROUND', (0, 0), (0, -1), colors.HexColor("#eef2f7")),
                ('VALIGN', (0, 0), (-1, -1), 'TOP'),
            ]))
            story.append(tab)
        story.append(Paragraph("Descrizione del lavoro svolto", h3))
        story.append(Paragraph(testo(r.get("descrizione")) or "-", corpo))
        foto = r.get("foto") or []
        if con_foto and foto:
            story.append(Paragraph(f"Foto allegate ({len(foto)})", h3))
            from reportlab.lib.utils import ImageReader
            for nome_file, dati_foto in foto:
                try:
                    larghezza_px, altezza_px = ImageReader(BytesIO(dati_foto)).getSize()
                    larghezza_max, altezza_max = 6.4 * inch, 4.6 * inch
                    fattore = min(larghezza_max / larghezza_px, altezza_max / altezza_px)
                    immagine = Image(BytesIO(dati_foto), width=larghezza_px * fattore, height=altezza_px * fattore)
                    story.append(KeepTogether([immagine, Paragraph(testo(nome_file), piccolo), Spacer(1, 0.1 * inch)]))
                except Exception:
                    story.append(Paragraph(f"(foto '{testo(nome_file)}' non leggibile)", piccolo))

    def piede(canvas, documento):
        canvas.saveState()
        canvas.setFont("Helvetica", 8)
        canvas.setFillColor(colors.grey)
        canvas.drawString(0.7 * inch, 0.4 * inch, "Vimek - Report interventi")
        canvas.drawRightString(A4[0] - 0.7 * inch, 0.4 * inch, f"Pagina {documento.page}")
        canvas.restoreState()

    doc.build(story, onFirstPage=piede, onLaterPages=piede)
    return buffer.getvalue()

def get_foto_report(report_id):
    """Elenco (nome_file, dati_foto) delle foto allegate a un report intervento."""
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("SELECT nome_file, foto FROM report_interventi_foto WHERE report_id = ?", (report_id,))
        return c.fetchall()

def compute_disponibilita_giornaliera(data_riferimento, area_filter=None):
    """Per il giorno indicato, restituisce lo stato di ogni dipendente: 'Ferie/
    Permesso' se ha una richiesta approvata che copre quel giorno, 'In trasferta' se
    ha una trasferta programmata che lo copre, altrimenti 'In sede'. È una vista di
    pianificazione basata sulle richieste approvate e sulle trasferte programmate,
    NON sulle timbrature effettive del giorno."""
    area_scelta = area_filter or "Tutte le aree"
    dipendenti = get_users_in_area(area_scelta)
    if not dipendenti:
        return pd.DataFrame(columns=["Dipendente", "Area", "Stato", "Dettaglio"])

    mappa_aree = get_users_area_map()
    data_iso = data_riferimento.isoformat()

    with db_connect() as conn:
        c = conn.cursor()
        c.execute("""SELECT Dipendente, Tipo FROM richieste WHERE Stato = 'Approvato'
                     AND Data_inizio <= ? AND Data_fine >= ?""", (data_iso, data_iso))
        ferie_permessi = {row[0]: row[1] for row in c.fetchall()}
        c.execute("""SELECT dipendente, cliente, stato FROM trasferte
                     WHERE data_inizio <= ? AND data_fine >= ?""", (data_iso, data_iso))
        trasferte_in_corso = {}
        for nome_dip, cliente_trasf, stato_trasf in c.fetchall():
            descrizione_trasf = cliente_trasf or ""
            if stato_trasf:
                descrizione_trasf = f"{descrizione_trasf} ({stato_trasf})" if descrizione_trasf else stato_trasf
            trasferte_in_corso[nome_dip] = descrizione_trasf

    righe = []
    for nome in dipendenti:
        if nome in ferie_permessi:
            righe.append({"Dipendente": nome, "Area": mappa_aree.get(nome, "Unknown"),
                          "Stato": ferie_permessi[nome], "Dettaglio": ""})
        elif nome in trasferte_in_corso:
            righe.append({"Dipendente": nome, "Area": mappa_aree.get(nome, "Unknown"),
                          "Stato": "In trasferta", "Dettaglio": trasferte_in_corso[nome] or ""})
        else:
            righe.append({"Dipendente": nome, "Area": mappa_aree.get(nome, "Unknown"),
                          "Stato": "In sede", "Dettaglio": ""})
    return pd.DataFrame(righe)

def _applica_mezzi_consigliati(chiave_mezzi, mezzi):
    st.session_state[chiave_mezzi] = list(mezzi)

def render_consiglio_mezzi(key_prefix, destinazione, chiave_mezzi, impianto=None, destinazione_e_impianto=False):
    """Riquadro 'Mezzo consigliato' del passo 3: confronta sede e destinazione (distanza in linea
    d'aria e, se serve, tempo in auto) e dice se conviene auto, treno o aereo, con la durata
    stimata del volo. Il calcolo si rifà solo se cambia la destinazione; il pulsante seleziona
    in un colpo i mezzi consigliati (es. Aereo + Auto a noleggio)."""
    destinazione = (destinazione or "").strip()
    if not destinazione:
        st.caption("💡 Scrivi lo Stato o l'indirizzo qui sopra: ti dico se conviene auto, treno o aereo.")
        return None
    chiave = f"{key_prefix}_consiglio_mezzi"
    memo = st.session_state.get(chiave)
    if not memo or memo.get("destinazione") != destinazione:
        with st.spinner("Calcolo il mezzo consigliato..."):
            try:
                memo = {"destinazione": destinazione, "consiglio": calcola_consiglio_mezzi(
                    destinazione, get_sede_aziendale(), impianto, destinazione_e_impianto)}
            except ErroreViaggio as e:
                memo = {"destinazione": destinazione, "errore": str(e)}
            except Exception as e:                      # mai bloccare il modulo per un consiglio
                memo = {"destinazione": destinazione, "errore": f"calcolo non riuscito ({type(e).__name__})"}
        st.session_state[chiave] = memo
    if memo.get("errore"):
        st.caption(f"💡 Non riesco a consigliarti il mezzo: {memo['errore']}")
        st.button("🔄 Riprova", key=f"{chiave}_riprova", on_click=lambda: st.session_state.pop(chiave, None))
        return None
    c = memo["consiglio"]
    st.info(f"💡 **Mezzo consigliato: {' + '.join(c['mezzi'])}**\n\n{c['motivo']}")
    if c.get("ore_volo"):
        col1, col2, col3 = st.columns(3)
        col1.metric("Distanza in linea d'aria", f"{_km_it(c['km_aria'])} km")
        col2.metric("Volo diretto (stima)", formatta_durata(c["ore_volo"]))
        col3.metric("Porta a porta (stima)", formatta_durata(c["ore_volo"] + ORE_AEROPORTI_PORTA_A_PORTA))
        st.caption("Stima indicativa: la durata reale dipende da rotta, vento e scali; gli orari e i prezzi li trovi sul sito della compagnia.")
    if sorted(st.session_state.get(chiave_mezzi, [])) != sorted(c["mezzi"]):
        st.button(f"✅ Seleziona {' + '.join(c['mezzi'])}", key=f"{chiave}_usa", on_click=_applica_mezzi_consigliati, args=(chiave_mezzi, c["mezzi"]))
    return c

def _data_da_iso(testo, default):
    try:
        return datetime.date.fromisoformat(str(testo)[:10])
    except ValueError:
        return default

def _blocco_tratta_volo(k, titolo, iniziale, data_default):
    st.markdown(f"**{titolo}**")
    iniziale = iniziale or {}
    col1, col2, col3 = st.columns(3)
    compagnia = col1.text_input("Compagnia", value=iniziale.get("compagnia", ""), key=f"{k}_compagnia", placeholder="es. ITA Airways")
    numero = col2.text_input("Numero volo", value=iniziale.get("numero", ""), key=f"{k}_numero", placeholder="es. AZ608")
    da = col3.text_input("Da (aeroporto)", value=iniziale.get("da", ""), key=f"{k}_da", placeholder="es. VCE Venezia")
    col4, col5, col6 = st.columns(3)
    a = col4.text_input("A (aeroporto)", value=iniziale.get("a", ""), key=f"{k}_a", placeholder="es. JFK New York")
    p_data = col5.date_input("Giorno di partenza", value=_data_da_iso(iniziale.get("partenza_data"), data_default), key=f"{k}_p_data")
    p_ora = col6.text_input("Ora di partenza (hh:mm)", value=iniziale.get("partenza_ora", ""), key=f"{k}_p_ora", placeholder="09:45")
    col7, col8, _col9 = st.columns(3)
    a_data = col7.date_input("Giorno di arrivo", value=_data_da_iso(iniziale.get("arrivo_data"), p_data), key=f"{k}_a_data")
    a_ora = col8.text_input("Ora di arrivo (hh:mm, ora locale)", value=iniziale.get("arrivo_ora", ""), key=f"{k}_a_ora", placeholder="13:30")
    return {"compagnia": compagnia, "numero": numero, "da": da, "a": a,
            "partenza_data": p_data.isoformat() if p_data else "", "partenza_ora": p_ora,
            "arrivo_data": a_data.isoformat() if a_data else "", "arrivo_ora": a_ora}

def render_dati_volo(key_prefix, iniziale, data_inizio, data_fine, ore_volo=None):
    """Scheda 'Dati del volo': volo di andata (compagnia, numero, aeroporti, giorno e ora di
    partenza e arrivo), volo di ritorno facoltativo, codice di prenotazione, oppure
    'ancora da prenotare'. Restituisce il dizionario da salvare (vedi pulisci_dati_volo)."""
    iniziale = pulisci_dati_volo(iniziale) if iniziale else {}
    k = f"{key_prefix}_volo"
    st.markdown("**✈️ Dati del volo**")
    if ore_volo:
        st.caption(f"Durata stimata di un volo diretto: circa {formatta_durata(ore_volo)}.")
    da_prenotare = st.checkbox("Volo ancora da prenotare (inserirò i dati più avanti)", value=bool(iniziale.get("da_prenotare")), key=f"{k}_da_prenotare")
    if da_prenotare:
        return {"da_prenotare": True}
    prenotazione = st.text_input("Codice di prenotazione", value=iniziale.get("prenotazione", ""), key=f"{k}_pren")
    andata = _blocco_tratta_volo(f"{k}_andata", "Volo di andata", iniziale.get("andata"), data_inizio)
    con_ritorno = st.checkbox("Aggiungi il volo di ritorno", value=bool(iniziale.get("ritorno")), key=f"{k}_con_ritorno")
    ritorno = _blocco_tratta_volo(f"{k}_ritorno", "Volo di ritorno", iniziale.get("ritorno"), data_fine) if con_ritorno else None
    return {"da_prenotare": False, "prenotazione": prenotazione, "andata": andata, "ritorno": ritorno}

def render_dati_noleggio(key_prefix, iniziale, data_inizio, data_fine, con_volo=False):
    """Scheda 'Auto a noleggio': agenzia, prenotazione, luogo e momento di ritiro e di
    riconsegna, note; oppure 'ancora da prenotare'. Facoltativa."""
    iniziale = pulisci_dati_noleggio(iniziale) if iniziale else {}
    k = f"{key_prefix}_noleggio"
    st.markdown("**🚗 Auto a noleggio**")
    da_prenotare = st.checkbox("Auto ancora da prenotare", value=bool(iniziale.get("da_prenotare")), key=f"{k}_da_prenotare")
    if da_prenotare:
        note = st.text_input("Note (opzionale)", value=iniziale.get("note", ""), key=f"{k}_note_dp")
        return {"da_prenotare": True, "note": note}
    col1, col2 = st.columns(2)
    agenzia = col1.text_input("Agenzia di noleggio", value=iniziale.get("agenzia", ""), key=f"{k}_agenzia", placeholder="es. Hertz")
    prenotazione = col2.text_input("Codice di prenotazione", value=iniziale.get("prenotazione", ""), key=f"{k}_pren")
    col3, col4, col5 = st.columns(3)
    r_luogo = col3.text_input("Ritiro: dove", value=iniziale.get("ritiro_luogo", "") or ("Aeroporto di arrivo" if con_volo else ""), key=f"{k}_r_luogo")
    r_data = col4.date_input("Ritiro: giorno", value=_data_da_iso(iniziale.get("ritiro_data"), data_inizio), key=f"{k}_r_data")
    r_ora = col5.text_input("Ritiro: ora (hh:mm)", value=iniziale.get("ritiro_ora", ""), key=f"{k}_r_ora", placeholder="14:30")
    col6, col7, col8 = st.columns(3)
    c_luogo = col6.text_input("Riconsegna: dove", value=iniziale.get("riconsegna_luogo", "") or ("Aeroporto di partenza" if con_volo else ""), key=f"{k}_c_luogo")
    c_data = col7.date_input("Riconsegna: giorno", value=_data_da_iso(iniziale.get("riconsegna_data"), data_fine), key=f"{k}_c_data")
    c_ora = col8.text_input("Riconsegna: ora (hh:mm)", value=iniziale.get("riconsegna_ora", ""), key=f"{k}_c_ora", placeholder="10:00")
    note = st.text_input("Note (opzionale)", value=iniziale.get("note", ""), key=f"{k}_note")
    return {"da_prenotare": False, "agenzia": agenzia, "prenotazione": prenotazione,
            "ritiro_luogo": r_luogo, "ritiro_data": r_data.isoformat() if r_data else "", "ritiro_ora": r_ora,
            "riconsegna_luogo": c_luogo, "riconsegna_data": c_data.isoformat() if c_data else "", "riconsegna_ora": c_ora, "note": note}

def render_nuova_trasferta(attore_nome, key_prefix):
    """Sotto-pagina 'Programmazione nuova Trasferta': scelta dell'operatore tra
    tutti i dipendenti, della commessa (da cui si ricava il cliente), del luogo di
    lavoro (stato/indirizzo, dato che l'azienda lavora in tutto il mondo),
    dell'albergo, e di uno o più mezzi di trasporto insieme (es. aereo per
    arrivare + auto a noleggio per muoversi sul posto). Accessibile
    all'amministratore e a chiunque faccia parte dell'area Service."""
    st.subheader("🧳 Programma una nuova trasferta")
    st.caption("Compila i 4 passi qui sotto, poi premi il pulsante verde in fondo. Il passo 4 (viaggio) è facoltativo.")
    st.markdown("##### 1️⃣ Chi parte e per quale commessa")
    operatori_disponibili = get_user_names()
    if not operatori_disponibili:
        st.warning("Nessun dipendente disponibile.")
        return
    operatore_scelto = st.selectbox("Operatore", operatori_disponibili, key=f"{key_prefix}_trasf_operatore")

    commesse_disponibili_trasf = get_commesse_names()
    if not commesse_disponibili_trasf:
        st.warning("Nessuna commessa configurata: creane una in 'Gestione Commesse' prima di programmare una trasferta (serve a determinare il cliente).")
        return
    commessa_scelta_trasf = selettore_commessa_filtrato(f"{key_prefix}_trasf", key_commessa=f"{key_prefix}_trasf_commessa",
                                                         etichetta="Commessa (determina il cliente)")
    cliente_derivato_trasf = get_cliente_commessa(commessa_scelta_trasf)
    st.text_input("Cliente (ricavato dalla commessa)", value=cliente_derivato_trasf or "(nessun cliente impostato per questa commessa)",
                  disabled=True, key=f"{key_prefix}_trasf_cliente_display")
    impianto_trasf = get_dati_impianto(commessa_scelta_trasf)
    indirizzo_impianto_default = (impianto_trasf or {}).get("indirizzo", "")
    if impianto_trasf and indirizzo_impianto_default:
        descrizione_impianto = " · ".join(x for x in (impianto_trasf["nome_impianto"], impianto_trasf["tipologia"]) if x)
        st.caption(f"🏭 Impianto{': ' + descrizione_impianto if descrizione_impianto else ''} — indirizzo compilato dalla commessa, modificabile.")
    elif commessa_scelta_trasf:
        st.caption("🏭 Questa commessa non ha ancora l'indirizzo dell'impianto: aggiungilo in 'Mappa impianti' per compilarlo da solo e avere la distanza automatica.")

    st.markdown("##### 2️⃣ Quando e dove")
    col_data1, col_data2 = st.columns(2)
    with col_data1:
        data_inizio_trasf = st.date_input("Data inizio trasferta", value=datetime.date.today(), key=f"{key_prefix}_trasf_inizio")
    with col_data2:
        data_fine_trasf = st.date_input("Data fine trasferta", value=datetime.date.today(), key=f"{key_prefix}_trasf_fine")

    col_luogo1, col_luogo2 = st.columns(2)
    with col_luogo1:
        stato_trasf = st.text_input("Stato", value=get_paese_commessa(commessa_scelta_trasf) or "", key=f"{key_prefix}_trasf_stato_{commessa_scelta_trasf}")
    with col_luogo2:
        indirizzo_trasf = st.text_input("Indirizzo", value=indirizzo_impianto_default, key=f"{key_prefix}_trasf_indirizzo_{commessa_scelta_trasf}")
    albergo_trasf = st.text_input("Albergo (nome e/o indirizzo)", key=f"{key_prefix}_trasf_albergo")

    st.markdown("##### 3️⃣ Come ci va")
    destinazione_consiglio = ", ".join(x for x in (indirizzo_trasf, stato_trasf) if (x or "").strip())
    indirizzo_e_quello_dell_impianto = bool(indirizzo_impianto_default) and (indirizzo_trasf or "").strip().casefold() == indirizzo_impianto_default.casefold()
    consiglio_trasf = render_consiglio_mezzi(f"{key_prefix}_trasf", destinazione_consiglio, f"{key_prefix}_trasf_mezzi",
                                             impianto=impianto_trasf, destinazione_e_impianto=indirizzo_e_quello_dell_impianto)
    st.caption("Puoi selezionarne più di uno: es. Aereo per arrivare e Auto a noleggio per muoversi una volta lì.")
    mezzi_scelti_trasf = st.multiselect("Seleziona uno o più mezzi", MEZZI_TRASPORTO_DISPONIBILI, key=f"{key_prefix}_trasf_mezzi")

    dettaglio_auto_trasf, auto_propria_trasf = "", False
    dettaglio_treno_trasf, dettaglio_aereo_trasf, dettaglio_noleggio_trasf = "", "", ""
    dati_volo_trasf, dati_noleggio_trasf = None, None

    if "Auto" in mezzi_scelti_trasf:
        col_auto1, col_auto2 = st.columns(2)
        with col_auto1:
            dettaglio_auto_trasf = st.text_input("Targa", key=f"{key_prefix}_trasf_targa")
        with col_auto2:
            auto_propria_trasf = st.checkbox("Auto propria (non aziendale)", key=f"{key_prefix}_trasf_auto_propria")
    if "Treno" in mezzi_scelti_trasf:
        dettaglio_treno_trasf = st.text_input("Numero treno", key=f"{key_prefix}_trasf_treno")
    if "Aereo" in mezzi_scelti_trasf:
        with st.container(border=True):
            dati_volo_trasf = render_dati_volo(f"{key_prefix}_trasf", None, data_inizio_trasf, data_fine_trasf,
                                               ore_volo=(consiglio_trasf or {}).get("ore_volo"))
            dettaglio_aereo_trasf = riassunto_volo(dati_volo_trasf)
    if "Auto a noleggio" in mezzi_scelti_trasf:
        with st.container(border=True):
            dati_noleggio_trasf = render_dati_noleggio(f"{key_prefix}_trasf", None, data_inizio_trasf, data_fine_trasf,
                                                       con_volo="Aereo" in mezzi_scelti_trasf)
            dettaglio_noleggio_trasf = riassunto_noleggio(dati_noleggio_trasf)

    st.markdown("##### 4️⃣ Viaggio e ore pagate (facoltativo)")
    with st.expander("Calcola il tempo di viaggio e decidi se pagarlo", expanded=False):
        viaggio_trasf = render_stima_viaggio(f"{key_prefix}_trasf", destinazione_trasferta=", ".join(x for x in (indirizzo_trasf, stato_trasf) if (x or "").strip()),
                                             data_default=data_inizio_trasf,
                                             impianto=impianto_trasf if indirizzo_e_quello_dell_impianto else None)
    # Il riepilogo resta visibile anche con il riquadro chiuso: chi programma deve vedere subito
    # se le ore di viaggio verranno pagate nel cartellino.
    if viaggio_trasf:
        st.caption(f"🧭 Viaggio previsto: **{formatta_durata(viaggio_trasf['ore_teoriche'])}** · "
                   + ("💶 le ore di viaggio effettive saranno **pagate nel cartellino**" if viaggio_trasf.get("da_pagare")
                      else "ore di viaggio **non** aggiunte al cartellino"))
    else:
        st.caption("🧭 Nessun viaggio indicato: apri il riquadro sopra per calcolarlo o per far pagare le ore di viaggio.")

    note_trasf = st.text_area("Note (opzionale)", key=f"{key_prefix}_trasf_note")

    if st.button("💾 Programma la trasferta", key=f"{key_prefix}_trasf_salva", type="primary"):
        ok, errore = crea_trasferta(operatore_scelto, data_inizio_trasf, data_fine_trasf, commessa_scelta_trasf,
                                     stato_trasf, indirizzo_trasf, albergo_trasf, mezzi_scelti_trasf,
                                     dettaglio_auto_trasf, auto_propria_trasf, dettaglio_treno_trasf,
                                     dettaglio_aereo_trasf, dettaglio_noleggio_trasf, note_trasf, attore_nome, viaggio=viaggio_trasf,
                                     dati_volo=dati_volo_trasf, dati_noleggio=dati_noleggio_trasf)
        if ok:
            for chiave_viaggio in (f"{key_prefix}_trasf_viaggio_stima", f"{key_prefix}_trasf_viaggio_ver"):
                st.session_state.pop(chiave_viaggio, None)     # la prossima trasferta riparte senza la stima di questa
            notifica_e_ricarica(f"Trasferta programmata per {operatore_scelto}.")
        else:
            st.error(errore)


def separa_trasferte_per_periodo(trasferte_df, periodo, oggi=None):
    """Aggiunge la colonna 'Situazione' (Da fare / In corso / Conclusa) e tiene solo le trasferte
    del periodo richiesto: 'da_fare' = non ancora finite (la prossima per prima), 'effettuate' =
    concluse (la più recente per prima), 'tutte' = senza filtro. Per le concluse la colonna
    'Rapporto' dice se l'operatore ha già inviato il rapporto di intervento."""
    oggi = (oggi or datetime.date.today()).isoformat()
    df = trasferte_df.copy()
    if df.empty:
        return df
    dal, al = df["Dal"].astype(str).str[:10], df["Al"].astype(str).str[:10]
    df.insert(df.columns.get_loc("Al") + 1, "Situazione", ["Conclusa" if a < oggi else ("Da fare" if d > oggi else "In corso") for d, a in zip(dal, al)])
    if "Rapporti ricevuti" in df.columns:
        n = pd.to_numeric(df["Rapporti ricevuti"], errors="coerce").fillna(0)
        df.insert(df.columns.get_loc("Situazione") + 1, "Rapporto", ["✅ ricevuto" if x > 0 else ("⚠️ mancante" if s_ == "Conclusa" else "") for x, s_ in zip(n, df["Situazione"])])
    if periodo == "da_fare":
        df = df[df["Situazione"] != "Conclusa"].sort_values(["Dal", "ID"], ascending=[True, True])
    elif periodo == "effettuate":
        df = df[df["Situazione"] == "Conclusa"].sort_values(["Al", "ID"], ascending=[False, False])
    return df.reset_index(drop=True)

def render_trasferte_programmate(key_prefix, periodo="tutte"):
    """Sotto-pagine dell'elenco trasferte: 'da_fare' (in programma o in corso) ed 'effettuate'
    (concluse), oppure 'tutte'. Permettono di modificare una trasferta (utile anche dopo che
    ha già un report intervento collegato) o eliminarla (se non ha ancora un report collegato)."""
    titoli = {"da_fare": "📅 Trasferte da fare", "effettuate": "✅ Trasferte effettuate", "tutte": "🧳 Trasferte programmate"}
    vuoti = {"da_fare": "Nessuna trasferta da fare: programmane una da «Programma una trasferta».",
             "effettuate": "Nessuna trasferta ancora conclusa.", "tutte": "Nessuna trasferta programmata."}
    st.subheader(titoli.get(periodo, titoli["tutte"]))
    if periodo == "da_fare":
        st.caption("Quelle in programma e quelle in corso (la prossima per prima). Quando finiscono passano in «Trasferte effettuate».")
    elif periodo == "effettuate":
        st.caption("Le trasferte concluse, la più recente per prima. «Rapporto» dice se l'operatore ha già inviato il rapporto di intervento.")
    commesse_disponibili_trasf = get_commesse_names()
    trasferte_df = separa_trasferte_per_periodo(get_trasferte_dettaglio(), periodo)
    if trasferte_df.empty:
        st.info(vuoti.get(periodo, vuoti["tutte"]))
    else:
        st.dataframe(trasferte_df, use_container_width=True)

        st.markdown("**Modifica una trasferta esistente**")
        st.caption("Utile per correggere un errore (data, indirizzo, albergo, mezzo...) scoperto dopo la creazione: a differenza dell'eliminazione, funziona anche se la trasferta ha già un report intervento collegato.")
        opzioni_modifica = [f"#{id_} - {dip} ({dal} → {al}) - {cliente or 'nessun cliente'}" for id_, dip, dal, al, cliente in
                             zip(trasferte_df["ID"], trasferte_df["Dipendente"], trasferte_df["Dal"], trasferte_df["Al"], trasferte_df["Cliente"])]
        mappa_id_modifica = dict(zip(opzioni_modifica, trasferte_df["ID"].tolist()))
        scelta_modifica = st.selectbox("Trasferta da modificare", opzioni_modifica, key=f"{key_prefix}_trasf_modifica_select")
        trasferta_id_modifica = mappa_id_modifica[scelta_modifica]
        dati_mod = get_trasferta_by_id(trasferta_id_modifica)
        if dati_mod is None:
            st.warning("Trasferta non trovata (potrebbe essere stata eliminata nel frattempo).")
        else:
            st.caption(f"Operatore: {dati_mod['dipendente']} (non modificabile qui: per cambiare operatore elimina la trasferta, se non ha ancora un report collegato, e ricreala).")

            commessa_mod = selettore_commessa_filtrato(
                f"{key_prefix}_trasf_mod_{trasferta_id_modifica}", key_commessa=f"{key_prefix}_trasf_mod_commessa_{trasferta_id_modifica}",
                etichetta="Commessa (determina il cliente)", valore_iniziale=dati_mod["commessa"])
            if commessa_mod is None:
                commessa_mod = dati_mod["commessa"]       # nessuna commessa passa i filtri: resta quella già salvata
            cliente_derivato_mod = get_cliente_commessa(commessa_mod)
            st.text_input("Cliente (ricavato dalla commessa)", value=cliente_derivato_mod or "(nessun cliente impostato per questa commessa)",
                          disabled=True, key=f"{key_prefix}_trasf_mod_cliente_display_{trasferta_id_modifica}")

            col_mod_data1, col_mod_data2 = st.columns(2)
            with col_mod_data1:
                data_inizio_mod = st.date_input("Data inizio trasferta", value=dati_mod["data_inizio"],
                                                 key=f"{key_prefix}_trasf_mod_inizio_{trasferta_id_modifica}")
            with col_mod_data2:
                data_fine_mod = st.date_input("Data fine trasferta", value=dati_mod["data_fine"],
                                               key=f"{key_prefix}_trasf_mod_fine_{trasferta_id_modifica}")

            st.markdown("Luogo di lavoro e alloggio")
            col_mod_luogo1, col_mod_luogo2 = st.columns(2)
            with col_mod_luogo1:
                stato_mod = st.text_input("Stato", value=dati_mod["stato"], key=f"{key_prefix}_trasf_mod_stato_{trasferta_id_modifica}")
            with col_mod_luogo2:
                indirizzo_mod = st.text_input("Indirizzo", value=dati_mod["indirizzo"], key=f"{key_prefix}_trasf_mod_indirizzo_{trasferta_id_modifica}")
            albergo_mod = st.text_input("Albergo (nome e/o indirizzo)", value=dati_mod["albergo"],
                                         key=f"{key_prefix}_trasf_mod_albergo_{trasferta_id_modifica}")

            st.markdown("Mezzi di trasporto")
            mezzi_mod = st.multiselect("Seleziona uno o più mezzi", MEZZI_TRASPORTO_DISPONIBILI, default=dati_mod["mezzi"],
                                        key=f"{key_prefix}_trasf_mod_mezzi_{trasferta_id_modifica}")

            dettaglio_auto_mod, auto_propria_mod = dati_mod["dettaglio_auto"], dati_mod["auto_propria"]
            dettaglio_treno_mod, dettaglio_aereo_mod = dati_mod["dettaglio_treno"], dati_mod["dettaglio_aereo"]
            dettaglio_noleggio_mod = dati_mod["dettaglio_auto_noleggio"]

            if "Auto" in mezzi_mod:
                col_mod_auto1, col_mod_auto2 = st.columns(2)
                with col_mod_auto1:
                    dettaglio_auto_mod = st.text_input("Targa", value=dettaglio_auto_mod, key=f"{key_prefix}_trasf_mod_targa_{trasferta_id_modifica}")
                with col_mod_auto2:
                    auto_propria_mod = st.checkbox("Auto propria (non aziendale)", value=auto_propria_mod,
                                                    key=f"{key_prefix}_trasf_mod_auto_propria_{trasferta_id_modifica}")
            if "Treno" in mezzi_mod:
                dettaglio_treno_mod = st.text_input("Numero treno", value=dettaglio_treno_mod, key=f"{key_prefix}_trasf_mod_treno_{trasferta_id_modifica}")
            dati_volo_mod, dati_noleggio_mod = None, None
            if "Aereo" in mezzi_mod:
                iniziale_volo = dati_mod["dati_volo"]
                if iniziale_volo is None and dettaglio_aereo_mod:       # trasferta salvata con il solo numero del volo
                    iniziale_volo = {"andata": {"numero": dettaglio_aereo_mod}}
                with st.container(border=True):
                    dati_volo_mod = render_dati_volo(f"{key_prefix}_trasf_mod_{trasferta_id_modifica}", iniziale_volo, data_inizio_mod, data_fine_mod)
                    dettaglio_aereo_mod = riassunto_volo(dati_volo_mod)
            if "Auto a noleggio" in mezzi_mod:
                iniziale_noleggio = dati_mod["dati_noleggio"]
                if iniziale_noleggio is None and dettaglio_noleggio_mod:   # trasferta salvata con note libere
                    iniziale_noleggio = {"note": dettaglio_noleggio_mod}
                with st.container(border=True):
                    dati_noleggio_mod = render_dati_noleggio(f"{key_prefix}_trasf_mod_{trasferta_id_modifica}", iniziale_noleggio,
                                                             data_inizio_mod, data_fine_mod, con_volo="Aereo" in mezzi_mod)
                    dettaglio_noleggio_mod = riassunto_noleggio(dati_noleggio_mod)

            st.markdown("---")
            viaggio_mod = render_stima_viaggio(f"{key_prefix}_trasf_mod_{trasferta_id_modifica}", iniziale=dati_mod["viaggio"],
                                               destinazione_trasferta=", ".join(x for x in (indirizzo_mod, stato_mod) if (x or "").strip()),
                                               data_default=data_inizio_mod)
            if dati_mod["ore_viaggio_effettive"]:
                st.caption(f"Ore di viaggio effettive indicate dall'operatore nel report: **{formatta_durata(dati_mod['ore_viaggio_effettive'])}**")
            st.markdown("---")

            note_mod = st.text_area("Note (opzionale)", value=dati_mod["note"], key=f"{key_prefix}_trasf_mod_note_{trasferta_id_modifica}")

            if st.button("💾 Salva modifiche", key=f"{key_prefix}_trasf_mod_salva_{trasferta_id_modifica}"):
                ok, errore = aggiorna_trasferta(trasferta_id_modifica, dati_mod["dipendente"], data_inizio_mod, data_fine_mod,
                                                 commessa_mod, stato_mod, indirizzo_mod, albergo_mod, mezzi_mod,
                                                 dettaglio_auto_mod, auto_propria_mod, dettaglio_treno_mod, dettaglio_aereo_mod,
                                                 dettaglio_noleggio_mod, note_mod, viaggio=viaggio_mod,
                                                 dati_volo=dati_volo_mod, dati_noleggio=dati_noleggio_mod)
                if ok:
                    notifica_e_ricarica("Trasferta aggiornata.")
                else:
                    st.error(errore)

        st.markdown("**Elimina una trasferta**")
        opzioni_elimina = [f"#{id_} - {dip} ({dal} → {al}) - {cliente or 'nessun cliente'}" for id_, dip, dal, al, cliente in
                            zip(trasferte_df["ID"], trasferte_df["Dipendente"], trasferte_df["Dal"], trasferte_df["Al"], trasferte_df["Cliente"])]
        mappa_id_elimina = dict(zip(opzioni_elimina, trasferte_df["ID"].tolist()))
        if opzioni_elimina:
            scelta_elimina = st.selectbox("Trasferta da eliminare", opzioni_elimina, key=f"{key_prefix}_trasf_elimina_select")
            if st.button("🗑️ Elimina trasferta selezionata", key=f"{key_prefix}_trasf_elimina_btn"):
                ok, errore = elimina_trasferta(mappa_id_elimina[scelta_elimina])
                if ok:
                    notifica_e_ricarica("Trasferta eliminata.")
                else:
                    st.error(errore)


# --- SITUAZIONE IN TEMPO REALE DELL'AREA SERVICE ---
# Dove sono e cosa stanno facendo, ora, i dipendenti dell'area Service. Si ricava SOLO da
# ciò che l'app già registra (timbrature, modalità di lavoro scelta, fase aperta,
# trasferte programmate, ferie/permessi approvati): non c'è nessuna posizione GPS.
PAGINA_SITUAZIONE_SERVICE = "📍 Situazione dipendenti"
# Sotto-menu delle trasferte (uguali per amministratore, responsabile e utenti Service).
PAGINA_NUOVA_TRASFERTA = "Programmazione nuova Trasferta"
PAGINA_TRASFERTE_PROGRAMMATE = "Trasferte programmate"            # quelle ancora da fare (in programma o in corso)
PAGINA_TRASFERTE_EFFETTUATE = "Trasferte effettuate"              # quelle concluse
PAGINA_POSIZIONI = "📍 Posizione timbrature"                      # dove sono state fatte le timbrature (GPS), per responsabile e admin
PAGINA_BI = "📈 Marginalità e produttività"                      # grafici di marginalità delle commesse e produttività dei reparti
PAGINA_STATISTICHE_ASSISTENZA = "🛠️ Statistiche Assistenza"
PAGINA_REPORT_RICEVUTI = "Report interventi ricevuti"            # tutti i report inviati dai dipendenti
PAGINA_REPORT_INTERVENTO = "📷 Compila Report Intervento"        # il report che compila il dipendente per la propria trasferta
PAGINE_TRASFERTE = [PAGINA_NUOVA_TRASFERTA, PAGINA_TRASFERTE_PROGRAMMATE, PAGINA_TRASFERTE_EFFETTUATE, PAGINA_STATISTICHE_ASSISTENZA]
# Menu unico "Trasferte e Team" per chi gestisce le trasferte (area Service): le stesse
# voci dell'amministratore, più il report intervento da compilare per le proprie trasferte.
PAGINA_MAPPA_IMPIANTI = "🗺️ Mappa impianti"
PAGINA_MAPPA_IMPIANTI_VISTA = "🗺️ Mappa impianti (vista)"   # per tutti i dipendenti, nel menu delle commesse: solo illustrativa
PAGINA_DISPONIBILITA_TEAM = "📅 Disponibilità Team"
PAGINE_TRASFERTE_SERVICE = PAGINE_TRASFERTE + [PAGINA_REPORT_RICEVUTI, PAGINA_MAPPA_IMPIANTI, PAGINA_DISPONIBILITA_TEAM,
                                               PAGINA_SITUAZIONE_SERVICE, PAGINA_REPORT_INTERVENTO]

def calcola_situazione_operatore(righe, adesso):
    """Stato di un dipendente a partire dalle sue timbrature recenti. 'righe' sono tuple
    (id, Azione, Data, Ora, Luogo, Dettaglio_Trasferta, Commessa, Fase, Dettaglio_Fase).
    Stesse regole della pagina Timbrature (ultima timbratura per Data, Ora, id; turno
    'dimenticato' oltre TIMBRATURA_STALE_HOURS). Restituisce un dizionario con stato,
    dove, attivita, commessa, ultima (testo con l'orario)."""
    risultato = {"stato": "⚪ Non timbrato", "dove": "-", "attivita": "-", "commessa": "", "ultima": "-"}
    if not righe:
        return risultato
    ordinate = sorted(righe, key=lambda r: (str(r[2]), str(r[3]), r[0]))
    ultima = ordinate[-1]
    ts = _parse_timbratura_timestamp(ultima[2], ultima[3])
    if ts is None:
        return risultato
    risultato["ultima"] = ts.strftime("%H:%M") if ts.date() == adesso.date() else ts.strftime("%d/%m %H:%M")
    if ultima[1] == "Uscita":
        risultato["stato"] = "🔴 Uscito" if ts.date() == adesso.date() else "⚪ Non timbrato"
        return risultato
    if (adesso - ts).total_seconds() / 3600 > TIMBRATURA_STALE_HOURS:
        return risultato              # ingresso dimenticato da molte ore: non si considera "al lavoro"
    ultima_pausa = next((r for r in reversed(ordinate) if r[1] in ("Inizio Pausa", "Fine Pausa")), None)
    ultima_fase = next((r for r in reversed(ordinate) if r[1] in ("Inizio fase", "Fine fase")), None)
    in_pausa = bool(ultima_pausa) and ultima_pausa[1] == "Inizio Pausa"
    risultato["stato"] = "☕ In pausa" if in_pausa else "🟢 Al lavoro"
    luogo = str(ultima[4] or "").strip()
    dettaglio = str(ultima[5] or "").strip()
    if luogo == "Trasferta":
        risultato["dove"] = "In trasferta" + (f" — {dettaglio}" if dettaglio not in ("", "-", "nan", "None") else "")
    elif luogo == "Smart":
        risultato["dove"] = "Smart working"
    elif luogo == "Vimek":
        risultato["dove"] = "In sede (Vimek)"
    elif luogo:
        risultato["dove"] = luogo
    if ultima_fase and ultima_fase[1] == "Inizio fase":
        commessa, fase, nota = ultima_fase[6] or "", ultima_fase[7] or "", str(ultima_fase[8] or "").strip()
        if commessa == ATTIVITA_REPARTO:
            risultato["attivita"] = f"Attività di reparto: {fase}" + (f" ({nota})" if nota else "")
        elif commessa == ATTIVITA_VARIE:
            risultato["attivita"] = "Varie" + (f": {nota}" if nota else "")
        else:
            risultato["attivita"] = f"{commessa} → {fase}"
            risultato["commessa"] = commessa
    return risultato

def get_situazione_service(adesso=None, area=None):
    """Tabella (una riga per dipendente di TUTTE le aree, oppure solo di 'area' se indicata:
    chi programma le trasferte deve vedere tutta l'azienda) con reparto, stato, dove si
    trova, attività in corso, cliente, ultima timbratura, trasferta di oggi ed eventuale
    ferie/permesso. Sempre letta dal database (nessuna cache): è la vista 'in tempo
    reale'. Poche query in blocco, non una per dipendente."""
    adesso = adesso or get_current_datetime()
    oggi = adesso.date()
    colonne = ["Dipendente", "Reparto", "Stato", "Dove", "Attività in corso", "Cliente", "Ultima timbratura", "Trasferta di oggi", "Assenza"]
    with db_connect() as conn:
        c = conn.cursor()
        if area and area != "Tutte le aree":
            c.execute("SELECT nome, area FROM utenti WHERE LOWER(TRIM(COALESCE(area,''))) = LOWER(TRIM(?)) AND LOWER(COALESCE(role,'')) IN ('user','responsabile') ORDER BY nome", (area,))
        else:
            c.execute("SELECT nome, area FROM utenti WHERE LOWER(COALESCE(role,'')) IN ('user','responsabile') ORDER BY nome")
        reparti = {}
        for nome_u, area_u in c.fetchall():
            reparti[nome_u] = (area_u or "").strip()
        nomi = list(reparti)
        if not nomi:
            return pd.DataFrame(columns=colonne)
        segnaposto = ",".join("?" for _ in nomi)
        da = (oggi - datetime.timedelta(days=3)).isoformat()
        c.execute(f"""SELECT Dipendente, id, Azione, Data, Ora, Luogo, Dettaglio_Trasferta, Commessa, Fase, Dettaglio_Fase
                      FROM timbrature WHERE Dipendente IN ({segnaposto}) AND Data >= ?""", (*nomi, da))
        per_dip = {}
        for riga in c.fetchall():
            per_dip.setdefault(riga[0], []).append(tuple(riga[1:]))
        c.execute(f"""SELECT dipendente, cliente, indirizzo, stato, albergo FROM trasferte
                      WHERE dipendente IN ({segnaposto}) AND data_inizio <= ? AND data_fine >= ?
                      ORDER BY data_inizio, id""", (*nomi, oggi.isoformat(), oggi.isoformat()))
        trasferte = {}
        for dip, cliente, indirizzo, stato, albergo in c.fetchall():
            testo = ", ".join(x for x in ((cliente or "").strip(), ", ".join(y for y in ((indirizzo or "").strip(), (stato or "").strip()) if y)) if x)
            trasferte.setdefault(dip, []).append(testo or "(dettagli non indicati)")
        c.execute("SELECT nome, cliente FROM commesse")
        clienti = {n: (cl or "").strip() for n, cl in c.fetchall()}
    assenze = get_mappa_assenze_approvate()
    righe = []
    for nome in nomi:
        sit = calcola_situazione_operatore(per_dip.get(nome, []), adesso)
        ore_assenza = assenze.get((nome, oggi), 0.0)
        assenza = "Ferie" if ore_assenza >= 8 else (f"Permesso ({ore_assenza:g}h)" if ore_assenza > 0 else "")
        righe.append({
            "Dipendente": nome, "Reparto": reparti.get(nome, ""), "Stato": sit["stato"], "Dove": sit["dove"], "Attività in corso": sit["attivita"],
            "Cliente": clienti.get(sit["commessa"], ""), "Ultima timbratura": sit["ultima"],
            "Trasferta di oggi": " | ".join(trasferte.get(nome, [])), "Assenza": assenza,
        })
    ordine = {"🟢": 0, "☕": 1, "🔴": 2, "⚪": 3}
    righe.sort(key=lambda r: (ordine.get(r["Stato"][:1], 9), r["Dipendente"]))
    return pd.DataFrame(righe, columns=colonne)

def render_situazione_service(key_prefix):
    """Pagina 'Situazione Service': chi è al lavoro, dove (sede, smart working, trasferta e
    dove), con quale attività e per quale cliente, in questo momento. Si aggiorna da sola
    ogni 60 secondi (come le altre pagine di sola visualizzazione) e col pulsante."""
    st.subheader("📍 Situazione dipendenti")
    adesso = get_current_datetime()
    col_ora, col_btn = st.columns([3, 1])
    col_ora.caption(f"Aggiornato alle {adesso.strftime('%H:%M:%S')} del {adesso.strftime('%d/%m/%Y')} · si aggiorna da solo ogni minuto")
    col_btn.button("🔄 Aggiorna ora", key=f"{key_prefix}_situazione_aggiorna")
    reparto_scelto = st.selectbox("Reparto", get_area_names(), key=f"{key_prefix}_situazione_reparto")
    tabella = get_situazione_service(adesso, reparto_scelto)
    if tabella.empty:
        st.info("Nessun dipendente in questo reparto.")
        return
    conteggi = tabella["Stato"].str[:1].value_counts()
    in_trasferta = int(tabella["Dove"].astype(str).str.startswith("In trasferta").sum())
    c1, c2, c3, c4, c5 = st.columns(5)
    c1.metric("Al lavoro", int(conteggi.get("🟢", 0)))
    c2.metric("In pausa", int(conteggi.get("☕", 0)))
    c3.metric("In trasferta", in_trasferta)
    c4.metric("Usciti", int(conteggi.get("🔴", 0)))
    c5.metric("Non timbrati", int(conteggi.get("⚪", 0)))
    st.dataframe(tabella, use_container_width=True, hide_index=True)
    st.caption("Si ricava dalle timbrature (modalità di lavoro e fase aperta), dalle trasferte programmate e da ferie/permessi approvati: non c'è la posizione GPS. "
               "'Non timbrato' = nessun ingresso oggi.")

# --- "IL MIO REPARTO": I COLLEGHI DELLA PROPRIA AREA --------------------------------
PAGINA_MIO_REPARTO = "👥 Il mio reparto"

def carica_timbrature_reparto(nomi, da, a):
    """Timbrature dei soli dipendenti indicati nel periodo [da, a] (date), con le stesse
    colonne di carica_dati_db(): per i grafici del reparto non serve l'intero storico."""
    if not nomi:
        return pd.DataFrame(columns=EXPECTED_COLS)
    segnaposto = ",".join("?" for _ in nomi)
    with db_connect() as conn:
        df = pd.read_sql(f"""SELECT Data, Dipendente, Ora, Azione, Luogo, Dettaglio_Trasferta, Commessa, Fase, Dettaglio_Fase, Ruolo
                             FROM timbrature WHERE Dipendente IN ({segnaposto}) AND Data >= ? AND Data <= ? ORDER BY id""",
                         conn, params=(*nomi, da.isoformat(), a.isoformat()))
    if df.empty:
        return pd.DataFrame(columns=EXPECTED_COLS)
    return df.rename(columns={"Dettaglio_Trasferta": "Dettaglio Trasferta", "Dettaglio_Fase": "Dettaglio Fase"})

GANTT_REPARTO_MAX_GIORNI = 62      # oltre due mesi il grafico diventa illeggibile e la lettura pesante

def _date_input_supporta_formato():
    """True se st.date_input accetta il parametro format (versioni recenti di Streamlit)."""
    try:
        import inspect
        return "format" in inspect.signature(st.date_input).parameters
    except (TypeError, ValueError):
        return False

def preparazione_gantt_reparto(gantt):
    """Aggiunge ai segmenti del Gantt le colonne per la vista 'Giorno per giorno': Giorno
    (testo gg/mm e giorno della settimana), ora_inizio/ora_fine portate su una data fissa,
    così tutti i giorni si confrontano sullo stesso asse delle ore."""
    g = gantt.copy()
    g["Giorno"] = g["Data"].apply(lambda d: f"{['lun','mar','mer','gio','ven','sab','dom'][d.weekday()]} {d.strftime('%d/%m')}")
    base = datetime.datetime(2000, 1, 1)
    g["ora_inizio"] = g["start"].apply(lambda t: base.replace(hour=t.hour, minute=t.minute, second=t.second))
    g["ora_fine"] = g.apply(lambda r: base.replace(hour=r["end"].hour, minute=r["end"].minute, second=r["end"].second)
                            if r["end"].date() == r["start"].date() else base.replace(hour=23, minute=59), axis=1)
    return g

def render_mio_reparto(area, nome_utente, key_prefix):
    """Pagina 'Il mio reparto', per tutti i dipendenti: dove sono e su cosa stanno
    lavorando, adesso, i colleghi della PROPRIA area (nessuna altra: amministratore e
    area Service hanno invece la pagina con tutti i reparti), più il Gantt di cosa ha
    fatto il reparto in una giornata e le ore della settimana per collega e commessa."""
    st.subheader("👥 Il mio reparto")
    area = (area or "").strip()
    if not area or area.lower() == "all":
        st.info("Al tuo utente non è assegnato un reparto: chiedi all'amministratore di impostarlo.")
        return
    adesso = get_current_datetime()
    col_ora, col_btn = st.columns([3, 1])
    col_ora.caption(f"Reparto **{area}** · aggiornato alle {adesso.strftime('%H:%M')} · si aggiorna da solo ogni minuto")
    col_btn.button("🔄 Aggiorna", key=f"{key_prefix}_reparto_aggiorna")

    tabella = get_situazione_service(adesso, area)
    if tabella.empty:
        st.info("Nessun collega in questo reparto.")
        return
    conteggi = tabella["Stato"].str[:1].value_counts()
    c1, c2, c3 = st.columns(3)
    c1.metric("Al lavoro", int(conteggi.get("🟢", 0)))
    c2.metric("In pausa", int(conteggi.get("☕", 0)))
    c3.metric("Altri", int(len(tabella) - conteggi.get("🟢", 0) - conteggi.get("☕", 0)))

    # Una scheda per collega (si legge bene anche sul telefono, dove una tabella larga no)
    for _, r in tabella.iterrows():
        with st.container(border=True):
            titolo = f"**{r['Dipendente']}**" + (" (tu)" if r["Dipendente"] == nome_utente else "")
            st.markdown(f"{r['Stato']} &nbsp; {titolo}")
            righe = []
            if r["Assenza"]:
                righe.append(f"🌴 {r['Assenza']} oggi")
            if r["Dove"] and r["Dove"] != "-":
                righe.append(f"📍 {r['Dove']}")
            if r["Attività in corso"] and r["Attività in corso"] != "-":
                righe.append(f"🛠️ {r['Attività in corso']}" + (f" (cliente: {r['Cliente']})" if r["Cliente"] else ""))
            if r["Trasferta di oggi"]:
                righe.append(f"🧳 Trasferta oggi: {r['Trasferta di oggi']}")
            if r["Ultima timbratura"] and r["Ultima timbratura"] != "-":
                righe.append(f"🕒 Ultima timbratura: {r['Ultima timbratura']}")
            st.caption("  \n".join(righe) if righe else "Nessuna attività registrata.")

    nomi = tabella["Dipendente"].tolist()
    st.markdown("---")
    st.markdown("### 📊 Gantt del reparto")
    oggi_d = adesso.date()
    periodo = st.date_input("Periodo (dal - al)", value=(oggi_d - datetime.timedelta(days=oggi_d.weekday()), oggi_d),
                            key=f"{key_prefix}_reparto_periodo", format="DD/MM/YYYY") if _date_input_supporta_formato() else \
              st.date_input("Periodo (dal - al)", value=(oggi_d - datetime.timedelta(days=oggi_d.weekday()), oggi_d), key=f"{key_prefix}_reparto_periodo")
    if isinstance(periodo, (tuple, list)):
        if len(periodo) != 2:
            st.info("Scegli anche la data di fine: basta cliccare un secondo giorno (anche lo stesso, per un giorno solo).")
            return
        dal, al = periodo
    else:
        dal = al = periodo
    if al < dal:
        dal, al = al, dal
    if (al - dal).days > GANTT_REPARTO_MAX_GIORNI:
        st.warning(f"Periodo troppo lungo: mostro gli ultimi {GANTT_REPARTO_MAX_GIORNI} giorni, fino al {al.strftime('%d/%m/%Y')}.")
        dal = al - datetime.timedelta(days=GANTT_REPARTO_MAX_GIORNI)
    colleghi = st.selectbox("Collega", ["Tutto il reparto"] + nomi, key=f"{key_prefix}_reparto_collega")
    nomi_gantt = nomi if colleghi == "Tutto il reparto" else [colleghi]
    vista = "Linea del tempo"
    if dal != al:
        vista = st.radio("Vista", ["Linea del tempo", "Giorno per giorno"], horizontal=True, key=f"{key_prefix}_reparto_vista",
                         help="Linea del tempo: una riga per collega lungo tutto il periodo. Giorno per giorno: una riga per giorno, con le ore della giornata.")
    # un giorno in più: l'uscita di un turno notturno cade il giorno dopo (vedi _assegna_turni_notturni)
    df_periodo = carica_timbrature_reparto(nomi_gantt, dal, al + datetime.timedelta(days=1))
    segmenti = [compute_commessa_gantt_segments(df_periodo, dal, al, n) for n in nomi_gantt]
    segmenti = [x for x in segmenti if not x.empty]
    if not segmenti:
        st.info("Nessuna fase lavorata in questo periodo.")
    else:
        gantt = pd.concat(segmenti, ignore_index=True)
        gantt = preparazione_gantt_reparto(gantt)
        tooltip = ["Dipendente:N", "Commessa:N", "Fase:N", "Giorno:N", "start:T", "end:T", "Ore:Q"]
        if vista == "Giorno per giorno":
            grafico = alt.Chart(gantt).mark_bar().encode(
                x=alt.X("ora_inizio:T", title="Ora del giorno", axis=alt.Axis(format="%H:%M")), x2="ora_fine:T",
                y=alt.Y("Giorno:N", title=None, sort=alt.EncodingSortField(field="Data", order="ascending")),
                color=alt.Color("Commessa:N"), tooltip=tooltip
            ).properties(height=34 * gantt["Giorno"].nunique() + 80)
        else:
            grafico = alt.Chart(gantt).mark_bar().encode(
                x=alt.X("start:T", title="Data e ora"), x2="end:T", y=alt.Y("Dipendente:N", title=None),
                color=alt.Color("Commessa:N"), tooltip=tooltip
            ).properties(height=50 * len(nomi_gantt) + 80)
        st.altair_chart(grafico, use_container_width=True)
        st.caption("Ogni barra è una fase timbrata (colore = commessa). Per le scadenze delle commesse del reparto vai su Commesse → Pianificazione.")

    st.markdown("### ⏱️ Ore per collega e commessa nel periodo")
    ore = compute_hours_by_commessa(df_periodo, dal, al) if not df_periodo.empty else pd.DataFrame()
    if ore.empty:
        st.info("Nessuna ora su commessa in questo periodo.")
    else:
        st.caption(f"Dal {dal.strftime('%d/%m/%Y')} al {al.strftime('%d/%m/%Y')}")
        st.dataframe(ore.pivot_table(index="Dipendente", columns="Commessa", values="Ore_lavorate", aggfunc="sum", fill_value=0), use_container_width=True)


REPORT_PER_PAGINA = 10

def _html_testo_a_capo(testo_):
    from html import escape as _h
    return _h(str(testo_ or "")).replace("\n", "<br>")

def render_schede_report(report_df, key_prefix, titolo_pdf):
    """Mostra i report a schede estese (non in tabella): dati della trasferta, descrizione per
    intero, foto a richiesta e PDF del singolo report; in alto il PDF di tutti i report
    della selezione. Le schede sono a pagine di REPORT_PER_PAGINA per non caricare troppe cose."""
    n = len(report_df)
    if n == 0:
        return
    pagine = max(1, math.ceil(n / REPORT_PER_PAGINA))
    pagina = 1
    if pagine > 1:
        pagina = int(st.number_input(f"Pagina (da 1 a {pagine})", min_value=1, max_value=pagine, value=1, step=1, key=f"{key_prefix}_rep_pagina"))
    st.caption(f"{n} report" + (f" · pagina {pagina} di {pagine}" if pagine > 1 else ""))

    # PDF di tutta la selezione (non solo della pagina visibile)
    con_foto_pdf = st.checkbox("Includi le foto nel PDF", value=True, key=f"{key_prefix}_rep_pdf_foto")
    chiave_tutti = f"{key_prefix}_pdf_tutti"
    if PDF_AVAILABLE:
        if st.button(f"📄 Prepara il PDF di tutti i {n} report", key=f"{key_prefix}_rep_pdf_tutti_prepara"):
            ids_tutti = report_df["ID"].tolist()
            completi = get_report_interventi_completi(ids_tutti)
            for r in completi:
                r["foto"] = get_foto_report(r["id"]) if con_foto_pdf else []
            st.session_state[chiave_tutti] = (generate_pdf_report_interventi(completi, titolo_pdf, con_foto_pdf), n)
        if st.session_state.get(chiave_tutti):
            dati_pdf, n_pdf = st.session_state[chiave_tutti]
            st.download_button(f"⬇️ Scarica il PDF ({n_pdf} report)", data=dati_pdf, file_name=f"report_interventi_{datetime.date.today().isoformat()}.pdf",
                               mime="application/pdf", key=f"{key_prefix}_rep_pdf_tutti_scarica")
    else:
        st.info("ℹ️ Per abilitare i PDF installa: pip install reportlab")

    visibili = report_df.iloc[(pagina - 1) * REPORT_PER_PAGINA: pagina * REPORT_PER_PAGINA]
    completi_visibili = {r["id"]: r for r in get_report_interventi_completi(visibili["ID"].tolist())}
    for _, riga in visibili.iterrows():
        rid = int(riga["ID"])
        r = completi_visibili.get(rid)
        if not r:
            continue
        titolo = f"Report n. {rid} · {r['dipendente']} · {r['commessa'] or r['trasferta_commessa'] or 'senza commessa'} · {r['giorno'] or r['data_report']}"
        with st.container(border=True):
            st.markdown(f"#### 📷 {titolo}")
            c1, c2, c3, c4 = st.columns(4)
            c1.metric("Giorno", str(r["giorno"] or r["data_report"] or "-"))
            c2.metric("Ore di lavoro", f"{float(r['ore_lavoro']):.2f} h" if r["ore_lavoro"] else "-")
            c3.metric("Viaggio effettivo", formatta_durata(r["viaggio_effettivo"]) if r["viaggio_effettivo"] else "-")
            c4.metric("Foto", int(riga["N. foto"]))
            dettagli = [f"{e}: {val}" for e, val in _riepilogo_report(r) if e in ("Cliente / luogo", "Commessa", "Trasferta", "Stato / indirizzo", "Albergo", "Mezzi", "Report inviato il")]
            if dettagli:
                st.caption(" · ".join(dettagli))
            st.markdown("**Descrizione del lavoro svolto**")
            st.markdown(f"<div style='white-space:normal'>{_html_testo_a_capo(r['descrizione'])}</div>", unsafe_allow_html=True)

            if int(riga["N. foto"]) > 0 and st.checkbox(f"Mostra le {int(riga['N. foto'])} foto", key=f"{key_prefix}_rep_mostra_foto_{rid}"):
                for nome_file, dati_foto in get_foto_report(rid):
                    st.image(dati_foto, caption=nome_file, use_container_width=True)

            if PDF_AVAILABLE:
                chiave_pdf = f"{key_prefix}_pdf_{rid}"
                if st.button("📄 Prepara PDF di questo report", key=f"{key_prefix}_rep_pdf_prepara_{rid}"):
                    r_pdf = dict(r)
                    r_pdf["foto"] = get_foto_report(rid) if con_foto_pdf else []
                    st.session_state[chiave_pdf] = generate_pdf_report_interventi([r_pdf], titolo, con_foto_pdf)
                if st.session_state.get(chiave_pdf):
                    st.download_button("⬇️ Scarica il PDF", data=st.session_state[chiave_pdf], file_name=f"report_intervento_{rid}.pdf",
                                       mime="application/pdf", key=f"{key_prefix}_rep_pdf_scarica_{rid}")

def render_report_interventi_ricevuti(key_prefix):
    """Sotto-pagina 'Report interventi ricevuti': tutti i report inviati dai dipendenti in
    trasferta, a schede estese con descrizione completa e foto, filtrabili per dipendente,
    commessa e periodo, salvabili in PDF (singolo report o tutti quelli selezionati)."""
    st.subheader("📷 Report interventi ricevuti")
    report_tutti = get_report_interventi_dettaglio()
    if report_tutti.empty:
        st.info("Nessun report intervento inviato finora.")
        return
    col1, col2 = st.columns(2)
    with col1:
        dipendenti_con_report = sorted(report_tutti["Dipendente"].dropna().unique().tolist())
        filtro_dip = st.selectbox("Dipendente", ["Tutti"] + dipendenti_con_report, key=f"{key_prefix}_report_filtro_dip")
    with col2:
        commesse_con_report = sorted({x for x in report_tutti["Commessa"].dropna().unique().tolist() if x})
        filtro_comm = st.selectbox("Commessa", ["Tutte"] + commesse_con_report, key=f"{key_prefix}_report_filtro_comm")
    if st.checkbox("Filtra per periodo (data del report)", key=f"{key_prefix}_report_filtro_periodo_on"):
        oggi = datetime.date.today()
        periodo = st.date_input("Periodo", value=(oggi.replace(day=1), oggi), key=f"{key_prefix}_report_filtro_periodo")
        if isinstance(periodo, (tuple, list)) and len(periodo) == 2:
            da, a = periodo[0].isoformat(), periodo[1].isoformat()
            report_tutti = report_tutti[(report_tutti["Data report"].astype(str) >= da) & (report_tutti["Data report"].astype(str) <= a)]
    if filtro_dip != "Tutti":
        report_tutti = report_tutti[report_tutti["Dipendente"] == filtro_dip]
    if filtro_comm != "Tutte":
        report_tutti = report_tutti[report_tutti["Commessa"] == filtro_comm]
    report_tutti = report_tutti.reset_index(drop=True)
    if report_tutti.empty:
        st.info("Nessun report con questi filtri.")
        return
    filtri_txt = ", ".join(x for x in (f"dipendente {filtro_dip}" if filtro_dip != "Tutti" else "", f"commessa {filtro_comm}" if filtro_comm != "Tutte" else "") if x)
    render_schede_report(report_tutti, key_prefix, "Report interventi" + (f" - {filtri_txt}" if filtri_txt else " - tutti"))


def render_report_intervento(dipendente_nome, df, key_prefix):
    """Il dipendente compila il report di un intervento svolto durante una propria
    trasferta già programmata (cliente/luogo, descrizione, commessa/fase) e può
    allegare una o più foto. Le ore di lavoro NON si inseriscono a mano: vengono
    calcolate automaticamente dalle sue timbrature reali (Ingresso/Uscita) del
    giorno dell'intervento scelto."""
    st.subheader("📷 Report Intervento")
    trasferte_dipendente = get_trasferte_dipendente(dipendente_nome)
    if trasferte_dipendente.empty:
        st.info("Non hai ancora trasferte programmate a cui associare un report. Contatta l'area Service.")
        _render_report_inviati(dipendente_nome)      # i report già inviati si vedono comunque
        return

    opzioni_trasferta = [
        f"#{id_} - {dal} → {al}" + (f" ({cliente}" + (f", {stato})" if stato else ")") if cliente else "")
        for id_, dal, al, cliente, stato in zip(trasferte_dipendente["ID"], trasferte_dipendente["Dal"], trasferte_dipendente["Al"],
                                                  trasferte_dipendente["Cliente"], trasferte_dipendente["Stato"])
    ]
    mappa_trasferta_id = dict(zip(opzioni_trasferta, trasferte_dipendente["ID"].tolist()))
    trasferta_scelta_label = st.selectbox("Trasferta di riferimento", opzioni_trasferta, key=f"{key_prefix}_rep_trasferta")
    trasferta_id_scelta = mappa_trasferta_id[trasferta_scelta_label]
    riga_trasferta_scelta = trasferte_dipendente[trasferte_dipendente["ID"] == trasferta_id_scelta].iloc[0]
    data_inizio_trasferta_scelta = datetime.date.fromisoformat(str(riga_trasferta_scelta["Dal"])[:10])
    data_fine_trasferta_scelta = datetime.date.fromisoformat(str(riga_trasferta_scelta["Al"])[:10])

    # Precompilato con cliente/indirizzo già noti dalla trasferta scelta, per non
    # farli riscrivere a mano: resta comunque modificabile per ogni singola trasferta
    # (la chiave include l'id, così cambiando trasferta il default si aggiorna).
    cliente_default_rep = str(riga_trasferta_scelta.get("Cliente") or "").strip()
    indirizzo_default_rep = str(riga_trasferta_scelta.get("Indirizzo") or "").strip()
    if cliente_default_rep and indirizzo_default_rep:
        default_cliente_luogo_rep = f"{cliente_default_rep} - {indirizzo_default_rep}"
    else:
        default_cliente_luogo_rep = cliente_default_rep or indirizzo_default_rep
    cliente_luogo_rep = st.text_input("Cliente / luogo dell'intervento", value=default_cliente_luogo_rep,
                                       key=f"{key_prefix}_rep_luogo_{trasferta_id_scelta}")
    descrizione_rep = st.text_area("Descrizione del lavoro svolto", key=f"{key_prefix}_rep_descrizione")

    # Il giorno dell'intervento deve rientrare nel periodo Dal/Al della trasferta
    # scelta sopra: altrimenti le ore calcolate si riferirebbero a una giornata che
    # non ha niente a che fare con quella trasferta (es. una giornata normale in sede).
    oggi_rep = datetime.date.today()
    valore_default_giorno_rep = oggi_rep if data_inizio_trasferta_scelta <= oggi_rep <= data_fine_trasferta_scelta else data_inizio_trasferta_scelta
    giorno_intervento_rep = st.date_input("Giorno dell'intervento", value=valore_default_giorno_rep,
                                           min_value=data_inizio_trasferta_scelta, max_value=data_fine_trasferta_scelta,
                                           key=f"{key_prefix}_rep_giorno_{trasferta_id_scelta}")
    st.caption(f"Deve rientrare nel periodo della trasferta scelta ({data_inizio_trasferta_scelta.isoformat()} → {data_fine_trasferta_scelta.isoformat()}).")
    ore_calcolate_rep = calcola_ore_lavorate_periodo(df, dipendente_nome, giorno_intervento_rep, giorno_intervento_rep)
    st.metric("Ore di lavoro (calcolate dalle tue timbrature)", f"{ore_calcolate_rep:.2f} h")
    st.caption("Le ore vengono calcolate automaticamente dalle timbrature Ingresso/Uscita registrate per il giorno indicato sopra: se risultano 0, verifica di aver timbrato quel giorno.")

    commesse_rep = get_commesse_names()
    commessa_rep, fase_rep = None, None
    if commesse_rep:
        commessa_scelta_rep = st.selectbox("Commessa (opzionale)", ["(nessuna)"] + commesse_rep, key=f"{key_prefix}_rep_commessa")
        if commessa_scelta_rep != "(nessuna)":
            commessa_rep = commessa_scelta_rep
            fasi_rep = get_fasi_per_commessa_e_area(commessa_rep, get_user_area_by_name(dipendente_nome))
            if fasi_rep:
                fase_scelta_rep = st.selectbox("Fase (opzionale)", ["(nessuna)"] + fasi_rep, key=f"{key_prefix}_rep_fase")
                fase_rep = fase_scelta_rep if fase_scelta_rep != "(nessuna)" else None

    st.markdown("**🚗 Ore di viaggio**")
    prev_rep = riga_trasferta_scelta.get("Ore viaggio previste")
    eff_rep = riga_trasferta_scelta.get("Ore viaggio effettive")
    if pd.notna(prev_rep) and prev_rep:
        st.caption(f"Viaggio previsto per questa trasferta: **{formatta_durata(prev_rep)}** in totale (andata e ritorno se previsto).")
    if pd.notna(eff_rep) and eff_rep:
        st.caption(f"Hai già indicato **{formatta_durata(eff_rep)}** di viaggio effettivo per questa trasferta: inserendo un nuovo valore lo sostituisci.")
    ore_viaggio_rep = st.number_input("Ore di viaggio effettive di tutta la trasferta (andata + ritorno; 0 = non indicare)",
                                      min_value=0.0, max_value=ORE_MAX_VIAGGIO, step=0.25, value=0.0,
                                      key=f"{key_prefix}_rep_ore_viaggio_{trasferta_id_scelta}")

    if not PIL_AVAILABLE:
        st.caption("ℹ️ Le foto verranno salvate senza compressione (libreria Pillow non disponibile).")
    foto_caricate = st.file_uploader("Foto dell'intervento (opzionale, puoi caricarne più di una)",
                                      type=["png", "jpg", "jpeg"], accept_multiple_files=True,
                                      key=f"{key_prefix}_rep_foto")

    if st.button("💾 Salva report intervento", key=f"{key_prefix}_rep_salva"):
        ok, errore = salva_report_intervento(trasferta_id_scelta, dipendente_nome, cliente_luogo_rep,
                                              descrizione_rep, ore_calcolate_rep, commessa_rep, fase_rep, foto_caricate,
                                              data_intervento=giorno_intervento_rep, ore_viaggio=ore_viaggio_rep or None)
        if ok:
            notifica_e_ricarica("Report salvato.")
        else:
            st.error(errore)

    # Recupero retroattivo: trasferte con un rapporto già consegnato ma senza le ore di viaggio.
    mancanti = get_trasferte_senza_ore_viaggio(dipendente_nome)
    if not mancanti.empty:
        st.markdown("---")
        st.markdown("**🕓 Completa le ore di viaggio dei rapporti già consegnati**")
        st.caption("Queste trasferte hanno già un rapporto, ma non le ore di viaggio effettive: indicale qui e verranno registrate sulla trasferta.")
        opzioni_mancanti = [f"#{id_} - {dal} → {al}" + (f" ({cliente})" if cliente else "")
                            for id_, dal, al, cliente in zip(mancanti["ID"], mancanti["Dal"], mancanti["Al"], mancanti["Cliente"])]
        mappa_mancanti = dict(zip(opzioni_mancanti, mancanti["ID"].tolist()))
        scelta_mancante = st.selectbox("Trasferta da completare", opzioni_mancanti, key=f"{key_prefix}_rep_viaggio_retro_sel")
        id_mancante = mappa_mancanti[scelta_mancante]
        previste_mancante = mancanti[mancanti["ID"] == id_mancante].iloc[0]["Ore viaggio previste"]
        if pd.notna(previste_mancante) and previste_mancante:
            st.caption(f"Viaggio previsto: {formatta_durata(previste_mancante)}")
        ore_retro = st.number_input("Ore di viaggio effettive (andata + ritorno)", min_value=0.0, max_value=ORE_MAX_VIAGGIO, step=0.25, value=0.0,
                                    key=f"{key_prefix}_rep_viaggio_retro_ore_{id_mancante}")
        if st.button("💾 Registra ore di viaggio", key=f"{key_prefix}_rep_viaggio_retro_salva"):
            ok_retro, errore_retro = imposta_ore_viaggio_effettive(id_mancante, dipendente_nome, ore_retro)
            if ok_retro:
                notifica_e_ricarica("Ore di viaggio registrate.")
            else:
                st.error(errore_retro)

    _render_report_inviati(dipendente_nome)

def _render_report_inviati(dipendente_nome):
    """Elenco dei report intervento già inviati da questo dipendente."""
    st.markdown("---")
    st.markdown("**I tuoi report inviati**")
    report_dip = get_report_interventi_dettaglio(dipendente=dipendente_nome)
    if report_dip.empty:
        st.info("Nessun report inviato finora.")
    else:
        render_schede_report(report_dip, f"mieirep_{re.sub(r'[^0-9A-Za-z]', '_', dipendente_nome)}", f"Report interventi di {dipendente_nome}")

# Colori della colonna Stato in "Disponibilità Team": verde = in sede, blu = in trasferta,
# arancione = ferie, viola = permesso (valori di compute_disponibilita_giornaliera).
COLORI_STATO_DISPONIBILITA = {"In sede": "#16a34a", "In trasferta": "#2563eb", "Ferie": "#d97706", "Permesso": "#7c3aed"}

def evidenzia_stato_disponibilita(df):
    """Styler che colora la casella 'Stato' della tabella Disponibilità Team in base al
    suo valore, per vedere a colpo d'occhio chi è in sede, in trasferta, in ferie o in
    permesso. Un valore non previsto resta senza colore; tabella vuota o senza colonna
    Stato: restituita invariata."""
    if df is None or df.empty or "Stato" not in df.columns:
        return df
    def colora(colonna):
        return [f"background-color: {COLORI_STATO_DISPONIBILITA[v]}33; color: {COLORI_STATO_DISPONIBILITA[v]}; font-weight: 600"
                if v in COLORI_STATO_DISPONIBILITA else "" for v in colonna]
    return df.style.apply(colora, subset=["Stato"])

def render_disponibilita_team(area_default=None, forza_area=False, key_prefix=""):
    """Vista 'chi è dove' per un giorno scelto: in sede, in trasferta o in ferie/
    permesso. È una vista di pianificazione basata sulle trasferte programmate e
    sulle richieste ferie/permessi già approvate, non sulle timbrature effettive."""
    st.subheader("📅 Disponibilità Team")
    data_riferimento = st.date_input("Giorno", value=datetime.date.today(), key=f"{key_prefix}_disp_data")

    if forza_area:
        area_scelta = area_default
        st.caption(f"Reparto: {area_scelta}")
    else:
        aree_disponibili = get_area_names()
        area_scelta = st.selectbox("Reparto", aree_disponibili, key=f"{key_prefix}_disp_area")

    disponibilita_df = compute_disponibilita_giornaliera(data_riferimento, area_scelta)
    if disponibilita_df.empty:
        st.info("Nessun dipendente trovato per questo reparto.")
        return
    st.dataframe(evidenzia_stato_disponibilita(disponibilita_df), use_container_width=True)
    st.caption("🟢 In sede · 🔵 In trasferta · 🟠 Ferie · 🟣 Permesso. Basata sulle trasferte programmate e sulle richieste ferie/permessi già approvate: se un dipendente non risulta né in trasferta né in ferie/permesso viene mostrato come 'In sede', indipendentemente dalle timbrature effettive del giorno.")

COLORI_STATO_FASE = {
    "Da iniziare": "#6b7280",
    "In corso": "#2563eb",
    "In pausa": "#d97706",
    "Completata": "#16a34a",
}

# Stessi colori usati anche per lo stato della commessa (stessi valori possibili -
# vedi STATI_COMMESSA_DISPONIBILI), e una palette analoga per la priorità: usati
# per i badge colorati nelle liste/schede delle commesse (Gestione Commesse,
# Resoconto Commesse, Le mie Commesse), come chiesto da Marco per distinguerle a
# colpo d'occhio invece che solo per testo.
COLORI_STATO_COMMESSA = COLORI_STATO_FASE
COLORI_PRIORITA_COMMESSA = {
    "Bassa": "#16a34a",
    "Media": "#d97706",
    "Alta": "#dc2626",
}

def _render_tag_pills(coppie_etichetta_colore):
    """Disegna una riga di 'tag' colorati (etichetta, colore esadecimale), come le
    etichette colorate per fase viste nell'esempio di Marco: usata per mostrare a
    colpo d'occhio, su ogni scheda commessa, quali macro-fasi ci sono e a che punto
    sono (colore = stato aggregato di quella macro-fase)."""
    if not coppie_etichetta_colore:
        return
    html = " ".join(
        f'<span style="background-color:{colore}22;color:{colore};border:1px solid {colore};'
        f'border-radius:12px;padding:2px 10px;margin:2px;display:inline-block;font-size:0.85em;">{etichetta}</span>'
        for etichetta, colore in coppie_etichetta_colore
    )
    st.markdown(html, unsafe_allow_html=True)

VISTE_LE_MIE_COMMESSE = ["📋 Da fare", "▶️ In corso", "⏸️ In pausa", "✅ Completate"]
_STATO_PER_VISTA_LE_MIE_COMMESSE = {
    "📋 Da fare": "Da iniziare",
    "▶️ In corso": "In corso",
    "⏸️ In pausa": "In pausa",
    "✅ Completate": "Completata",
}

def filtra_commesse_per_vista(riepilogo, vista_scelta):
    """Filtra il riepilogo di 'Le mie Commesse' in base alla vista scelta col radio
    (Da fare/In corso/In pausa/Completate): ogni vista mostra solo le commesse con
    quello specifico stato, uno a uno (a differenza di prima, dove 'Da fare'
    includeva anche le commesse già 'In corso', che invece Marco ha chiesto di
    vedere in una scheda separata)."""
    stato_cercato = _STATO_PER_VISTA_LE_MIE_COMMESSE.get(vista_scelta)
    if stato_cercato is None or riepilogo.empty:
        return riepilogo.iloc[0:0]
    return riepilogo[riepilogo["Stato"] == stato_cercato]

def render_le_mie_commesse(dipendente_nome, area, key_prefix):
    """Le commesse (non le singole fasi) in cui questo dipendente ha almeno una fase
    assegnata nel proprio reparto, in forma di scheda: la commessa è il contenitore
    più grande, come chiesto da Marco, e il suo stato (Da iniziare/In corso/In
    pausa/Completata) NON si imposta più a mano ma si calcola in automatico dagli
    stati delle sue fasi. Ogni scheda mostra un'etichetta colorata per ogni
    macro-fase presente sulla commessa (di qualsiasi reparto, per avere visibilità
    sull'intero processo produttivo) e, aprendola, l'elenco completo delle sue fasi:
    lo stato di una fase si può cambiare solo se è del proprio reparto ed è
    assegnata a sé (o a nessuno) - vedi puo_modificare_stato_fase."""
    st.subheader("🏭 Le mie Commesse")
    riepilogo = get_commesse_con_fasi_assegnate(dipendente_nome, area)
    if riepilogo.empty:
        st.info("Nessuna fase è ancora stata assegnata specificamente a te. Le fasi non assegnate a nessuno restano comunque disponibili nella scheda Timbrature.")
        return

    vista_scelta = st.radio("Vista", VISTE_LE_MIE_COMMESSE, horizontal=True, key=f"{key_prefix}_commesse_vista")
    filtrate = filtra_commesse_per_vista(riepilogo, vista_scelta)

    if filtrate.empty:
        st.info("Nessuna commessa in questa categoria.")
        return

    for _, riga_commessa in filtrate.iterrows():
        commessa = riga_commessa["Commessa"]
        cliente = riga_commessa["Cliente"] if pd.notna(riga_commessa["Cliente"]) and riga_commessa["Cliente"] else ""
        tipologia = riga_commessa["Tipologia impianto"] if pd.notna(riga_commessa["Tipologia impianto"]) and riga_commessa["Tipologia impianto"] else ""
        with st.container(border=True):
            titolo = f"**{commessa}**"
            if cliente:
                titolo += f" — {cliente}"
            if tipologia:
                titolo += f" ({tipologia})"
            st.write(titolo)
            _render_tag_pills([
                (riga_commessa["Priorità"], COLORI_PRIORITA_COMMESSA.get(riga_commessa["Priorità"], "#6b7280")),
                (riga_commessa["Stato"], COLORI_STATO_COMMESSA.get(riga_commessa["Stato"], "#6b7280")),
            ])

            # Tutte le fasi della commessa, di ogni reparto: per avere visibilità
            # sull'intero processo produttivo, non solo sulla propria parte.
            fasi_tutte = get_fasi_commessa(commessa)
            macro_fasi_presenti = {}
            for row in fasi_tutte:
                macro_fasi_presenti.setdefault(row[5] or "Altro", []).append(row[6])
            pills = [(macro_fase, COLORI_STATO_FASE.get(_aggrega_stati_fasi(stati), "#6b7280"))
                     for macro_fase, stati in macro_fasi_presenti.items()]
            _render_tag_pills(pills)

            with st.expander("🔍 Vedi tutte le fasi"):
                for row in fasi_tutte:
                    fase_id, nome_fase, area_fase, ore, operatore, macro_fase, stato_fase = row
                    modificabile = puo_modificare_stato_fase(area_fase, operatore, dipendente_nome, area)
                    col_info, col_stato = st.columns([3, 2])
                    with col_info:
                        etichetta_operatore = operatore if operatore else "chiunque nel reparto"
                        st.write(f"**{nome_fase}** ({macro_fase or 'Altro'} - {area_fase}, {ore:g}h, assegnata a: {etichetta_operatore})")
                    with col_stato:
                        if modificabile:
                            nuovo_stato_fase = st.selectbox(
                                "Stato", options=STATI_COMMESSA_DISPONIBILI,
                                index=STATI_COMMESSA_DISPONIBILI.index(stato_fase) if stato_fase in STATI_COMMESSA_DISPONIBILI else 0,
                                key=f"{key_prefix}_stato_fase_{fase_id}")
                            if nuovo_stato_fase != stato_fase:
                                ok, errore = aggiorna_stato_fase(fase_id, nuovo_stato_fase, dipendente_nome, area)
                                if ok:
                                    st.rerun()
                                else:
                                    st.error(errore)
                        else:
                            st.caption(f"Stato: {stato_fase} (altro reparto/operatore)")

    st.caption("Ordinate per priorità (Alta prima). La priorità la imposta l'amministratore in 'Gestione Commesse'; lo stato di ogni commessa si calcola invece in automatico dagli stati delle sue fasi.")

# --- FUNZIONI RUOLO RESPONSABILE ---

def get_responsabile_area(area):
    """Recupera il responsabile di un'area."""
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("SELECT nome FROM utenti WHERE area = ? AND role = 'responsabile' LIMIT 1", (area,))
        row = c.fetchone()
        return row[0] if row else None

def get_utenti_responsabile(username):
    """Recupera i dipendenti di cui è responsabile."""
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("SELECT area FROM utenti WHERE username = ?", (username,))
        row = c.fetchone()
        if not row:
            return []
        area = row[0]
        c.execute("SELECT nome FROM utenti WHERE area = ? AND role = 'user' ORDER BY nome", (area,))
        return [r[0] for r in c.fetchall()]

# --- FUNZIONI DI CALCOLO E TABELLE (Invariate rispetto a prima, ma alleggerite) ---

def attach_request_area(df_requests):
    if df_requests.empty: return df_requests.copy()
    df = df_requests.copy()
    df["Area"] = df["Dipendente"].map(get_users_area_map()).fillna("Unknown")
    return df

# Giorni di ferie: si scalano solo i giorni lavorativi. Il sabato non è lavorativo
# (settimana di 5 giorni; metti True se in azienda il sabato conta come giorno di ferie).
SABATO_LAVORATIVO = False
# Festività locali (es. il santo patrono) come coppie (mese, giorno): ((6, 13),) = 13 giugno.
# Le festività nazionali sono già comprese (vedi festivita_italiane).
FESTIVITA_LOCALI = ()

def calculate_ferie_days(start_date, end_date):
    """Giorni di ferie da scalare tra due date (estremi inclusi): solo i giorni lavorativi,
    cioè senza domeniche, sabati (se SABATO_LAVORATIVO è False), festività nazionali e
    festività locali (FESTIVITA_LOCALI)."""
    if pd.isna(start_date) or pd.isna(end_date) or end_date < start_date: return 0
    festivi = {}
    giorni = 0
    giorno = start_date
    while giorno <= end_date:
        if giorno.weekday() < 6 and (giorno.weekday() < 5 or SABATO_LAVORATIVO):
            if giorno.year not in festivi:
                festivi[giorno.year] = festivita_italiane(giorno.year)
            if giorno not in festivi[giorno.year] and (giorno.month, giorno.day) not in FESTIVITA_LOCALI:
                giorni += 1
        giorno += datetime.timedelta(days=1)
    return giorni

NOTA_SALDI_FERIE = ("Disponibili = spettanza dell'anno secondo il livello CCNL del dipendente (impostabile in Utenti e password → Livelli CCNL), "
                    "in proporzione ai mesi dalla data di assunzione. Le ferie si contano in giorni lavorativi: sabati, domeniche e festivi non vengono scalati.")

def get_users_data_assunzione_map():
    """Mappa {nome_dipendente: data di assunzione (date) o None}, una sola query."""
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("SELECT nome, data_assunzione FROM utenti")
        righe = c.fetchall()
    mappa = {}
    for nome, valore in righe:
        try:
            mappa[nome] = datetime.datetime.strptime(valore, "%Y-%m-%d").date() if valore else None
        except (ValueError, TypeError):
            mappa[nome] = None
    return mappa

def get_livelli_ferie_permessi_map():
    """Mappa {livello: (ferie_giorni_anno, permesso_ore_anno)}, una sola query."""
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("SELECT livello, ferie_giorni_anno, permesso_ore_anno FROM livelli_ferie_permessi")
        return {r[0]: (float(r[1]), float(r[2])) for r in c.fetchall()}

def compute_leave_balances(df_requests, year=None, area="Tutte le aree"):
    """Saldo ferie/permessi per dipendente nell'anno indicato (di base quello in corso).
    Usa le stesse regole del cartellino mensile (compute_saldo_ferie_permessi_mensile): il
    monte annuale è quello del livello CCNL del dipendente, in proporzione alla data di
    assunzione, e le ferie si contano in giorni lavorativi."""
    anno = year if year is not None else datetime.date.today().year
    requests = attach_request_area(df_requests)
    required_cols = ["Dipendente", "Stato", "Tipo", "Data_inizio", "Data_fine", "Ore_permesso"]
    colonne = ["Dipendente", "Area", "Ferie disponibili", "Ferie usate", "Ferie residue", "Permesso ore disponibili", "Permesso ore usate", "Permesso ore residue"]
    if requests.empty or not all(col in requests.columns for col in required_cols):
        return pd.DataFrame(columns=colonne)
    requests["Data_inizio"] = pd.to_datetime(requests["Data_inizio"], errors="coerce").dt.date
    requests["Data_fine"] = pd.to_datetime(requests["Data_fine"], errors="coerce").dt.date
    if area != "Tutte le aree" and "Area" in requests.columns: requests = requests[requests["Area"] == area]

    inizio_anno, fine_anno = datetime.date(anno, 1, 1), datetime.date(anno, 12, 31)
    rows = []
    mappa_aree = get_users_area_map()  # una sola query, invece di una per dipendente nel ciclo
    mappa_livelli = get_users_livello_map()
    mappa_ferie_livello = get_livelli_ferie_permessi_map()
    mappa_assunzioni = get_users_data_assunzione_map()
    for name in get_users_in_area(area):
        area_name = mappa_aree.get(name, "Unknown")
        ferie_annue, permesso_annuo = mappa_ferie_livello.get(mappa_livelli.get(name, ""), (float(DEFAULT_FERIE_GIORNI), float(DEFAULT_PERMESSO_ORE)))
        mesi = mesi_maturazione_nell_anno(mappa_assunzioni.get(name), anno, 12)
        ferie_disponibili = round(ferie_annue / 12 * mesi, 2)
        permesso_disponibile = round(permesso_annuo / 12 * mesi, 2)
        user_requests = requests[(requests["Dipendente"] == name) & (requests["Stato"] == "Approvato")]
        ferie_presi = 0; permesso_ore_presi = 0.0
        for _, row in user_requests.iterrows():
            if pd.isna(row["Data_inizio"]) or pd.isna(row["Data_fine"]):
                continue
            if row["Tipo"] == "Ferie":
                # solo i giorni che cadono nell'anno (una ferie a cavallo d'anno si divide)
                ferie_presi += calculate_ferie_days(max(row["Data_inizio"], inizio_anno), min(row["Data_fine"], fine_anno))
            elif row["Tipo"] == "Permesso" and row["Data_inizio"].year == anno:
                try: permesso_ore_presi += float(row["Ore_permesso"]) if row["Ore_permesso"] else 0.0
                except (TypeError, ValueError): pass
        rows.append({"Dipendente": name, "Area": area_name, "Ferie disponibili": ferie_disponibili, "Ferie usate": ferie_presi,
                     "Ferie residue": round(max(ferie_disponibili - ferie_presi, 0), 2),
                     "Permesso ore disponibili": permesso_disponibile, "Permesso ore usate": round(permesso_ore_presi, 1),
                     "Permesso ore residue": round(max(permesso_disponibile - permesso_ore_presi, 0), 1)})
    return pd.DataFrame(rows)

# --- LIVELLI CCNL E CARTELLINO MENSILE ---
# Nel CCNL Metalmeccanico il livello di inquadramento determina normalmente la paga,
# non i giorni di ferie o le ore di permesso (uguali per tutti a parità di CCNL). Qui
# però l'azienda vuole poter differenziare ferie/permessi anche per livello: la tabella
# "livelli_ferie_permessi" è liberamente configurabile dall'admin per riflettere le
# regole realmente in vigore in azienda, con valori di partenza uguali per tutti.

def get_livelli_disponibili():
    """Elenco dei livelli CCNL configurati (con le relative ferie/permessi annuali)."""
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("SELECT livello FROM livelli_ferie_permessi ORDER BY livello")
        return [row[0] for row in c.fetchall()]

def get_livelli_ferie_permessi_dettaglio():
    """Tutti i livelli con ferie/permessi annuali e costo orario, per la tabella di gestione admin."""
    with db_connect() as conn:
        return pd.read_sql(
            "SELECT livello AS Livello, ferie_giorni_anno AS 'Ferie (giorni/anno)', "
            "permesso_ore_anno AS 'Permesso (ore/anno)', costo_orario_operaio AS 'Costo orario operaio (€/h)', "
            "costo_orario AS 'Costo orario impiegato (€/h)' "
            "FROM livelli_ferie_permessi ORDER BY livello", conn)

def get_ferie_permessi_per_livello(livello):
    """(ferie_giorni_anno, permesso_ore_anno) per il livello indicato. Se il livello
    non è impostato o non risulta configurato, usa i valori di default aziendali."""
    if livello:
        with db_connect() as conn:
            c = conn.cursor()
            c.execute("SELECT ferie_giorni_anno, permesso_ore_anno FROM livelli_ferie_permessi WHERE livello=?", (livello,))
            row = c.fetchone()
            if row:
                return float(row[0]), float(row[1])
    return float(DEFAULT_FERIE_GIORNI), float(DEFAULT_PERMESSO_ORE)

def get_costo_orario_per_livello(livello, categoria=DEFAULT_CATEGORIA):
    """Costo orario (€/h) configurato per livello e categoria (Operaio/Impiegato). Se il livello non è
    impostato o non risulta configurato, usa il costo orario di default aziendale."""
    if livello:
        with db_connect() as conn:
            c = conn.cursor()
            c.execute("SELECT costo_orario, costo_orario_operaio FROM livelli_ferie_permessi WHERE livello=?", (livello,))
            row = c.fetchone()
            if row:
                if categoria_valida(categoria) == "Operaio" and row[1] is not None:
                    return float(row[1])
                if row[0] is not None:
                    return float(row[0])
    return float(DEFAULT_COSTO_ORARIO)

def aggiorna_livello_ferie_permessi(livello, ferie_giorni_anno, permesso_ore_anno, costo_orario, costo_orario_operaio=None):
    """Crea (se nuovo) o aggiorna un livello CCNL con ferie/permessi annuali e costo orario di
    impiegati ('costo_orario') e operai ('costo_orario_operaio'; se omesso, uguale a quello degli
    impiegati). Restituisce (ok, messaggio_errore)."""
    livello = (livello or "").strip()
    if not livello:
        return False, "Il nome del livello è obbligatorio."
    try:
        ferie_giorni_anno = float(ferie_giorni_anno)
        permesso_ore_anno = float(permesso_ore_anno)
        costo_orario = float(costo_orario)
        costo_orario_operaio = costo_orario if costo_orario_operaio is None else float(costo_orario_operaio)
    except (TypeError, ValueError):
        return False, "Ferie, permessi e costi orari devono essere numeri."
    if ferie_giorni_anno < 0 or permesso_ore_anno < 0 or costo_orario < 0 or costo_orario_operaio < 0:
        return False, "Ferie, permessi e costi orari non possono essere negativi."
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("""INSERT INTO livelli_ferie_permessi (livello, ferie_giorni_anno, permesso_ore_anno, costo_orario, costo_orario_operaio) VALUES (?,?,?,?,?)
                     ON CONFLICT(livello) DO UPDATE SET ferie_giorni_anno=excluded.ferie_giorni_anno,
                        permesso_ore_anno=excluded.permesso_ore_anno, costo_orario=excluded.costo_orario,
                        costo_orario_operaio=excluded.costo_orario_operaio""",
                  (livello, ferie_giorni_anno, permesso_ore_anno, costo_orario, costo_orario_operaio))
        conn.commit()
    return True, ""

def elimina_livello_ferie_permessi(livello):
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("DELETE FROM livelli_ferie_permessi WHERE livello=?", (livello,))
        conn.commit()

def get_livello_utente(nome_dipendente):
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("SELECT livello FROM utenti WHERE nome=?", (nome_dipendente,))
        row = c.fetchone()
        return row[0] if row and row[0] else ""

def get_data_assunzione_utente(nome_dipendente):
    """Data di assunzione (date) del dipendente, o None se non impostata/non valida."""
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("SELECT data_assunzione FROM utenti WHERE nome=?", (nome_dipendente,))
        row = c.fetchone()
    if not row or not row[0]:
        return None
    try:
        return datetime.datetime.strptime(row[0], "%Y-%m-%d").date()
    except (ValueError, TypeError):
        return None

def get_distanza_km_utente(nome_dipendente):
    """Distanza casa-lavoro (km, sola andata) impostata dal dipendente nella sua Area
    Personale. 0 se non impostata: in tal caso il dipendente non contribuisce alla stima
    di CO2 evitata dal mancato tragitto casa-lavoro nella sezione Sostenibilità."""
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("SELECT distanza_km FROM utenti WHERE nome=?", (nome_dipendente,))
        row = c.fetchone()
    try:
        return float(row[0]) if row and row[0] is not None else 0.0
    except (TypeError, ValueError):
        return 0.0

def get_orario_fine_giornata_utente(nome_dipendente):
    """Orario di fine giornata (turno tipo) impostato dal dipendente nella sua Area
    Personale, come datetime.time. DEFAULT_ORARIO_FINE_GIORNATA_TIME se non ancora
    impostato: usato per chiudere automaticamente una fase o una giornata la cui
    Uscita/Fine fase è stata dimenticata (vedi compute_costi_fasi_commessa)."""
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("SELECT orario_fine_giornata FROM utenti WHERE nome=?", (nome_dipendente,))
        row = c.fetchone()
    return _parse_orario_fine_giornata(row[0] if row else None)

CODICE_FISCALE_REGEX = re.compile(r'^[A-Z0-9]{16}$')

def get_dati_personali_utente(username):
    """Dati dell'Area Personale di un utente (per username): livello CCNL e data di
    assunzione (informativi, impostati dall'amministratore) più codice fiscale, data di
    nascita, distanza casa-lavoro e orario di fine giornata (modificabili direttamente
    dal dipendente)."""
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("""SELECT livello, data_assunzione, codice_fiscale, data_nascita, distanza_km, orario_fine_giornata,
                            pausa_pranzo_inizio, pausa_pranzo_fine, role, categoria
                     FROM utenti WHERE username=?""", (username,))
        row = c.fetchone()
    if not row:
        return {"livello": "", "categoria": DEFAULT_CATEGORIA, "data_assunzione": None, "codice_fiscale": "", "data_nascita": None,
                "distanza_km": 0.0, "orario_fine_giornata": DEFAULT_ORARIO_FINE_GIORNATA_TIME,
                "pausa_pranzo_inizio": _parse_pausa_pranzo("", "")[0], "pausa_pranzo_fine": _parse_pausa_pranzo("", "")[1],
                "ha_pausa_pranzo": True}

    def _parse_data(valore):
        try:
            return datetime.datetime.strptime(valore, "%Y-%m-%d").date() if valore else None
        except (ValueError, TypeError):
            return None

    livello, data_assunzione, codice_fiscale, data_nascita, distanza_km, orario_fine_giornata, pausa_inizio, pausa_fine, ruolo, categoria = row
    pausa_pranzo = _parse_pausa_pranzo(pausa_inizio, pausa_fine)
    return {
        "livello": livello or "",
        "categoria": categoria_valida(categoria),
        "data_assunzione": _parse_data(data_assunzione),
        "codice_fiscale": codice_fiscale or "",
        "data_nascita": _parse_data(data_nascita),
        "distanza_km": float(distanza_km) if distanza_km is not None else 0.0,
        "orario_fine_giornata": _parse_orario_fine_giornata(orario_fine_giornata),
        "pausa_pranzo_inizio": pausa_pranzo[0],
        "pausa_pranzo_fine": pausa_pranzo[1],
        # L'admin non ha una pausa pranzo abituale da dedurre.
        "ha_pausa_pranzo": str(ruolo or "").strip().lower() != "admin",
    }

_NON_MODIFICARE = object()

def aggiorna_dati_personali_utente(username, codice_fiscale, data_nascita, distanza_km, orario_fine_giornata=None,
                                    pausa_pranzo_inizio=_NON_MODIFICARE, pausa_pranzo_fine=_NON_MODIFICARE):
    """Aggiorna i dati dell'Area Personale che il dipendente può modificare da solo
    (codice fiscale, data di nascita, distanza casa-lavoro, orario di fine giornata).
    Livello CCNL e data di assunzione NON sono toccati qui: restano impostabili solo
    dall'amministratore, perché incidono sul calcolo di ferie/permessi e sul costo del
    personale. orario_fine_giornata è il proprio turno tipo (fine giornata "ideale"):
    usato per chiudere automaticamente il conteggio delle ore su una commessa se ci si
    dimentica di timbrare l'Uscita o di chiudere una fase (vedi
    compute_costi_fasi_commessa), cosi' una singola timbratura dimenticata non genera
    ore/costi assurdi. pausa_pranzo_inizio/pausa_pranzo_fine sono la propria pausa
    pranzo abituale: se in un giorno non timbra la pausa, le ore di quel giorno
    vengono ridotte di questa fascia (vedi calcola_pausa_giornaliera); vanno passati
    insieme (entrambi vuoti = fascia di default) e la fine deve essere dopo
    l'inizio; se non passati, restano quelli già salvati.
    Restituisce (ok, messaggio_errore)."""
    codice_fiscale = (codice_fiscale or "").strip().upper()
    if codice_fiscale and not CODICE_FISCALE_REGEX.match(codice_fiscale):
        return False, "Il Codice Fiscale deve essere di 16 caratteri alfanumerici."
    try:
        distanza_km = float(distanza_km)
    except (TypeError, ValueError):
        return False, "La distanza casa-lavoro deve essere un numero."
    if distanza_km < 0:
        return False, "La distanza casa-lavoro non può essere negativa."
    if isinstance(data_nascita, (datetime.date, datetime.datetime)):
        if data_nascita > datetime.date.today():
            return False, "La data di nascita non può essere nel futuro."
        data_nascita_str = data_nascita.isoformat() if isinstance(data_nascita, datetime.date) and not isinstance(data_nascita, datetime.datetime) else data_nascita.date().isoformat()
    elif not data_nascita:
        data_nascita_str = ""
    else:
        return False, "Data di nascita non valida."

    if orario_fine_giornata is None or orario_fine_giornata == "":
        orario_fine_giornata_str = ""
    elif isinstance(orario_fine_giornata, datetime.time):
        orario_fine_giornata_str = orario_fine_giornata.strftime("%H:%M")
    elif isinstance(orario_fine_giornata, str):
        try:
            datetime.datetime.strptime(orario_fine_giornata, "%H:%M")
        except ValueError:
            return False, "L'orario di fine giornata non è valido (usa il formato HH:MM)."
        orario_fine_giornata_str = orario_fine_giornata
    else:
        return False, "L'orario di fine giornata non è valido."

    aggiorna_pausa = not (pausa_pranzo_inizio is _NON_MODIFICARE and pausa_pranzo_fine is _NON_MODIFICARE)
    pausa_inizio_str = pausa_fine_str = ""
    if aggiorna_pausa:
        def _a_stringa(valore):
            if valore is None or valore is _NON_MODIFICARE or valore == "":
                return ""
            if isinstance(valore, datetime.time):
                return valore.strftime("%H:%M")
            datetime.datetime.strptime(valore, "%H:%M")  # solleva ValueError se non valido
            return valore
        try:
            pausa_inizio_str, pausa_fine_str = _a_stringa(pausa_pranzo_inizio), _a_stringa(pausa_pranzo_fine)
        except (TypeError, ValueError):
            return False, "L'orario della pausa pranzo non è valido (usa il formato HH:MM)."
        if bool(pausa_inizio_str) != bool(pausa_fine_str):
            return False, "Per la pausa pranzo indica sia l'orario di inizio che quello di fine."
        if pausa_inizio_str and pausa_fine_str <= pausa_inizio_str:
            return False, "La fine della pausa pranzo deve essere dopo l'inizio."

    with db_connect() as conn:
        c = conn.cursor()
        c.execute("UPDATE utenti SET codice_fiscale=?, data_nascita=?, distanza_km=?, orario_fine_giornata=? WHERE username=?",
                  (codice_fiscale, data_nascita_str, distanza_km, orario_fine_giornata_str, username))
        if aggiorna_pausa:
            c.execute("UPDATE utenti SET pausa_pranzo_inizio=?, pausa_pranzo_fine=? WHERE username=?",
                      (pausa_inizio_str, pausa_fine_str, username))
        conn.commit()
    return True, ""

def mesi_maturazione_nell_anno(data_assunzione, anno, mese):
    """Quanti mesi, da 0 a `mese`, un dipendente ha diritto a maturare ferie/permessi
    nell'anno indicato, tenendo conto della data di assunzione (se nota): se assunto
    prima dell'anno, matura dal mese 1; se assunto durante l'anno, matura dal mese di
    assunzione; se assunto dopo il mese indicato (o dopo l'anno), 0 mesi maturati."""
    primo_mese_utile = 1
    if data_assunzione is not None:
        if data_assunzione.year > anno:
            return 0
        if data_assunzione.year == anno:
            primo_mese_utile = data_assunzione.month
    if mese < primo_mese_utile:
        return 0
    return mese - primo_mese_utile + 1

def compute_saldo_ferie_permessi_mensile(df_requests, nome_dipendente, anno, mese):
    """Saldo di ferie e permessi di un dipendente, maturato mese per mese fino al mese
    indicato incluso (es. a marzo è maturato 3/12 del monte annuale previsto dal suo
    livello CCNL), tenendo conto della data di assunzione quando impostata: se assunto
    a metà anno, la maturazione parte dal mese di assunzione invece che da gennaio. Le
    richieste approvate con Data_inizio nell'anno, fino alla fine del mese indicato,
    vengono conteggiate come già usate."""
    livello = get_livello_utente(nome_dipendente)
    ferie_giorni_anno, permesso_ore_anno = get_ferie_permessi_per_livello(livello)
    data_assunzione = get_data_assunzione_utente(nome_dipendente)
    mesi_maturati = mesi_maturazione_nell_anno(data_assunzione, anno, mese)

    ferie_maturate = round(ferie_giorni_anno / 12 * mesi_maturati, 2)
    permesso_maturate = round(permesso_ore_anno / 12 * mesi_maturati, 2)

    ferie_usate = 0
    permesso_usate = 0.0
    requests = df_requests.copy() if df_requests is not None else pd.DataFrame()
    required_cols = ["Dipendente", "Stato", "Tipo", "Data_inizio", "Data_fine", "Ore_permesso"]
    if not requests.empty and all(col in requests.columns for col in required_cols):
        requests["Data_inizio"] = pd.to_datetime(requests["Data_inizio"], errors="coerce").dt.date
        requests["Data_fine"] = pd.to_datetime(requests["Data_fine"], errors="coerce").dt.date
        fine_periodo = datetime.date(anno, mese, calendar.monthrange(anno, mese)[1])
        mask = ((requests["Dipendente"] == nome_dipendente) & (requests["Stato"] == "Approvato") &
                requests["Data_inizio"].apply(lambda d: pd.notna(d) and d.year == anno and d <= fine_periodo))
        for _, row in requests[mask].iterrows():
            if row["Tipo"] == "Ferie":
                # fino alla fine dell'anno (una ferie a cavallo d'anno conta solo per la parte di quest'anno)
                ferie_usate += calculate_ferie_days(row["Data_inizio"], min(row["Data_fine"], datetime.date(anno, 12, 31)))
            elif row["Tipo"] == "Permesso":
                try:
                    permesso_usate += float(row["Ore_permesso"]) if row["Ore_permesso"] else 0.0
                except (TypeError, ValueError):
                    pass

    return {
        "livello": livello or "(non impostato)",
        "data_assunzione": data_assunzione,
        "ferie_giorni_anno": ferie_giorni_anno,
        "permesso_ore_anno": permesso_ore_anno,
        "ferie_maturate": ferie_maturate,
        "ferie_usate": ferie_usate,
        "ferie_residue": round(max(ferie_maturate - ferie_usate, 0), 2),
        "permesso_maturate": permesso_maturate,
        "permesso_usate": round(permesso_usate, 2),
        "permesso_residue": round(max(permesso_maturate - permesso_usate, 0), 2),
    }

def compute_costo_dipendenti(df, start_date, end_date, employee_name=None):
    """Costo del personale nel periodo: ore lavorate (Ingresso->Uscita) per ciascun
    dipendente, moltiplicate per il costo orario del suo livello CCNL e della sua categoria
    (operaio/impiegato). Il costo orario
    è quello configurato in 'Gestione Utenti DB' -> 'Livelli CCNL' (o il default
    aziendale se il dipendente non ha un livello impostato): è una stima, non un dato
    di paga ufficiale."""
    ore_per_dipendente = compute_daily_work(df)
    if ore_per_dipendente.empty:
        return pd.DataFrame(columns=["Dipendente", "Area", "Livello", "Categoria", "Ore_lavorate", "Costo_orario", "Costo_totale"])
    ore_per_dipendente = ore_per_dipendente[(ore_per_dipendente["Data"] >= start_date) & (ore_per_dipendente["Data"] <= end_date)]
    if employee_name:
        ore_per_dipendente = ore_per_dipendente[ore_per_dipendente["Dipendente"] == employee_name]
    if ore_per_dipendente.empty:
        return pd.DataFrame(columns=["Dipendente", "Area", "Livello", "Categoria", "Ore_lavorate", "Costo_orario", "Costo_totale"])

    agg = ore_per_dipendente.groupby("Dipendente", as_index=False).agg({"Ore_lavorate": "sum"})
    # Tre mappe con una query ciascuna, invece di tre query per ogni dipendente in tabella.
    mappa_aree = get_users_area_map()
    mappa_livelli = get_users_livello_categoria_map()
    mappa_costi_livello = get_livelli_costo_orario_map()
    agg["Area"] = agg["Dipendente"].map(lambda n: mappa_aree.get(n, "Unknown"))
    agg["Livello"] = agg["Dipendente"].map(lambda n: mappa_livelli.get(n, ("", ""))[0] or "(non impostato)")
    agg["Categoria"] = agg["Dipendente"].map(lambda n: mappa_livelli.get(n, ("", DEFAULT_CATEGORIA))[1])
    agg["Costo_orario"] = agg["Dipendente"].map(lambda n: _costo_orario_dipendente(n, mappa_livelli, mappa_costi_livello))
    agg["Ore_lavorate"] = agg["Ore_lavorate"].round(2)
    agg["Costo_totale"] = (agg["Ore_lavorate"] * agg["Costo_orario"]).round(2)
    return agg.sort_values("Costo_totale", ascending=False).reset_index(drop=True)

def compute_costo_per_area(df, start_date, end_date, area_filter=None):
    """Costo del personale (stimato in base a ore lavorate x costo orario per livello),
    aggregato per area."""
    dettaglio = compute_costo_dipendenti(df, start_date, end_date)
    if dettaglio.empty:
        return pd.DataFrame(columns=["Area", "Ore_lavorate", "Costo_totale"])
    if area_filter and area_filter != "Tutte le aree":
        dettaglio = dettaglio[dettaglio["Area"] == area_filter]
    if dettaglio.empty:
        return pd.DataFrame(columns=["Area", "Ore_lavorate", "Costo_totale"])
    agg = dettaglio.groupby("Area", as_index=False).agg({"Ore_lavorate": "sum", "Costo_totale": "sum"})
    agg["Ore_lavorate"] = agg["Ore_lavorate"].round(2)
    agg["Costo_totale"] = agg["Costo_totale"].round(2)
    return agg.sort_values("Costo_totale", ascending=False).reset_index(drop=True)

def _costo_orario_dipendente(dipendente, mappa_livelli, mappa_costi_livello):
    """Costo orario (€/h) di un dipendente in base al suo livello CCNL e alla sua categoria
    (operaio/impiegato): 'mappa_livelli' = get_users_livello_categoria_map(), 'mappa_costi_livello' =
    get_livelli_costo_orario_map(). Con lo
    stesso fallback sul costo aziendale di default usato in tutta l'app (vedi
    compute_costo_dipendenti). Se 'dipendente' è vuoto/None (fase non ancora
    assegnata a nessuno), usa direttamente il costo di default."""
    if not dipendente:
        return float(DEFAULT_COSTO_ORARIO)
    livello, categoria = mappa_livelli.get(dipendente, ("", DEFAULT_CATEGORIA))
    return mappa_costi_livello.get((livello, categoria), float(DEFAULT_COSTO_ORARIO))

def get_costi_trasferte(df):
    """Costo di ogni trasferta programmata, per la pagina 'Costi': costo di
    alloggio e trasporto (inseriti a mano da chi gestisce l'area Costi - vedi
    aggiorna_costi_trasferta) più il costo del personale in trasferta, calcolato
    in automatico dalle ore effettivamente lavorate (Ingresso->Uscita) nel
    periodo della trasferta, moltiplicate per il costo orario CCNL del
    dipendente (stessa logica di compute_costo_dipendenti, qui applicata al solo
    periodo/dipendente di quella trasferta). Include anche il reparto del
    dipendente (Area, non salvata sulla trasferta: si ricava dalla sua utenza, come
    altrove nell'app) e l'anno di produzione della commessa collegata, se c'è, per
    poterle filtrare come le fasi."""
    with db_connect() as conn:
        trasferte = pd.read_sql("""SELECT t.id AS ID, t.dipendente AS Dipendente, t.data_inizio AS Dal,
                                           t.data_fine AS Al, t.commessa AS Commessa, co.anno_produzione AS Anno_produzione,
                                           t.cliente AS Cliente, t.costo_alloggio AS Costo_alloggio, t.costo_trasporto AS Costo_trasporto
                                    FROM trasferte t LEFT JOIN commesse co ON co.nome = t.commessa
                                    ORDER BY t.data_inizio DESC, t.id DESC""", conn)
    colonne = ["ID", "Dipendente", "Area", "Dal", "Al", "Commessa", "Anno_produzione", "Cliente",
               "Costo_alloggio", "Costo_trasporto", "Costo_personale", "Costo_totale"]
    if trasferte.empty:
        return pd.DataFrame(columns=colonne)

    trasferte["Area"] = trasferte["Dipendente"].map(get_users_area_map()).fillna("Unknown")
    trasferte["Costo_alloggio"] = trasferte["Costo_alloggio"].fillna(0.0)
    trasferte["Costo_trasporto"] = trasferte["Costo_trasporto"].fillna(0.0)

    ore_giornaliere = compute_daily_work(df)  # Dipendente, Data, Ore_lavorate
    mappa_livelli = get_users_livello_categoria_map()
    mappa_costi_livello = get_livelli_costo_orario_map()

    def _costo_personale(riga):
        if ore_giornaliere.empty:
            return 0.0
        try:
            inizio = datetime.date.fromisoformat(str(riga["Dal"])[:10])
            fine = datetime.date.fromisoformat(str(riga["Al"])[:10])
        except ValueError:
            return 0.0
        sotto_periodo = ore_giornaliere[(ore_giornaliere["Dipendente"] == riga["Dipendente"]) &
                                         (ore_giornaliere["Data"] >= inizio) & (ore_giornaliere["Data"] <= fine)]
        if sotto_periodo.empty:
            return 0.0
        costo_orario = _costo_orario_dipendente(riga["Dipendente"], mappa_livelli, mappa_costi_livello)
        return float(sotto_periodo["Ore_lavorate"].sum()) * costo_orario

    trasferte["Costo_personale"] = trasferte.apply(_costo_personale, axis=1).round(2)
    trasferte["Costo_totale"] = (trasferte["Costo_alloggio"] + trasferte["Costo_trasporto"] + trasferte["Costo_personale"]).round(2)
    return trasferte[colonne]

def _chiudi_timestamp_con_fallback(inizio_ts, fine_ts_reale, nome_dipendente, mappa_orario_fine, indice_pause=None):
    """Restituisce il timestamp di chiusura da usare per calcolare la durata di una
    sessione Inizio fase -> Fine fase: quello reale, se la chiusura è arrivata lo
    stesso giorno dell'apertura; altrimenti (Fine fase dimenticata: arrivata un
    giorno diverso, o mai arrivata) l'orario di fine giornata "tipo" impostato dal
    dipendente in Area Personale (vedi get_users_orario_fine_map), nel giorno di
    apertura. Cosi' un'unica Fine fase dimenticata non genera più ore/costi assurdi
    abbinandosi a una chiusura molto successiva (vedi compute_costi_fasi_commessa,
    l'unico punto del codice che confronta gli eventi di un'intera fase su tutta la
    sua storia invece che giorno per giorno)."""
    if fine_ts_reale is not None and pd.notna(fine_ts_reale) and fine_ts_reale.date() == inizio_ts.date():
        return fine_ts_reale
    # Fine fase dimenticata: se quel giorno c'è un'Uscita dopo l'inizio (timbrata, o approvata in seguito con una
    # correzione di mancata timbratura) la fase finisce lì; solo senza uscita si usa l'orario di fine giornata abituale.
    if indice_pause is not None:
        uscita = indice_pause.uscita_dopo(nome_dipendente, inizio_ts)
        if uscita is not None:
            return uscita
    orario_fine = mappa_orario_fine.get(nome_dipendente) or DEFAULT_ORARIO_FINE_GIORNATA_TIME
    return datetime.datetime.combine(inizio_ts.date(), orario_fine)

def _sessioni_fase_con_fallback_dettaglio(gruppo_ordinato, nome_dipendente, mappa_orario_fine, ora_attuale,
                                           indice_pause=None):
    """Come _sessioni_fase_con_fallback (stessa logica, vedi sotto), ma per ogni
    sessione restituisce la tupla (inizio, ore, dettaglio_fase) invece delle sole
    ore: serve alle statistiche che devono sapere QUANDO è iniziata ogni sessione
    (es. Statistiche Assistenza, per periodo/mese) e la nota scritta al momento
    dell'avvio. Con indice_pause (vedi IndicePauseFasi) le ore sono nette della
    pausa pranzo, timbrata o automatica; senza, sono lorde."""
    sessioni = []
    inizio_pendente = None
    dettaglio_pendente = ""

    def _chiudi_con_fallback():
        fine_fallback = _chiudi_timestamp_con_fallback(inizio_pendente, None, nome_dipendente, mappa_orario_fine, indice_pause)
        if fine_fallback > inizio_pendente:
            ore = _ore_fra(indice_pause, nome_dipendente, inizio_pendente, fine_fallback)
            if ore > 0:
                sessioni.append((inizio_pendente, ore, dettaglio_pendente))

    for _, riga in gruppo_ordinato.iterrows():
        if pd.isna(riga["Timestamp"]):
            continue
        if riga["Azione"] == "Inizio fase":
            if inizio_pendente is not None:
                _chiudi_con_fallback()
            inizio_pendente = riga["Timestamp"]
            dettaglio_valore = riga.get("Dettaglio Fase", "") if hasattr(riga, "get") else ""
            dettaglio_pendente = "" if pd.isna(dettaglio_valore) else str(dettaglio_valore)
        elif riga["Azione"] == "Fine fase" and inizio_pendente is not None:
            fine_ts = _chiudi_timestamp_con_fallback(inizio_pendente, riga["Timestamp"], nome_dipendente, mappa_orario_fine, indice_pause)
            if fine_ts > inizio_pendente:
                ore = _ore_fra(indice_pause, nome_dipendente, inizio_pendente, fine_ts)
                if ore > 0:
                    sessioni.append((inizio_pendente, ore, dettaglio_pendente))
            inizio_pendente = None
    if inizio_pendente is not None:
        ore_trascorse = (ora_attuale - inizio_pendente).total_seconds() / 3600
        gia_uscito = indice_pause is not None and indice_pause.uscita_dopo(nome_dipendente, inizio_pendente) is not None
        if ore_trascorse > TIMBRATURA_STALE_HOURS or gia_uscito:
            _chiudi_con_fallback()
    return sessioni

def _sessioni_fase_con_fallback(gruppo_ordinato, nome_dipendente, mappa_orario_fine, ora_attuale, indice_pause=None):
    """Dato il gruppo (già ordinato per Timestamp) delle righe Inizio fase/Fine fase
    di un singolo dipendente su una singola fase di una singola commessa, restituisce
    la lista delle ore di ciascuna sessione realmente lavorata. Una fase resta aperta
    una alla volta (lo garantisce già validate_timbratura: non si può avviare una
    nuova fase se una è già aperta): se nella storia arriva comunque una nuova
    'Inizio fase' prima che la precedente sia stata chiusa, o se l'ultima risulta
    ancora aperta da più di TIMBRATURA_STALE_HOURS, quella precedente è stata
    dimenticata e viene chiusa in automatico con _chiudi_timestamp_con_fallback,
    invece di restare in sospeso ad "avvelenare" l'abbinamento con una Fine fase
    molto successiva (il bug segnalato da Marco: 'se un utente si dimentica di
    timbrare l'uscita, i dati si rovinano tutti')."""
    return [ore for _inizio, ore, _dettaglio in
            _sessioni_fase_con_fallback_dettaglio(gruppo_ordinato, nome_dipendente, mappa_orario_fine, ora_attuale,
                                                  indice_pause)]

def compute_costi_fasi_commessa(df, commessa_filter=None, area_filter=None, fase_filter=None,
                                 macro_fase_filter=None, anno_produzione_filter=None):
    """Costo ipotetico (preventivo) e costo reale di ogni fase configurata, con lo
    stesso costo orario CCNL già usato altrove nell'app (vedi
    compute_costo_dipendenti):
    - Costo_ipotetico = ore stimate della fase x costo orario dell'operatore
      assegnato (o il costo orario aziendale di default se la fase non è ancora
      assegnata a nessuno);
    - Costo_reale = somma, per ogni dipendente che ha davvero lavorato quella
      fase (Inizio fase -> Fine fase, su tutta la storia della fase, non solo un
      periodo: una fase può durare mesi e va confrontata nel suo complesso),
      delle sue ore effettive x il SUO costo orario (non necessariamente quello
      dell'assegnatario, per riflettere chi ha davvero lavorato).
    Include anche l'anno di produzione della commessa (utile a chi si occupa di
    fatturazione) e si può filtrare, oltre che per commessa e area, anche per fase,
    macro-fase e anno di produzione."""
    with db_connect() as conn:
        fasi = pd.read_sql("""SELECT f.commessa AS Commessa, co.anno_produzione AS Anno_produzione,
                                      f.fase AS Fase, f.area AS Area,
                                      f.macro_fase AS 'Macro-fase', f.stato AS Stato,
                                      f.ore_stimate AS Ore_stimate, f.operatore_assegnato AS Operatore
                               FROM fasi_commessa f LEFT JOIN commesse co ON co.nome = f.commessa""", conn)
    colonne = ["Commessa", "Anno_produzione", "Fase", "Area", "Macro-fase", "Stato", "Ore_stimate",
               "Costo_ipotetico", "Ore_effettive", "Costo_reale"]
    # Chiavi (Commessa, Fase, Area) delle fasi realmente pianificate, PRIMA di
    # applicare i filtri: servono a riconoscere le ore di 'Assistenza' che non
    # appartengono a nessuna fase pianificata (vedi FASE_ASSISTENZA, sotto).
    chiavi_fasi_pianificate = set(zip(fasi["Commessa"], fasi["Fase"], fasi["Area"]))

    def _applica_filtri(tabella):
        if commessa_filter and commessa_filter != "Tutte le commesse":
            tabella = tabella[tabella["Commessa"] == commessa_filter]
        if area_filter and area_filter != "Tutte le aree":
            tabella = tabella[tabella["Area"] == area_filter]
        if fase_filter and fase_filter != "Tutte le fasi":
            tabella = tabella[tabella["Fase"] == fase_filter]
        if macro_fase_filter and macro_fase_filter != "Tutte le macro-fasi":
            tabella = tabella[tabella["Macro-fase"] == macro_fase_filter]
        if anno_produzione_filter and anno_produzione_filter != "Tutti gli anni":
            tabella = tabella[tabella["Anno_produzione"] == anno_produzione_filter]
        return tabella

    fasi = _applica_filtri(fasi).copy()

    mappa_livelli = get_users_livello_categoria_map()
    mappa_costi_livello = get_livelli_costo_orario_map()
    if fasi.empty:
        fasi["Costo_ipotetico"] = pd.Series(dtype=float)
    else:
        fasi["Costo_ipotetico"] = fasi.apply(
            lambda r: round(float(r["Ore_stimate"] or 0) * _costo_orario_dipendente(r["Operatore"], mappa_livelli, mappa_costi_livello), 2),
            axis=1)

    dfn = normalize_datetime(df)
    righe_reali = []
    if not dfn.empty:
        dfn = dfn.copy()
        # Come in compute_fasi_commessa_ore_effettive: l'area della lavorazione si
        # ricava dal reparto del dipendente che l'ha eseguita, non salvata sulla
        # singola timbratura.
        dfn["Area"] = dfn["Dipendente"].map(get_users_area_map()).fillna("Unknown")
        indice_pause = IndicePauseFasi(dfn)  # prima di restringere alle sole righe fase
        dfn = dfn[dfn["Azione"].isin(["Inizio fase", "Fine fase"])]
        mappa_orario_fine = get_users_orario_fine_map()
        ora_attuale = get_current_datetime()
        for (dip, commessa, fase, area), gruppo in dfn.groupby(["Dipendente", "Commessa", "Fase", "Area"]):
            if not commessa or not fase:
                continue
            gruppo = gruppo.sort_values("Timestamp")
            for ore in _sessioni_fase_con_fallback(gruppo, dip, mappa_orario_fine, ora_attuale, indice_pause):
                righe_reali.append({"Dipendente": dip, "Commessa": commessa, "Fase": fase, "Area": area, "Ore": ore})

    if righe_reali:
        reale_df = pd.DataFrame(righe_reali)
        reale_df["Costo"] = reale_df.apply(
            lambda r: r["Ore"] * _costo_orario_dipendente(r["Dipendente"], mappa_livelli, mappa_costi_livello), axis=1)
        aggregato = reale_df.groupby(["Commessa", "Fase", "Area"], as_index=False).agg({"Ore": "sum", "Costo": "sum"})
        aggregato = aggregato.rename(columns={"Ore": "Ore_effettive", "Costo": "Costo_reale"})
    else:
        aggregato = pd.DataFrame(columns=["Commessa", "Fase", "Area", "Ore_effettive", "Costo_reale"])

    risultato = fasi.merge(aggregato, on=["Commessa", "Fase", "Area"], how="left")

    # Ore di 'Assistenza' (FASE_ASSISTENZA) su una commessa, svolte da un reparto
    # per cui non esiste una fase pianificata con quel nome: non hanno una riga in
    # fasi_commessa, quindi senza questo passaggio non comparirebbero mai nei
    # costi. Diventano una riga extra (nessuna ora stimata, quindi costo
    # ipotetico 0) per ogni (commessa, reparto). Se invece l'admin ha creato una
    # vera fase chiamata "Assistenza" per quel reparto, le ore vanno su quella.
    # Lo stesso vale per le altre fasi virtuali (Ricambi, Manuali): vedi FASI_VIRTUALI_COMMESSA.
    if not aggregato.empty:
        anni = None
        for fase_virtuale_nome in FASI_VIRTUALI_COMMESSA:
            virtuale = aggregato[aggregato["Fase"] == fase_virtuale_nome]
            virtuale = virtuale[[(c, f, a) not in chiavi_fasi_pianificate
                                  for c, f, a in zip(virtuale["Commessa"], virtuale["Fase"], virtuale["Area"])]]
            if virtuale.empty:
                continue
            if anni is None:
                with db_connect() as conn:
                    anni = dict(conn.execute("SELECT nome, anno_produzione FROM commesse").fetchall())
            extra = virtuale.copy()
            extra["Anno_produzione"] = extra["Commessa"].map(anni)
            extra["Macro-fase"] = fase_virtuale_nome
            extra["Stato"] = "-"
            extra["Ore_stimate"] = 0.0
            extra["Costo_ipotetico"] = 0.0
            extra = _applica_filtri(extra)
            if not extra.empty:
                risultato = pd.concat([risultato, extra[risultato.columns.intersection(extra.columns).tolist()]], ignore_index=True)

    if risultato.empty:
        return pd.DataFrame(columns=colonne)
    risultato["Ore_effettive"] = risultato["Ore_effettive"].fillna(0.0).round(2)
    risultato["Costo_reale"] = risultato["Costo_reale"].fillna(0.0).round(2)
    return risultato[colonne]

def get_riepilogo_costi_commesse(df):
    """Riepilogo dei costi di ogni commessa, per la pagina 'Costi': costo
    ipotetico e reale delle sue fasi (compute_costi_fasi_commessa) e costo delle
    trasferte legate ad essa (get_costi_trasferte), con un totale. Il costo
    ipotetico resta un riferimento (preventivo vs reale) e non entra nel totale,
    per non sommare una stima insieme a costi reali."""
    commesse_dettaglio = get_commesse_dettaglio()
    colonne = ["Commessa", "Cliente", "Costo_ipotetico_fasi", "Costo_reale_fasi", "Costo_trasferte", "Costo_totale"]
    if commesse_dettaglio.empty:
        return pd.DataFrame(columns=colonne)

    fasi_costi = compute_costi_fasi_commessa(df)
    if not fasi_costi.empty:
        agg_fasi = fasi_costi.groupby("Commessa", as_index=False).agg(
            Costo_ipotetico_fasi=("Costo_ipotetico", "sum"), Costo_reale_fasi=("Costo_reale", "sum"))
    else:
        agg_fasi = pd.DataFrame(columns=["Commessa", "Costo_ipotetico_fasi", "Costo_reale_fasi"])

    trasferte_costi = get_costi_trasferte(df)
    trasferte_con_commessa = trasferte_costi[trasferte_costi["Commessa"].astype(bool)] if not trasferte_costi.empty else trasferte_costi
    if not trasferte_con_commessa.empty:
        agg_trasferte = trasferte_con_commessa.groupby("Commessa", as_index=False).agg(Costo_trasferte=("Costo_totale", "sum"))
    else:
        agg_trasferte = pd.DataFrame(columns=["Commessa", "Costo_trasferte"])

    risultato = commesse_dettaglio[["Nome", "Cliente"]].rename(columns={"Nome": "Commessa"})
    risultato = risultato.merge(agg_fasi, on="Commessa", how="left").merge(agg_trasferte, on="Commessa", how="left")
    for colonna in ["Costo_ipotetico_fasi", "Costo_reale_fasi", "Costo_trasferte"]:
        risultato[colonna] = risultato[colonna].fillna(0.0).round(2)
    risultato["Costo_totale"] = (risultato["Costo_reale_fasi"] + risultato["Costo_trasferte"]).round(2)
    return risultato.sort_values("Costo_totale", ascending=False).reset_index(drop=True)[colonne]

def render_gestione_costi(df, key_prefix):
    """Pagina 'Costi': visibile all'amministratore e a chi fa parte dell'area
    Costi (responsabile o utente semplice), sullo stesso modello dell'area
    Service. Per ogni commessa mostra il costo ipotetico e reale delle sue fasi
    (ore stimate/effettive x costo orario CCNL - vedi compute_costi_fasi_commessa)
    e il costo delle trasferte legate ad essa (alloggio + trasporto inseriti qui
    a mano, più il costo del personale in trasferta calcolato in automatico -
    vedi get_costi_trasferte). Oltre al filtro per commessa, la tabella 'Costo
    delle fasi' ha anche i filtri per Area, Macro-fase, Fase e Anno di
    produzione (utile a chi fa fatturazione); la tabella 'Costo delle
    trasferte' ha i filtri Area e Anno di produzione (una trasferta non è
    legata a una singola fase, quindi niente filtro Fase/Macro-fase lì)."""
    st.subheader("💰 Costi per commessa")
    st.caption("Il costo ipotetico delle fasi è una stima (ore stimate × costo orario CCNL dell'assegnatario, o quello aziendale di default se non ancora assegnata): resta un riferimento e non è sommato nel totale, che invece somma i costi reali (fasi + trasferte).")
    riepilogo = get_riepilogo_costi_commesse(df)
    if riepilogo.empty:
        st.info("Nessuna commessa configurata.")
        return
    st.dataframe(riepilogo, use_container_width=True)

    st.markdown("---")
    commesse_options_costi = ["Tutte le commesse"] + get_commesse_names()
    commessa_filtro_costi = st.selectbox("Filtra per commessa", options=commesse_options_costi, key=f"{key_prefix}_costi_commessa_filtro")
    mostra_info_commessa(None if commessa_filtro_costi == "Tutte le commesse" else commessa_filtro_costi)

    st.subheader("🧩 Costo delle fasi")
    col_area_fasi, col_macro_fasi, col_fase_fasi, col_anno_fasi = st.columns(4)
    with col_area_fasi:
        area_filtro_fasi = st.selectbox("Area", options=get_area_names(), key=f"{key_prefix}_costi_fasi_area_filtro")
    with col_macro_fasi:
        macro_fase_filtro_fasi = st.selectbox("Macro-fase", options=["Tutte le macro-fasi"] + MACRO_FASI_DISPONIBILI + list(FASI_VIRTUALI_COMMESSA), key=f"{key_prefix}_costi_fasi_macro_filtro")
    with col_fase_fasi:
        fase_filtro_fasi = st.selectbox("Fase", options=["Tutte le fasi"] + sorted(set(get_fase_names_disponibili()) | set(FASI_VIRTUALI_COMMESSA)), key=f"{key_prefix}_costi_fasi_fase_filtro")
    with col_anno_fasi:
        anno_filtro_fasi = st.selectbox("Anno di produzione", options=["Tutti gli anni"] + get_anni_produzione_disponibili(), key=f"{key_prefix}_costi_fasi_anno_filtro")
    fasi_costi = compute_costi_fasi_commessa(
        df,
        commessa_filter=None if commessa_filtro_costi == "Tutte le commesse" else commessa_filtro_costi,
        area_filter=None if area_filtro_fasi == "Tutte le aree" else area_filtro_fasi,
        fase_filter=None if fase_filtro_fasi == "Tutte le fasi" else fase_filtro_fasi,
        macro_fase_filter=None if macro_fase_filtro_fasi == "Tutte le macro-fasi" else macro_fase_filtro_fasi,
        anno_produzione_filter=None if anno_filtro_fasi == "Tutti gli anni" else anno_filtro_fasi,
    )
    if fasi_costi.empty:
        st.info("Nessuna fase configurata.")
    else:
        st.dataframe(fasi_costi, use_container_width=True)

    st.markdown("---")
    st.subheader("🧳 Costo delle trasferte")
    col_area_trasferte, col_anno_trasferte = st.columns(2)
    with col_area_trasferte:
        area_filtro_trasferte = st.selectbox("Area", options=get_area_names(), key=f"{key_prefix}_costi_trasferte_area_filtro")
    with col_anno_trasferte:
        anno_filtro_trasferte = st.selectbox("Anno di produzione", options=["Tutti gli anni"] + get_anni_produzione_disponibili(), key=f"{key_prefix}_costi_trasferte_anno_filtro")
    trasferte_costi = get_costi_trasferte(df)
    if commessa_filtro_costi != "Tutte le commesse":
        trasferte_costi = trasferte_costi[trasferte_costi["Commessa"] == commessa_filtro_costi]
    if area_filtro_trasferte != "Tutte le aree":
        trasferte_costi = trasferte_costi[trasferte_costi["Area"] == area_filtro_trasferte]
    if anno_filtro_trasferte != "Tutti gli anni":
        trasferte_costi = trasferte_costi[trasferte_costi["Anno_produzione"] == anno_filtro_trasferte]
    if trasferte_costi.empty:
        st.info("Nessuna trasferta trovata.")
    else:
        st.dataframe(trasferte_costi, use_container_width=True)

        st.markdown("**Aggiorna costi di una trasferta**")
        opzioni_trasferta = {
            f"#{riga['ID']} - {riga['Dipendente']} ({riga['Dal']} → {riga['Al']})" + (f" - {riga['Commessa']}" if riga['Commessa'] else ""): riga["ID"]
            for _, riga in trasferte_costi.iterrows()
        }
        trasferta_scelta_label = st.selectbox("Trasferta", options=list(opzioni_trasferta.keys()), key=f"{key_prefix}_costi_trasferta_select")
        trasferta_id_scelta = opzioni_trasferta[trasferta_scelta_label]
        riga_scelta = trasferte_costi[trasferte_costi["ID"] == trasferta_id_scelta].iloc[0]
        col_alloggio, col_trasporto = st.columns(2)
        with col_alloggio:
            nuovo_costo_alloggio = st.number_input("Costo alloggio (€)", min_value=0.0, step=10.0,
                                                     value=float(riga_scelta["Costo_alloggio"]), key=f"{key_prefix}_costo_alloggio_{trasferta_id_scelta}")
        with col_trasporto:
            nuovo_costo_trasporto = st.number_input("Costo trasporto (€)", min_value=0.0, step=10.0,
                                                       value=float(riga_scelta["Costo_trasporto"]), key=f"{key_prefix}_costo_trasporto_{trasferta_id_scelta}")
        if st.button("💾 Salva costi trasferta", key=f"{key_prefix}_btn_salva_costi_trasferta_{trasferta_id_scelta}"):
            ok, errore = aggiorna_costi_trasferta(trasferta_id_scelta, nuovo_costo_alloggio, nuovo_costo_trasporto)
            if ok:
                notifica_e_ricarica("Costi trasferta aggiornati.")
            else:
                st.error(errore)
        st.caption("Il costo del personale in trasferta è calcolato in automatico dalle ore effettivamente lavorate nel periodo della trasferta × il costo orario CCNL del dipendente (lo stesso usato in 'Grafici e Classifiche').")

def compute_ore_assistenza(df, start_date=None, end_date=None, commessa_filter=None,
                            area_filter=None, dipendente_filter=None):
    """Una riga per ogni sessione di 'Assistenza' (FASE_ASSISTENZA) timbrata su una
    commessa: [Data, Dipendente, Area, Commessa, Cliente, Anno_produzione, Ore,
    Costo, Dettaglio]. Si basa sulle timbrature (Inizio fase -> Fine fase, con la
    stessa chiusura automatica di una Fine fase dimenticata usata nei costi), e il
    periodo filtra per giorno di INIZIO della sessione. Il costo è Ore x costo
    orario CCNL del dipendente."""
    colonne = ["Data", "Dipendente", "Area", "Commessa", "Cliente", "Anno_produzione", "Ore", "Costo", "Dettaglio"]
    dfn = normalize_datetime(df)
    if dfn.empty:
        return pd.DataFrame(columns=colonne)
    indice_pause = IndicePauseFasi(dfn)  # prima di restringere alle sole righe fase
    dfn = dfn[dfn["Azione"].isin(["Inizio fase", "Fine fase"]) & (dfn["Fase"] == FASE_ASSISTENZA)
              & dfn["Commessa"].fillna("").astype(bool)]
    if dfn.empty:
        return pd.DataFrame(columns=colonne)
    mappa_area = get_users_area_map()
    mappa_orario_fine = get_users_orario_fine_map()
    mappa_livelli = get_users_livello_categoria_map()
    mappa_costi_livello = get_livelli_costo_orario_map()
    with db_connect() as conn:
        info_commesse = {nome: (cliente or "", anno) for nome, cliente, anno in
                         conn.execute("SELECT nome, cliente, anno_produzione FROM commesse").fetchall()}
    ora_attuale = get_current_datetime()
    righe = []
    for (dip, commessa), gruppo in dfn.groupby(["Dipendente", "Commessa"]):
        area = mappa_area.get(dip, "Unknown")
        cliente, anno = info_commesse.get(commessa, ("", None))
        costo_orario = _costo_orario_dipendente(dip, mappa_livelli, mappa_costi_livello)
        for inizio, ore, dettaglio in _sessioni_fase_con_fallback_dettaglio(
                gruppo.sort_values("Timestamp"), dip, mappa_orario_fine, ora_attuale, indice_pause):
            righe.append({"Data": inizio.date(), "Dipendente": dip, "Area": area, "Commessa": commessa,
                          "Cliente": cliente, "Anno_produzione": anno, "Ore": round(ore, 2),
                          "Costo": round(ore * costo_orario, 2), "Dettaglio": dettaglio})
    if not righe:
        return pd.DataFrame(columns=colonne)
    risultato = pd.DataFrame(righe)
    if start_date is not None:
        risultato = risultato[risultato["Data"] >= start_date]
    if end_date is not None:
        risultato = risultato[risultato["Data"] <= end_date]
    if commessa_filter and commessa_filter != "Tutte le commesse":
        risultato = risultato[risultato["Commessa"] == commessa_filter]
    if area_filter and area_filter != "Tutte le aree":
        risultato = risultato[risultato["Area"] == area_filter]
    if dipendente_filter and dipendente_filter != "Tutti i dipendenti":
        risultato = risultato[risultato["Dipendente"] == dipendente_filter]
    return risultato.sort_values(["Data", "Dipendente"], ascending=[False, True]).reset_index(drop=True)[colonne]

def riepiloga_ore_assistenza(sessioni):
    """Riepiloghi della tabella di compute_ore_assistenza: dict con 'per_commessa'
    (Commessa, Cliente, Sessioni, Dipendenti, Ore, Costo), 'per_dipendente'
    (Dipendente, Area, Sessioni, Commesse, Ore, Costo) e 'per_mese' (Mese, Ore),
    tutti ordinati per ore decrescenti (per_mese cronologico)."""
    if sessioni.empty:
        vuoto = pd.DataFrame
        return {"per_commessa": vuoto(columns=["Commessa", "Cliente", "Sessioni", "Dipendenti", "Ore", "Costo"]),
                "per_dipendente": vuoto(columns=["Dipendente", "Area", "Sessioni", "Commesse", "Ore", "Costo"]),
                "per_mese": vuoto(columns=["Mese", "Ore"])}
    per_commessa = sessioni.groupby(["Commessa", "Cliente"], as_index=False).agg(
        Sessioni=("Ore", "size"), Dipendenti=("Dipendente", "nunique"), Ore=("Ore", "sum"), Costo=("Costo", "sum"))
    per_dipendente = sessioni.groupby(["Dipendente", "Area"], as_index=False).agg(
        Sessioni=("Ore", "size"), Commesse=("Commessa", "nunique"), Ore=("Ore", "sum"), Costo=("Costo", "sum"))
    mesi = sessioni.assign(Mese=sessioni["Data"].map(lambda d: d.strftime("%Y-%m")))
    per_mese = mesi.groupby("Mese", as_index=False).agg(Ore=("Ore", "sum")).sort_values("Mese")
    for tabella in (per_commessa, per_dipendente, per_mese):
        tabella["Ore"] = tabella["Ore"].round(2)
    for tabella in (per_commessa, per_dipendente):
        tabella["Costo"] = tabella["Costo"].round(2)
    return {"per_commessa": per_commessa.sort_values("Ore", ascending=False).reset_index(drop=True),
            "per_dipendente": per_dipendente.sort_values("Ore", ascending=False).reset_index(drop=True),
            "per_mese": per_mese.reset_index(drop=True)}

def render_statistiche_assistenza(df, key_prefix):
    """Pagina 'Statistiche Assistenza' (admin): ore, sessioni e costo delle
    timbrature in fase 'Assistenza', sempre legate alla commessa su cui sono
    state fatte. Filtri per periodo, commessa, area e dipendente; riepilogo per
    commessa, per dipendente e per mese, più l'elenco di ogni singola sessione."""
    st.subheader("🛠️ Statistiche Assistenza")
    st.caption("Ore timbrate in fase 'Assistenza' sulle commesse (costo = ore × costo orario CCNL del dipendente). Il periodo filtra per giorno di inizio dell'intervento.")
    oggi = datetime.date.today()
    col1, col2, col3, col4 = st.columns(4)
    with col1:
        periodo = st.date_input("Periodo", value=(oggi.replace(month=1, day=1), oggi), key=f"{key_prefix}_ass_periodo")
    with col2:
        commessa_f = st.selectbox("Commessa", ["Tutte le commesse"] + get_commesse_names(), key=f"{key_prefix}_ass_commessa")
    with col3:
        area_f = st.selectbox("Area", get_area_names(), key=f"{key_prefix}_ass_area")
    with col4:
        dip_f = st.selectbox("Dipendente", ["Tutti i dipendenti"] + get_user_names(), key=f"{key_prefix}_ass_dip")
    if isinstance(periodo, (tuple, list)) and len(periodo) == 2:
        inizio, fine = periodo
    elif isinstance(periodo, (tuple, list)):
        inizio = fine = periodo[0] if periodo else oggi
    else:
        inizio = fine = periodo if periodo else oggi

    sessioni = compute_ore_assistenza(df, inizio, fine, commessa_f, area_f, dip_f)
    if sessioni.empty:
        st.info("Nessuna ora di assistenza timbrata nel periodo e con i filtri selezionati.")
        return
    riepilogo = riepiloga_ore_assistenza(sessioni)
    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Ore di assistenza", f"{sessioni['Ore'].sum():.2f} h")
    m2.metric("Interventi", f"{len(sessioni)}")
    m3.metric("Commesse coinvolte", f"{sessioni['Commessa'].nunique()}")
    m4.metric("Costo del personale", f"{sessioni['Costo'].sum():.2f} €")

    st.markdown("**Per commessa**")
    st.dataframe(riepilogo["per_commessa"], use_container_width=True)
    st.markdown("**Per dipendente**")
    st.dataframe(riepilogo["per_dipendente"], use_container_width=True)
    st.markdown("**Andamento mensile (ore)**")
    st.bar_chart(riepilogo["per_mese"].set_index("Mese")["Ore"])
    st.markdown("**Dettaglio interventi**")
    st.dataframe(sessioni, use_container_width=True)

def compute_ore_attivita_non_commessa(df, tipo, start_date=None, end_date=None, area_filter=None, dipendente_filter=None):
    """Una riga per ogni sessione (Inizio fase -> Fine fase, al netto della pausa
    pranzo e con la stessa chiusura automatica di una Fine fase dimenticata usata nei
    costi) timbrata su un'attività NON legata a una commessa: tipo = ATTIVITA_REPARTO
    (attività fisse del reparto) oppure ATTIVITA_VARIE. Colonne: [Data, Dipendente,
    Area, Attività, Ore, Costo, Dettaglio]. Per 'Varie' l'Attività è la descrizione
    libera scritta alla timbratura ('(senza descrizione)' se vuota); per le attività
    di reparto è il nome dell'attività. Il periodo filtra per giorno di INIZIO."""
    colonne = ["Data", "Dipendente", "Area", "Attività", "Ore", "Costo", "Dettaglio"]
    dfn = normalize_datetime(df) if df is not None else pd.DataFrame()
    if dfn.empty:
        return pd.DataFrame(columns=colonne)
    indice_pause = IndicePauseFasi(dfn)
    dfn = dfn[dfn["Azione"].isin(["Inizio fase", "Fine fase"]) & (dfn["Commessa"] == tipo)]
    if dfn.empty:
        return pd.DataFrame(columns=colonne)
    mappa_area = get_users_area_map()
    mappa_orario_fine = get_users_orario_fine_map()
    mappa_livelli = get_users_livello_categoria_map()
    mappa_costi_livello = get_livelli_costo_orario_map()
    ora_attuale = get_current_datetime()
    righe = []
    for (dip, fase), gruppo in dfn.groupby(["Dipendente", "Fase"]):
        area = mappa_area.get(dip, "Unknown")
        costo_orario = _costo_orario_dipendente(dip, mappa_livelli, mappa_costi_livello)
        for inizio, ore, dettaglio in _sessioni_fase_con_fallback_dettaglio(
                gruppo.sort_values("Timestamp"), dip, mappa_orario_fine, ora_attuale, indice_pause):
            if tipo == ATTIVITA_VARIE:
                attivita = dettaglio.strip() or "(senza descrizione)"
            else:
                attivita = str(fase)
            righe.append({"Data": inizio.date(), "Dipendente": dip, "Area": area, "Attività": attivita,
                          "Ore": round(ore, 2), "Costo": round(ore * costo_orario, 2), "Dettaglio": dettaglio})
    if not righe:
        return pd.DataFrame(columns=colonne)
    risultato = pd.DataFrame(righe)
    if start_date is not None:
        risultato = risultato[risultato["Data"] >= start_date]
    if end_date is not None:
        risultato = risultato[risultato["Data"] <= end_date]
    if area_filter and area_filter != "Tutte le aree":
        risultato = risultato[risultato["Area"].map(lambda a: _stesso_reparto(a, area_filter))]
    if dipendente_filter and dipendente_filter != "Tutti i dipendenti":
        risultato = risultato[risultato["Dipendente"] == dipendente_filter]
    return risultato.sort_values(["Data", "Dipendente"], ascending=[False, True]).reset_index(drop=True)[colonne]

def riepiloga_ore_attivita(sessioni):
    """Riepiloghi della tabella di compute_ore_attivita_non_commessa: dict con
    'per_attivita' (Area, Attività, Sessioni, Dipendenti, Ore, Costo) e
    'per_dipendente' (Dipendente, Area, Sessioni, Attività, Ore, Costo), per ore
    decrescenti. Le descrizioni 'Varie' che differiscono solo per maiuscole o spazi
    sono la stessa attività."""
    col_att = ["Area", "Attività", "Sessioni", "Dipendenti", "Ore", "Costo"]
    col_dip = ["Dipendente", "Area", "Sessioni", "Attività", "Ore", "Costo"]
    if sessioni is None or sessioni.empty:
        return {"per_attivita": pd.DataFrame(columns=col_att), "per_dipendente": pd.DataFrame(columns=col_dip)}
    s = sessioni.copy()
    s["_chiave"] = s["Attività"].str.strip().str.casefold()
    nome_per_chiave = s.groupby("_chiave")["Attività"].agg(lambda x: x.iloc[0])
    s["Attività"] = s["_chiave"].map(nome_per_chiave)
    per_attivita = s.groupby(["Area", "Attività"], as_index=False).agg(
        Sessioni=("Ore", "size"), Dipendenti=("Dipendente", "nunique"), Ore=("Ore", "sum"), Costo=("Costo", "sum"))
    per_dipendente = s.groupby(["Dipendente", "Area"], as_index=False).agg(
        Sessioni=("Ore", "size"), Attività=("Attività", "nunique"), Ore=("Ore", "sum"), Costo=("Costo", "sum"))
    for t in (per_attivita, per_dipendente):
        t["Ore"] = t["Ore"].round(2); t["Costo"] = t["Costo"].round(2)
    return {"per_attivita": per_attivita.sort_values("Ore", ascending=False).reset_index(drop=True)[col_att],
            "per_dipendente": per_dipendente.sort_values("Ore", ascending=False).reset_index(drop=True)[col_dip]}

def _mostra_statistiche_non_commessa(sessioni, titolo_vuoto, etichetta_attivita):
    if sessioni.empty:
        st.info(titolo_vuoto)
        return
    riepilogo = riepiloga_ore_attivita(sessioni)
    m1, m2, m3 = st.columns(3)
    m1.metric("Ore", f"{sessioni['Ore'].sum():.2f} h")
    m2.metric(etichetta_attivita, f"{sessioni['Attività'].str.strip().str.casefold().nunique()}")
    m3.metric("Costo del personale", f"{sessioni['Costo'].sum():.2f} €")
    st.markdown(f"**Per {etichetta_attivita.lower()}**")
    st.dataframe(riepilogo["per_attivita"], use_container_width=True)
    st.markdown("**Per dipendente**")
    st.dataframe(riepilogo["per_dipendente"], use_container_width=True)
    st.markdown("**Dettaglio sessioni**")
    st.dataframe(sessioni, use_container_width=True)

def render_attivita_reparto(df, key_prefix, scope_area=None, attore=""):
    """Pagina 'Attività di reparto': (1) l'elenco delle attività fisse di un reparto,
    per i reparti che non lavorano (solo) per commessa, e (2) le ore timbrate su quelle
    attività e su 'Varie' (con la descrizione scritta da chi timbra: serve a capire
    cosa aggiungere agli elenchi). Admin: tutti i reparti; responsabile: solo il
    proprio (scope_area)."""
    st.subheader("🗂️ Attività di reparto")
    area_gestita = render_gestione_attivita_reparto(key_prefix, scope_area=scope_area)

    st.markdown("---")
    st.markdown("### 📊 Ore timbrate")
    oggi = datetime.date.today()
    col1, col2, col3 = st.columns(3)
    with col1:
        periodo = st.date_input("Periodo", value=(oggi.replace(day=1), oggi), key=f"{key_prefix}_att_periodo")
    if scope_area:
        area_f = scope_area
        dipendenti = get_users_in_area(scope_area)
        with col2:
            st.caption(f"Reparto: **{scope_area}**")
    else:
        with col2:
            area_f = st.selectbox("Reparto", get_area_names(), key=f"{key_prefix}_att_area_stat")
        dipendenti = get_users_in_area(area_f or "Tutte le aree")
    with col3:
        dip_f = st.selectbox("Dipendente", ["Tutti i dipendenti"] + list(dipendenti), key=f"{key_prefix}_att_dip_stat")
    if isinstance(periodo, (tuple, list)) and len(periodo) == 2:
        inizio, fine = periodo
    elif isinstance(periodo, (tuple, list)):
        inizio = fine = periodo[0] if periodo else oggi
    else:
        inizio = fine = periodo if periodo else oggi

    st.markdown("**🗂️ Attività di reparto**")
    _mostra_statistiche_non_commessa(
        compute_ore_attivita_non_commessa(df, ATTIVITA_REPARTO, inizio, fine, area_f, dip_f),
        "Nessuna ora timbrata sulle attività di reparto nel periodo selezionato.", "Attività")
    st.markdown("---")
    st.markdown("**🔧 'Varie' per descrizione**")
    st.caption("Cosa scrivono gli utenti quando timbrano 'Varie': le descrizioni che compaiono spesso sono buone candidate per diventare attività fisse del reparto.")
    _mostra_statistiche_non_commessa(
        compute_ore_attivita_non_commessa(df, ATTIVITA_VARIE, inizio, fine, area_f, dip_f),
        "Nessuna ora timbrata su 'Varie' nel periodo selezionato.", "Descrizioni")

def _grafico_gantt_tutte_commesse(gantt, tooltip_extra):
    """Grafico a barre della vista d'insieme (una barra per commessa, sia teorico sia
    effettivo): a sinistra, sotto il numero della commessa, il nome del cliente (se c'è),
    e il cliente compare anche nel suggerimento che si apre passando sopra la barra.
    'gantt' ha le colonne Commessa, Cliente, Stato, Inizio, Fine più quelle indicate in
    tooltip_extra."""
    dati = gantt.copy()
    dati["Fine (esclusa)"] = pd.to_datetime(dati["Fine"]) + pd.Timedelta(days=1)
    # Etichetta su due righe 'commessa|cliente' (il separatore è spezzato da labelExpr);
    # senza cliente resta il solo nome della commessa.
    dati["Etichetta"] = [
        f"{str(c).replace('|', '/')}|{str(cl).replace('|', '/')}" if str(cl or "").strip() else str(c).replace("|", "/")
        for c, cl in zip(dati["Commessa"], dati["Cliente"])]
    return alt.Chart(dati).mark_bar().encode(
        x=alt.X("Inizio:T", title="Data"), x2="Fine (esclusa):T",
        y=alt.Y("Etichetta:N", title="Commessa / Cliente", sort=alt.EncodingSortField(field="Inizio", order="ascending"),
                axis=alt.Axis(labelExpr="split(datum.label, '|')", labelLimit=220)),
        color=alt.Color("Stato:N", scale=alt.Scale(domain=list(COLORI_STATO_COMMESSA.keys()), range=list(COLORI_STATO_COMMESSA.values()))),
        tooltip=["Commessa:N", "Cliente:N", "Stato:N", "Inizio:T", "Fine:T"] + list(tooltip_extra)
    ).properties(height=42 * len(dati) + 80)

def render_pianificazione_per_reparto(commessa, key_prefix, reparti_modificabili):
    """Sezione 'Pianificazione per reparto' di una commessa: per ogni reparto con fasi
    su di essa, la data di inizio lavori del reparto e le scadenze per macro-fase.
    Tutti le vedono; le modifica solo chi ha il reparto in reparti_modificabili
    (admin: tutti; responsabile: solo il proprio)."""
    st.markdown("---")
    st.markdown("**🏢 Pianificazione per reparto**")
    st.caption("Ogni reparto può avere una propria data di inizio lavori (se vuota vale quella della commessa) e proprie scadenze per macro-fase. La data di inizio del reparto guida il Gantt teorico delle sue fasi.")
    fasi = get_fasi_commessa(commessa)
    reparti = {}
    for _id, _fase, area, _ore, _op, macro_fase, _stato in fasi:
        reparti.setdefault(_chiave_reparto(area), {"nome": (area or "").strip(), "macro": set()})["macro"].add(macro_fase or "Altro")
    if not reparti:
        st.info("Questa commessa non ha ancora fasi.")
        return
    chiavi_modificabili = {_chiave_reparto(a) for a in (reparti_modificabili or [])}
    inizi = get_date_inizio_reparti(commessa)
    scadenze = get_scadenze_macro_fase_reparti(commessa)
    for chiave, info in sorted(reparti.items(), key=lambda kv: kv[1]["nome"].casefold()):
        nome = info["nome"]
        modificabile = chiave in chiavi_modificabili
        with st.expander(f"{nome}" + (" ✏️" if modificabile else ""), expanded=modificabile):
            inizio_attuale = inizi.get(chiave)
            if modificabile:
                col_d, col_b = st.columns([3, 1])
                with col_d:
                    nuovo_inizio = st.date_input(
                        "Data di inizio lavori del reparto (vuota = quella della commessa)",
                        value=datetime.date.fromisoformat(inizio_attuale) if inizio_attuale else None,
                        key=f"{key_prefix}_rep_inizio_{commessa}_{chiave}")
                with col_b:
                    if st.button("💾 Salva", key=f"{key_prefix}_rep_btn_inizio_{commessa}_{chiave}"):
                        ok, errore = imposta_data_inizio_reparto(commessa, nome, nuovo_inizio.isoformat() if nuovo_inizio else "")
                        if ok:
                            notifica_e_ricarica("Data di inizio del reparto aggiornata.")
                        else:
                            st.error(errore)
                for macro_fase in sorted(info["macro"]):
                    valore = scadenze.get((chiave, macro_fase), "")
                    c_nome, c_data, c_az = st.columns([2, 2, 1])
                    with c_nome:
                        st.write(macro_fase)
                    with c_data:
                        nuova_scad = st.date_input("Scadenza", value=datetime.date.fromisoformat(valore) if valore else None,
                                                   key=f"{key_prefix}_rep_scad_{commessa}_{chiave}_{macro_fase}")
                    with c_az:
                        if st.button("💾", key=f"{key_prefix}_rep_btn_scad_{commessa}_{chiave}_{macro_fase}"):
                            ok, errore = imposta_scadenza_macro_fase_reparto(commessa, nome, macro_fase, nuova_scad.isoformat() if nuova_scad else "")
                            if ok:
                                notifica_e_ricarica(f"Scadenza di '{macro_fase}' aggiornata.")
                            else:
                                st.error(errore)
            else:
                st.write(f"Data di inizio lavori del reparto: **{inizio_attuale or 'quella della commessa'}**")
                righe = [{"Macro-fase": mf, "Scadenza prevista": scadenze[(chiave, mf)]}
                         for mf in sorted(info["macro"]) if (chiave, mf) in scadenze]
                if righe:
                    st.dataframe(pd.DataFrame(righe), use_container_width=True)
                else:
                    st.caption("Nessuna scadenza impostata per questo reparto.")

def render_pianificazione_commessa(df, key_prefix, puo_modificare=False, reparti_modificabili=None):
    """Pagina 'Pianificazione' (Gantt): visibile a TUTTI (admin, responsabile, utente
    semplice) per qualsiasi commessa, con due Gantt - teorico (calcolato da zero, vedi
    compute_gantt_teorico_commessa) ed effettivo (dalle timbrature reali, vedi
    compute_gantt_effettivo_commessa) - più le eventuali scadenze previste per
    macro-fase, impostabili a mano come riferimento. Solo se puo_modificare è True
    (admin) si possono cambiare la data di inizio lavori e le scadenze: agli altri
    ruoli la pagina è di sola consultazione, come già per la priorità delle commesse.
    La tendina Commessa include anche 'Tutte le commesse (vista d'insieme)' - prima
    mancava, segnalato da Marco - che mostra un Gantt con un intervallo per commessa
    (non fase per fase, vedi compute_gantt_teorico_tutte_commesse/
    compute_gantt_effettivo_tutte_commesse), sola consultazione per tutti.
    La sezione 'Pianificazione per reparto' (data di inizio e scadenze di ciascun
    reparto) è modificabile dall'admin per tutti i reparti (puo_modificare) e da un
    responsabile solo per il proprio (reparti_modificabili=[suo reparto])."""
    st.subheader("📅 Pianificazione commessa (Gantt)")
    commesse_disponibili = get_commesse_names()
    if not commesse_disponibili:
        st.info("Nessuna commessa configurata.")
        return

    OPZIONE_TUTTE_LE_COMMESSE = "📊 Tutte le commesse (vista d'insieme)"
    commessa_scelta, nomi_filtrati_pian = selettore_commessa_filtrato(
        f"{key_prefix}_pianificazione", key_commessa=f"{key_prefix}_pianificazione_commessa",
        opzioni_extra=(OPZIONE_TUTTE_LE_COMMESSE,), restituisci_nomi=True)

    if commessa_scelta == OPZIONE_TUTTE_LE_COMMESSE:
        # Vista d'insieme richiesta da Marco ("non è possibile visualizzare il
        # gantt con tutte le commesse, posso vederle solo singolarmente"): un
        # intervallo per commessa (non fase per fase, altrimenti con molte
        # commesse diventerebbe illeggibile). Data di inizio lavori, scadenze
        # per macro-fase e dettaglio fase per fase restano disponibili solo
        # scegliendo una singola commessa dalla tendina sopra.
        st.caption("Un intervallo per commessa, non fase per fase: per la data di inizio lavori, le scadenze e il dettaglio fase per fase di una singola commessa, selezionala dalla tendina sopra.")

        st.markdown("---")
        st.markdown("**📐 Gantt teorico — tutte le commesse**")
        st.caption("Calcolato dalla data di inizio lavori e dalle ore stimate delle fasi di ogni commessa (vedi Gantt teorico della singola commessa per i dettagli).")
        gantt_teorico_tutte = compute_gantt_teorico_tutte_commesse()
        if nomi_filtrati_pian is not None and not gantt_teorico_tutte.empty:
            gantt_teorico_tutte = gantt_teorico_tutte[gantt_teorico_tutte["Commessa"].isin(nomi_filtrati_pian)]
        if gantt_teorico_tutte.empty:
            st.info("Nessuna commessa ha ancora sia una data di inizio lavori sia delle fasi: imposta questi due dati sulla singola commessa per vederla comparire qui.")
        else:
            st.altair_chart(_grafico_gantt_tutte_commesse(gantt_teorico_tutte, ["Numero fasi:Q"]), use_container_width=True)
            st.dataframe(gantt_teorico_tutte, use_container_width=True)

        st.markdown("---")
        st.markdown("**✅ Gantt effettivo — tutte le commesse**")
        st.caption("Dalle timbrature reali: per ogni commessa, dal primo giorno lavorato all'ultimo (prolungato fino a oggi per quelle ancora in corso).")
        gantt_effettivo_tutte = compute_gantt_effettivo_tutte_commesse(df)
        if nomi_filtrati_pian is not None and not gantt_effettivo_tutte.empty:
            gantt_effettivo_tutte = gantt_effettivo_tutte[gantt_effettivo_tutte["Commessa"].isin(nomi_filtrati_pian)]
        if gantt_effettivo_tutte.empty:
            st.info("Nessuna commessa ha ancora fasi lavorate.")
        else:
            st.altair_chart(_grafico_gantt_tutte_commesse(gantt_effettivo_tutte, ["In corso:N", "Fasi lavorate:Q"]), use_container_width=True)
            st.dataframe(gantt_effettivo_tutte, use_container_width=True)
        return

    mostra_info_commessa(commessa_scelta)

    data_inizio_attuale = get_data_inizio_lavori_commessa(commessa_scelta)
    if puo_modificare:
        valore_default = datetime.date.fromisoformat(data_inizio_attuale) if data_inizio_attuale else datetime.date.today()
        nuova_data_inizio = st.date_input("Data di inizio lavori (punto di partenza del Gantt teorico)", value=valore_default, key=f"{key_prefix}_pianificazione_data_inizio_{commessa_scelta}")
        if st.button("💾 Salva data di inizio lavori", key=f"{key_prefix}_pianificazione_btn_salva_inizio_{commessa_scelta}"):
            ok, errore = aggiorna_data_inizio_lavori_commessa(commessa_scelta, nuova_data_inizio.isoformat())
            if ok:
                notifica_e_ricarica("Data di inizio lavori aggiornata.")
            else:
                st.error(errore)
    else:
        st.caption(f"Data di inizio lavori: **{data_inizio_attuale or 'non ancora impostata'}**")

    st.markdown("---")
    st.markdown("**🎯 Scadenze previste per macro-fase**")
    st.caption("Obiettivo di riferimento impostato a mano (facoltativo), da confrontare con il Gantt teorico calcolato in automatico e con l'andamento reale.")
    scadenze_attuali = get_scadenze_macro_fase(commessa_scelta)
    macro_fasi_commessa = sorted({(row[5] or "Altro") for row in get_fasi_commessa(commessa_scelta)})
    if not macro_fasi_commessa:
        st.info("Questa commessa non ha ancora fasi: aggiungile in 'Gestione Commesse' prima di pianificare.")
    elif puo_modificare:
        for macro_fase in macro_fasi_commessa:
            valore_scadenza = scadenze_attuali.get(macro_fase, "")
            col_nome, col_data, col_azione = st.columns([2, 2, 1])
            with col_nome:
                st.write(macro_fase)
            with col_data:
                default_scadenza = datetime.date.fromisoformat(valore_scadenza) if valore_scadenza else None
                nuova_scadenza = st.date_input("Scadenza", value=default_scadenza, key=f"{key_prefix}_scadenza_{commessa_scelta}_{macro_fase}")
            with col_azione:
                if st.button("💾", key=f"{key_prefix}_btn_scadenza_{commessa_scelta}_{macro_fase}"):
                    ok, errore = imposta_scadenza_macro_fase(commessa_scelta, macro_fase, nuova_scadenza.isoformat() if nuova_scadenza else "")
                    if ok:
                        notifica_e_ricarica(f"Scadenza di '{macro_fase}' aggiornata.")
                    else:
                        st.error(errore)
    elif scadenze_attuali:
        st.dataframe(pd.DataFrame([{"Macro-fase": mf, "Scadenza prevista": data} for mf, data in scadenze_attuali.items()]), use_container_width=True)
    else:
        st.info("Nessuna scadenza impostata per questa commessa.")

    if puo_modificare:
        reparti_da_modificare = sorted({(row[2] or "").strip() for row in get_fasi_commessa(commessa_scelta)})
    else:
        reparti_da_modificare = list(reparti_modificabili or [])
    render_pianificazione_per_reparto(commessa_scelta, key_prefix, reparti_da_modificare)

    st.markdown("---")
    st.markdown("**📐 Gantt teorico**")
    st.caption("Calcolato dalla data di inizio lavori (del reparto, se impostata, altrimenti della commessa) e dalle ore stimate di ogni fase (8 ore/giorno per l'operatore assegnato), saltando sabati, domeniche, festività italiane e le ferie/permessi già approvati dell'operatore.")
    gantt_teorico, messaggio_teorico = compute_gantt_teorico_commessa(commessa_scelta)
    reparti_esclusi = reparti_senza_data_inizio(commessa_scelta) if not gantt_teorico.empty else []
    if reparti_esclusi:
        st.warning("Non compaiono nel Gantt teorico, perché senza data di inizio (né propria né della commessa): " + ", ".join(reparti_esclusi) + ".")
    if messaggio_teorico:
        st.info(messaggio_teorico)
    else:
        gantt_teorico_chart = gantt_teorico.copy()
        gantt_teorico_chart["Fine (esclusa)"] = pd.to_datetime(gantt_teorico_chart["Fine"]) + pd.Timedelta(days=1)
        chart_teorico = alt.Chart(gantt_teorico_chart).mark_bar().encode(
            x=alt.X("Inizio:T", title="Data"), x2="Fine (esclusa):T",
            y=alt.Y("Fase:N", sort=alt.EncodingSortField(field="Inizio", order="ascending")),
            color=alt.Color("Macro-fase:N"),
            tooltip=["Fase:N", "Macro-fase:N", "Area:N", "Operatore:N", "Inizio:T", "Fine:T", "Ore stimate:Q"]
        ).properties(height=32 * len(gantt_teorico_chart) + 80)
        st.altair_chart(chart_teorico, use_container_width=True)
        st.dataframe(gantt_teorico, use_container_width=True)
        confronto = confronta_scadenze_reparti(gantt_teorico, get_scadenze_macro_fase_reparti(commessa_scelta))
        if not confronto.empty:
            st.markdown("**Scadenze dei reparti a confronto con il Gantt teorico**")
            st.dataframe(confronto, use_container_width=True)

    st.markdown("---")
    st.markdown("**✅ Gantt effettivo**")
    st.caption("Calcolato dalle timbrature reali (Inizio fase → Fine fase): mostra solo le fasi già iniziate, con la finestra prolungata fino a oggi per quelle non ancora completate.")
    gantt_effettivo = compute_gantt_effettivo_commessa(commessa_scelta, df)
    if gantt_effettivo.empty:
        st.info("Nessuna fase ancora iniziata su questa commessa.")
    else:
        gantt_effettivo_chart = gantt_effettivo.copy()
        gantt_effettivo_chart["Fine (esclusa)"] = pd.to_datetime(gantt_effettivo_chart["Fine"]) + pd.Timedelta(days=1)
        chart_effettivo = alt.Chart(gantt_effettivo_chart).mark_bar().encode(
            x=alt.X("Inizio:T", title="Data"), x2="Fine (esclusa):T",
            y=alt.Y("Fase:N", sort=alt.EncodingSortField(field="Inizio", order="ascending")),
            color=alt.Color("Stato:N", scale=alt.Scale(domain=list(COLORI_STATO_FASE.keys()), range=list(COLORI_STATO_FASE.values()))),
            tooltip=["Fase:N", "Macro-fase:N", "Area:N", "Operatore:N", "Stato:N", "Inizio:T", "Fine:T", "In corso:N"]
        ).properties(height=32 * len(gantt_effettivo_chart) + 80)
        st.altair_chart(chart_effettivo, use_container_width=True)
        st.dataframe(gantt_effettivo, use_container_width=True)

def get_parametri_sostenibilita():
    """Coefficienti configurati per la sezione Sostenibilità: quanto si stima che
    l'azienda risparmi (€/h di smart working, in costi di gestione ufficio) e quanta
    CO2 (kg/h di smart working) si eviti facendo lavorare un dipendente da casa invece
    che in sede. Restituisce (costo_orario_evitato, co2_kg_orario_evitato)."""
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("SELECT costo_orario_ufficio_evitato, co2_kg_orario_evitato FROM impostazioni_sostenibilita WHERE id=1")
        row = c.fetchone()
    if row:
        return float(row[0]), float(row[1])
    return float(DEFAULT_COSTO_ORARIO_UFFICIO_EVITATO), float(DEFAULT_CO2_KG_ORARIO_EVITATO)

def aggiorna_parametri_sostenibilita(costo_orario_evitato, co2_kg_orario_evitato):
    """Aggiorna i coefficienti €/h e kg CO2/h usati per stimare il risparmio dello
    smart working. Restituisce (ok, messaggio_errore)."""
    try:
        costo_orario_evitato = float(costo_orario_evitato)
        co2_kg_orario_evitato = float(co2_kg_orario_evitato)
    except (TypeError, ValueError):
        return False, "I valori devono essere numeri."
    if costo_orario_evitato < 0 or co2_kg_orario_evitato < 0:
        return False, "I valori non possono essere negativi."
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("UPDATE impostazioni_sostenibilita SET costo_orario_ufficio_evitato=?, co2_kg_orario_evitato=? WHERE id=1",
                  (costo_orario_evitato, co2_kg_orario_evitato))
        conn.commit()
    return True, ""

def get_co2_kg_per_km_pendolarismo():
    """Fattore di emissione (kg CO2/km) configurato per stimare la CO2 evitata dal
    mancato tragitto casa-lavoro nei giorni di smart working, in base alla distanza
    casa-lavoro impostata da ciascun dipendente nella sua Area Personale."""
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("SELECT co2_kg_per_km_pendolarismo FROM impostazioni_sostenibilita WHERE id=1")
        row = c.fetchone()
    if row and row[0] is not None:
        return float(row[0])
    return float(DEFAULT_CO2_KG_PER_KM_PENDOLARISMO)

def aggiorna_co2_kg_per_km_pendolarismo(co2_kg_per_km):
    """Aggiorna il fattore di emissione (kg CO2/km) usato per stimare la CO2 evitata dal
    tragitto casa-lavoro. Restituisce (ok, messaggio_errore)."""
    try:
        co2_kg_per_km = float(co2_kg_per_km)
    except (TypeError, ValueError):
        return False, "Il valore deve essere un numero."
    if co2_kg_per_km < 0:
        return False, "Il valore non può essere negativo."
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("UPDATE impostazioni_sostenibilita SET co2_kg_per_km_pendolarismo=? WHERE id=1", (co2_kg_per_km,))
        conn.commit()
    return True, ""

def compute_ore_per_luogo(df, start_date, end_date, area_filter=None, employee_name=None):
    """Ore lavorate (Ingresso->Uscita) nel periodo, aggregate per modalità di lavoro
    (Luogo: Vimek, Smart, Trasferta) registrata all'Ingresso di ciascuna sessione.
    "Vimek" è la modalità "in sede" (comprende sia chi lavora in ufficio che chi lavora
    in officina). Usata per confrontare le ore in sede/smart/trasferta nella sezione
    Sostenibilità."""
    dfn = normalize_datetime(df) if df is not None else pd.DataFrame()
    if dfn.empty:
        return pd.DataFrame(columns=["Luogo", "Ore_lavorate"])
    dfn = dfn[(dfn["Data"] >= start_date) & (dfn["Data"] <= end_date)]
    if employee_name:
        dfn = dfn[dfn["Dipendente"] == employee_name]
    if area_filter and area_filter != "Tutte le aree":
        mappa_aree = get_users_area_map()
        dfn = dfn[dfn["Dipendente"].map(lambda n: mappa_aree.get(n, "Unknown")) == area_filter]
    if dfn.empty:
        return pd.DataFrame(columns=["Luogo", "Ore_lavorate"])

    righe = []
    for (_, _), gruppo in dfn.groupby(["Dipendente", "Data"]):
        gruppo = gruppo.sort_values("Timestamp")
        ingresso_queue = []
        for _, riga in gruppo.iterrows():
            if riga["Azione"] == "Ingresso":
                ingresso_queue.append(riga)
            elif riga["Azione"] == "Uscita" and ingresso_queue:
                inizio = ingresso_queue.pop(0)
                if pd.notna(inizio["Timestamp"]) and pd.notna(riga["Timestamp"]) and riga["Timestamp"] > inizio["Timestamp"]:
                    ore = (riga["Timestamp"] - inizio["Timestamp"]).total_seconds() / 3600
                    # "Vimek" è la modalità "in sede" (comprende sia chi lavora in ufficio
                    # che chi lavora in officina): eventuali valori storici o sconosciuti
                    # (es. il vecchio "Ufficio") ricadono qui.
                    luogo = str(inizio.get("Luogo") or "Vimek").strip()
                    if luogo not in ("Vimek", "Smart", "Trasferta"):
                        luogo = "Vimek"
                    righe.append({"Luogo": luogo, "Ore_lavorate": ore})

    if not righe:
        return pd.DataFrame(columns=["Luogo", "Ore_lavorate"])
    agg = pd.DataFrame(righe).groupby("Luogo", as_index=False).agg({"Ore_lavorate": "sum"})
    agg["Ore_lavorate"] = agg["Ore_lavorate"].round(2)
    return agg.sort_values("Ore_lavorate", ascending=False).reset_index(drop=True)

def compute_risparmio_smart_working(ore_smart, costo_orario_evitato=None, co2_kg_orario_evitato=None):
    """Risparmio stimato (€) e CO2 evitata (kg) per un dato numero di ore di smart
    working, in base ai coefficienti configurati in 'Sostenibilità' (o passati
    esplicitamente). È una stima basata su studi di settore, non un dato aziendale
    misurato: va tarata sui costi energetici reali dell'azienda."""
    if costo_orario_evitato is None or co2_kg_orario_evitato is None:
        costo_default, co2_default = get_parametri_sostenibilita()
        if costo_orario_evitato is None:
            costo_orario_evitato = costo_default
        if co2_kg_orario_evitato is None:
            co2_kg_orario_evitato = co2_default
    risparmio_euro = round(float(ore_smart) * float(costo_orario_evitato), 2)
    co2_kg = round(float(ore_smart) * float(co2_kg_orario_evitato), 2)
    return risparmio_euro, co2_kg

def compute_giorni_smart_per_dipendente(df, start_date, end_date, area_filter=None, employee_name=None):
    """Numero di giorni distinti, nel periodo, in cui ciascun dipendente ha timbrato
    l'Ingresso in modalità Smart almeno una volta. Usato per stimare la CO2 evitata dal
    mancato tragitto casa-lavoro (vedi compute_co2_risparmiata_pendolarismo)."""
    dfn = normalize_datetime(df) if df is not None else pd.DataFrame()
    if dfn.empty:
        return pd.DataFrame(columns=["Dipendente", "Giorni_smart"])
    dfn = dfn[(dfn["Data"] >= start_date) & (dfn["Data"] <= end_date)]
    if employee_name:
        dfn = dfn[dfn["Dipendente"] == employee_name]
    if area_filter and area_filter != "Tutte le aree":
        mappa_aree = get_users_area_map()
        dfn = dfn[dfn["Dipendente"].map(lambda n: mappa_aree.get(n, "Unknown")) == area_filter]
    if dfn.empty:
        return pd.DataFrame(columns=["Dipendente", "Giorni_smart"])

    ingressi_smart = dfn[(dfn["Azione"] == "Ingresso") & (dfn["Luogo"].astype(str) == "Smart")]
    if ingressi_smart.empty:
        return pd.DataFrame(columns=["Dipendente", "Giorni_smart"])
    agg = ingressi_smart.groupby("Dipendente")["Data"].nunique().reset_index()
    agg.columns = ["Dipendente", "Giorni_smart"]
    return agg.sort_values("Giorni_smart", ascending=False).reset_index(drop=True)

def compute_co2_risparmiata_pendolarismo(df, start_date, end_date, area_filter=None, employee_name=None, co2_kg_per_km=None):
    """CO2 evitata (kg) grazie al mancato tragitto casa-lavoro nei giorni di smart
    working: per ciascun dipendente, giorni di smart working x distanza casa-lavoro
    (andata e ritorno) x fattore di emissione medio (kg CO2/km). Richiede che il
    dipendente abbia impostato la propria distanza casa-lavoro in 'Area Personale': chi
    non l'ha impostata (distanza 0) non contribuisce alla stima. Restituisce (dettaglio
    per dipendente, CO2 totale evitata in kg)."""
    if co2_kg_per_km is None:
        co2_kg_per_km = get_co2_kg_per_km_pendolarismo()
    giorni_smart = compute_giorni_smart_per_dipendente(df, start_date, end_date, area_filter=area_filter, employee_name=employee_name)
    colonne = ["Dipendente", "Giorni_smart", "Distanza_km", "CO2_evitata_kg"]
    if giorni_smart.empty:
        return pd.DataFrame(columns=colonne), 0.0

    giorni_smart["Distanza_km"] = giorni_smart["Dipendente"].map(get_users_distanza_map()).fillna(0.0)
    giorni_smart["CO2_evitata_kg"] = (giorni_smart["Giorni_smart"] * giorni_smart["Distanza_km"] * 2 * float(co2_kg_per_km)).round(2)
    totale_kg = round(float(giorni_smart["CO2_evitata_kg"].sum()), 2)
    return giorni_smart[colonne].sort_values("CO2_evitata_kg", ascending=False).reset_index(drop=True), totale_kg

def _parse_pausa_pranzo(inizio_str, fine_str):
    """Converte i due valori salvati in DB ("HH:MM") nella fascia (inizio, fine) come
    datetime.time. Se uno dei due manca o non è valido, o la fine non è dopo
    l'inizio, restituisce la fascia di default (DEFAULT_PAUSA_PRANZO_*)."""
    try:
        inizio = datetime.datetime.strptime(inizio_str, "%H:%M").time()
        fine = datetime.datetime.strptime(fine_str, "%H:%M").time()
        if fine > inizio:
            return inizio, fine
    except (TypeError, ValueError):
        pass
    return (datetime.datetime.strptime(DEFAULT_PAUSA_PRANZO_INIZIO, "%H:%M").time(),
            datetime.datetime.strptime(DEFAULT_PAUSA_PRANZO_FINE, "%H:%M").time())

def get_users_pausa_pranzo_map():
    """Mappa {nome_dipendente: (inizio, fine)} della pausa pranzo abituale impostata
    in Area Personale (fascia di default se non impostata). Per l'admin il valore è
    None: l'admin non ha una pausa pranzo da dedurre automaticamente. Una sola query
    per tutti i dipendenti, come get_users_orario_fine_map."""
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("SELECT nome, role, pausa_pranzo_inizio, pausa_pranzo_fine FROM utenti")
        return {nome: (None if str(ruolo or "").strip().lower() == "admin" else _parse_pausa_pranzo(inizio, fine))
                for nome, ruolo, inizio, fine in c.fetchall()}

def pausa_pranzo_abituale_di(nome_dipendente, mappa_pause):
    """Fascia abituale (inizio, fine) di un dipendente dalla mappa di
    get_users_pausa_pranzo_map(); None per l'admin; fascia di default per un nome
    non presente tra gli utenti."""
    if nome_dipendente in mappa_pause:
        return mappa_pause[nome_dipendente]
    return _parse_pausa_pranzo("", "")

def sessioni_ingresso_uscita(gruppo_ordinato):
    """Coppie (ingresso, uscita) di un singolo giorno di un dipendente (gruppo già
    ordinato per Timestamp), abbinate in ordine come nel resto dell'app."""
    coda, sessioni = [], []
    for _, r in gruppo_ordinato.iterrows():
        if r["Azione"] == "Ingresso":
            coda.append(r["Timestamp"])
        elif r["Azione"] == "Uscita" and coda:
            inizio = coda.pop(0)
            if pd.notna(inizio) and pd.notna(r["Timestamp"]) and r["Timestamp"] > inizio:
                sessioni.append((inizio, r["Timestamp"]))
    return sessioni

def calcola_pausa_giornaliera(gruppo_ordinato, sessioni, data, pausa_abituale):
    """Secondi di pausa pranzo da sottrarre alle ore lorde di un giorno. Se il
    dipendente ha timbrato almeno una pausa completa (Inizio Pausa -> Fine Pausa) vale
    quella realmente timbrata. Altrimenti, se ha una pausa abituale (non l'admin), si
    deduce la parte della fascia abituale che cade dentro le sue sessioni di lavoro
    del giorno: chi ha lavorato solo di mattina, per esempio, non perde nulla.
    Restituisce (secondi, automatica, fascia): 'automatica' è True solo se è stata
    dedotta la pausa abituale (secondi > 0); 'fascia' è (datetime inizio, datetime
    fine) di quella pausa, None negli altri casi."""
    coda, secondi_timbrati = [], 0.0
    for _, r in gruppo_ordinato.iterrows():
        if r["Azione"] == "Inizio Pausa":
            coda.append(r["Timestamp"])
        elif r["Azione"] == "Fine Pausa" and coda:
            inizio = coda.pop(0)
            if pd.notna(inizio) and pd.notna(r["Timestamp"]) and r["Timestamp"] > inizio:
                secondi_timbrati += (r["Timestamp"] - inizio).total_seconds()
    if secondi_timbrati > 0:
        return secondi_timbrati, False, None
    if not pausa_abituale or not sessioni:
        return 0.0, False, None
    inizio_pausa = datetime.datetime.combine(data, pausa_abituale[0])
    fine_pausa = datetime.datetime.combine(data, pausa_abituale[1])
    secondi = 0.0
    for ingresso, uscita in sessioni:
        sovrapposizione = (min(uscita, fine_pausa) - max(ingresso, inizio_pausa)).total_seconds()
        if sovrapposizione > 0:
            secondi += sovrapposizione
    if secondi <= 0:
        return 0.0, False, None
    return secondi, True, (inizio_pausa, fine_pausa)

class IndicePauseFasi:
    """Toglie la pausa pranzo dalle ORE DI FASE/COMMESSA (Inizio fase -> Fine fase).
    Una fase resta spesso aperta durante il pranzo (get_fase_aperta la mantiene
    aperta anche in pausa): quell'ora non è lavorata e non deve finire sulla
    commessa, che la pausa sia stata timbrata o dedotta in automatico.

    Regola, giorno per giorno, identica a quella di calcola_pausa_giornaliera:
    - se il dipendente ha almeno una pausa completa timbrata (Inizio Pausa -> Fine
      Pausa) quel giorno, si sottrae la sovrapposizione con le pause timbrate;
    - altrimenti, per chi ha una pausa abituale (non l'admin), la sovrapposizione
      con la fascia abituale (default 12:00-13:00). Una fase conclusa prima di
      pranzo, o iniziata dopo, non perde nulla.
    Va costruito con il df normalizzato COMPLETO (che contiene anche le righe di
    pausa), prima di restringerlo alle sole righe Inizio/Fine fase."""

    def __init__(self, df_normalizzato, mappa_pause=None):
        self._mappa = get_users_pausa_pranzo_map() if mappa_pause is None else mappa_pause
        self._timbrate = {}  # (dipendente, data) -> [(inizio, fine), ...]
        self._uscite = {}    # (dipendente, data) -> [timestamp di ogni Uscita, in ordine] (anche quelle approvate con una correzione)
        if df_normalizzato is None or df_normalizzato.empty:
            return
        for (dip, data), gruppo in df_normalizzato[df_normalizzato["Azione"] == "Uscita"].groupby(["Dipendente", "Data"]):
            self._uscite[(dip, data)] = sorted(t for t in gruppo["Timestamp"] if pd.notna(t))
        pause = df_normalizzato[df_normalizzato["Azione"].isin(["Inizio Pausa", "Fine Pausa"])]
        for (dip, data), gruppo in pause.groupby(["Dipendente", "Data"]):
            coda, coppie = [], []
            for _, r in gruppo.sort_values("Timestamp").iterrows():
                if r["Azione"] == "Inizio Pausa":
                    coda.append(r["Timestamp"])
                elif coda:
                    inizio = coda.pop(0)
                    if pd.notna(inizio) and pd.notna(r["Timestamp"]) and r["Timestamp"] > inizio:
                        coppie.append((inizio, r["Timestamp"]))
            if coppie:
                self._timbrate[(dip, data)] = coppie

    def uscita_dopo(self, dipendente, inizio):
        """Prima Uscita del dipendente, nello stesso giorno, dopo 'inizio' (None se non c'è). Serve a chiudere
        una fase rimasta aperta: se il dipendente è uscito (o l'uscita dimenticata è stata poi approvata con una
        correzione), quella è l'ora in cui ha smesso di lavorare."""
        for t in self._uscite.get((dipendente, inizio.date()), []):
            if t > inizio:
                return t
        return None

    def secondi_pausa(self, dipendente, inizio, fine):
        """Secondi di pausa che cadono dentro l'intervallo [inizio, fine]."""
        if inizio is None or fine is None or pd.isna(inizio) or pd.isna(fine) or fine <= inizio:
            return 0.0
        totale = 0.0
        giorno = inizio.date()
        while giorno <= fine.date():
            inizio_g = max(inizio, datetime.datetime.combine(giorno, datetime.time.min))
            fine_g = min(fine, datetime.datetime.combine(giorno, datetime.time.max))
            finestre = self._timbrate.get((dipendente, giorno))
            if not finestre:
                abituale = pausa_pranzo_abituale_di(dipendente, self._mappa)
                finestre = ([(datetime.datetime.combine(giorno, abituale[0]),
                              datetime.datetime.combine(giorno, abituale[1]))] if abituale else [])
            for a, b in finestre:
                sovrapposizione = (min(fine_g, b) - max(inizio_g, a)).total_seconds()
                if sovrapposizione > 0:
                    totale += sovrapposizione
            giorno += datetime.timedelta(days=1)
        return totale

    def ore_nette(self, dipendente, inizio, fine):
        """Ore tra inizio e fine al netto della pausa pranzo (mai negative)."""
        lorde = (fine - inizio).total_seconds()
        return max(0.0, lorde - self.secondi_pausa(dipendente, inizio, fine)) / 3600

def _ore_fra(indice_pause, dipendente, inizio, fine):
    """Ore tra due timestamp, nette della pausa se è disponibile l'indice."""
    if indice_pause is None:
        return (fine - inizio).total_seconds() / 3600
    return indice_pause.ore_nette(dipendente, inizio, fine)

GIORNI_SETTIMANA_IT = ["Lun", "Mar", "Mer", "Gio", "Ven", "Sab", "Dom"]

def compute_cartellino_mensile(df, nome_dipendente, anno, mese, df_requests=None):
    """Cartellino mensile di un dipendente: una riga per ogni giorno del mese con
    ingresso/uscita, inizio/fine pausa pranzo, luogo di lavoro, ore ordinarie e ore
    straordinarie (oltre ORE_ORDINARIE_GIORNALIERE ore/giorno, al netto della pausa
    pranzo), più le 'Ore viaggio' delle trasferte con l'opzione "aggiungi al cartellino"
    (colonna a parte, nel primo giorno della trasferta, comprese nelle Ore Per Portale). I giorni coperti da una richiesta di ferie/permesso approvata vengono
    marcati come tali. Non elenca più le commesse/fasi lavorate giorno per giorno
    (c'era una colonna 'Commesse/Fasi'): tolta su richiesta di Marco, che quel
    dettaglio lo consulta già nella pagina 'Riepilogo personale' e qui, nel
    cartellino mensile, non gli interessa."""
    dfn = normalize_datetime(df) if df is not None else pd.DataFrame()
    if not dfn.empty:
        dfn = dfn[dfn["Dipendente"] == nome_dipendente]

    giorni_ferie, giorni_permesso = set(), set()
    if df_requests is not None and not df_requests.empty and all(
        col in df_requests.columns for col in ["Dipendente", "Stato", "Tipo", "Data_inizio", "Data_fine"]
    ):
        richieste_dip = df_requests[(df_requests["Dipendente"] == nome_dipendente) & (df_requests["Stato"] == "Approvato")].copy()
        richieste_dip["Data_inizio"] = pd.to_datetime(richieste_dip["Data_inizio"], errors="coerce").dt.date
        richieste_dip["Data_fine"] = pd.to_datetime(richieste_dip["Data_fine"], errors="coerce").dt.date
        for _, row in richieste_dip.iterrows():
            inizio, fine = row["Data_inizio"], row["Data_fine"]
            if pd.isna(inizio) or pd.isna(fine):
                continue
            giorno_corrente = inizio
            while giorno_corrente <= fine:
                if giorno_corrente.year == anno and giorno_corrente.month == mese:
                    (giorni_ferie if row["Tipo"] == "Ferie" else giorni_permesso).add(giorno_corrente)
                giorno_corrente += datetime.timedelta(days=1)

    pausa_abituale = pausa_pranzo_abituale_di(nome_dipendente, get_users_pausa_pranzo_map())

    # Ore di viaggio effettive delle trasferte con l'opzione "aggiungi al cartellino":
    # tutte nel primo giorno della trasferta (vedi get_ore_viaggio_da_pagare_mese).
    ore_viaggio_mese = {g: o for (dip, g), o in get_ore_viaggio_da_pagare_mese(anno, mese).items() if dip == nome_dipendente}

    n_giorni = calendar.monthrange(anno, mese)[1]
    righe = []
    for giorno in range(1, n_giorni + 1):
        data_corrente = datetime.date(anno, mese, giorno)
        gruppo = dfn[dfn["Data"] == data_corrente] if not dfn.empty else pd.DataFrame()
        gruppo = gruppo.sort_values("Timestamp") if not gruppo.empty else gruppo

        ingresso_txt, uscita_txt, dove_txt = "-", "-", "-"
        inizio_pausa_txt, fine_pausa_txt = "-", "-"
        ore_ordinarie, ore_straordinarie = 0.0, 0.0

        if not gruppo.empty:
            ingressi = gruppo[gruppo["Azione"] == "Ingresso"]
            uscite = gruppo[gruppo["Azione"] == "Uscita"]
            if not ingressi.empty:
                ingresso_txt = str(ingressi.iloc[0]["Ora"])[:8]
            if not uscite.empty:
                uscita_txt = str(uscite.iloc[-1]["Ora"])[:8]

            inizio_pause = gruppo[gruppo["Azione"] == "Inizio Pausa"]
            fine_pause = gruppo[gruppo["Azione"] == "Fine Pausa"]
            if not inizio_pause.empty:
                inizio_pausa_txt = str(inizio_pause.iloc[0]["Ora"])[:8]
            if not fine_pause.empty:
                fine_pausa_txt = str(fine_pause.iloc[-1]["Ora"])[:8]

            luoghi = sorted(set(str(l) for l in gruppo["Luogo"].tolist() if l and str(l) != "nan"))
            if luoghi:
                dove_txt = ", ".join(luoghi)

            # Ore lavorate nette: sessioni Ingresso->Uscita meno la pausa pranzo
            # (quella timbrata; se manca, quella abituale del dipendente).
            sessioni = sessioni_ingresso_uscita(gruppo)
            secondi_lavorati = sum((fine - inizio).total_seconds() for inizio, fine in sessioni)
            secondi_pausa, pausa_automatica, fascia_pausa = calcola_pausa_giornaliera(
                gruppo, sessioni, data_corrente, pausa_abituale)
            if pausa_automatica:
                inizio_pausa_txt = f"{fascia_pausa[0].strftime('%H:%M')} (auto)"
                fine_pausa_txt = f"{fascia_pausa[1].strftime('%H:%M')} (auto)"

            ore_nette = max(secondi_lavorati - secondi_pausa, 0) / 3600
            ore_ordinarie = round(min(ore_nette, ORE_ORDINARIE_GIORNALIERE), 2)
            ore_straordinarie = round(max(ore_nette - ORE_ORDINARIE_GIORNALIERE, 0), 2)

        ore_viaggio = round(float(ore_viaggio_mese.get(data_corrente, 0.0)), 2)
        if dove_txt == "-" and ore_viaggio > 0:
            dove_txt = "Viaggio (trasferta)"
        if dove_txt == "-":
            if data_corrente in giorni_ferie:
                dove_txt = "Ferie"
            elif data_corrente in giorni_permesso:
                dove_txt = "Permesso"

        # Straordinari arrotondati alla mezz'ora; "Ore Per Portale" = ore totali del
        # giorno (ordinarie + straordinarie arrotondate) in formato ore,minuti.
        ore_arrotondate = arrotonda_mezz_ora(ore_straordinarie)

        nome_giorno = GIORNI_SETTIMANA_IT[data_corrente.weekday()]
        righe.append({
            "Giorno": f"{data_corrente.strftime('%d/%m')} ({nome_giorno})",
            "Ingresso": ingresso_txt,
            "Uscita": uscita_txt,
            "Inizio Pausa": inizio_pausa_txt,
            "Fine Pausa": fine_pausa_txt,
            "Dove": dove_txt,
            "Ore ordinarie": ore_ordinarie,
            "Ore straordinarie": ore_straordinarie,
            "Ore viaggio": ore_viaggio,
            "Ore Arrotondate": ore_arrotondate,
            # Ore per il portale paghe: ordinarie + straordinarie arrotondate + ore di
            # viaggio (anch'esse alla mezz'ora, come le ordinarie).
            "Ore Per Portale": formato_ore_portale(arrotonda_mezz_ora(ore_ordinarie) + ore_arrotondate + arrotonda_mezz_ora(ore_viaggio)),
        })

    return pd.DataFrame(righe)

def compute_totali_cartellino(cartellino_df, df, nome_dipendente, anno, mese):
    """Totali di riepilogo del cartellino mensile: ore ordinarie/straordinarie lavorate
    nel mese (più straordinari arrotondati alla mezz'ora, ore totali arrotondate e
    ore totali nel formato del portale paghe), ore effettivamente tracciate su
    fasi/commesse, e giorni lavorati."""
    if cartellino_df is None or cartellino_df.empty:
        ore_ordinarie_tot, ore_straordinarie_tot, giorni_lavorati = 0.0, 0.0, 0
        ore_arrotondate_tot, ore_totali_arrotondate = 0.0, 0.0
        ore_viaggio_tot = 0.0
    else:
        ore_ordinarie_tot = round(float(cartellino_df["Ore ordinarie"].sum()), 2)
        ore_straordinarie_tot = round(float(cartellino_df["Ore straordinarie"].sum()), 2)
        # Si sommano i valori GIÀ arrotondati giorno per giorno (non si arrotonda il
        # totale del mese): è quello che finisce in busta paga giorno per giorno.
        ore_arrotondate_tot = float(cartellino_df["Ore Arrotondate"].sum())
        ore_viaggio_tot = round(float(cartellino_df["Ore viaggio"].sum()), 2) if "Ore viaggio" in cartellino_df.columns else 0.0
        ore_viaggio_arrotondate = float(sum(arrotonda_mezz_ora(o) for o in cartellino_df["Ore viaggio"])) if "Ore viaggio" in cartellino_df.columns else 0.0
        ore_totali_arrotondate = float(sum(arrotonda_mezz_ora(o) for o in cartellino_df["Ore ordinarie"])) + ore_arrotondate_tot + ore_viaggio_arrotondate
        viaggio_giornaliero = cartellino_df["Ore viaggio"] if "Ore viaggio" in cartellino_df.columns else 0
        giorni_lavorati = int(((cartellino_df["Ore ordinarie"] + cartellino_df["Ore straordinarie"] + viaggio_giornaliero) > 0).sum())

    inizio_mese = datetime.date(anno, mese, 1)
    fine_mese = datetime.date(anno, mese, calendar.monthrange(anno, mese)[1])
    ore_fase_df = compute_phase_hours_by_employee(df, inizio_mese, fine_mese, employee_name=nome_dipendente)
    ore_su_commesse = round(float(ore_fase_df["Ore_fase"].sum()), 2) if not ore_fase_df.empty else 0.0

    return {
        "ore_ordinarie": ore_ordinarie_tot,
        "ore_straordinarie": ore_straordinarie_tot,
        "ore_viaggio": ore_viaggio_tot,
        "ore_straordinarie_arrotondate": ore_arrotondate_tot,
        "ore_totali_arrotondate": ore_totali_arrotondate,
        "ore_per_portale": formato_ore_portale(ore_totali_arrotondate),
        "ore_su_commesse": ore_su_commesse,
        "giorni_lavorati": giorni_lavorati,
    }

def compute_kpi_summary(df_requests, year=None, area="Tutte le aree"):
    requests = attach_request_area(df_requests)
    if requests.empty: return {"Totale richieste": 0, "Richieste approvate": 0, "Richieste rifiutate": 0, "Richieste in attesa": 0, "Tasso approvazione": "0%", "Giorni ferie approvati": 0, "Ore permesso approvate": 0.0}
    requests["Data_inizio"] = pd.to_datetime(requests["Data_inizio"], errors="coerce").dt.date
    requests["Data_fine"] = pd.to_datetime(requests["Data_fine"], errors="coerce").dt.date
    if area != "Tutte le aree" and "Area" in requests.columns: requests = requests[requests["Area"] == area]
    if year is not None: requests = requests[requests["Data_inizio"].apply(lambda d: pd.notna(d) and d.year == year)]

    total = len(requests)
    approvate = len(requests[requests["Stato"] == "Approvato"])
    rifiutate = len(requests[requests["Stato"] == "Rifiutato"])
    in_attesa = len(requests[requests["Stato"] == "In attesa"])
    ferie_giorni = 0; permesso_ore = 0.0
    for _, row in requests[requests["Stato"] == "Approvato"].iterrows():
        if row["Tipo"] == "Ferie": ferie_giorni += calculate_ferie_days(row["Data_inizio"], row["Data_fine"])
        elif row["Tipo"] == "Permesso":
            try: permesso_ore += float(row["Ore_permesso"])
            except: pass
    return {"Totale richieste": total, "Richieste approvate": approvate, "Richieste rifiutate": rifiutate, "Richieste in attesa": in_attesa, "Tasso approvazione": f"{round(approvate/total*100,1)}%" if total else "0%", "Giorni ferie approvati": ferie_giorni, "Ore permesso approvate": round(permesso_ore, 1)}

def _assegna_turni_notturni(df):
    """Un turno che attraversa la mezzanotte (Ingresso il giorno D, Uscita il giorno D+1)
    viene attribuito per intero al giorno dell'Ingresso: ingresso, fasi, pause e uscita
    finiscono nello stesso giorno di lavoro, così tutti i calcoli che abbinano le timbrature
    giorno per giorno (ore, cartellino, fasi, Gantt) vedono il turno completo invece di un
    ingresso senza uscita e di un'uscita senza ingresso. Il Timestamp resta quello reale.
    Si sposta solo ciò che sta dopo un Ingresso rimasto aperto, entro TIMBRATURA_STALE_HOURS
    (oltre quella soglia l'uscita si considera dimenticata, come nel resto dell'app)."""
    if df.empty or not {"Dipendente", "Azione", "Timestamp", "Data"} <= set(df.columns):
        return df
    lavoro = df[["Dipendente", "Azione", "Timestamp"]].reset_index(drop=True)
    lavoro["_pos"] = range(len(lavoro))
    ordine = lavoro.sort_values(["Dipendente", "Timestamp"], kind="stable")
    ts, dip, azione = ordine["Timestamp"], ordine["Dipendente"], ordine["Azione"]
    ultimo_ingresso = ts.where(azione == "Ingresso").groupby(dip).ffill()
    ultima_uscita = ts.where(azione == "Uscita").groupby(dip).ffill()
    uscita_prima = ultima_uscita.groupby(dip).shift(1)                       # per una Uscita conta lo stato PRIMA di lei
    riferimento = uscita_prima.where(azione == "Uscita", ultima_uscita)
    aperto = ultimo_ingresso.notna() & (riferimento.isna() | (riferimento < ultimo_ingresso)) & (azione != "Ingresso")
    entro_soglia = (ts - ultimo_ingresso) <= pd.Timedelta(hours=TIMBRATURA_STALE_HOURS)
    sposta = (aperto & entro_soglia).to_numpy()
    if not sposta.any():
        return df
    giorno_ingresso = ultimo_ingresso.dt.date
    giorni = list(df["Data"])
    posizioni = ordine["_pos"].to_numpy()
    for k in range(len(ordine)):
        if sposta[k] and pd.notna(giorno_ingresso.iloc[k]):
            giorni[posizioni[k]] = giorno_ingresso.iloc[k]
    df = df.copy()
    df["Data"] = giorni
    return df

def normalize_datetime(df):
    if df.empty: return df
    df = df.copy()
    df["Data"] = pd.to_datetime(df["Data"], errors="coerce").dt.date
    df["Ora"] = pd.to_datetime(df["Ora"], format="%H:%M:%S", errors="coerce").dt.time
    df["Timestamp"] = pd.to_datetime(df["Data"].astype(str) + " " + df["Ora"].astype(str), errors="coerce")
    return _assegna_turni_notturni(df)

def compute_daily_work(df):
    """Ore lavorate per dipendente e giorno (Ingresso->Uscita) al netto della pausa
    pranzo: quella timbrata, oppure, se non c'è, quella abituale impostata in Area
    Personale (vedi calcola_pausa_giornaliera). Stesso calcolo del cartellino mensile,
    così le ore sono le stesse ovunque nell'app."""
    df = normalize_datetime(df)
    if df.empty: return pd.DataFrame(columns=["Dipendente", "Data", "Ore_lavorate", "Timbrature"])
    mappa_pause = get_users_pausa_pranzo_map()
    rows = []
    for (user, work_date), group in df.groupby(["Dipendente", "Data"]):
        group = group.sort_values("Timestamp")
        sessioni = sessioni_ingresso_uscita(group)
        total_seconds = sum((fine - inizio).total_seconds() for inizio, fine in sessioni)
        if sessioni and pd.notna(work_date):
            secondi_pausa, _, _ = calcola_pausa_giornaliera(group, sessioni, work_date, pausa_pranzo_abituale_di(user, mappa_pause))
            total_seconds = max(total_seconds - secondi_pausa, 0)
        rows.append({"Dipendente": user, "Data": work_date, "Ore_lavorate": total_seconds / 3600, "Timbrature": len(group)})
    return pd.DataFrame(rows)

def build_gantt_segments(df, year, month, user_name=None):
    df = normalize_datetime(df)
    if df.empty: return pd.DataFrame(columns=["Dipendente", "start", "end", "Data", "Luogo"])
    if user_name: df = df[df["Dipendente"] == user_name]
    df = df[df["Data"].apply(lambda d: d.year == year and d.month == month)]
    if df.empty: return pd.DataFrame(columns=["Dipendente", "start", "end", "Data", "Luogo"])
    rows = []
    for (user, date), group in df.groupby(["Dipendente", "Data"]):
        group = group.sort_values("Timestamp")
        ingressi = group[group["Azione"] == "Ingresso"]["Timestamp"]
        uscite = group[group["Azione"] == "Uscita"]["Timestamp"]
        if ingressi.empty or uscite.empty: continue
        start = ingressi.iloc[0]; end = uscite.iloc[-1]
        if pd.isna(start) or pd.isna(end) or end <= start: continue
        luogo = ", ".join(sorted(set(group["Luogo"].astype(str).replace("nan", "-").tolist())))
        rows.append({"Dipendente": user, "start": start, "end": end, "Data": date, "Luogo": luogo})
    return pd.DataFrame(rows)

def get_day_records(df, selected_date, user_name=None):
    day_rows = df[df["Data"] == selected_date.isoformat()]
    if user_name: day_rows = day_rows[day_rows["Dipendente"] == user_name]
    return day_rows

def get_phase_options(user_info=None):
    area = (user_info.get("area", "") if user_info else "") or ""
    position = (user_info.get("position", "") if user_info else "") or ""
    return get_fasi_area(area=area, posizione=position)

def compute_hours_by_commessa(df, start_date, end_date, employee_name=None):
    df = normalize_datetime(df)
    if df.empty: return pd.DataFrame(columns=["Dipendente", "Commessa", "Ore_lavorate"])
    df = df[df["Data"].apply(lambda d: start_date <= d <= end_date)]
    if employee_name: df = df[df["Dipendente"] == employee_name]
    indice_pause = IndicePauseFasi(df)  # le righe di pausa sono ancora nel df
    rows = []
    for (user, date, commessa), group in df.groupby(["Dipendente", "Data", "Commessa"]):
        if not commessa: continue
        group = group.sort_values("Timestamp")
        ingresso_queue = []
        for _, row in group.iterrows():
            if row["Azione"] == "Inizio fase": ingresso_queue.append(row["Timestamp"])
            elif row["Azione"] == "Fine fase" and ingresso_queue:
                start = ingresso_queue.pop(0)
                if pd.notna(start) and pd.notna(row["Timestamp"]) and row["Timestamp"] > start:
                    duration = indice_pause.ore_nette(user, start, row["Timestamp"])
                    rows.append({"Dipendente": user, "Commessa": commessa, "Ore_lavorate": duration})
    if not rows: return pd.DataFrame(columns=["Dipendente", "Commessa", "Ore_lavorate"])
    return pd.DataFrame(rows).groupby(["Dipendente", "Commessa"], as_index=False).agg({"Ore_lavorate": "sum"}).assign(Ore_lavorate=lambda d: d["Ore_lavorate"].round(2))

def compute_commessa_gantt_segments(df, start_date, end_date, employee_name):
    """Segmenti (Commessa, Fase, giorno, inizio, fine) dalle sessioni Inizio fase ->
    Fine fase di un dipendente nel periodo indicato: a differenza del Gantt presenze
    (colorato/raggruppato per Luogo di lavoro), qui il colore è la Commessa, per
    rispondere visivamente a 'quando ho lavorato su quale commessa'. Usato nella
    pagina 'Riepilogo personale' insieme a compute_hours_by_commessa (che dà invece il
    totale ore per commessa, senza la dimensione temporale)."""
    colonne = ["Dipendente", "Commessa", "Fase", "Data", "start", "end", "Ore"]
    if df is None or df.empty or not employee_name:
        return pd.DataFrame(columns=colonne)
    dfn = normalize_datetime(df)
    dfn = dfn[(dfn["Dipendente"] == employee_name) & (dfn["Data"] >= start_date) & (dfn["Data"] <= end_date)]
    indice_pause = IndicePauseFasi(dfn)  # prima di restringere alle sole righe fase
    dfn = dfn[(dfn["Dipendente"] == employee_name) & (dfn["Data"] >= start_date) & (dfn["Data"] <= end_date)
              & (dfn["Azione"].isin(["Inizio fase", "Fine fase"])) & (dfn["Commessa"].astype(str) != "")]
    if dfn.empty:
        return pd.DataFrame(columns=colonne)
    righe = []
    for (commessa, data_lavoro), gruppo in dfn.groupby(["Commessa", "Data"]):
        gruppo = gruppo.sort_values("Timestamp")
        coda_inizio = []
        for _, riga in gruppo.iterrows():
            if riga["Azione"] == "Inizio fase":
                coda_inizio.append((riga["Timestamp"], riga["Fase"]))
            elif riga["Azione"] == "Fine fase" and coda_inizio:
                inizio_ts, fase = coda_inizio.pop(0)
                if pd.notna(inizio_ts) and pd.notna(riga["Timestamp"]) and riga["Timestamp"] > inizio_ts:
                    righe.append({"Dipendente": employee_name, "Commessa": commessa, "Fase": fase,
                                  "Data": data_lavoro, "start": inizio_ts, "end": riga["Timestamp"],
                                  "Ore": round(indice_pause.ore_nette(employee_name, inizio_ts, riga["Timestamp"]), 4)})
    if not righe:
        return pd.DataFrame(columns=colonne)
    return pd.DataFrame(righe, columns=colonne).sort_values(["Data", "start"]).reset_index(drop=True)

def compute_ore_fasi_per_commessa(df, start_date, end_date, employee_name):
    """Ore lavorate per fase, raggruppate per commessa, nel periodo indicato: usato
    dal rapporto PDF (generate_pdf_report), che mostra le fasi lavorate per commessa
    invece delle timbrature grezze di ingresso/uscita/pausa pranzo. Derivato dagli
    stessi segmenti di compute_commessa_gantt_segments (una riga per sessione Inizio
    fase -> Fine fase), sommati per (Commessa, Fase). Restituisce un DataFrame
    [Commessa, Fase, Ore] già ordinato: prima le commesse con più ore totali, e dentro
    ciascuna commessa prima le fasi con più ore."""
    colonne = ["Commessa", "Fase", "Ore"]
    segmenti = compute_commessa_gantt_segments(df, start_date, end_date, employee_name)
    if segmenti.empty:
        return pd.DataFrame(columns=colonne)
    segmenti = segmenti.copy()  # la colonna Ore dei segmenti è già netta della pausa pranzo
    per_fase = segmenti.groupby(["Commessa", "Fase"], as_index=False)["Ore"].sum()
    per_fase["Ore"] = per_fase["Ore"].round(2)
    totali_commessa = per_fase.groupby("Commessa")["Ore"].sum().sort_values(ascending=False)
    ordine_commessa = {commessa: indice for indice, commessa in enumerate(totali_commessa.index)}
    per_fase["_ordine_commessa"] = per_fase["Commessa"].map(ordine_commessa)
    per_fase = per_fase.sort_values(["_ordine_commessa", "Ore"], ascending=[True, False]).drop(columns=["_ordine_commessa"]).reset_index(drop=True)
    return per_fase[colonne]

def render_dettaglio_commesse_periodo(df, start_date, end_date, dipendente):
    """Sezione 'Dettaglio commesse (ore)' della pagina 'Riepilogo personale': indica
    esplicitamente, commessa per commessa, quante ore sono state lavorate nel periodo
    (es. 'Commessa N321: 18.00 ore'), oltre alla tabella riassuntiva già presente e a
    un Gantt giorno per giorno di quando si è lavorato su quale commessa (con la
    tabella dei suoi dati). Condivisa fra la pagina personale del responsabile e
    quella dell'utente semplice, per avere lo stesso identico riepilogo in entrambe."""
    st.markdown("**Dettaglio commesse (ore)**")
    commessa_user = compute_hours_by_commessa(df, start_date, end_date, employee_name=dipendente)
    if commessa_user.empty:
        st.info("Nessuna commessa registrata nel periodo.")
        return
    for _, riga in commessa_user.sort_values("Ore_lavorate", ascending=False).iterrows():
        st.write(f"🏭 Commessa **{riga['Commessa']}**: {riga['Ore_lavorate']:.2f} ore")
    st.dataframe(commessa_user, use_container_width=True)
    bar_comm = alt.Chart(commessa_user).mark_bar().encode(
        x=alt.X("Ore_lavorate:Q"), y=alt.Y("Commessa:N", sort='-x'),
        tooltip=[alt.Tooltip("Commessa:N"), alt.Tooltip("Ore_lavorate:Q")]
    ).properties(height=300)
    st.altair_chart(bar_comm, use_container_width=True)

    st.markdown("**Gantt: quando hai lavorato su quale commessa**")
    segmenti_commessa = compute_commessa_gantt_segments(df, start_date, end_date, dipendente)
    if segmenti_commessa.empty:
        st.info("Nessuna sessione 'Inizio fase' → 'Fine fase' registrata nel periodo.")
    else:
        gantt_commesse = alt.Chart(segmenti_commessa).mark_bar().encode(
            x="start:T", x2="end:T", y=alt.Y("Data:T", axis=alt.Axis(title="Data")),
            color=alt.Color("Commessa:N"),
            tooltip=["Commessa:N", "Fase:N", "Data:T", "start:T", "end:T"]
        ).properties(height=40 * len(segmenti_commessa["Data"].unique()) + 100)
        st.altair_chart(gantt_commesse, use_container_width=True)
        st.dataframe(segmenti_commessa, use_container_width=True)

def compute_phase_hours_by_employee(df, start_date, end_date, employee_name=None):
    """Ore totali passate con una fase/commessa attiva (Inizio fase -> Fine fase),
    per dipendente, nel periodo indicato. È il tempo "tracciato" su un'attività
    specifica, a differenza delle ore di presenza (Ingresso -> Uscita) che
    includono anche il tempo non assegnato a nessuna fase."""
    df = normalize_datetime(df)
    if df.empty: return pd.DataFrame(columns=["Dipendente", "Ore_fase"])
    df = df[df["Data"].apply(lambda d: start_date <= d <= end_date)]
    if employee_name: df = df[df["Dipendente"] == employee_name]
    if df.empty: return pd.DataFrame(columns=["Dipendente", "Ore_fase"])
    indice_pause = IndicePauseFasi(df)
    rows = []
    for (user, work_date), group in df.groupby(["Dipendente", "Data"]):
        group = group.sort_values("Timestamp")
        fase_queue = []
        for _, row in group.iterrows():
            if row["Azione"] == "Inizio fase": fase_queue.append(row["Timestamp"])
            elif row["Azione"] == "Fine fase" and fase_queue:
                start = fase_queue.pop(0)
                if pd.notna(start) and pd.notna(row["Timestamp"]) and row["Timestamp"] > start:
                    rows.append({"Dipendente": user, "Ore_fase": indice_pause.ore_nette(user, start, row["Timestamp"])})
    if not rows: return pd.DataFrame(columns=["Dipendente", "Ore_fase"])
    return pd.DataFrame(rows).groupby("Dipendente", as_index=False).agg({"Ore_fase": "sum"})

def compute_productivity_by_area(df, start_date, end_date, area_filter="Tutte le aree"):
    """Calcola, per reparto, la percentuale di ore di presenza effettivamente
    tracciate su una fase/commessa: Produttivita_% = Ore_fase / Ore_presenza * 100.
    Non è un giudizio assoluto (dipende da quanto rigorosamente si usano Inizio/Fine
    fase), ma è un indicatore confrontabile tra reparti con i dati già raccolti oggi."""
    presence = compute_daily_work(df)
    if not presence.empty:
        presence = presence[(presence["Data"] >= start_date) & (presence["Data"] <= end_date)]
    presence_tot = presence.groupby("Dipendente", as_index=False).agg({"Ore_lavorate": "sum"}) if not presence.empty else pd.DataFrame(columns=["Dipendente", "Ore_lavorate"])

    phase_tot = compute_phase_hours_by_employee(df, start_date, end_date)

    merged = presence_tot.merge(phase_tot, on="Dipendente", how="left")
    if merged.empty:
        return pd.DataFrame(columns=["Area", "Ore_presenza", "Ore_fase", "Produttivita_%"])
    merged["Ore_fase"] = merged["Ore_fase"].fillna(0.0)
    merged["Area"] = merged["Dipendente"].map(get_users_area_map()).fillna("Unknown")

    if area_filter and area_filter != "Tutte le aree":
        merged = merged[merged["Area"] == area_filter]
    if merged.empty:
        return pd.DataFrame(columns=["Area", "Ore_presenza", "Ore_fase", "Produttivita_%"])

    agg = merged.groupby("Area", as_index=False).agg({"Ore_lavorate": "sum", "Ore_fase": "sum"})
    agg = agg.rename(columns={"Ore_lavorate": "Ore_presenza"})
    agg["Ore_presenza"] = agg["Ore_presenza"].round(2)
    agg["Ore_fase"] = agg["Ore_fase"].round(2)
    agg["Produttivita_%"] = agg.apply(lambda r: round(r["Ore_fase"] / r["Ore_presenza"] * 100, 1) if r["Ore_presenza"] > 0 else 0.0, axis=1)
    return agg.sort_values("Produttivita_%", ascending=False).reset_index(drop=True)

def get_area_productivity_ranking(productivity_df, area_name):
    """Restituisce la posizione in classifica di un'area per produttività, insieme
    al proprio valore e alla media aziendale — senza esporre i valori delle altre
    aree singolarmente (utile per una vista "anonima" ad uso dei responsabili)."""
    if productivity_df.empty or area_name not in productivity_df["Area"].values:
        return None
    ordered = productivity_df.sort_values("Produttivita_%", ascending=False).reset_index(drop=True)
    position = int(ordered.index[ordered["Area"] == area_name][0]) + 1
    own_pct = float(ordered.loc[ordered["Area"] == area_name, "Produttivita_%"].iloc[0])
    company_avg = float(ordered["Produttivita_%"].mean())
    return {"position": position, "total_areas": len(ordered), "own_pct": own_pct, "company_avg_pct": round(company_avg, 1)}

def compute_fasi_commessa_ore_effettive(df, start_date, end_date, area_filter=None):
    """Ore effettive lavorate (Inizio fase -> Fine fase) per ogni combinazione
    Commessa/Fase/Area, nel periodo indicato. Somma le ore di tutti i dipendenti
    che hanno lavorato quella fase di quella commessa."""
    dfn = normalize_datetime(df)
    if dfn.empty: return pd.DataFrame(columns=["Commessa", "Fase", "Area", "Ore_effettive"])
    dfn = dfn[dfn["Data"].apply(lambda d: start_date <= d <= end_date)]
    if dfn.empty: return pd.DataFrame(columns=["Commessa", "Fase", "Area", "Ore_effettive"])
    dfn = dfn.copy()
    dfn["Area"] = dfn["Dipendente"].map(get_users_area_map()).fillna("Unknown")
    if area_filter and area_filter != "Tutte le aree":
        dfn = dfn[dfn["Area"] == area_filter]
    if dfn.empty: return pd.DataFrame(columns=["Commessa", "Fase", "Area", "Ore_effettive"])

    indice_pause = IndicePauseFasi(dfn)
    rows = []
    for (_dip, _date, commessa, fase, area), group in dfn.groupby(["Dipendente", "Data", "Commessa", "Fase", "Area"]):
        if not commessa or not fase: continue
        group = group.sort_values("Timestamp")
        queue = []
        for _, row in group.iterrows():
            if row["Azione"] == "Inizio fase": queue.append(row["Timestamp"])
            elif row["Azione"] == "Fine fase" and queue:
                start = queue.pop(0)
                if pd.notna(start) and pd.notna(row["Timestamp"]) and row["Timestamp"] > start:
                    rows.append({"Commessa": commessa, "Fase": fase, "Area": area, "Ore_effettive": indice_pause.ore_nette(_dip, start, row["Timestamp"])})
    if not rows: return pd.DataFrame(columns=["Commessa", "Fase", "Area", "Ore_effettive"])
    return pd.DataFrame(rows).groupby(["Commessa", "Fase", "Area"], as_index=False).agg({"Ore_effettive": "sum"})

def compute_produttivita_commesse(df, start_date, end_date, area_filter=None, commessa_filter=None):
    """Confronta, per ogni Commessa/Fase/Area configurata, le ore stimate (impostate
    da admin/responsabile) con le ore effettivamente lavorate nel periodo.
    Produttivita_% = ore_stimate / ore_effettive * 100: sopra 100% significa che si
    è finito prima del previsto (bene), sotto 100% che si è sforato (male).
    Le fasi non ancora lavorate nel periodo hanno Produttivita_% = None (non ancora avviate)."""
    with db_connect() as conn:
        stime = pd.read_sql("SELECT commessa AS Commessa, fase AS Fase, area AS Area, ore_stimate AS Ore_stimate FROM fasi_commessa", conn)
    if stime.empty:
        return pd.DataFrame(columns=["Commessa", "Fase", "Area", "Ore_stimate", "Ore_effettive", "Produttivita_%"])

    if area_filter and area_filter != "Tutte le aree":
        stime = stime[stime["Area"] == area_filter]
    if commessa_filter and commessa_filter != "Tutte le commesse":
        stime = stime[stime["Commessa"] == commessa_filter]
    if stime.empty:
        return pd.DataFrame(columns=["Commessa", "Fase", "Area", "Ore_stimate", "Ore_effettive", "Produttivita_%"])

    effettive = compute_fasi_commessa_ore_effettive(df, start_date, end_date, area_filter=area_filter)
    merged = stime.merge(effettive, on=["Commessa", "Fase", "Area"], how="left")
    merged["Ore_effettive"] = merged["Ore_effettive"].fillna(0.0).round(2)
    merged["Ore_stimate"] = merged["Ore_stimate"].round(2)
    merged["Produttivita_%"] = merged.apply(
        lambda r: round(r["Ore_stimate"] / r["Ore_effettive"] * 100, 1) if r["Ore_effettive"] > 0 else None, axis=1
    )
    return merged.sort_values(["Commessa", "Area", "Fase"]).reset_index(drop=True)

def compute_produttivita_per_area(produttivita_df):
    """Aggrega la produttività per area a partire dal dettaglio per fase, pesando
    sulle ore (rapporto tra somma ore stimate e somma ore effettive) invece di fare
    una semplice media delle percentuali, così le fasi più grandi pesano di più."""
    if produttivita_df.empty:
        return pd.DataFrame(columns=["Area", "Ore_stimate", "Ore_effettive", "Produttivita_%"])
    valide = produttivita_df[produttivita_df["Ore_effettive"] > 0]
    if valide.empty:
        return pd.DataFrame(columns=["Area", "Ore_stimate", "Ore_effettive", "Produttivita_%"])
    agg = valide.groupby("Area", as_index=False).agg({"Ore_stimate": "sum", "Ore_effettive": "sum"})
    agg["Ore_stimate"] = agg["Ore_stimate"].round(2)
    agg["Ore_effettive"] = agg["Ore_effettive"].round(2)
    agg["Produttivita_%"] = agg.apply(lambda r: round(r["Ore_stimate"] / r["Ore_effettive"] * 100, 1) if r["Ore_effettive"] > 0 else None, axis=1)
    return agg.sort_values("Produttivita_%", ascending=False).reset_index(drop=True)

def get_user_color(username):
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("SELECT colore FROM utenti WHERE nome=?", (username,))
        row = c.fetchone()
        return row[0] if row else '#4fa8ff'

def get_users_colors_map():
    """Mappa {nome_dipendente: colore}, per colorare in blocco le righe di un report
    che mostra più dipendenti insieme (una sola query invece di una per riga)."""
    with db_connect() as conn:
        c = conn.cursor()
        c.execute("SELECT nome, colore FROM utenti")
        return {row[0]: (row[1] or '#4fa8ff') for row in c.fetchall()}

def _testo_leggibile_su(colore_hex):
    """'black' o 'white': qualunque sia più leggibile sopra uno sfondo colore_hex,
    in base alla luminanza percepita del colore."""
    try:
        colore_hex = (colore_hex or "").lstrip("#")
        r, g, b = int(colore_hex[0:2], 16), int(colore_hex[2:4], 16), int(colore_hex[4:6], 16)
        luminanza = (0.299 * r + 0.587 * g + 0.114 * b) / 255
        return "black" if luminanza > 0.55 else "white"
    except (ValueError, IndexError):
        return "black"

def evidenzia_dipendenti_per_colore(df):
    """Restituisce uno Styler che colora lo sfondo di ogni riga con il colore
    assegnato al dipendente di quella riga (colonna 'Dipendente'): utile per
    individuare a colpo d'occhio le righe di ciascuno in un report che ne mostra
    più di uno insieme. Se il DataFrame non ha una colonna 'Dipendente', o è
    vuoto, viene restituito invariato."""
    if df is None or df.empty or "Dipendente" not in df.columns:
        return df
    colori = get_users_colors_map()

    def _stile_riga(row):
        colore = colori.get(row["Dipendente"])
        if not colore:
            return [''] * len(row)
        return [f'background-color: {colore}; color: {_testo_leggibile_su(colore)}'] * len(row)

    return df.style.apply(_stile_riga, axis=1)

# Colori delle righe nelle tabelle di richieste ferie/permessi, in base a stato e tipo:
# Approvato = verde, Rifiutato = grigio, In attesa - Ferie = rosso, In attesa - Permesso = giallo.
COLORI_RICHIESTE = {
    "Approvato": ("#d4edda", "#155724"),
    "Rifiutato": ("#e2e3e5", "#383d41"),
    ("In attesa", "Ferie"): ("#f8d7da", "#721c24"),
    ("In attesa", "Permesso"): ("#fff3cd", "#856404"),
}
LEGENDA_COLORI_RICHIESTE = "🟩 Approvata &nbsp;·&nbsp; 🟥 Ferie in attesa &nbsp;·&nbsp; 🟨 Permesso in attesa &nbsp;·&nbsp; ⬜ Rifiutata"

def evidenzia_richieste_per_stato(df):
    """Restituisce uno Styler che colora ogni riga di una tabella di richieste
    ferie/permessi in base a stato e tipo (vedi COLORI_RICHIESTE), per riconoscerle
    a colpo d'occhio: verde = approvata, grigio = rifiutata, rosso = ferie ancora in
    attesa, giallo = permesso ancora in attesa. Se il DataFrame non ha le colonne
    'Stato'/'Tipo', o è vuoto, viene restituito invariato."""
    if df is None or df.empty or "Stato" not in df.columns or "Tipo" not in df.columns:
        return df

    def _stile_riga(row):
        stato = row.get("Stato")
        tipo = row.get("Tipo")
        if stato in ("Approvato", "Rifiutato"):
            colori = COLORI_RICHIESTE[stato]
        elif (stato, tipo) in COLORI_RICHIESTE:
            colori = COLORI_RICHIESTE[(stato, tipo)]
        else:
            return [''] * len(row)
        sfondo, testo = colori
        return [f'background-color: {sfondo}; color: {testo}'] * len(row)

    return df.style.apply(_stile_riga, axis=1)

def evidenzia_stato_e_priorita_commesse(df):
    """Restituisce uno Styler che colora le celle delle colonne 'Stato' e
    'Priorità' di una tabella di commesse (vedi COLORI_STATO_COMMESSA/
    COLORI_PRIORITA_COMMESSA), per distinguerle a colpo d'occhio invece che solo
    per testo, come chiesto da Marco. Colora solo le colonne effettivamente
    presenti nel DataFrame; se non ce n'è nessuna, o il DataFrame è vuoto, viene
    restituito invariato."""
    if df is None or df.empty:
        return df

    def _colora_con_mappa(mappa_colori):
        def _colora_colonna(colonna):
            return [f'background-color: {mappa_colori[v]}22; color: {mappa_colori[v]}; font-weight: 600' if v in mappa_colori else '' for v in colonna]
        return _colora_colonna

    styler = df.style
    if "Stato" in df.columns:
        styler = styler.apply(_colora_con_mappa(COLORI_STATO_COMMESSA), subset=["Stato"])
    if "Priorità" in df.columns:
        styler = styler.apply(_colora_con_mappa(COLORI_PRIORITA_COMMESSA), subset=["Priorità"])
    return styler

def render_report_mensile(nome_dipendente, df, key_prefix, mese=None, anno=None):
    """Report/cartellino mensile personale: giorno per giorno orari, fasi lavorate e
    luogo di lavoro, ore ordinarie/straordinarie, più il saldo di ferie e permessi
    maturato fino al mese selezionato in base al livello CCNL dell'utente."""
    oggi = datetime.date.today()
    if mese is not None and anno is not None:
        # Mese/anno già scelti dalla pagina chiamante (es. Cartellini dipendenti
        # delle Risorse Umane): niente titolo e niente selettori duplicati.
        mese_sel, anno_sel = int(mese), int(anno)
    else:
        st.subheader("🗓️ Report mensile")
        col_mese, col_anno = st.columns(2)
        with col_mese:
            mese_sel = st.selectbox("Mese", options=list(range(1, 13)),
                                     format_func=lambda m: calendar.month_name[m].capitalize(),
                                     index=oggi.month - 1, key=f"{key_prefix}_report_mese")
        with col_anno:
            anno_sel = st.number_input("Anno", min_value=2020, max_value=oggi.year + 1, value=oggi.year, key=f"{key_prefix}_report_anno")

    richieste_dipendente = carica_richieste()

    st.markdown(f"### Cartellino di {calendar.month_name[mese_sel].capitalize()} {anno_sel}")
    cartellino = compute_cartellino_mensile(df, nome_dipendente, anno_sel, mese_sel, df_requests=richieste_dipendente)
    st.dataframe(cartellino, use_container_width=True)
    if cartellino["Inizio Pausa"].astype(str).str.contains("(auto)", regex=False).any():
        st.caption("(auto) = pausa pranzo non timbrata: dedotta in automatico secondo l'orario di pausa abituale impostato in Area Personale.")

    totali = compute_totali_cartellino(cartellino, df, nome_dipendente, anno_sel, mese_sel)
    st.markdown("**Totale del mese**")
    col_t1, col_t2, col_t3, col_t4 = st.columns(4)
    col_t1.metric("Giorni lavorati", totali["giorni_lavorati"])
    col_t2.metric("Ore ordinarie", f"{totali['ore_ordinarie']:.2f}h")
    col_t3.metric("Ore straordinarie", f"{totali['ore_straordinarie']:.2f}h")
    col_t4.metric("Ore su commesse", f"{totali['ore_su_commesse']:.2f}h")
    col_a1, col_a2, col_a3, col_a4 = st.columns(4)
    col_a1.metric("Straordinari arrotondati (mezz'ora)", f"{totali['ore_straordinarie_arrotondate']:.2f}h")
    col_a2.metric("Ore di viaggio", f"{totali['ore_viaggio']:.2f}h")
    col_a3.metric("Ore totali arrotondate", f"{totali['ore_totali_arrotondate']:.2f}h")
    col_a4.metric("Ore Per Portale", totali["ore_per_portale"])
    st.caption("Ore Per Portale = ore totali (ordinarie + straordinarie arrotondate + ore di viaggio, alla mezz'ora) nel formato ore,minuti richiesto dal portale paghe: 8,30 = 8 ore e 30 minuti (non 8,5). "
               "Le ore di viaggio sono quelle effettive delle trasferte con l'opzione \"aggiungi al cartellino\", attribuite al primo giorno della trasferta.")

    st.markdown("---")
    st.markdown("**Saldo ferie e permessi (maturati fino a questo mese)**")
    saldo = compute_saldo_ferie_permessi_mensile(richieste_dipendente, nome_dipendente, anno_sel, mese_sel)
    st.caption(f"Livello CCNL: {saldo['livello']} — {saldo['ferie_giorni_anno']:g} giorni ferie e {saldo['permesso_ore_anno']:g} ore permesso/ROL all'anno. "
               f"La maturazione è proporzionale ai mesi trascorsi dell'anno ({mese_sel}/12).")
    col_f1, col_f2, col_f3 = st.columns(3)
    col_f1.metric("Ferie maturate", f"{saldo['ferie_maturate']:.1f}gg")
    col_f2.metric("Ferie usate", f"{saldo['ferie_usate']}gg")
    col_f3.metric("Ferie residue", f"{saldo['ferie_residue']:.1f}gg")
    col_p1, col_p2, col_p3 = st.columns(3)
    col_p1.metric("Permesso maturato", f"{saldo['permesso_maturate']:.1f}h")
    col_p2.metric("Permesso usato", f"{saldo['permesso_usate']:.1f}h")
    col_p3.metric("Permesso residuo", f"{saldo['permesso_residue']:.1f}h")

    st.markdown("---")
    col_dl1, col_dl2 = st.columns(2)
    with col_dl1:
        csv_cartellino = cartellino.to_csv(index=False).encode("utf-8")
        st.download_button("📥 Scarica cartellino in CSV", data=csv_cartellino,
                            file_name=f"cartellino_{nome_dipendente}_{anno_sel}_{mese_sel:02d}.csv",
                            mime="text/csv", key=f"{key_prefix}_download_cartellino_csv")
    with col_dl2:
        if PDF_AVAILABLE:
            pdf_cartellino = generate_pdf_cartellino_mensile(nome_dipendente, anno_sel, mese_sel, cartellino, totali, saldo)
            if pdf_cartellino:
                st.download_button("📄 Scarica cartellino in PDF", data=pdf_cartellino.getvalue(),
                                    file_name=f"cartellino_{nome_dipendente}_{anno_sel}_{mese_sel:02d}.pdf",
                                    mime="application/pdf", key=f"{key_prefix}_download_cartellino_pdf")
        else:
            st.warning("⚠️ PDF non disponibile. Installa ReportLab: pip install reportlab")

def _giorni_con_timbrature_anomale(df, nome_dipendente, anno, mese):
    """Giorni del mese (esclusa la data di oggi, in cui il turno può essere ancora
    in corso) in cui il numero di Ingressi e di Uscite non coincide: tipicamente
    un'uscita dimenticata, che nel cartellino lascia quella giornata con 0 ore.
    Servono a chi prepara i dati per le buste paga per sapere cosa verificare
    (o far rettificare) prima di mandare i cartellini allo studio."""
    dfn = normalize_datetime(df) if df is not None else pd.DataFrame()
    if dfn.empty:
        return []
    dfn = dfn[(dfn["Dipendente"] == nome_dipendente) & dfn["Azione"].isin(["Ingresso", "Uscita"])]
    oggi = datetime.date.today()
    giorni = []
    for data, gruppo in dfn.groupby("Data"):
        if pd.isna(data) or data.year != anno or data.month != mese or data == oggi:
            continue
        if (gruppo["Azione"] == "Ingresso").sum() != (gruppo["Azione"] == "Uscita").sum():
            giorni.append(data)
    return sorted(giorni)

def compute_riepilogo_hr_mensile(df, anno, mese, dipendenti, df_requests=None, df_rettifiche=None):
    """Riepilogo del mese di ogni dipendente indicato, una riga ciascuno, con i dati
    che servono per le buste paga: giorni lavorati, ore ordinarie e straordinarie
    (le stesse del cartellino mensile; 'Ore Arrotondate' = straordinari arrotondati alla
    mezz'ora, 'Ore Per Portale' = ore totali arrotondate nel formato ore,minuti del
    portale paghe), giorni di ferie e ore di permesso approvati
    nel mese (le ferie contano i giorni di calendario, come nel resto dell'app).
    Più due colonne di controllo: 'Giorni da verificare' (giorni con ingressi e
    uscite non corrispondenti, vedi _giorni_con_timbrature_anomale) e 'In sospeso'
    (rettifiche e richieste ferie/permessi del mese ancora 'In attesa': finché
    non sono approvate/rifiutate il cartellino potrebbe cambiare)."""
    colonne = ["Dipendente", "Area", "Giorni lavorati", "Ore ordinarie", "Ore straordinarie", "Ore viaggio",
               "Ore Arrotondate", "Ore Per Portale", "Giorni ferie", "Ore permesso", "Giorni da verificare", "In sospeso"]
    mappa_area = get_users_area_map()
    inizio_mese = datetime.date(anno, mese, 1)
    fine_mese = datetime.date(anno, mese, calendar.monthrange(anno, mese)[1])

    richieste = df_requests.copy() if df_requests is not None else pd.DataFrame()
    richieste_ok = (not richieste.empty and all(c in richieste.columns for c in
                    ["Dipendente", "Stato", "Tipo", "Data_inizio", "Data_fine", "Ore_permesso"]))
    if richieste_ok:
        richieste["Data_inizio"] = pd.to_datetime(richieste["Data_inizio"], errors="coerce").dt.date
        richieste["Data_fine"] = pd.to_datetime(richieste["Data_fine"], errors="coerce").dt.date
    rettifiche = df_rettifiche.copy() if df_rettifiche is not None else pd.DataFrame()
    rettifiche_ok = (not rettifiche.empty and all(c in rettifiche.columns for c in
                     ["Dipendente", "Stato", "Data_prevista"]))
    if rettifiche_ok:
        rettifiche["Data_prevista"] = pd.to_datetime(rettifiche["Data_prevista"], errors="coerce").dt.date

    righe = []
    for nome in dipendenti:
        cartellino = compute_cartellino_mensile(df, nome, anno, mese, df_requests=df_requests)
        totali = compute_totali_cartellino(cartellino, df, nome, anno, mese)
        giorni_ferie, ore_permesso, in_sospeso = 0, 0.0, 0
        if richieste_ok:
            mie = richieste[(richieste["Dipendente"] == nome) & richieste["Data_inizio"].notna() & richieste["Data_fine"].notna()]
            sovrapposte = mie[(mie["Data_inizio"] <= fine_mese) & (mie["Data_fine"] >= inizio_mese)]
            for _, r in sovrapposte.iterrows():
                if r["Stato"] == "In attesa":
                    in_sospeso += 1
                elif r["Stato"] == "Approvato" and r["Tipo"] == "Ferie":
                    giorni_ferie += calculate_ferie_days(max(r["Data_inizio"], inizio_mese), min(r["Data_fine"], fine_mese))
                elif r["Stato"] == "Approvato" and r["Tipo"] == "Permesso" and inizio_mese <= r["Data_inizio"] <= fine_mese:
                    try:
                        ore_permesso += float(r["Ore_permesso"]) if r["Ore_permesso"] else 0.0
                    except (TypeError, ValueError):
                        pass
        if rettifiche_ok:
            mie_r = rettifiche[(rettifiche["Dipendente"] == nome) & (rettifiche["Stato"] == "In attesa")
                               & rettifiche["Data_prevista"].notna()]
            in_sospeso += int(((mie_r["Data_prevista"] >= inizio_mese) & (mie_r["Data_prevista"] <= fine_mese)).sum())
        righe.append({
            "Dipendente": nome, "Area": mappa_area.get(nome, ""),
            "Giorni lavorati": totali["giorni_lavorati"],
            "Ore ordinarie": totali["ore_ordinarie"], "Ore straordinarie": totali["ore_straordinarie"],
            "Ore viaggio": totali["ore_viaggio"],
            "Ore Arrotondate": totali["ore_straordinarie_arrotondate"], "Ore Per Portale": totali["ore_per_portale"],
            "Giorni ferie": giorni_ferie, "Ore permesso": round(ore_permesso, 2),
            "Giorni da verificare": len(_giorni_con_timbrature_anomale(df, nome, anno, mese)),
            "In sospeso": in_sospeso,
        })
    if not righe:
        return pd.DataFrame(columns=colonne)
    return pd.DataFrame(righe)[colonne]

def build_zip_cartellini(df, anno, mese, dipendenti, df_requests=None):
    """ZIP con il cartellino mensile in PDF di ciascun dipendente indicato
    (cartellino_<Nome>_<anno>_<mese>.pdf), da inviare in un colpo solo allo studio
    esterno delle buste paga. Restituisce (bytes_zip, nomi_falliti): se la
    generazione del PDF di un dipendente fallisce, gli altri vengono comunque
    inclusi e il suo nome finisce nell'elenco dei falliti."""
    import zipfile
    buffer = BytesIO()
    falliti = []
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archivio:
        for nome in dipendenti:
            cartellino = compute_cartellino_mensile(df, nome, anno, mese, df_requests=df_requests)
            totali = compute_totali_cartellino(cartellino, df, nome, anno, mese)
            saldo = compute_saldo_ferie_permessi_mensile(df_requests, nome, anno, mese)
            pdf = generate_pdf_cartellino_mensile(nome, anno, mese, cartellino, totali, saldo)
            if not pdf:
                falliti.append(nome)
                continue
            nome_file = re.sub(r"[^\w\-]+", "_", nome.strip()).strip("_") or "dipendente"
            archivio.writestr(f"cartellino_{nome_file}_{anno}_{mese:02d}.pdf", pdf.getvalue())
    return buffer.getvalue(), falliti

def render_risorse_umane(df, key_prefix):
    """Pagina 'Cartellini dipendenti' dell'area Amministrazione (e dell'admin): i
    cartellini mensili di TUTTI i dipendenti, per preparare i dati da mandare allo
    studio esterno che redige le buste paga. Dall'alto: riepilogo del mese con una
    riga per dipendente (ore ordinarie/straordinarie, ferie, permessi, più i
    controlli da fare prima dell'invio: giorni con timbrature incomplete e
    rettifiche/richieste ancora in sospeso), CSV del riepilogo, cartellino
    dettagliato di un singolo dipendente (lo stesso del 'Report mensile', con
    download PDF/CSV) e ZIP con tutti i cartellini in PDF."""
    st.subheader("👥 Cartellini dipendenti")
    st.caption("Cartellini mensili di tutti i dipendenti, da inviare allo studio esterno per le buste paga. Prima di inviarli controlla le colonne 'Giorni da verificare' e 'In sospeso'.")
    oggi = datetime.date.today()
    col_mese, col_anno, col_area = st.columns(3)
    with col_mese:
        mese_sel = st.selectbox("Mese", options=list(range(1, 13)), format_func=lambda m: calendar.month_name[m].capitalize(),
                                 index=oggi.month - 1, key=f"{key_prefix}_hr_mese")
    with col_anno:
        anno_sel = st.number_input("Anno", min_value=2020, max_value=oggi.year + 1, value=oggi.year, key=f"{key_prefix}_hr_anno")
    with col_area:
        area_sel = st.selectbox("Area", options=get_area_names(), key=f"{key_prefix}_hr_area")
    mese_sel = int(mese_sel or oggi.month)
    anno_sel = int(anno_sel or oggi.year)
    dipendenti = get_users_in_area(area_sel or "Tutte le aree")
    if not dipendenti:
        st.info("Nessun dipendente trovato per l'area selezionata.")
        return

    richieste = carica_richieste()
    rettifiche = carica_rettifiche()
    riepilogo = compute_riepilogo_hr_mensile(df, anno_sel, mese_sel, dipendenti, richieste, rettifiche)
    st.markdown(f"### Riepilogo di {calendar.month_name[mese_sel].capitalize()} {anno_sel}")
    da_controllare = riepilogo[(riepilogo["Giorni da verificare"] > 0) | (riepilogo["In sospeso"] > 0)]
    if not da_controllare.empty:
        st.warning(f"⚠️ {len(da_controllare)} dipendenti hanno giorni da verificare o richieste in sospeso: "
                   + ", ".join(da_controllare["Dipendente"].tolist()))
    st.dataframe(riepilogo, use_container_width=True)
    st.download_button("📥 Scarica riepilogo (CSV)", data=riepilogo.to_csv(index=False, sep=";").encode("utf-8-sig"),
                        file_name=f"riepilogo_presenze_{anno_sel}_{mese_sel:02d}.csv", mime="text/csv",
                        key=f"{key_prefix}_hr_download_riepilogo")

    st.markdown("---")
    st.markdown("### 📦 Tutti i cartellini in PDF")
    if not PDF_AVAILABLE:
        st.warning("⚠️ PDF non disponibile. Installa ReportLab: pip install reportlab")
    else:
        chiave_zip = f"{key_prefix}_hr_zip_{anno_sel}_{mese_sel}_{area_sel}"
        if st.button("📦 Prepara ZIP con tutti i cartellini", key=f"{key_prefix}_hr_prepara_zip"):
            dati_zip, falliti = build_zip_cartellini(df, anno_sel, mese_sel, dipendenti, richieste)
            st.session_state[chiave_zip] = (dati_zip, falliti)
        if chiave_zip in st.session_state:
            dati_zip, falliti = st.session_state[chiave_zip]
            if falliti:
                st.error("Cartellino non generato per: " + ", ".join(falliti))
            st.download_button("⬇️ Scarica ZIP dei cartellini", data=dati_zip,
                                file_name=f"cartellini_{anno_sel}_{mese_sel:02d}.zip", mime="application/zip",
                                key=f"{key_prefix}_hr_download_zip")

    st.markdown("---")
    st.markdown("### 🔎 Cartellino di un singolo dipendente")
    dipendente_sel = st.selectbox("Dipendente", options=dipendenti, key=f"{key_prefix}_hr_dipendente")
    if dipendente_sel:
        render_report_mensile(dipendente_sel, df, key_prefix=f"{key_prefix}_hr_dip", mese=mese_sel, anno=anno_sel)

def render_area_personale(username, key_prefix):
    """Area Personale del dipendente: livello CCNL e data di assunzione (impostati
    dall'amministratore, mostrati come riferimento) più i dati anagrafici che il
    dipendente può inserire o modificare da solo (codice fiscale, data di nascita,
    distanza casa-lavoro, orario di fine giornata, pausa pranzo abituale)."""
    st.subheader("🪪 Area Personale")
    dati = get_dati_personali_utente(username)

    st.markdown("**Inquadramento** _(impostato dall'amministratore)_")
    col_inq1, col_inq0, col_inq2 = st.columns(3)
    col_inq1.metric("Livello CCNL", dati["livello"] or "(non impostato)")
    col_inq0.metric("Categoria", dati["categoria"])
    col_inq2.metric("Data di assunzione", dati["data_assunzione"].strftime("%d/%m/%Y") if dati["data_assunzione"] else "(non impostata)")

    st.markdown("---")
    st.markdown("**I tuoi dati personali**")
    st.caption("La distanza casa-lavoro viene usata per stimare in modo più preciso la CO2 risparmiata nei giorni di smart working (tragitto casa-lavoro non percorso), nella sezione Sostenibilità.")
    with st.form(f"{key_prefix}_area_personale_form"):
        codice_fiscale_input = st.text_input("Codice Fiscale", value=dati["codice_fiscale"], max_chars=16, key=f"{key_prefix}_ap_cf")
        data_nascita_input = st.date_input("Data di Nascita", value=dati["data_nascita"] or datetime.date(1990, 1, 1),
                                            min_value=datetime.date(1930, 1, 1), max_value=datetime.date.today(), key=f"{key_prefix}_ap_dob")
        distanza_km_input = st.number_input("Distanza casa-lavoro (km, sola andata)", min_value=0.0, step=0.5,
                                             value=dati["distanza_km"], key=f"{key_prefix}_ap_dist")
        st.caption("L'orario di fine giornata è il tuo turno tipo (a che ora finisci di solito): se un giorno ti dimentichi di timbrare l'Uscita (o di chiudere una fase), il conteggio delle ore su quel giorno si ferma automaticamente a quest'orario invece di restare bloccato o di calcolare ore sbagliate fino alla timbratura successiva.")
        orario_fine_giornata_input = st.time_input("Orario di fine giornata (turno tipo)",
                                                     value=dati["orario_fine_giornata"], key=f"{key_prefix}_ap_orario_fine")
        pausa_inizio_input = pausa_fine_input = _NON_MODIFICARE
        if dati["ha_pausa_pranzo"]:
            st.caption("La pausa pranzo abituale serve quando un giorno non timbri la pausa: in quel caso, dalle ore lavorate viene tolta in automatico la parte di questa fascia che cade nel tuo orario di lavoro. Se timbri la pausa, vale quella timbrata.")
            col_pp1, col_pp2 = st.columns(2)
            with col_pp1:
                pausa_inizio_input = st.time_input("Pausa pranzo abituale: dalle", value=dati["pausa_pranzo_inizio"], key=f"{key_prefix}_ap_pausa_inizio")
            with col_pp2:
                pausa_fine_input = st.time_input("Pausa pranzo abituale: alle", value=dati["pausa_pranzo_fine"], key=f"{key_prefix}_ap_pausa_fine")
        if st.form_submit_button("💾 Salva dati personali"):
            ok, errore = aggiorna_dati_personali_utente(username, codice_fiscale_input, data_nascita_input,
                                                          distanza_km_input, orario_fine_giornata_input,
                                                          pausa_inizio_input, pausa_fine_input)
            if ok:
                notifica_e_ricarica("Dati personali aggiornati.")
            else:
                st.error(errore)


def render_grafici_classifiche(df, key_prefix):
    """Grafici e classifiche per Area: ore lavorate, costo del personale stimato,
    classifica annuale reparti più produttivi, produttività per reparto e
    riepilogo dettagliato per singolo utente. Vista dell'amministratore, ora
    condivisa anche con i responsabili/utenti dell'area Costi."""
    st.write("### 📈 Grafici e Classifiche per Area")
    g_start = st.date_input("Inizio periodo", value=datetime.date.today().replace(day=1), key=f"{key_prefix}_g_start")
    g_end = st.date_input("Fine periodo", value=datetime.date.today(), key=f"{key_prefix}_g_end")
    st.caption("Il costo del personale qui sotto è calcolato automaticamente in base alle ore lavorate da ciascun dipendente e al costo orario del suo livello CCNL e della sua categoria, operaio o impiegato (configurabile in 'Gestione Utenti DB' → 'Livelli CCNL'). È una stima, non un dato di paga ufficiale.")

    def compute_hours_by_area(df_all, start_date, end_date, area_filter=None):
        df_hours = compute_daily_work(df_all)
        if df_hours.empty:
            return pd.DataFrame(columns=["Area", "Ore_lavorate"])
        df_hours = df_hours[(df_hours["Data"] >= start_date) & (df_hours["Data"] <= end_date)]
        if df_hours.empty:
            return pd.DataFrame(columns=["Area", "Ore_lavorate"])
        df_hours["Area"] = df_hours["Dipendente"].map(get_users_area_map()).fillna("Unknown")
        if area_filter and area_filter != "Tutte le aree":
            df_hours = df_hours[df_hours["Area"] == area_filter]
        agg = df_hours.groupby("Area", as_index=False).agg({"Ore_lavorate": "sum"})
        agg["Ore_lavorate"] = agg["Ore_lavorate"].round(2)
        return agg.sort_values("Ore_lavorate", ascending=False)

    hours_by_area = compute_hours_by_area(df, g_start, g_end)
    if hours_by_area.empty:
        st.info("Nessuna timbratura valida nel periodo selezionato.")
    else:
        st.subheader("Ore lavorate per Area")
        st.dataframe(hours_by_area, use_container_width=True)

        # Grafico a torta ore
        pie_hours = alt.Chart(hours_by_area).mark_arc().encode(
            theta=alt.Theta(field="Ore_lavorate", type="quantitative"),
            color=alt.Color(field="Area", type="nominal"),
            tooltip=[alt.Tooltip("Area:N"), alt.Tooltip("Ore_lavorate:Q")]
        ).properties(height=400)
        st.altair_chart(pie_hours, use_container_width=True)

        # Calcolo automatico dei costi per area, in base a ore lavorate x costo orario del livello CCNL
        costi_per_area = compute_costo_per_area(df, g_start, g_end)
        st.subheader("Costi del personale stimati per Area")
        if costi_per_area.empty:
            st.info("Nessun costo calcolabile nel periodo selezionato.")
        else:
            st.dataframe(costi_per_area, use_container_width=True)
            pie_costs = alt.Chart(costi_per_area).mark_arc().encode(
                theta=alt.Theta(field="Costo_totale", type="quantitative"),
                color=alt.Color(field="Area", type="nominal"),
                tooltip=[alt.Tooltip("Area:N"), alt.Tooltip("Costo_totale:Q", format=".2f")]
            ).properties(height=400)
            st.altair_chart(pie_costs, use_container_width=True)

        with st.expander("Dettaglio costo stimato per dipendente"):
            costi_dipendenti = compute_costo_dipendenti(df, g_start, g_end)
            if costi_dipendenti.empty:
                st.info("Nessun dato nel periodo selezionato.")
            else:
                st.dataframe(costi_dipendenti, use_container_width=True)

        st.markdown("---")
        st.subheader("Classifica annuale reparti più produttivi")
        sel_year = st.number_input("Seleziona anno per classifica", min_value=2000, max_value=datetime.date.today().year, value=datetime.date.today().year, key=f"{key_prefix}_sel_year")
        year_start = datetime.date(sel_year, 1, 1)
        year_end = datetime.date(sel_year, 12, 31)
        ranking = compute_hours_by_area(df, year_start, year_end)
        if ranking.empty:
            st.info("Nessun dato per l'anno selezionato.")
        else:
            st.write("Classifica ore totali per Area (anno selezionato):")
            st.dataframe(ranking, use_container_width=True)
            bar = alt.Chart(ranking).mark_bar().encode(
                x=alt.X("Ore_lavorate:Q"), y=alt.Y("Area:N", sort="-x"), tooltip=[alt.Tooltip("Area:N"), alt.Tooltip("Ore_lavorate:Q")]
            ).properties(height=400)
            st.altair_chart(bar, use_container_width=True)

        st.markdown("---")
        st.subheader("📈 Produttività per reparto")
        st.caption("Rapporto tra ore stimate e ore effettivamente lavorate sulle fasi delle commesse, nel periodo selezionato sopra. Sopra 100% = si è finito prima del previsto (bene); sotto 100% = si è sforato (male). Calcolata solo sulle fasi con ore stimate configurate (vedi 'Gestione Commesse').")
        produttivita_dettaglio_area = compute_produttivita_commesse(df, g_start, g_end)
        productivity_by_area = compute_produttivita_per_area(produttivita_dettaglio_area)
        if productivity_by_area.empty:
            st.info("Nessuna fase con ore stimate lavorata nel periodo selezionato. Configura le ore stimate in 'Gestione Commesse'.")
        else:
            top_area = productivity_by_area.iloc[0]
            st.success(f"🏆 Reparto più produttivo nel periodo: **{top_area['Area']}** ({top_area['Produttivita_%']:.1f}% — ore stimate su ore effettive)")
            st.dataframe(productivity_by_area, use_container_width=True)
            bar_prod = alt.Chart(productivity_by_area).mark_bar().encode(
                x=alt.X("Produttivita_%:Q", title="% ore stimate su ore effettive"),
                y=alt.Y("Area:N", sort="-x"),
                tooltip=[alt.Tooltip("Area:N"), alt.Tooltip("Ore_stimate:Q"), alt.Tooltip("Ore_effettive:Q"), alt.Tooltip("Produttivita_%:Q", title="Produttività %")]
            ).properties(height=40 * len(productivity_by_area) + 100)
            st.altair_chart(bar_prod, use_container_width=True)

        st.markdown("---")
        st.subheader("Riepilogo per singolo utente (visualizzazione)")
        user_list = ["Tutti"] + get_user_names()
        sel_user = st.selectbox("Seleziona utente", options=user_list, key=f"{key_prefix}_sel_user")
        u_start = st.date_input("Inizio periodo (utente)", value=g_start, key=f"{key_prefix}_u_start")
        u_end = st.date_input("Fine periodo (utente)", value=g_end, key=f"{key_prefix}_u_end")

        def build_user_gantt(df_all, start_date, end_date, user_name):
            dfn = normalize_datetime(df_all)
            if dfn.empty: return pd.DataFrame(columns=["Dipendente", "start", "end", "Data", "Luogo"])
            if user_name and user_name != "Tutti": dfn = dfn[dfn["Dipendente"] == user_name]
            dfn = dfn[(dfn["Data"] >= start_date) & (dfn["Data"] <= end_date)]
            if dfn.empty: return pd.DataFrame(columns=["Dipendente", "start", "end", "Data", "Luogo"])
            rows = []
            for (user, date), group in dfn.groupby(["Dipendente", "Data"]):
                group = group.sort_values("Timestamp")
                ingressi = group[group["Azione"] == "Ingresso"]["Timestamp"]
                uscite = group[group["Azione"] == "Uscita"]["Timestamp"]
                if ingressi.empty or uscite.empty: continue
                start = ingressi.iloc[0]; end = uscite.iloc[-1]
                if pd.isna(start) or pd.isna(end) or end <= start: continue
                luogo = ", ".join(sorted(set(group["Luogo"].astype(str).replace("nan", "-").tolist())))
                rows.append({"Dipendente": user, "start": start, "end": end, "Data": date, "Luogo": luogo})
            return pd.DataFrame(rows)

        user_gantt = build_user_gantt(df, u_start, u_end, sel_user)
        if user_gantt.empty:
            st.info("Nessun dato timbrature per l'utente nel periodo selezionato.")
        else:
            st.markdown("**Gantt temporale per utente**")
            gantt_chart_user = alt.Chart(user_gantt).mark_bar().encode(
                x="start:T", x2="end:T", y=alt.Y("Data:T", axis=alt.Axis(title="Data")),
                color=alt.Color("Luogo:N"), tooltip=["Dipendente:N", "Data:T", "start:T", "end:T", "Luogo:N"]
            ).properties(height=40 * len(user_gantt["Data"].unique()) + 100)
            st.altair_chart(gantt_chart_user, use_container_width=True)

            # Statistiche riepilogo
            df_daily = compute_daily_work(df)
            df_user_daily = df_daily[(df_daily["Data"] >= u_start) & (df_daily["Data"] <= u_end)]
            if sel_user != "Tutti":
                df_user_daily = df_user_daily[df_user_daily["Dipendente"] == sel_user]

            total_hours = round(df_user_daily["Ore_lavorate"].sum(), 2) if not df_user_daily.empty else 0.0
            days_worked = int(df_user_daily.shape[0])
            avg_hours = round(df_user_daily["Ore_lavorate"].mean(), 2) if days_worked else 0.0
            timbrature_count = 0
            phases_started = 0
            if sel_user != "Tutti":
                dfn_all = normalize_datetime(df)
                tmp = dfn_all[(dfn_all["Data"] >= u_start) & (dfn_all["Data"] <= u_end) & (dfn_all["Dipendente"] == sel_user)]
                timbrature_count = tmp.shape[0]
                phases_started = tmp[tmp["Azione"] == "Inizio fase"].shape[0]

            st.markdown("**Statistiche riepilogo**")
            col_a, col_b, col_c, col_d = st.columns(4)
            col_a.metric("Ore totali", f"{total_hours}")
            col_b.metric("Giorni lavorati", f"{days_worked}")
            col_c.metric("Media ore/giorno", f"{avg_hours}")
            col_d.metric("Timbrature/azioni", f"{timbrature_count}")

            st.markdown("**Dettaglio commesse (ore)**")
            commessa_user = compute_hours_by_commessa(df, u_start, u_end, employee_name=None if sel_user == "Tutti" else sel_user)
            if commessa_user.empty:
                st.info("Nessuna commessa registrata per l'utente nel periodo.")
            else:
                st.dataframe(commessa_user, use_container_width=True)
                bar_comm = alt.Chart(commessa_user).mark_bar().encode(x=alt.X("Ore_lavorate:Q"), y=alt.Y("Commessa:N", sort='-x'), tooltip=[alt.Tooltip("Commessa:N"), alt.Tooltip("Ore_lavorate:Q")]).properties(height=300)
                st.altair_chart(bar_comm, use_container_width=True)


def render_sostenibilita(df, key_prefix):
    """Confronto Vimek / Smart Working / Trasferta con stima del risparmio sui
    costi di gestione della sede e della CO2 evitata grazie allo smart working.
    Vista dell'amministratore, ora condivisa anche con i responsabili/utenti
    dell'area Costi."""
    st.write("### 🌱 Sostenibilità: Vimek vs Smart Working vs Trasferta")
    st.caption("Confronto tra le ore lavorate in sede (Vimek, sia ufficio che officina), in smart working e in trasferta, con una stima di quanto lo smart working fa risparmiare all'azienda in costi di gestione della sede (energia, riscaldamento, climatizzazione, servizi igienici) e di quanta CO2 evita. La modalità di ciascuna sessione è quella scelta dal dipendente all'Ingresso.")

    sost_start = st.date_input("Inizio periodo", value=datetime.date.today().replace(day=1), key=f"{key_prefix}_sost_start")
    sost_end = st.date_input("Fine periodo", value=datetime.date.today(), key=f"{key_prefix}_sost_end")
    aree_disponibili_sost = ["Tutte le aree"] + get_area_names()
    sost_area = st.selectbox("Area", options=aree_disponibili_sost, key=f"{key_prefix}_sost_area")

    ore_per_luogo = compute_ore_per_luogo(df, sost_start, sost_end, area_filter=sost_area)

    if ore_per_luogo.empty:
        st.info("Nessuna timbratura valida nel periodo selezionato.")
    else:
        mappa_ore = dict(zip(ore_per_luogo["Luogo"], ore_per_luogo["Ore_lavorate"]))
        ore_vimek = mappa_ore.get("Vimek", 0.0)
        ore_smart = mappa_ore.get("Smart", 0.0)
        ore_trasferta = mappa_ore.get("Trasferta", 0.0)
        ore_totali = ore_vimek + ore_smart + ore_trasferta

        costo_orario_evitato, co2_kg_orario_evitato = get_parametri_sostenibilita()
        risparmio_euro, _ = compute_risparmio_smart_working(ore_smart, costo_orario_evitato, co2_kg_orario_evitato)

        co2_kg_per_km = get_co2_kg_per_km_pendolarismo()
        dettaglio_co2_pendolarismo, co2_evitata_kg_pendolarismo = compute_co2_risparmiata_pendolarismo(
            df, sost_start, sost_end, area_filter=sost_area, co2_kg_per_km=co2_kg_per_km)
        # La stima basata sulla distanza casa-lavoro richiede che i dipendenti
        # l'abbiano impostata in "Area Personale": se nessuno l'ha ancora fatto,
        # si usa come ripiego la stima generica per ora di smart working.
        usa_stima_precisa = co2_evitata_kg_pendolarismo > 0
        if usa_stima_precisa:
            co2_evitata_kg = co2_evitata_kg_pendolarismo
        else:
            _, co2_evitata_kg = compute_risparmio_smart_working(ore_smart, costo_orario_evitato, co2_kg_orario_evitato)

        st.markdown("#### 📊 Ore lavorate per modalità")
        col_o1, col_o2, col_o3 = st.columns(3)
        col_o1.metric("🏭 Vimek", f"{ore_vimek:.1f} h", f"{(ore_vimek/ore_totali*100):.0f}%" if ore_totali else None)
        col_o2.metric("🏠 Smart", f"{ore_smart:.1f} h", f"{(ore_smart/ore_totali*100):.0f}%" if ore_totali else None)
        col_o3.metric("🚗 Trasferta", f"{ore_trasferta:.1f} h", f"{(ore_trasferta/ore_totali*100):.0f}%" if ore_totali else None)

        pie_luoghi = alt.Chart(ore_per_luogo).mark_arc().encode(
            theta=alt.Theta(field="Ore_lavorate", type="quantitative"),
            color=alt.Color(field="Luogo", type="nominal"),
            tooltip=[alt.Tooltip("Luogo:N"), alt.Tooltip("Ore_lavorate:Q")]
        ).properties(height=350)
        st.altair_chart(pie_luoghi, use_container_width=True)

        st.markdown("#### 🌱 Zona Green: risparmio stimato dallo Smart Working")
        col_g1, col_g2 = st.columns(2)
        col_g1.metric("💶 Risparmio stimato costi sede", f"{risparmio_euro:.2f} €")
        col_g2.metric("🌍 CO2 evitata stimata", f"{co2_evitata_kg:.2f} kg")
        if usa_stima_precisa:
            st.caption(f"CO2 calcolata sui giorni di smart working effettivi x la distanza casa-lavoro (andata e ritorno) che ogni dipendente ha impostato in 'Area Personale' x {co2_kg_per_km:g} kg CO2/km (fattore di emissione medio). Risparmio in € calcolato come {ore_smart:.1f} ore di smart working × {costo_orario_evitato:g} €/h evitati in costi di gestione della sede.")
            with st.expander("Dettaglio CO2 evitata per dipendente"):
                st.dataframe(dettaglio_co2_pendolarismo, use_container_width=True)
        else:
            st.caption(f"Nessun dipendente ha ancora impostato la propria distanza casa-lavoro in 'Area Personale': la CO2 è quindi stimata in modo generico come {ore_smart:.1f} ore di smart working × {co2_kg_orario_evitato:g} kg CO2/h evitati. Una volta impostate le distanze, la stima diventerà più precisa (basata sui km di tragitto casa-lavoro realmente risparmiati).")

        with st.expander("⚙️ Personalizza i coefficienti di stima"):
            st.caption("Valori di partenza derivati (in modo approssimativo) dai dati dell'Osservatorio Smart Working del Politecnico di Milano (risparmio energetico) e ISPRA (emissioni medie auto) su risparmio e riduzione di CO2 per giornata di smart working. Sono medie nazionali, non i costi/dati reali della tua azienda: personalizzale in base alle tue bollette (energia, riscaldamento, climatizzazione, servizi igienici) e al parco mezzi realmente usato dai dipendenti per il tragitto casa-lavoro.")
            nuovo_costo_evitato = st.number_input("Risparmio stimato (€ per ora di smart working)", min_value=0.0, step=0.01, value=costo_orario_evitato, format="%.2f", key=f"{key_prefix}_sost_costo_evitato")
            nuovo_co2_evitato = st.number_input("CO2 evitata stimata (kg per ora di smart working, usata se nessuno ha impostato la distanza)", min_value=0.0, step=0.01, value=co2_kg_orario_evitato, format="%.2f", key=f"{key_prefix}_sost_co2_evitato")
            nuovo_co2_km = st.number_input("Fattore di emissione (kg CO2 per km percorso in auto)", min_value=0.0, step=0.001, value=co2_kg_per_km, format="%.3f", key=f"{key_prefix}_sost_co2_km",
                                            help="Usato insieme alla distanza casa-lavoro di ciascun dipendente (impostata in 'Area Personale') per stimare la CO2 evitata nei giorni di smart working.")
            if st.button("💾 Salva coefficienti", key=f"{key_prefix}_btn_salva_sostenibilita"):
                ok1, errore1 = aggiorna_parametri_sostenibilita(nuovo_costo_evitato, nuovo_co2_evitato)
                ok2, errore2 = aggiorna_co2_kg_per_km_pendolarismo(nuovo_co2_km)
                if ok1 and ok2:
                    notifica_e_ricarica("Coefficienti aggiornati.")
                else:
                    st.error(errore1 or errore2)


# Nome interno della pagina iniziale ("Oggi"): vedi render_home.
PAGINA_HOME = "🏠 Oggi"

# Pagine dell'amministratore che NON usano lo storico completo delle timbrature (la
# lettura più pesante dell'app): per queste non viene caricato.
PAGINE_ADMIN_SENZA_STORICO = {
    PAGINA_HOME, PAGINA_NUOVA_TRASFERTA, PAGINA_TRASFERTE_PROGRAMMATE, PAGINA_TRASFERTE_EFFETTUATE, PAGINA_REPORT_RICEVUTI, PAGINA_POSIZIONI,
    PAGINA_DISPONIBILITA_TEAM, PAGINA_MAPPA_IMPIANTI, PAGINA_MAPPA_IMPIANTI_VISTA, PAGINA_SITUAZIONE_SERVICE,
    "Richieste ferie/permessi", "Rettifiche timbrature", "Gestione Commesse", "Gestione Utenti DB",
}

# Nomi mostrati nei menu. Il codice delle pagine continua a ragionare con i nomi interni
# (le chiavi di questo dizionario); i menu mostrano questi testi, scritti in italiano
# semplice e con il verbo di ciò che si può fare ("Chiedi ferie o permessi"), per chi non
# ha dimestichezza con i programmi. Un nome interno senza voce qui sotto si vede così com'è.
ETICHETTE_MENU = {
    PAGINA_HOME: "🏠 Oggi",
    # --- presenze
    "Timbrature": "🕒 Timbra",
    "Dati e Presenze": "📋 Presenze di tutti",
    "Timbrature del team": "👥 Timbrature del team",
    "Riepilogo personale": "📊 Il mio riepilogo",
    "Report mensile": "📄 Il mio mese",
    "Richiesta ferie/permessi": "🌴 Chiedi ferie o permessi",
    "Richiesta rettifica": "✏️ Correggi una timbratura",
    "Richieste ferie/permessi": "🌴 Ferie e permessi da approvare",
    "Rettifiche timbrature": "✏️ Correzioni da approvare",
    "Profilo": "👤 Il mio profilo",
    # --- commesse
    "Le mie Commesse": "🏭 Le mie commesse",
    "Gestione Commesse": "🏭 Gestisci commesse",
    "Gestione fasi commessa": "🧩 Fasi delle commesse",
    "Resoconto Commesse": "📊 Resoconto commesse",
    "📅 Pianificazione": "📅 Pianificazione",
    "🗂️ Attività di reparto": "🗂️ Attività di reparto",
    "Statistiche area": "📈 Statistiche del reparto",
    # --- trasferte
    PAGINA_NUOVA_TRASFERTA: "➕ Programma una trasferta",
    PAGINA_TRASFERTE_PROGRAMMATE: "📅 Trasferte da fare",
    PAGINA_TRASFERTE_EFFETTUATE: "✅ Trasferte effettuate",
    PAGINA_POSIZIONI: "📍 Dove si è timbrato",
    PAGINA_BI: "📈 Margini e produttività",
    PAGINA_STATISTICHE_ASSISTENZA: "🛠️ Statistiche assistenza",
    PAGINA_REPORT_RICEVUTI: "📥 Rapporti ricevuti",
    PAGINA_REPORT_INTERVENTO: "📷 Rapporto di intervento",
    # --- mappe e disponibilità
    PAGINA_MAPPA_IMPIANTI: "🗺️ Mappa impianti (modifica)",
    PAGINA_MAPPA_IMPIANTI_VISTA: "🗺️ Mappa impianti",
    PAGINA_DISPONIBILITA_TEAM: "📅 Chi è disponibile",
    PAGINA_SITUAZIONE_SERVICE: "📍 Dove sono ora",
    PAGINA_MIO_REPARTO: "👥 Il mio reparto",
    # --- altro
    "Grafici e Classifiche": "📈 Grafici e classifiche",
    "🌱 Sostenibilità (Smart Working)": "🌱 Smart working",
    "Cartellini dipendenti": "🧾 Cartellini dipendenti",
    "💰 Costi commesse": "💰 Costi commesse",
    "Gestione Utenti DB": "👤 Utenti e password",
    # --- scelta di modalità del responsabile
    "Mie funzioni personali": "👤 Io",
    "Gestione Team": "👥 Il mio team",
    "🧳 Trasferte Service": "🧳 Trasferte",
    "💰 Gestione Costi": "💰 Costi e statistiche",
    "👥 Risorse Umane": "🧾 Risorse umane",
}

def categorie_trasferte_service():
    """Sezioni del menu per chi gestisce le trasferte (area Service), uguali per il
    responsabile Service e per l'utente Service: programmare e consultare le trasferte,
    vedere dove sono tutti, la mappa degli impianti e il proprio rapporto di intervento."""
    return [
        ("🧳 Trasferte", [PAGINA_NUOVA_TRASFERTA, PAGINA_TRASFERTE_PROGRAMMATE, PAGINA_TRASFERTE_EFFETTUATE, PAGINA_REPORT_RICEVUTI, PAGINA_STATISTICHE_ASSISTENZA]),
        ("📍 Chi è dove", [PAGINA_SITUAZIONE_SERVICE, PAGINA_DISPONIBILITA_TEAM]),
        ("🗺️ Impianti", [PAGINA_MAPPA_IMPIANTI]),
        ("📷 Il mio rapporto", [PAGINA_REPORT_INTERVENTO]),
    ]

def etichetta_menu(nome):
    """Testo mostrato nei menu per il nome interno di una pagina o sezione."""
    return ETICHETTE_MENU.get(nome, nome)


def vai_a_pagina(prefisso_menu, categoria, pagina=None, modalita=None):
    """Porta l'utente su una sezione (e pagina) del menu con prefisso 'prefisso_menu'
    (per i responsabili anche cambiando prima 'modalita', la scelta Funzioni personali /
    Gestione Team ecc.). Va usata come on_click di un pulsante: i valori dei menu si
    possono cambiare solo prima che i menu vengano disegnati, e le callback girano
    proprio in quel momento."""
    if collaudi_link is not None:
        collaudi_link.lascia_pagina()   # si esce dalla pagina Collaudi
    if ordini_link is not None:
        ordini_link.lascia_pagina()     # si esce dalla pagina Ordini materiale
    if modalita is not None:
        st.session_state["resp_modalita"] = modalita
    st.session_state[f"{prefisso_menu}_categoria"] = categoria
    if pagina is not None:
        st.session_state[f"{prefisso_menu}_pagina_{categoria}"] = pagina


def _ripristina_scelta(chiave):
    """Con i pulsanti a scelta singola si può togliere la selezione cliccando di nuovo
    quello attivo: qui si rimette l'ultima scelta, così una pagina resta sempre selezionata."""
    if st.session_state.get(chiave) is None:
        st.session_state[chiave] = st.session_state.get(f"{chiave}__ultima")
    else:
        st.session_state[f"{chiave}__ultima"] = st.session_state[chiave]

def scelta_a_pulsanti(etichetta, opzioni, chiave, classe_css="navmenu"):
    """Scelta di una voce tra poche, mostrata come fila di pulsanti arrotondati (st.pills,
    che vanno a capo da soli sul telefono e si toccano comodamente). Se la versione di
    Streamlit non ha st.pills si usa un normale radio orizzontale, reso a pulsanti dallo
    stile in _inject_stile_vimek. Restituisce l'opzione scelta (mai None)."""
    opzioni = list(opzioni)
    if st.session_state.get(chiave) not in opzioni:
        st.session_state.pop(chiave, None)           # valore rimasto da un altro menu: riparte dalla prima voce
    if hasattr(st, "pills"):
        parametri = {} if chiave in st.session_state else {"default": opzioni[0]}
        scelta = st.pills(etichetta, opzioni, selection_mode="single", key=chiave, format_func=etichetta_menu,
                          label_visibility="collapsed", on_change=_ripristina_scelta, args=(chiave,), **parametri)
        if scelta is None:
            scelta = st.session_state.get(f"{chiave}__ultima") or opzioni[0]
        st.session_state[f"{chiave}__ultima"] = scelta
        return scelta
    # Versioni più vecchie: radio orizzontale + marcatore per lo stile a pulsanti.
    st.markdown(f'<span class="{classe_css}-marker"></span>', unsafe_allow_html=True)
    return st.radio(etichetta, opzioni, key=chiave, horizontal=True, label_visibility="collapsed", format_func=etichetta_menu)


def _scegli_voce_menu(prefisso_menu, categoria, pagina=None, modalita=None):
    """Callback dei pulsanti del menu laterale: memorizza area (per i responsabili), sezione e pagina
    scelte (le stesse chiavi di sessione che usa vai_a_pagina, così i pulsanti di 'Oggi' funzionano)."""
    vai_a_pagina(prefisso_menu, categoria, pagina, modalita)

def _voce_menu_laterale(contenitore, testo, chiave, attiva, args):
    if collaudi_link is not None and collaudi_link.pagina_attiva():
        attiva = False   # sulla pagina Collaudi nessun'altra voce è evidenziata
    if ordini_link is not None and ordini_link.pagina_attiva():
        attiva = False   # sulla pagina Ordini materiale nessun'altra voce è evidenziata
    contenitore.button(testo, key=f"navv_{chiave}", use_container_width=True,
                       type="primary" if attiva else "secondary", on_click=_scegli_voce_menu, args=args)

def _titolo_menu_laterale(contenitore, testo):
    """Titolo piccolo, maiuscolo, grigio-azzurro: separa 'La mia area' da 'Il mio gruppo' o le sezioni di un riquadro."""
    # Deve stare dentro un paragrafo (<p><span>): Streamlit toglie 1rem sotto ogni blocco di testo per
    # compensare il margine del paragrafo, quindi un titolo o un <div> al posto del <p> tirava il
    # riquadro successivo 1rem più in alto, sopra il titolo.
    contenitore.markdown(f'<span class="navv-titolo">{testo}</span>', unsafe_allow_html=True)

def _stato_menu(categorie, key_prefix):
    """(sezione attiva, pagina attiva) del menu 'key_prefix', correggendo i valori di sessione non
    più validi (si riparte dalla prima voce)."""
    mappa = dict(categorie)
    nomi = list(mappa.keys())
    if st.session_state.get(f"{key_prefix}_categoria") not in nomi:
        st.session_state[f"{key_prefix}_categoria"] = nomi[0]
    categoria = st.session_state[f"{key_prefix}_categoria"]
    pagine = mappa[categoria]
    if len(pagine) == 1:
        return categoria, pagine[0]
    chiave_pagina = f"{key_prefix}_pagina_{categoria}"
    if st.session_state.get(chiave_pagina) not in pagine:
        st.session_state[chiave_pagina] = pagine[0]
    return categoria, st.session_state[chiave_pagina]

def modalita_responsabile(user_info):
    """Aree di lavoro del responsabile: sempre 'Mie funzioni personali' e 'Gestione Team', più
    Trasferte (area Service), Costi e Risorse umane secondo l'area."""
    opzioni = ["Mie funzioni personali", "Gestione Team"]
    if is_area_service(user_info["area"]):
        opzioni.append("🧳 Trasferte Service")
    if is_area_costi(user_info["area"]):
        opzioni.append("💰 Gestione Costi")
    if is_area_amministrazione(user_info["area"]):
        opzioni.append("👥 Risorse Umane")
    return opzioni

PERSONALE = "👤 LA MIA AREA"
GRUPPO = "👥 IL MIO GRUPPO"

def menu_per_utente(user_info):
    """Tutte le voci del menu laterale per questo utente, in un posto solo. Restituisce
    (blocchi, categorie_per_prefisso). Ogni blocco è un riquadro apribile (o un pulsante diretto se
    ha una sola pagina): {'titolo', 'prefisso', 'modalita' (solo responsabili), 'gruppo', 'categorie'}.
    Idea: nell'AREA PERSONALE c'è tutto ciò che riguarda me (timbrare, ore, ferie, commesse mie,
    profilo); nel GRUPPO tutto ciò che riguarda il reparto/team e la gestione."""
    ruolo = user_info["role"]
    area = user_info["area"]
    blocchi = []
    if ruolo == "admin":
        categorie = [
            ("🏠 Oggi", [PAGINA_HOME]),
            ("🕒 Presenze", ["Dati e Presenze", "Richieste ferie/permessi", "Rettifiche timbrature", "Cartellini dipendenti", PAGINA_POSIZIONI]),
            ("🏭 Commesse", ["Gestione Commesse", "Resoconto Commesse", "📅 Pianificazione", "🗂️ Attività di reparto", PAGINA_MAPPA_IMPIANTI]),
            ("🧳 Trasferte", [PAGINA_NUOVA_TRASFERTA, PAGINA_TRASFERTE_PROGRAMMATE, PAGINA_TRASFERTE_EFFETTUATE, PAGINA_REPORT_RICEVUTI, PAGINA_STATISTICHE_ASSISTENZA]),
            ("📍 Chi è dove", [PAGINA_SITUAZIONE_SERVICE, PAGINA_DISPONIBILITA_TEAM]),
            ("📈 Statistiche e costi", ["Grafici e Classifiche", "🌱 Sostenibilità (Smart Working)", "💰 Costi commesse", PAGINA_BI]),
            ("⚙️ Utenti", ["Gestione Utenti DB"]),
        ]
        for c in categorie:
            blocchi.append({"titolo": c[0], "prefisso": "admin_menu", "modalita": None, "gruppo": None, "categorie": [c]})
        return blocchi, {"admin_menu": categorie}

    sono_service = is_area_service(area)
    if ruolo == "responsabile":
        personale = ["Timbrature", "Riepilogo personale", "Report mensile", "Richiesta ferie/permessi", "Richiesta rettifica", "Le mie Commesse"]
        if not sono_service:
            personale.append(PAGINA_REPORT_INTERVENTO)
        personale.append("Profilo")
        cat_personale = [("🏠 Oggi", [PAGINA_HOME]), ("👤 Area personale", personale)]
        cat_team = [
            ("🕒 Presenze team", ["Timbrature del team", "Richieste ferie/permessi", "Rettifiche timbrature", PAGINA_POSIZIONI]),
            ("🏭 Commesse e statistiche", ["Resoconto Commesse", "Gestione fasi commessa", "📅 Pianificazione", "🗂️ Attività di reparto",
                                          "Statistiche area", PAGINA_MAPPA_IMPIANTI_VISTA]),
            ("📍 Chi è dove", [PAGINA_MIO_REPARTO, PAGINA_DISPONIBILITA_TEAM]),
        ]
        cat_hr = [("🧾 Risorse umane", ["Richieste ferie/permessi", "Cartellini dipendenti"])]
        cat_costi = [("💰 Costi", ["💰 Costi commesse", "Resoconto Commesse"]),
                     ("📈 Statistiche", ["Grafici e Classifiche", "🌱 Sostenibilità (Smart Working)", PAGINA_BI])]
        mappa = {"resp_personale_menu": cat_personale, "resp_team_menu": cat_team, "resp_trasferte_menu": categorie_trasferte_service(),
                 "resp_hr_menu": cat_hr, "resp_costi_menu": cat_costi}
        blocchi.append({"titolo": "🏠 Oggi", "prefisso": "resp_personale_menu", "modalita": "Mie funzioni personali", "gruppo": None, "categorie": [cat_personale[0]]})
        blocchi.append({"titolo": "👤 Area personale", "prefisso": "resp_personale_menu", "modalita": "Mie funzioni personali", "gruppo": PERSONALE, "categorie": [cat_personale[1]]})
        blocchi.append({"titolo": "👥 Il mio team", "prefisso": "resp_team_menu", "modalita": "Gestione Team", "gruppo": GRUPPO, "categorie": cat_team})
        if sono_service:
            blocchi.append({"titolo": "🧳 Trasferte", "prefisso": "resp_trasferte_menu", "modalita": "🧳 Trasferte Service", "gruppo": GRUPPO, "categorie": mappa["resp_trasferte_menu"]})
        if is_area_amministrazione(area):
            blocchi.append({"titolo": "🧾 Risorse umane", "prefisso": "resp_hr_menu", "modalita": "👥 Risorse Umane", "gruppo": GRUPPO, "categorie": cat_hr})
        if is_area_costi(area):
            blocchi.append({"titolo": "💰 Costi e statistiche", "prefisso": "resp_costi_menu", "modalita": "💰 Gestione Costi", "gruppo": GRUPPO, "categorie": cat_costi})
        return blocchi, mappa

    # Operatore
    personale = ["Timbrature", "Riepilogo personale", "Report mensile", "Richiesta ferie/permessi", "Richiesta rettifica", "Le mie Commesse"]
    if sono_service or ha_trasferte(user_info["name"]):
        personale.append(PAGINA_REPORT_INTERVENTO)
    personale.append("Profilo")
    categorie = [("🏠 Oggi", [PAGINA_HOME]), ("👤 Area personale", personale)]
    blocchi.append({"titolo": "🏠 Oggi", "prefisso": "user_menu", "modalita": None, "gruppo": None, "categorie": [categorie[0]]})
    blocchi.append({"titolo": "👤 Area personale", "prefisso": "user_menu", "modalita": None, "gruppo": PERSONALE, "categorie": [categorie[1]]})
    if sono_service:
        cat_gruppo = [
            ("🧳 Trasferte", [PAGINA_NUOVA_TRASFERTA, PAGINA_TRASFERTE_PROGRAMMATE, PAGINA_TRASFERTE_EFFETTUATE, PAGINA_REPORT_RICEVUTI, PAGINA_STATISTICHE_ASSISTENZA]),
            ("📍 Chi è dove", [PAGINA_SITUAZIONE_SERVICE, PAGINA_DISPONIBILITA_TEAM]),
            ("🏭 Commesse", ["📅 Pianificazione", PAGINA_MAPPA_IMPIANTI]),
        ]
        titolo_gruppo = "🧳 Trasferte e gruppo"
    else:
        cat_gruppo = [("👥 Il mio reparto", [PAGINA_MIO_REPARTO, "📅 Pianificazione", PAGINA_MAPPA_IMPIANTI_VISTA])]
        titolo_gruppo = "👥 Il mio reparto"
    categorie += cat_gruppo
    blocchi.append({"titolo": titolo_gruppo, "prefisso": "user_menu", "modalita": None, "gruppo": GRUPPO, "categorie": cat_gruppo})
    if is_area_amministrazione(area):
        c = ("🧾 Risorse umane", ["Richieste ferie/permessi", "Cartellini dipendenti"])
        categorie.append(c)
        blocchi.append({"titolo": c[0], "prefisso": "user_menu", "modalita": None, "gruppo": GRUPPO, "categorie": [c]})
    if is_area_costi(area):
        c = ("💰 Costi e statistiche", ["💰 Costi commesse", "Resoconto Commesse", "Grafici e Classifiche", "🌱 Sostenibilità (Smart Working)", PAGINA_BI])
        categorie.append(c)
        blocchi.append({"titolo": c[0], "prefisso": "user_menu", "modalita": None, "gruppo": GRUPPO, "categorie": [c]})
    return blocchi, {"user_menu": categorie}

def disegna_menu_laterale(blocchi, mappa_categorie, modalita_attiva=None):
    """Disegna il menu nella barra laterale blu: ogni blocco è un riquadro a scomparsa come quello
    delle Notifiche (aperto quello in cui ci si trova), con le pagine come pulsanti allineati a
    sinistra; la pagina attiva è in bianco. Un blocco con una sola pagina è un pulsante diretto.
    Se ci sono sia voci personali sia di gruppo, due titoli le separano."""
    stati = {}
    for prefisso, categorie in mappa_categorie.items():
        if modalita_attiva is None or any(b["prefisso"] == prefisso and b["modalita"] == modalita_attiva for b in blocchi):
            stati[prefisso] = _stato_menu(categorie, prefisso)
    gruppi = {b["gruppo"] for b in blocchi if b["gruppo"]}
    titoli_visti = set()
    for b in blocchi:
        if len(gruppi) > 1 and b["gruppo"] and b["gruppo"] not in titoli_visti:
            titoli_visti.add(b["gruppo"])
            _titolo_menu_laterale(st.sidebar, b["gruppo"])
        prefisso, modalita = b["prefisso"], b["modalita"]
        attivo_blocco = (modalita is None or modalita == modalita_attiva) and prefisso in stati
        cat_att, pag_att = stati.get(prefisso, (None, None))
        categorie = b["categorie"]
        n_pagine = sum(len(pagine) for _, pagine in categorie)
        if n_pagine == 1:
            nome_categoria = categorie[0][0]
            _voce_menu_laterale(st.sidebar, b["titolo"], f"{prefisso}_{nome_categoria}", attivo_blocco and cat_att == nome_categoria,
                                (prefisso, nome_categoria, None, modalita))
            continue
        aperto = attivo_blocco and cat_att in [c for c, _ in categorie]
        riquadro = st.sidebar.expander(b["titolo"], expanded=aperto)
        con_titoli = len(categorie) > 1
        for nome_categoria, pagine in categorie:
            if con_titoli:
                _titolo_menu_laterale(riquadro, nome_categoria)
            for pagina in pagine:
                _voce_menu_laterale(riquadro, etichetta_menu(pagina), f"{prefisso}_{nome_categoria}_{pagina}",
                                    attivo_blocco and nome_categoria == cat_att and pagina == pag_att,
                                    (prefisso, nome_categoria, pagina, modalita))

def render_menu_a_categorie(categorie, key_prefix, titolo_categoria="Sezione"):
    """Restituisce il nome interno della pagina scelta nel menu 'key_prefix' (il menu vero e proprio è
    già stato disegnato da disegna_menu_laterale): il resto del codice che lo confronta con le singole
    pagine non cambia. Sopra la pagina mette il percorso 'Sezione > Pagina', utile da telefono dove la
    barra laterale è chiusa."""
    st.session_state["_menu_attivo"] = key_prefix
    categoria, pagina = _stato_menu(categorie, key_prefix)
    if len(dict(categorie)[categoria]) > 1:
        st.caption(f"📍 {etichetta_menu(categoria)}  ›  {etichetta_menu(pagina)}")
    return pagina


def render_email_profilo(username, nome, key_prefix):
    """Campo 'La tua email' del Profilo: ognuno inserisce il proprio indirizzo (non per tutti è
    nome.cognome), usato per le email di richiesta ed esito di ferie, permessi e correzioni."""
    attuale = get_email_utente(nome)[1]
    nuova = st.text_input("La tua email", value=attuale, key=f"{key_prefix}_profilo_email",
                          help="Ci arrivano le email di conferma e di esito delle tue richieste (ferie, permessi, correzioni timbrature).")
    if not attuale:
        st.caption("⚠️ Non hai ancora inserito la tua email: senza non ricevi le conferme delle tue richieste.")
    if st.button("Salva email", key=f"{key_prefix}_profilo_email_salva"):
        ok, errore = aggiorna_email_utente(username, nuova)
        if ok:
            notifica_e_ricarica("Email salvata.")
        else:
            st.error(errore)


# --- FERIE E PERMESSI: PAGINA DI APPROVAZIONE (RISORSE UMANE) -----------------------
def utente_e_risorse_umane(user_info):
    """Vero per chi può approvare ferie e permessi: l'amministratore e chi fa parte dell'area
    Amministrazione (Risorse Umane)."""
    return user_info["role"] == "admin" or is_area_amministrazione(user_info.get("area"))

def richieste_ferie_da_approvare(richieste, user_info):
    """Richieste di ferie/permesso in attesa che questo utente può approvare. Le nuove
    richieste sono indirizzate a Risorse Umane (mai approvabili dal richiedente stesso);
    l'amministratore vede anche quelle storiche indirizzate a lui."""
    if richieste.empty or "Approvatore_Richiesto" not in richieste.columns:
        return richieste.iloc[0:0] if not richieste.empty else richieste
    in_attesa = richieste["Stato"] == "In attesa"
    if user_info["role"] == "admin":
        return richieste[in_attesa & richieste["Approvatore_Richiesto"].isin(["admin", APPROVATORE_HR])]
    if is_area_amministrazione(user_info.get("area")):
        return richieste[in_attesa & (richieste["Approvatore_Richiesto"] == APPROVATORE_HR) & (richieste["Dipendente"] != user_info["name"])]
    return richieste.iloc[0:0]

def render_richieste_ferie_hr(user_info, key_prefix):
    """Pagina 'Ferie e permessi da approvare' per Risorse Umane e amministratore: richieste in
    attesa con approvazione/rifiuto (ogni decisione manda l'email di esito al dipendente),
    storico delle decise e saldo ferie/permessi."""
    st.subheader("🌴 Ferie e permessi da approvare")
    if not utente_e_risorse_umane(user_info):
        st.warning("Questa pagina è riservata a Risorse Umane.")
        return
    richieste = carica_richieste()
    da_approvare = richieste_ferie_da_approvare(richieste, user_info)
    if da_approvare.empty:
        st.success("✅ Nessuna richiesta in attesa.")
    else:
        st.caption(LEGENDA_COLORI_RICHIESTE)
        for _, r in da_approvare.iterrows():
            with st.container(border=True):
                periodo = _descrizione_richiesta(r["Tipo"], r["Data_inizio"], r["Data_fine"], r.get("Ore_permesso", ""))
                st.markdown(f"**{r['Dipendente']}** — {r['Tipo']} {periodo}")
                st.caption(f"Motivo: {r.get('Motivo') or '-'} · richiesta il {r.get('Data_richiesta') or '-'}")
                col1, col2 = st.columns(2)
                rid = str(r["ID"])
                if col1.button("✅ Approva", key=f"{key_prefix}_ferie_ok_{rid}", use_container_width=True):
                    aggiorna_stato_richiesta(rid, "Approvato", deciso_da=user_info["name"])
                    notifica_e_ricarica(f"Richiesta di {r['Dipendente']} approvata: email di conferma inviata.")
                if col2.button("❌ Rifiuta", key=f"{key_prefix}_ferie_no_{rid}", use_container_width=True):
                    aggiorna_stato_richiesta(rid, "Rifiutato", deciso_da=user_info["name"])
                    notifica_e_ricarica(f"Richiesta di {r['Dipendente']} rifiutata: email inviata.")
    st.markdown("---")
    st.markdown("**Richieste già decise**")
    decise = richieste[(richieste["Stato"] != "In attesa")] if not richieste.empty else richieste
    if decise.empty:
        st.info("Nessuna richiesta decisa finora.")
    else:
        st.caption(LEGENDA_COLORI_RICHIESTE)
        st.dataframe(evidenzia_richieste_per_stato(decise), use_container_width=True)
    st.markdown("---")
    st.markdown("**Saldo ferie e permessi**")
    anno = st.number_input("Anno", min_value=2020, max_value=datetime.date.today().year + 1, value=datetime.date.today().year, key=f"{key_prefix}_anno_saldo_ferie")
    st.caption(NOTA_SALDI_FERIE)
    st.dataframe(compute_leave_balances(richieste, year=anno), use_container_width=True)


# --- PAGINA INIZIALE "OGGI" ----------------------------------------------------------
def _conta_da_approvare(user_info):
    """(richieste ferie/permessi in attesa, correzioni timbrature in attesa) che spettano a
    questo utente: ferie e permessi a Risorse Umane (e all'amministratore), le correzioni al
    responsabile del reparto (e all'amministratore)."""
    n_richieste = len(richieste_ferie_da_approvare(carica_richieste(), user_info)) if utente_e_risorse_umane(user_info) else 0
    n_rettifiche = 0
    if user_info["role"] in ("admin", "responsabile"):
        membri = get_users_in_area(user_info["area"]) if user_info["role"] == "responsabile" else None
        n_rettifiche = len(rettifiche_da_approvare(carica_rettifiche(), user_info, membri))
    return n_richieste, n_rettifiche

def render_home(user_info, menu_prefix, azioni, mostra_stato_personale=True, mostra_panoramica=False, approvazioni=None, profilo=None):
    """Pagina iniziale 'Oggi': in una schermata ciò che serve sapere e fare adesso.
    - stato della propria timbratura (in servizio / fase aperta / pausa) e prossime trasferte;
    - per chi approva: quante richieste aspettano una risposta (con il pulsante per andarci);
    - per chi gestisce le trasferte: quanti sono al lavoro/in trasferta e quante trasferte iniziano;
    - pulsanti grandi per le cose più frequenti ('azioni' = [(testo, sezione, pagina[, modalita])]).
    Poche letture del database, nessuna sullo storico di tutte le timbrature."""
    nome = user_info["name"]
    oggi = get_current_datetime().date()
    st.subheader("🏠 Oggi")
    if not get_email_utente(nome)[1]:
        if user_info["role"] == "admin":
            st.warning("✉️ Il tuo utente non ha un indirizzo email: impostalo in Utenti e password.")
        else:
            st.warning("✉️ Non hai ancora inserito la tua email: senza non ricevi le conferme delle tue richieste.")
            if profilo:
                st.button("✉️ Inserisci la tua email", key=f"{menu_prefix}_home_email", on_click=vai_a_pagina, args=profilo)
    if mostra_stato_personale:
        if is_clocked_in(nome):
            fase = get_fase_aperta(nome)
            testo = "🟢 **Sei in servizio.**"
            if fase:
                testo += f" Fase aperta: {fase[1]} ({fase[0]})."
            if is_pausa_attiva(nome):
                testo += " ☕ Sei in pausa pranzo."
            st.success(testo)
        else:
            st.info("⚪ **Non sei in servizio.** Quando inizi a lavorare vai su Timbra e premi INGRESSO.")
        trasferte = get_trasferte_dipendente(nome)
        if not trasferte.empty:
            future = trasferte[trasferte["Al"].astype(str) >= oggi.isoformat()].sort_values("Dal")
            for _, t in future.head(3).iterrows():
                in_corso = str(t["Dal"]) <= oggi.isoformat()
                with st.container(border=True):
                    st.markdown(("🧳 **Trasferta in corso**" if in_corso else "🧳 **Prossima trasferta**") + f" — {t['Cliente'] or 'cliente non indicato'}")
                    st.caption(f"Dal {t['Dal']} al {t['Al']}" + (f" · {t['Indirizzo']}" if t.get("Indirizzo") else ""))
        senza_ore = get_trasferte_senza_ore_viaggio(nome)
        if not senza_ore.empty:
            st.warning(f"Hai {len(senza_ore)} trasferta/e con rapporto consegnato ma senza le ore di viaggio effettive: completale da 'Rapporto di intervento'.")

    if approvazioni is not None:
        n_ric, n_ret = _conta_da_approvare(user_info)
        if n_ric or n_ret:
            st.markdown("**Da approvare**")
            c1, c2 = st.columns(2)
            if utente_e_risorse_umane(user_info):
                c1.metric("Ferie/permessi in attesa", n_ric)
            if user_info["role"] in ("admin", "responsabile"):
                c2.metric("Correzioni timbrature in attesa", n_ret)
        else:
            st.success("✅ Non hai richieste da approvare.")

    if mostra_panoramica:
        tabella = get_situazione_service(get_current_datetime())
        if not tabella.empty:
            conteggi = tabella["Stato"].str[:1].value_counts()
            in_trasferta = int(tabella["Dove"].astype(str).str.startswith("In trasferta").sum())
            st.markdown("**Azienda in questo momento**")
            c1, c2, c3 = st.columns(3)
            c1.metric("Al lavoro", int(conteggi.get("🟢", 0)))
            c2.metric("In trasferta", in_trasferta)
            c3.metric("In ferie/permesso", int((tabella["Assenza"] != "").sum()))

    st.markdown("**Cosa vuoi fare?**")
    colonne = st.columns(2)
    for i, azione in enumerate(azioni):
        testo, sezione, pagina = azione[:3]
        modalita = azione[3] if len(azione) > 3 else None
        prefisso = azione[4] if len(azione) > 4 else menu_prefix      # menu di destinazione, se è un altro (es. modalità del responsabile)
        colonne[i % 2].button(testo, key=f"{menu_prefix}_home_azione_{i}", use_container_width=True,
                              on_click=vai_a_pagina, args=(prefisso, sezione, pagina, modalita))


# --- CONFERME CHE NON SPARISCONO ---------------------------------------------------
# Dopo un salvataggio il programma si ricarica (st.rerun) per mostrare i dati nuovi, ma
# un messaggio "Salvato!" scritto prima del ricaricamento spariva in un istante e chi
# usava il programma non sapeva se l'operazione era riuscita. Il messaggio viene quindi
# messo da parte e mostrato in cima alla pagina dopo il ricaricamento.
def notifica(messaggio, tipo="success"):
    """Mette da parte un messaggio da mostrare dopo il prossimo ricaricamento."""
    st.session_state.setdefault("_notifiche", []).append((tipo, str(messaggio)))

def notifica_e_ricarica(messaggio, tipo="success"):
    """Conferma persistente + ricaricamento della pagina."""
    notifica(messaggio, tipo)
    st.rerun()

def mostra_notifiche():
    """Mostra (una volta sola) i messaggi messi da parte con notifica()."""
    messaggi = st.session_state.pop("_notifiche", None) or []
    for tipo, testo in messaggi:
        {"success": st.success, "error": st.error, "warning": st.warning}.get(tipo, st.info)(testo)


# Pagine su cui l'aggiornamento automatico ogni 60 secondi (st_autorefresh più sotto)
# viene saltato: sono le pagine con moduli da compilare (campi di testo, foto, form
# di richiesta), dove un ricaricamento della pagina mentre si sta scrivendo risultava
# fastidioso ("la pagina continua ad aggiornarsi"). Sulle pagine di sola
# visualizzazione (dashboard, report, elenchi) l'aggiornamento resta attivo, perché lì
# è comodo vedere i dati aggiornati senza dover premere nulla. Il nome è quello esatto
# restituito da render_menu_a_categorie() per quella pagina (uguale su più ruoli
# quando la pagina si chiama allo stesso modo, es. "Gestione fasi commessa").
PAGINE_SENZA_AUTOREFRESH_AUTOMATICO = {
    "Gestione Commesse", "Gestione fasi commessa", "Gestione Utenti DB",
    "Profilo", "Timbrature", PAGINA_REPORT_INTERVENTO, PAGINA_MAPPA_IMPIANTI,
    "Programmazione nuova Trasferta", "Trasferte programmate", "Trasferte effettuate", "🧳 Trasferte Service",
    "Richiesta ferie/permessi", "Richiesta rettifica",
    "💰 Costi commesse", "💰 Gestione Costi", "📅 Pianificazione",
    "Cartellini dipendenti", "🗂️ Attività di reparto",
}

def pagina_abilitata_per_autorefresh(pagina):
    """True se la pagina indicata (l'ultima pagina vista, da session_state) può avere
    l'aggiornamento automatico ogni 60 secondi attivo; False per le pagine con moduli
    da compilare elencate in PAGINE_SENZA_AUTOREFRESH_AUTOMATICO, per non interrompere
    chi sta scrivendo in un campo. None (nessuna pagina vista ancora, es. subito dopo
    il login) è trattato come abilitato, cioè il comportamento di prima."""
    return pagina not in PAGINE_SENZA_AUTOREFRESH_AUTOMATICO

# ================== INTERFACCIA STREAMLIT ==================

if not st.session_state.logged_in:
    _, col_login, _ = st.columns([1, 1.1, 1])
    with col_login:
        _render_logo_header(centrato=True)
        with st.container(border=True):
            st.subheader("🔐 Accedi a Timbra")
            username = st.text_input("Nome utente", placeholder="es. mario, admin")
            password = st.text_input("Password", type="password")
            if st.button("Accedi", use_container_width=True):
                if login(username.strip(), password):
                    st.success("Accesso effettuato con successo.")
                    st.rerun()
                else:
                    st.error("Nome utente o password errati.")
else:
    # Aggiorna automaticamente la pagina ogni 60 secondi (prima erano 5): con un
    # database locale non aveva costi, ma con un database remoto come Turso ogni
    # aggiornamento richiede una richiesta di rete, e farlo ogni 5 secondi per ogni
    # persona collegata appesantiva parecchio l'app. 60 secondi è un buon compromesso
    # per un'app di presenze aziendali (i dati non devono essere aggiornati al secondo).
    # Viene saltato del tutto sulle pagine con moduli da compilare (vedi
    # PAGINE_SENZA_AUTOREFRESH_AUTOMATICO sopra), cosi non si interrompe più chi sta
    # scrivendo in un campo: si basa sull'ultima pagina vista (session_state), quindi
    # nel caso limite di un cambio pagina l'aggiornamento può scattare al più una volta
    # in più prima di fermarsi, cosa che non crea alcun problema pratico.
    if pagina_abilitata_per_autorefresh(st.session_state.get("_ultima_pagina_vista")):
        st_autorefresh(interval=60000, key="datarefresh")
    user_info = get_user_info()
    # Promemoria "uscita dimenticata": il controllo vero e proprio gira al massimo ogni 15 minuti per tutti.
    _adesso_controllo = get_current_datetime()
    if (_adesso_controllo - st.session_state.get("_controllo_uscite_ts", datetime.datetime.min)).total_seconds() > 300:
        st.session_state["_controllo_uscite_ts"] = _adesso_controllo
        controlla_uscite_dimenticate(_adesso_controllo)
    _render_logo_header(container=st.sidebar)
    st.sidebar.markdown("---")
    _ruolo_visibile = {"admin": "Amministratore", "responsabile": "Responsabile"}.get(user_info["role"], "Operatore")
    st.sidebar.markdown(f"**{user_info['name'].strip()}**  \n{_ruolo_visibile}" + (f" · {user_info['area']}" if user_info.get("area") and user_info["area"] != "All" else ""))
    st.sidebar.button("Esci", on_click=logout)
    col_saluto, col_campanella, col_esci = st.columns([4, 1, 1])
    col_saluto.markdown(f"#### Ciao, {user_info['name']}!")
    render_campanella(user_info["name"], col_campanella)
    col_esci.button("Esci", on_click=logout, key="logout_principale", use_container_width=True)
    mostra_notifiche()
    _blocchi_menu, menu_cat = menu_per_utente(user_info)
    if user_info["role"] == "responsabile":
        _opzioni_modalita = modalita_responsabile(user_info)
        if st.session_state.get("resp_modalita") not in _opzioni_modalita:
            st.session_state["resp_modalita"] = _opzioni_modalita[0]
        disegna_menu_laterale(_blocchi_menu, menu_cat, st.session_state["resp_modalita"])
    else:
        disegna_menu_laterale(_blocchi_menu, menu_cat)

    # --- Pagine collegate (Collaudi, Ordini materiale): visibili a tutti, uguali per ogni ruolo ---
    # Prima si disegnano TUTTE le voci di menu, poi si apre la pagina attiva: altrimenti lo
    # st.stop() della prima pagina impedisce di disegnare la voce della seconda.
    if user_info["role"] == "admin" and _ERRORI_LINK:
        for _nome_file, _errore in _ERRORI_LINK.items():
            st.sidebar.warning(f"{_nome_file} non caricato: {_errore}")
    if collaudi_link is not None:
        collaudi_link.voce_menu(st.session_state.username)
    if ordini_link is not None:
        ordini_link.voce_menu(st.session_state.username)
    if collaudi_link is not None and collaudi_link.pagina_attiva():
        st.session_state["_ultima_pagina_vista"] = "Collaudi"
        collaudi_link.render_pagina(user_info, st.session_state.username, db_connect)
        st.stop()
    if ordini_link is not None and ordini_link.pagina_attiva():
        st.session_state["_ultima_pagina_vista"] = "Ordini materiale"
        ordini_link.render_pagina(user_info, st.session_state.username, db_connect)
        st.stop()

    # Le timbrature di tutti NON si caricano più qui, a ogni clic e per ogni pagina: la
    # pagina "Timbrature" personale non le usa (le sue servono solo quelle di oggi, vedi
    # carica_timbrature_utente_giorno) e ricaricare l'intero storico, dopo ogni
    # timbratura e ogni 30 secondi, era tra le cause della lentezza. Ogni ramo qui sotto
    # le carica con carica_dati_db() appena sa quale pagina deve mostrare.
    df = None
    _STATO_TIMBRATURA_RUN.clear()
    _STATO_TIMBRATURA_RUN_ATTIVO = True   # vedi _stato_timbratura_utente

    if user_info["role"] == "admin":

        admin_page = render_menu_a_categorie(menu_cat["admin_menu"], key_prefix="admin_menu", titolo_categoria="Sezione")
        st.session_state["_ultima_pagina_vista"] = admin_page
        # Lo storico completo delle timbrature serve solo alle pagine che lo usano: le altre
        # (home, trasferte, mappe, chi è dove) non lo caricano affatto.
        if admin_page not in PAGINE_ADMIN_SENZA_STORICO:
            df = carica_dati_db()

        if admin_page == PAGINA_HOME:
            render_home(user_info, "admin_menu", mostra_stato_personale=False, mostra_panoramica=True, approvazioni=True, azioni=[
                ("✅ Ferie e permessi da approvare", "🕒 Presenze", "Richieste ferie/permessi"),
                ("✏️ Correzioni da approvare", "🕒 Presenze", "Rettifiche timbrature"),
                ("➕ Programma una trasferta", "🧳 Trasferte", PAGINA_NUOVA_TRASFERTA),
                ("📍 Dove sono ora i dipendenti", "📍 Chi è dove", PAGINA_SITUAZIONE_SERVICE),
                ("🏭 Gestisci commesse", "🏭 Commesse", "Gestione Commesse"),
                ("🗺️ Mappa impianti", "🏭 Commesse", PAGINA_MAPPA_IMPIANTI),
            ])

        elif admin_page == "Dati e Presenze":
            st.subheader("📊 Pannello Amministrazione")

            user_names = get_user_names()
            selected_users = st.multiselect("Visualizza le timbrature di (nessuna selezione = tutti)", options=user_names, default=[])
            selected_period = st.date_input("Seleziona periodo", value=(datetime.date.today().replace(day=1), datetime.date.today()))
            if isinstance(selected_period, tuple):
                start_date, end_date = selected_period
            else:
                start_date = end_date = selected_period

            selected_month = st.selectbox("Seleziona mese", options=[f"{m} - {calendar.month_name[m]}" for m in range(1, 13)], index=datetime.date.today().month - 1)
            selected_year = st.number_input("Seleziona anno", min_value=2020, max_value=datetime.date.today().year + 1, value=datetime.date.today().year)
            selected_month_num = int(selected_month.split(" - ")[0])

            selected_user = selected_users  # lista vuota = tutti, un nome = singolo, più nomi = sottoinsieme

            df_filtrato = prepare_registro_for_export(df, selected_user=selected_user, start_date=start_date, end_date=end_date)
            if not selected_users:
                st.write("### Registro completo")
            elif len(selected_users) == 1:
                st.write(f"### Timbrature dal {start_date.isoformat()} al {end_date.isoformat()} per {selected_users[0]}")
            else:
                st.write(f"### Timbrature dal {start_date.isoformat()} al {end_date.isoformat()} per {len(selected_users)} dipendenti selezionati")

            if not df_filtrato.empty and df_filtrato["Dipendente"].nunique() > 1:
                colori_legenda = get_users_colors_map()
                legenda_html = " &nbsp; ".join(
                    f'<span style="background-color:{colori_legenda.get(dip, "#4fa8ff")}; '
                    f'color:{_testo_leggibile_su(colori_legenda.get(dip, "#4fa8ff"))}; '
                    f'padding:2px 8px; border-radius:4px;">{dip}</span>'
                    for dip in sorted(df_filtrato["Dipendente"].unique())
                )
                st.markdown(legenda_html, unsafe_allow_html=True)
                st.dataframe(evidenzia_dipendenti_per_colore(df_filtrato), use_container_width=True)
            else:
                st.dataframe(df_filtrato, use_container_width=True)

            gantt_df = build_gantt_segments(df_filtrato, selected_year, selected_month_num, user_name=None)
            if not gantt_df.empty:
                st.markdown("### Gantt presenze mensili")
                gantt_chart = alt.Chart(gantt_df).mark_bar().encode(
                    x="start:T", x2="end:T", y=alt.Y("Dipendente:N", sort=alt.EncodingSortField(field="Dipendente", order="ascending")),
                    color=alt.Color("Luogo:N"), tooltip=["Dipendente:N", "Data:T", "start:T", "end:T", "Luogo:N"]
                ).properties(height=40 * len(gantt_df["Dipendente"].unique()) + 100)
                st.altair_chart(gantt_chart, use_container_width=True)
            else:
                st.info("Nessun dato valido per il Gantt in questo mese.")

        elif admin_page == "Richieste ferie/permessi":
            render_richieste_ferie_hr(user_info, key_prefix="admin")

        elif admin_page == "Rettifiche timbrature":
            st.write("### 📝 Gestione Rettifiche Timbrature")
            rettifiche = carica_rettifiche()
            
            rettifiche_in_attesa = rettifiche[rettifiche["Stato"] == "In attesa"]
            if rettifiche_in_attesa.empty:
                st.info("Nessuna richiesta di rettifica in attesa.")
            else:
                st.dataframe(rettifiche_in_attesa, use_container_width=True)
                
                col_ret1, col_ret2 = st.columns(2)
                with col_ret1:
                    selected_rettifica = st.selectbox("Seleziona rettifica da approvare", rettifiche_in_attesa["ID"].tolist())
                    if st.button("✅ Approva"):
                        approva_rettifica(selected_rettifica, user_info["name"])
                        st.rerun()
                
                with col_ret2:
                    selected_rettifica_rifiuta = st.selectbox("Seleziona rettifica da rifiutare", rettifiche_in_attesa["ID"].tolist(), key="rifiuta")
                    if st.button("❌ Rifiuta"):
                        rifiuta_rettifica(selected_rettifica_rifiuta, user_info["name"])
                        st.rerun()
            
            st.markdown("---")
            st.subheader("Storico rettifiche")
            st.dataframe(rettifiche, use_container_width=True)

        elif admin_page == "Gestione Commesse":
            render_gestione_fasi_commessa(scope_area=None, allow_create_commessa=True, attore=st.session_state.username)
            st.markdown("---")
            render_gestione_template_fasi(scope_area=None, attore=st.session_state.username)

        elif admin_page == "Resoconto Commesse":
            render_resoconto_commesse(df, key_prefix="admin_resoconto")

        elif admin_page == "📅 Pianificazione":
            render_pianificazione_commessa(df, key_prefix="admin_pianificazione", puo_modificare=True)

        elif admin_page == "💰 Costi commesse":
            render_gestione_costi(df, key_prefix="admin_costi")

        elif admin_page == PAGINA_BI:
            render_bi_commesse(df, key_prefix="admin_bi")

        elif admin_page == PAGINA_POSIZIONI:
            render_posizioni_timbrature(user_info, key_prefix="admin_geo")

        elif admin_page == "Grafici e Classifiche":
            render_grafici_classifiche(df, key_prefix="admin_grafici")

        elif admin_page == "🛠️ Statistiche Assistenza":
            render_statistiche_assistenza(df, key_prefix="admin_assistenza")

        elif admin_page == "🗂️ Attività di reparto":
            render_attivita_reparto(df, key_prefix="admin_attivita", scope_area=None, attore=st.session_state.username)

        elif admin_page == "Cartellini dipendenti":
            render_risorse_umane(df, key_prefix="admin_hr")

        elif admin_page == "🌱 Sostenibilità (Smart Working)":
            render_sostenibilita(df, key_prefix="admin_sostenibilita")

        elif admin_page == "Gestione Utenti DB":
            st.write("### 👥 Aggiungi o Modifica Utenti nel Database")

            # Carica elenco utenti live per gestirli
            with db_connect() as conn:
                utenti_db = pd.read_sql("SELECT username, nome, email, role, area, posizione, categoria, livello, colore, data_assunzione, codice_fiscale, data_nascita, distanza_km FROM utenti", conn)

            livelli_disponibili = get_livelli_disponibili()

            user_action = st.radio("Seleziona azione", ["Visualizza tutti", "Aggiungi utente", "Modifica password/ruolo", "Elimina utente", "Livelli CCNL (ferie/permessi)"])

            if user_action == "Visualizza tutti":
                st.dataframe(utenti_db, use_container_width=True)

            elif user_action == "Aggiungi utente":
                new_username = st.text_input("Username (univoco)").lower().strip()
                new_name = st.text_input("Nome completo")
                new_email = st.text_input("Email", placeholder="nome@azienda.com", help="Serve per le email di richiesta ed esito di ferie, permessi e correzioni timbrature.").strip()
                new_password = st.text_input("Password", type="password")
                new_role = st.selectbox("Ruolo", ["user", "admin", "responsabile"])
                new_area = st.text_input("Area").strip()
                new_position = st.text_input("Posizione").strip()
                new_categoria = st.radio("Categoria", CATEGORIE_DIPENDENTE, index=CATEGORIE_DIPENDENTE.index(DEFAULT_CATEGORIA), horizontal=True, key="nuovo_utente_categoria",
                                         help="Operaio o impiegato: il costo orario cambia in base alla categoria (vedi 'Livelli CCNL').")
                new_level = st.selectbox("Livello CCNL", options=livelli_disponibili, help="Determina le ferie/permessi annuali maturati e, insieme alla categoria, il costo orario stimato (vedi 'Livelli CCNL' qui sotto).") if livelli_disponibili else ""
                new_hire_date = st.date_input("Data di assunzione", value=datetime.date.today(), key="new_user_hire_date", help="Usata per calcolare correttamente la maturazione di ferie e permessi dal mese di assunzione invece che da gennaio.")
                new_color = st.color_picker("Colore", value="#4fa8ff" if new_role != "responsabile" else "#2f5d62")

                if st.button("Salva nuovo utente nel DB"):
                    if not new_username or not new_password:
                        st.error("Username e Password sono obbligatori.")
                    elif not email_valida(new_email):
                        st.error("L'indirizzo email non sembra valido (es. nome@azienda.com).")
                    else:
                        try:
                            with db_connect() as conn:
                                c = conn.cursor()
                                c.execute("INSERT INTO utenti (username, nome, password, role, area, posizione, livello, colore, data_assunzione, email, categoria) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                                          (new_username, new_name, hash_password(new_password), new_role, new_area, new_position, new_level, new_color, new_hire_date.isoformat(), new_email, new_categoria))
                                conn.commit()
                            get_area_names.clear()
                            get_users_in_area.clear()
                            notifica_e_ricarica(f"Utente {new_name} aggiunto!")
                        except db_error_classes("IntegrityError"):
                            st.error("Errore: Questo username esiste già.")

            elif user_action == "Modifica password/ruolo":
                selected_username = st.selectbox("Seleziona username", utenti_db["username"].tolist())
                email_attuale = utenti_db.loc[utenti_db["username"] == selected_username, "email"].iloc[0] if selected_username in utenti_db["username"].tolist() else ""
                nuova_email = st.text_input("Email", value=email_attuale or "", key=f"modifica_email_{selected_username}",
                                            help="Serve per le email di richiesta ed esito di ferie, permessi e correzioni timbrature.").strip()
                new_password = st.text_input("Nuova password (lascia vuoto per non cambiare)", type="password")
                new_role = st.selectbox("Nuovo Ruolo", ["user", "admin", "responsabile"])
                livello_attuale = utenti_db.loc[utenti_db["username"] == selected_username, "livello"].iloc[0] if selected_username in utenti_db["username"].tolist() else ""
                opzioni_livello = livelli_disponibili if livelli_disponibili else [""]
                indice_livello = opzioni_livello.index(livello_attuale) if livello_attuale in opzioni_livello else 0
                categoria_attuale = categoria_valida(utenti_db.loc[utenti_db["username"] == selected_username, "categoria"].iloc[0]) if selected_username in utenti_db["username"].tolist() else DEFAULT_CATEGORIA
                new_categoria = st.radio("Categoria", CATEGORIE_DIPENDENTE, index=CATEGORIE_DIPENDENTE.index(categoria_attuale), horizontal=True,
                                         key=f"modifica_categoria_{selected_username}", help="Operaio o impiegato: il costo orario cambia in base alla categoria (vedi 'Livelli CCNL').")
                new_level = st.selectbox("Livello CCNL", options=opzioni_livello, index=indice_livello, key="modifica_livello_utente")
                data_assunzione_attuale = utenti_db.loc[utenti_db["username"] == selected_username, "data_assunzione"].iloc[0] if selected_username in utenti_db["username"].tolist() else ""
                try:
                    valore_data_assunzione = datetime.datetime.strptime(data_assunzione_attuale, "%Y-%m-%d").date() if data_assunzione_attuale else datetime.date.today()
                except (TypeError, ValueError):
                    valore_data_assunzione = datetime.date.today()
                new_hire_date = st.date_input("Data di assunzione", value=valore_data_assunzione, key="modifica_hire_date")
                new_color = st.color_picker("Nuovo colore", value="#4fa8ff")

                if st.button("Aggiorna utente"):
                    if not email_valida(nuova_email):
                        st.error("L'indirizzo email non sembra valido (es. nome@azienda.com).")
                    else:
                        with db_connect() as conn:
                            c = conn.cursor()
                            if new_password:
                                c.execute("UPDATE utenti SET password=?, role=?, livello=?, colore=?, data_assunzione=?, email=?, categoria=? WHERE username=?", (hash_password(new_password), new_role, new_level, new_color, new_hire_date.isoformat(), nuova_email, new_categoria, selected_username))
                            else:
                                c.execute("UPDATE utenti SET role=?, livello=?, colore=?, data_assunzione=?, email=?, categoria=? WHERE username=?", (new_role, new_level, new_color, new_hire_date.isoformat(), nuova_email, new_categoria, selected_username))
                            conn.commit()
                        get_area_names.clear()
                        get_users_in_area.clear()
                        notifica_e_ricarica("Utente aggiornato!")

            elif user_action == "Elimina utente":
                to_delete = st.selectbox("Utente da eliminare", [u for u in utenti_db["username"].tolist() if u != "admin"])
                if st.button("Elimina definitivamente"):
                    with db_connect() as conn:
                        c = conn.cursor()
                        c.execute("DELETE FROM utenti WHERE username=?", (to_delete,))
                        conn.commit()
                    get_area_names.clear()
                    get_users_in_area.clear()
                    notifica_e_ricarica("Utente eliminato dal database!")

            elif user_action == "Livelli CCNL (ferie/permessi)":
                st.write("#### 🏭 Ferie e permessi annuali per livello CCNL")
                st.caption("Nel settore metalmeccanico il livello determina normalmente l'inquadramento e la paga, non le ferie o i permessi: qui puoi comunque impostare i valori realmente in vigore in azienda per ciascun livello. I nuovi utenti maturano ferie/permessi in proporzione ai mesi trascorsi nell'anno, in base a questi valori.")
                livelli_dettaglio = get_livelli_ferie_permessi_dettaglio()
                if livelli_dettaglio.empty:
                    st.info("Nessun livello configurato.")
                else:
                    st.dataframe(livelli_dettaglio, use_container_width=True)

                st.markdown("**Aggiungi o modifica un livello**")
                modalita_livello = st.radio("Livello", ["Esistente", "Nuovo"], horizontal=True, key="livello_ccnl_mode") if livelli_disponibili else "Nuovo"
                if modalita_livello == "Esistente" and livelli_disponibili:
                    livello_sel = st.selectbox("Seleziona livello", options=livelli_disponibili, key="livello_ccnl_select")
                    ferie_attuali, permesso_attuali = get_ferie_permessi_per_livello(livello_sel)
                    costo_attuale = get_costo_orario_per_livello(livello_sel, "Impiegato")
                    costo_attuale_operaio = get_costo_orario_per_livello(livello_sel, "Operaio")
                else:
                    livello_sel = st.text_input("Nome nuovo livello (es. 2S)", key="livello_ccnl_nuovo").strip()
                    ferie_attuali, permesso_attuali = float(DEFAULT_FERIE_GIORNI), float(DEFAULT_PERMESSO_ORE)
                    costo_attuale = float(DEFAULT_COSTO_ORARIO)
                    costo_attuale_operaio = float(DEFAULT_COSTO_ORARIO)

                col_liv1, col_liv2, col_liv3, col_liv4 = st.columns(4)
                with col_liv1:
                    nuove_ferie_livello = st.number_input("Ferie (giorni/anno)", min_value=0.0, step=0.5, value=ferie_attuali, key=f"ferie_livello_{livello_sel}")
                with col_liv2:
                    nuovo_permesso_livello = st.number_input("Permesso/ROL (ore/anno)", min_value=0.0, step=1.0, value=permesso_attuali, key=f"permesso_livello_{livello_sel}")
                with col_liv3:
                    nuovo_costo_livello = st.number_input("Costo orario impiegato (€/h)", min_value=0.0, step=0.5, value=costo_attuale, key=f"costo_livello_{livello_sel}", help="Stima del costo orario aziendale per un IMPIEGATO di questo livello: usato per calcolare automaticamente il costo del personale in 'Grafici e Classifiche'. Non è un dato di paga ufficiale: personalizzalo in base ai costi reali (retribuzione, contributi, TFR, ecc.).")
                with col_liv4:
                    nuovo_costo_livello_operaio = st.number_input("Costo orario operaio (€/h)", min_value=0.0, step=0.5, value=costo_attuale_operaio, key=f"costo_livello_operaio_{livello_sel}",
                                                                  help="Come il costo dell'impiegato, ma per un OPERAIO di questo livello.")

                col_liv_btn1, col_liv_btn2 = st.columns(2)
                with col_liv_btn1:
                    if st.button("💾 Salva livello", key="btn_salva_livello"):
                        ok, errore = aggiorna_livello_ferie_permessi(livello_sel, nuove_ferie_livello, nuovo_permesso_livello, nuovo_costo_livello, nuovo_costo_livello_operaio)
                        if ok:
                            notifica_e_ricarica(f"Livello '{livello_sel}' salvato.")
                        else:
                            st.error(errore)
                with col_liv_btn2:
                    if modalita_livello == "Esistente" and livelli_disponibili and st.button("🗑️ Elimina livello", key="btn_elimina_livello"):
                        elimina_livello_ferie_permessi(livello_sel)
                        notifica_e_ricarica(f"Livello '{livello_sel}' eliminato. Gli utenti con questo livello useranno i valori di default aziendali.")

        if admin_page == PAGINA_NUOVA_TRASFERTA:
            render_nuova_trasferta(user_info["name"], key_prefix="admin")

        if admin_page == PAGINA_TRASFERTE_PROGRAMMATE:
            render_trasferte_programmate(key_prefix="admin", periodo="da_fare")

        if admin_page == PAGINA_TRASFERTE_EFFETTUATE:
            render_trasferte_programmate(key_prefix="admin_eff", periodo="effettuate")

        if admin_page == PAGINA_REPORT_RICEVUTI:
            render_report_interventi_ricevuti(key_prefix="admin")

        if admin_page == PAGINA_DISPONIBILITA_TEAM:
            render_disponibilita_team(key_prefix="admin")

        if admin_page == PAGINA_MAPPA_IMPIANTI:
            render_mappa_impianti(key_prefix="admin", puo_impostare_sede=True)

        if admin_page == PAGINA_MAPPA_IMPIANTI_VISTA:
            render_mappa_impianti_vista(key_prefix="admin")

        if admin_page == PAGINA_SITUAZIONE_SERVICE:
            render_situazione_service(key_prefix="admin")

        if df is not None and not df.empty and admin_page == "Dati e Presenze":
            st.markdown("---")
            export_df = prepare_registro_for_export(df, selected_user=selected_user, start_date=start_date, end_date=end_date)
            if not export_df.empty:
                col_export1, col_export2 = st.columns(2)
                with col_export1:
                    st.download_button("📥 ESPORTA REGISTRO IN CSV", data=export_df.to_csv(index=False).encode('utf-8'), file_name=f"registro_ore_{datetime.date.today()}.csv", mime="text/csv")
                
                with col_export2:
                    if PDF_AVAILABLE:
                        pdf_buffer = generate_pdf_report("Report Generale", start_date, end_date, export_df)
                        if pdf_buffer:
                            st.download_button("📄 ESPORTA REPORT PDF", data=pdf_buffer.getvalue(), file_name=f"rapporto_{datetime.date.today()}.pdf", mime="application/pdf")
                    else:
                        st.warning("⚠️ PDF non disponibile. Installa ReportLab: pip install reportlab")

    elif user_info["role"] == "responsabile":
        # --- LATO RESPONSABILE CON DOPPIO ACCESSO ---

        # Selettore principale: Mie funzioni vs Gestione Team (più Trasferte Service
        # se il responsabile fa parte dell'area Service)
        modalita = st.session_state["resp_modalita"]

        if modalita == "Mie funzioni personali":
            # *** REPLICA DELLA SEZIONE UTENTE PER IL RESPONSABILE ***
            dipendente_scelto = user_info["name"]
            # Chi è nell'area Service ha tutto ciò che riguarda le trasferte (anche il
            # proprio report intervento) nel menu unico della modalità "Trasferte Service".
            pagina_utente = render_menu_a_categorie(
                menu_cat["resp_personale_menu"], key_prefix="resp_personale_menu", titolo_categoria="Funzione personale")
            st.session_state["_ultima_pagina_vista"] = pagina_utente
            if pagina_utente not in ("Timbrature", PAGINA_HOME, PAGINA_MIO_REPARTO, PAGINA_SITUAZIONE_SERVICE, PAGINA_MAPPA_IMPIANTI_VISTA,
                                     "Profilo", "Richiesta ferie/permessi", "Richiesta rettifica"):
                df = carica_dati_db()

            if pagina_utente == PAGINA_HOME:
                azioni_resp = [
                    ("🕒 Timbra", "👤 Area personale", "Timbrature"),
                    ("✏️ Correzioni da approvare", "🕒 Presenze team", "Rettifiche timbrature", "Gestione Team", "resp_team_menu"),
                    ("👥 Il mio reparto", "📍 Chi è dove", PAGINA_MIO_REPARTO, "Gestione Team", "resp_team_menu"),
                    ("🌴 Chiedi ferie o permessi", "👤 Area personale", "Richiesta ferie/permessi"),
                ]
                if is_area_amministrazione(user_info["area"]):
                    azioni_resp.insert(1, ("✅ Ferie e permessi da approvare", "🧾 Risorse umane", "Richieste ferie/permessi", "👥 Risorse Umane", "resp_hr_menu"))
                render_home(user_info, "resp_personale_menu", azioni_resp, approvazioni=True,
                            profilo=("resp_personale_menu", "👤 Area personale", "Profilo"))

            elif pagina_utente == PAGINA_MIO_REPARTO:
                render_mio_reparto(user_info["area"], user_info["name"], key_prefix="resp_reparto")

            elif pagina_utente == "Profilo":
                st.subheader("👤 Profilo personale")
                st.write(f"**Nome:** {dipendente_scelto}")
                st.write(f"**Area:** {user_info['area']}")
                st.write(f"**Ruolo:** {user_info['role']}")
                render_email_profilo(st.session_state.username, dipendente_scelto, "resp")
                render_colore_profilo(st.session_state.username, dipendente_scelto, "resp")
                render_installa_app()
                st.markdown("---")
                with st.form("change_password_form_resp"):
                    new_pw = st.text_input("Nuova password", type="password")
                    if st.form_submit_button("Cambia password"):
                        if new_pw:
                            with db_connect() as conn:
                                c = conn.cursor()
                                c.execute("UPDATE utenti SET password=? WHERE username=?", (hash_password(new_pw), st.session_state.username))
                                conn.commit()
                            st.success("Password cambiata con successo!")
                st.markdown("---")
                render_area_personale(st.session_state.username, key_prefix="resp")
                    
            elif pagina_utente == "Timbrature":
                st.subheader(f"Area Timbratura: {dipendente_scelto}")
                luogo_scelto, dove_trasferta = render_selettore_luogo(dipendente_scelto, "resp_timbra")

                # Verifica stato dell'ultima timbratura per disabilitare pulsanti illogici
                last_action = get_last_timbratura(dipendente_scelto)
                clocked_in = is_clocked_in(dipendente_scelto)

                # Ingresso - disabilitato se c'è già un ingresso attivo
                ingresso_enabled = not clocked_in
                ingresso_help = "✅ Pronto" if ingresso_enabled else "❌ Hai già un ingresso attivo"

                # Uscita - disabilitato se non c'è un ingresso
                uscita_enabled = clocked_in
                uscita_help = "✅ Pronto" if uscita_enabled else "❌ Fai prima un ingresso"

                col1, col2 = st.columns(2)
                if col1.button("🚀 INGRESSO", use_container_width=True, disabled=not ingresso_enabled, help=ingresso_help):
                    registra_orario(dipendente_scelto, "Ingresso", luogo_scelto, dove_trasferta)
                if col2.button("🛑 USCITA", use_container_width=True, disabled=not uscita_enabled, help=uscita_help):
                    registra_orario(dipendente_scelto, "Uscita", luogo_scelto, dove_trasferta)

                st.markdown("---")
                st.subheader("☕ Pausa Pranzo")

                # Pausa - disabilitata se non c'è un ingresso attivo o se si è già in
                # pausa: si può timbrare la pausa anche con una fase aperta, senza
                # doverla chiudere prima (vedi is_pausa_attiva/get_fase_aperta).
                pausa_gia_attiva = is_pausa_attiva(dipendente_scelto)
                pausa_enabled = clocked_in and not pausa_gia_attiva
                fine_pausa_enabled = pausa_gia_attiva
                
                col_pausa1, col_pausa2 = st.columns(2)
                if col_pausa1.button("▶️ INIZIO PAUSA", use_container_width=True, disabled=not pausa_enabled, help="Inizia la pausa pranzo"):
                    registra_orario(dipendente_scelto, "Inizio Pausa", luogo_scelto, dove_trasferta)
                if col_pausa2.button("⏹️ FINE PAUSA", use_container_width=True, disabled=not fine_pausa_enabled, help="Termina la pausa pranzo"):
                    registra_orario(dipendente_scelto, "Fine Pausa", luogo_scelto, dove_trasferta)

                st.markdown("---")
                render_sezione_fase_lavorativa(dipendente_scelto, user_info, luogo_scelto, dove_trasferta, key_prefix="resp")

                st.markdown("---")
                st.write("Le tue timbrature di oggi:")
                st.dataframe(carica_timbrature_utente_giorno(dipendente_scelto, datetime.date.today()), use_container_width=True)
            
            elif pagina_utente == "Riepilogo personale":
                st.subheader("📊 Riepilogo Ore Lavorate")
                up_start = st.date_input("Inizio", value=datetime.date.today().replace(day=1), key="resp_up_start")
                up_end = st.date_input("Fine", value=datetime.date.today(), key="resp_up_end")
                
                if not df.empty:
                    df_user = df[df["Dipendente"] == dipendente_scelto]
                    df_user = prepare_registro_for_export(df_user, selected_user=dipendente_scelto, start_date=up_start, end_date=up_end)
                    hours_user = compute_daily_work(df_user)
                    hours_period = hours_user[(hours_user["Data"] >= up_start) & (hours_user["Data"] <= up_end)]
                    
                    if not hours_period.empty:
                        st.dataframe(hours_period, use_container_width=True)
                        st.metric("Totale ore", f"{hours_period['Ore_lavorate'].sum():.2f}h")
                    else:
                        st.info("Nessuna timbratura nel periodo.")
                        
                    render_dettaglio_commesse_periodo(df, up_start, up_end, dipendente_scelto)

                st.markdown("---")
                st.subheader("📥 Esportazione Rapporto")

                if st.button("Scarica report PDF"):
                    if PDF_AVAILABLE:
                        pdf_buffer = generate_pdf_report(f"Report {dipendente_scelto}", up_start, up_end, prepare_registro_for_export(df, selected_user=dipendente_scelto, start_date=up_start, end_date=up_end), df_ore_fasi_commessa=compute_ore_fasi_per_commessa(df, up_start, up_end, dipendente_scelto))
                        if pdf_buffer:
                            st.download_button("📄 SCARICA REPORT PDF", data=pdf_buffer.getvalue(), file_name=f"rapporto_{dipendente_scelto}_{up_end}.pdf", mime="application/pdf")
                    else:
                        st.info("ℹ️ Per abilitare i report PDF, installa: pip install reportlab")

            elif pagina_utente == "Report mensile":
                render_report_mensile(dipendente_scelto, df, key_prefix="resp")

            elif pagina_utente == "Le mie Commesse":
                render_le_mie_commesse(dipendente_scelto, user_info["area"], key_prefix="resp")

            elif pagina_utente == PAGINA_MAPPA_IMPIANTI_VISTA:
                render_mappa_impianti_vista(key_prefix="resp_personale")

            elif pagina_utente == PAGINA_REPORT_INTERVENTO:
                render_report_intervento(dipendente_scelto, df, key_prefix="resp")

            elif pagina_utente == "Richiesta ferie/permessi":
                st.subheader("Richiesta ferie / permessi")
                tipo_richiesta = st.radio("Tipo", ["Ferie", "Permesso"])
                data_inizio = st.date_input("Inizio")
                data_fine = st.date_input("Fine") if tipo_richiesta == "Ferie" else data_inizio
                ore_permesso = st.number_input("Ore", 0.5, 8.0, 0.5) if tipo_richiesta == "Permesso" else 8
                if tipo_richiesta == "Ferie":
                    st.caption(f"📅 Verranno scalati **{calculate_ferie_days(data_inizio, data_fine)}** giorni di ferie (sabati, domeniche e festivi non contano).")
                motivo = st.text_area("Motivo")
                
                if st.button("Invia richiesta"):
                    salva_richiesta(dipendente_scelto, tipo_richiesta, data_inizio, data_fine, ore_permesso, motivo, ruolo_richiedente=user_info["role"])
                    st.rerun()

                st.write("### Le tue richieste")
                st.caption(LEGENDA_COLORI_RICHIESTE)
                mie_richieste = carica_richieste()
                mie_richieste = mie_richieste[mie_richieste["Dipendente"] == dipendente_scelto]
                st.dataframe(evidenzia_richieste_per_stato(mie_richieste), use_container_width=True)

            elif pagina_utente == "Richiesta rettifica":
                st.subheader("📝 Richiesta Rettifica Timbratura")
                st.info("Hai dimenticato di timbrare? Chiedi la correzione: la approva il tuo responsabile di reparto (l'amministratore se non ne hai uno) e ricevi l'esito per email.")
                azione = st.selectbox("Azione", ["Ingresso", "Uscita", "Inizio fase", "Fine fase"])
                commessa_rett, fase_rett = render_selettore_fase_rettifica(azione, user_info["area"], "resp_rett")
                data_rettifica = st.date_input("Data da rettificare")
                ora_rettifica = st.time_input("Ora")
                motivo_rettifica = st.text_area("Motivo della rettifica")
                if st.button("Invia richiesta di rettifica"):
                    if salva_richiesta_rettifica(dipendente_scelto, azione, data_rettifica, ora_rettifica.isoformat(), motivo_rettifica, commessa_rett, fase_rett):
                        st.rerun()
                
                st.write("### Tutte le tue rettifiche")
                st.dataframe(carica_rettifiche()[carica_rettifiche()["Dipendente"] == dipendente_scelto], use_container_width=True)
        
        elif modalita == "Gestione Team":
            # *** SEZIONE GESTIONE TEAM (ORIGINALE DEL RESPONSABILE) ***
            st.subheader("📊 Pannello Responsabile - Gestione Team")

            area_responsabile = user_info["area"]
            dipendenti_area = get_users_in_area(area_responsabile)

            resp_page = render_menu_a_categorie(menu_cat["resp_team_menu"], key_prefix="resp_team_menu", titolo_categoria="Sezione team")
            st.session_state["_ultima_pagina_vista"] = resp_page
            if resp_page not in (PAGINA_MIO_REPARTO, PAGINA_DISPONIBILITA_TEAM, PAGINA_MAPPA_IMPIANTI_VISTA, "Richieste ferie/permessi", PAGINA_POSIZIONI):
                df = carica_dati_db()

            if resp_page == "Timbrature del team":
                st.subheader(f"📋 Timbrature - Area: {area_responsabile}")
                df_filtrato = df[df["Dipendente"].isin(dipendenti_area)] if not df.empty else pd.DataFrame()
                
                selected_dipendente = st.selectbox("Seleziona dipendente", dipendenti_area)
                selected_date = st.date_input("Seleziona data", value=datetime.date.today())
                
                if not df_filtrato.empty:
                    st.dataframe(get_day_records(df_filtrato, selected_date, user_name=selected_dipendente), use_container_width=True)
                else:
                    st.info("Nessun dato disponibile.")
            
            elif resp_page == PAGINA_POSIZIONI:
                render_posizioni_timbrature(user_info, key_prefix="resp_geo")

            elif resp_page == "Richieste ferie/permessi":
                st.subheader("🌴 Ferie e permessi del team")
                st.info("Le richieste di ferie e permessi vengono approvate da Risorse Umane (il richiedente riceve l'esito per email). Qui vedi cosa ha chiesto il tuo team.")
                richieste = carica_richieste()
                richieste_area = richieste[richieste["Dipendente"].isin(dipendenti_area)]
                # Richieste storiche ancora indirizzate a questo responsabile (prima del passaggio a Risorse Umane)
                richieste_da_approvare = richieste_area[(richieste_area["Stato"] == "In attesa") &
                                                        (richieste_area["Approvatore_Richiesto"] == user_info["name"])]
                if not richieste_da_approvare.empty:
                    st.markdown("**Richieste arretrate indirizzate a te**")
                    st.caption(LEGENDA_COLORI_RICHIESTE)
                    st.dataframe(evidenzia_richieste_per_stato(richieste_da_approvare), use_container_width=True)
                    selected_id = st.selectbox("Seleziona richiesta da gestire", richieste_da_approvare["ID"].tolist())
                    col1, col2 = st.columns(2)
                    if col1.button("✅ Approva"):
                        aggiorna_stato_richiesta(selected_id, "Approvato", deciso_da=user_info["name"])
                        notifica_e_ricarica("Richiesta approvata!")
                    if col2.button("❌ Rifiuta"):
                        aggiorna_stato_richiesta(selected_id, "Rifiutato", deciso_da=user_info["name"])
                        notifica_e_ricarica("Richiesta rifiutata.")
                st.markdown("**Richieste del team**")
                if richieste_area.empty:
                    st.info("Il tuo team non ha ancora fatto richieste.")
                else:
                    st.caption(LEGENDA_COLORI_RICHIESTE)
                    st.dataframe(evidenzia_richieste_per_stato(richieste_area), use_container_width=True)

                st.markdown("---")
                st.subheader("Saldo ferie e permessi - Team")
                st.caption(NOTA_SALDI_FERIE)
                st.dataframe(compute_leave_balances(richieste_area, year=datetime.date.today().year, area=area_responsabile), use_container_width=True)
            
            elif resp_page == "Rettifiche timbrature":
                st.subheader("✏️ Correzioni di timbratura da approvare")
                st.caption("Le richieste del tuo reparto arrivano anche per email. Approvando o rifiutando, il dipendente riceve l'esito per email.")
                rettifiche = carica_rettifiche()
                rettifiche_in_attesa = rettifiche_da_approvare(rettifiche, user_info, dipendenti_area)
                if rettifiche_in_attesa.empty:
                    st.success("✅ Nessuna correzione in attesa dal tuo team.")
                else:
                    st.dataframe(rettifiche_in_attesa, use_container_width=True)
                    col_ret1, col_ret2 = st.columns(2)
                    with col_ret1:
                        selected_rettifica = st.selectbox("Seleziona rettifica da approvare", rettifiche_in_attesa["ID"].tolist())
                        if st.button("✅ Approva"):
                            approva_rettifica(selected_rettifica, user_info["name"])
                            st.rerun()
                    with col_ret2:
                        selected_rettifica_rifiuta = st.selectbox("Seleziona rettifica da rifiutare", rettifiche_in_attesa["ID"].tolist(), key="rifiuta_resp")
                        if st.button("❌ Rifiuta"):
                            rifiuta_rettifica(selected_rettifica_rifiuta, user_info["name"])
                            st.rerun()
                storico = rettifiche[rettifiche["Dipendente"].isin(dipendenti_area)] if not rettifiche.empty else rettifiche
                if not storico.empty:
                    st.markdown("**Storico del team**")
                    st.dataframe(storico, use_container_width=True)
            
            elif resp_page == "Gestione fasi commessa":
                render_gestione_fasi_commessa(scope_area=area_responsabile, allow_create_commessa=False, attore=st.session_state.username)
                st.markdown("---")
                render_gestione_template_fasi(scope_area=area_responsabile, attore=st.session_state.username)

            elif resp_page == "Resoconto Commesse":
                render_resoconto_commesse(df, key_prefix="resp_resoconto", area=area_responsabile)

            elif resp_page == "Statistiche area":
                st.subheader(f"📊 Statistiche - Area {area_responsabile}")
                stat_start = st.date_input("Inizio periodo", value=datetime.date.today().replace(day=1))
                stat_end = st.date_input("Fine periodo", value=datetime.date.today())
                
                df_area = df[df["Dipendente"].isin(dipendenti_area)] if not df.empty else pd.DataFrame()
                hours_by_dipendente = compute_daily_work(df_area) if not df_area.empty else pd.DataFrame()
                
                if not hours_by_dipendente.empty:
                    hours_by_dipendente = hours_by_dipendente[(hours_by_dipendente["Data"] >= stat_start) & (hours_by_dipendente["Data"] <= stat_end)]
                    st.dataframe(hours_by_dipendente, use_container_width=True)
                else:
                    st.info("Nessun dato disponibile nel periodo selezionato.")

                st.markdown("---")
                st.subheader("📈 Produttività del tuo reparto")
                st.caption("Rapporto tra ore stimate e ore effettivamente lavorate sulle fasi delle commesse, nel periodo selezionato sopra. Sopra 100% = si è finito prima del previsto (bene); sotto 100% = si è sforato (male).")
                produttivita_dettaglio_resp = compute_produttivita_commesse(df, stat_start, stat_end)
                productivity_all_areas = compute_produttivita_per_area(produttivita_dettaglio_resp)
                ranking_info = get_area_productivity_ranking(productivity_all_areas, area_responsabile)
                if ranking_info is None:
                    st.info("Nessun dato sufficiente per calcolare la produttività del tuo reparto nel periodo selezionato.")
                else:
                    col_rank1, col_rank2, col_rank3 = st.columns(3)
                    col_rank1.metric("Il tuo reparto", f"{ranking_info['own_pct']:.1f}%")
                    col_rank2.metric("Media aziendale", f"{ranking_info['company_avg_pct']:.1f}%")
                    col_rank3.metric("Posizione in classifica", f"{ranking_info['position']}° su {ranking_info['total_areas']}")
                    if ranking_info["own_pct"] >= ranking_info["company_avg_pct"]:
                        st.success("Il tuo reparto è sopra la media aziendale in questo periodo.")
                    else:
                        st.info("Il tuo reparto è sotto la media aziendale in questo periodo.")

            elif resp_page == PAGINA_DISPONIBILITA_TEAM:
                render_disponibilita_team(area_default=area_responsabile, forza_area=True, key_prefix="resp")

            elif resp_page == PAGINA_MIO_REPARTO:
                render_mio_reparto(area_responsabile, user_info["name"], key_prefix="resp_team")

            elif resp_page == "🗂️ Attività di reparto":
                render_attivita_reparto(df, key_prefix="resp_attivita", scope_area=area_responsabile, attore=st.session_state.username)

            elif resp_page == PAGINA_MAPPA_IMPIANTI_VISTA:
                render_mappa_impianti_vista(key_prefix="resp_team")

            elif resp_page == "📅 Pianificazione":
                render_pianificazione_commessa(df, key_prefix="resp_pianificazione", puo_modificare=False,
                                               reparti_modificabili=[area_responsabile])

        elif modalita == "🧳 Trasferte Service":
            trasferte_page = render_menu_a_categorie(
                menu_cat["resp_trasferte_menu"], key_prefix="resp_trasferte_menu", titolo_categoria="Sezione Trasferte")
            st.session_state["_ultima_pagina_vista"] = trasferte_page

            if trasferte_page == PAGINA_NUOVA_TRASFERTA:
                render_nuova_trasferta(user_info["name"], key_prefix="resp_service")

            elif trasferte_page == PAGINA_TRASFERTE_PROGRAMMATE:
                render_trasferte_programmate(key_prefix="resp_service", periodo="da_fare")

            elif trasferte_page == PAGINA_TRASFERTE_EFFETTUATE:
                render_trasferte_programmate(key_prefix="resp_service_eff", periodo="effettuate")

            elif trasferte_page == PAGINA_STATISTICHE_ASSISTENZA:
                df = carica_dati_db()
                render_statistiche_assistenza(df, key_prefix="resp_assistenza")

            elif trasferte_page == PAGINA_REPORT_RICEVUTI:
                render_report_interventi_ricevuti(key_prefix="resp_service")

            elif trasferte_page == PAGINA_REPORT_INTERVENTO:
                df = carica_dati_db()
                render_report_intervento(user_info["name"], df, key_prefix="resp")

            elif trasferte_page == PAGINA_MAPPA_IMPIANTI:
                render_mappa_impianti(key_prefix="resp_service")

            elif trasferte_page == PAGINA_DISPONIBILITA_TEAM:
                render_disponibilita_team(key_prefix="resp_service")

            elif trasferte_page == PAGINA_SITUAZIONE_SERVICE:
                render_situazione_service(key_prefix="resp_personale")

        elif modalita == "👥 Risorse Umane":
            hr_page = render_menu_a_categorie(menu_cat["resp_hr_menu"], key_prefix="resp_hr_menu", titolo_categoria="Risorse umane")
            st.session_state["_ultima_pagina_vista"] = hr_page
            if hr_page == "Richieste ferie/permessi":
                render_richieste_ferie_hr(user_info, key_prefix="resp_hr")
            else:
                df = carica_dati_db()
                render_risorse_umane(df, key_prefix="resp_hr")

        elif modalita == "💰 Gestione Costi":
            costi_page = render_menu_a_categorie(menu_cat["resp_costi_menu"], key_prefix="resp_costi_menu", titolo_categoria="Sezione Costi")
            st.session_state["_ultima_pagina_vista"] = costi_page
            df = carica_dati_db()

            if costi_page == "💰 Costi commesse":
                render_gestione_costi(df, key_prefix="resp_costi")

            elif costi_page == "Resoconto Commesse":
                render_resoconto_commesse(df, key_prefix="resp_costi_resoconto")

            elif costi_page == "Grafici e Classifiche":
                render_grafici_classifiche(df, key_prefix="resp_grafici")

            elif costi_page == PAGINA_BI:
                render_bi_commesse(df, key_prefix="resp_bi")

            elif costi_page == "🌱 Sostenibilità (Smart Working)":
                render_sostenibilita(df, key_prefix="resp_sostenibilita")

    else:
        # --- LATO UTENTE ---
        dipendente_scelto = user_info["name"]
        # Sezioni (poche e con nomi semplici): si apre su "Timbra", la cosa che si fa più spesso.
        # Il Service ha in più le trasferte di tutti e dove sono i dipendenti; chi non è
        # Service vede "Rapporto di intervento" solo se ha almeno una trasferta.
        sono_service = is_area_service(user_info["area"])
        pagina_utente = render_menu_a_categorie(
            menu_cat["user_menu"], key_prefix="user_menu", titolo_categoria="Funzione utente")
        st.session_state["_ultima_pagina_vista"] = pagina_utente
        if pagina_utente not in ("Timbrature", PAGINA_HOME, PAGINA_MIO_REPARTO, PAGINA_SITUAZIONE_SERVICE, PAGINA_NUOVA_TRASFERTA, PAGINA_TRASFERTE_PROGRAMMATE, PAGINA_TRASFERTE_EFFETTUATE,
                                    PAGINA_REPORT_RICEVUTI, PAGINA_MAPPA_IMPIANTI, PAGINA_DISPONIBILITA_TEAM, PAGINA_MAPPA_IMPIANTI_VISTA,
                                    "Profilo", "Richiesta ferie/permessi", "Richiesta rettifica", "Richieste ferie/permessi"):
            df = carica_dati_db()

        if pagina_utente == PAGINA_HOME:
            azioni_utente = [("🕒 Timbra", "👤 Area personale", "Timbrature")]
            if sono_service:
                azioni_utente += [("➕ Programma una trasferta", "🧳 Trasferte", PAGINA_NUOVA_TRASFERTA),
                                  ("📍 Dove sono ora i dipendenti", "📍 Chi è dove", PAGINA_SITUAZIONE_SERVICE)]
            else:
                azioni_utente.append(("👥 Il mio reparto", "👥 Il mio reparto", PAGINA_MIO_REPARTO))
            azioni_utente += [("🌴 Chiedi ferie o permessi", "👤 Area personale", "Richiesta ferie/permessi"),
                              ("🏭 Le mie commesse", "👤 Area personale", "Le mie Commesse")]
            if is_area_amministrazione(user_info["area"]):
                azioni_utente.insert(1, ("✅ Ferie e permessi da approvare", "🧾 Risorse umane", "Richieste ferie/permessi"))
            render_home(user_info, "user_menu", azioni_utente, mostra_panoramica=sono_service, profilo=("user_menu", "👤 Area personale", "Profilo"),
                        approvazioni=True if is_area_amministrazione(user_info["area"]) else None)

        elif pagina_utente == PAGINA_MIO_REPARTO:
            render_mio_reparto(user_info["area"], user_info["name"], key_prefix="user_reparto")

        elif pagina_utente == "Profilo":
            st.subheader("👤 Profilo personale")
            st.write(f"**Nome:** {dipendente_scelto}")
            st.write(f"**Area:** {user_info['area']}")
            st.write(f"**Ruolo:** {user_info['role']}")
            render_email_profilo(st.session_state.username, dipendente_scelto, "user")
            render_colore_profilo(st.session_state.username, dipendente_scelto, "user")
            render_installa_app()
            st.markdown("---")
            with st.form("change_password_form"):
                new_pw = st.text_input("Nuova password", type="password")
                if st.form_submit_button("Cambia password"):
                    if new_pw:
                        with db_connect() as conn:
                            c = conn.cursor()
                            c.execute("UPDATE utenti SET password=? WHERE username=?", (hash_password(new_pw), st.session_state.username))
                            conn.commit()
                        st.success("Password cambiata con successo!")
            st.markdown("---")
            render_area_personale(st.session_state.username, key_prefix="user")

        elif pagina_utente == "Timbrature":
            st.subheader(f"Area Timbratura: {dipendente_scelto}")
            luogo_scelto, dove_trasferta = render_selettore_luogo(dipendente_scelto, "utente_timbra")

            # Verifica stato dell'ultima timbratura per disabilitare pulsanti illogici
            last_action = get_last_timbratura(dipendente_scelto)
            clocked_in = is_clocked_in(dipendente_scelto)

            # Ingresso - disabilitato se c'è già un ingresso attivo
            ingresso_enabled = not clocked_in
            ingresso_help = "✅ Pronto" if ingresso_enabled else "❌ Hai già un ingresso attivo"

            # Uscita - disabilitato se non c'è un ingresso
            uscita_enabled = clocked_in
            uscita_help = "✅ Pronto" if uscita_enabled else "❌ Fai prima un ingresso"

            col1, col2 = st.columns(2)
            if col1.button("🚀 INGRESSO", use_container_width=True, disabled=not ingresso_enabled, help=ingresso_help):
                registra_orario(dipendente_scelto, "Ingresso", luogo_scelto, dove_trasferta)
            if col2.button("🛑 USCITA", use_container_width=True, disabled=not uscita_enabled, help=uscita_help):
                registra_orario(dipendente_scelto, "Uscita", luogo_scelto, dove_trasferta)

            st.markdown("---")
            st.subheader("☕ Pausa Pranzo")

            # Pausa - disabilitata se non c'è un ingresso attivo o se si è già in
            # pausa: si può timbrare la pausa anche con una fase aperta, senza
            # doverla chiudere prima (vedi is_pausa_attiva/get_fase_aperta).
            pausa_gia_attiva = is_pausa_attiva(dipendente_scelto)
            pausa_enabled = clocked_in and not pausa_gia_attiva
            fine_pausa_enabled = pausa_gia_attiva
            
            col_pausa1, col_pausa2 = st.columns(2)
            if col_pausa1.button("▶️ INIZIO PAUSA", use_container_width=True, disabled=not pausa_enabled, help="Inizia la pausa pranzo"):
                registra_orario(dipendente_scelto, "Inizio Pausa", luogo_scelto, dove_trasferta)
            if col_pausa2.button("⏹️ FINE PAUSA", use_container_width=True, disabled=not fine_pausa_enabled, help="Termina la pausa pranzo"):
                registra_orario(dipendente_scelto, "Fine Pausa", luogo_scelto, dove_trasferta)

            st.markdown("---")
            render_sezione_fase_lavorativa(dipendente_scelto, user_info, luogo_scelto, dove_trasferta, key_prefix="utente")

            st.markdown("---")
            st.write("Le tue timbrature di oggi:")
            st.dataframe(carica_timbrature_utente_giorno(dipendente_scelto, datetime.date.today()), use_container_width=True)

        elif pagina_utente == "Riepilogo personale":
            richieste = carica_richieste()
            st.subheader("📊 Riepilogo personale: ferie, Gantt e statistiche")
            saldi_completi = compute_leave_balances(richieste, year=datetime.date.today().year)
            saldi_personali = saldi_completi[saldi_completi["Dipendente"] == dipendente_scelto]
            st.caption(NOTA_SALDI_FERIE)
            st.dataframe(saldi_personali, use_container_width=True)

            # Periodo per riepilogo personale
            st.markdown("---")
            st.write("### Visualizza attività nel tempo")
            up_start = st.date_input("Inizio", value=datetime.date.today().replace(day=1), key="up_start")
            up_end = st.date_input("Fine", value=datetime.date.today(), key="up_end")

            def build_user_gantt_local(df_all, start_date, end_date, user_name):
                dfn = normalize_datetime(df_all)
                if dfn.empty: return pd.DataFrame(columns=["Dipendente", "start", "end", "Data", "Luogo"])
                dfn = dfn[dfn["Dipendente"] == user_name]
                dfn = dfn[(dfn["Data"] >= start_date) & (dfn["Data"] <= end_date)]
                if dfn.empty: return pd.DataFrame(columns=["Dipendente", "start", "end", "Data", "Luogo"])
                rows = []
                for (user, date), group in dfn.groupby(["Dipendente", "Data"]):
                    group = group.sort_values("Timestamp")
                    ingressi = group[group["Azione"] == "Ingresso"]["Timestamp"]
                    uscite = group[group["Azione"] == "Uscita"]["Timestamp"]
                    if ingressi.empty or uscite.empty: continue
                    start = ingressi.iloc[0]; end = uscite.iloc[-1]
                    if pd.isna(start) or pd.isna(end) or end <= start: continue
                    luogo = ", ".join(sorted(set(group["Luogo"].astype(str).replace("nan", "-").tolist())))
                    rows.append({"Dipendente": user, "start": start, "end": end, "Data": date, "Luogo": luogo})
                return pd.DataFrame(rows)

            user_name = dipendente_scelto
            user_gantt = build_user_gantt_local(df, up_start, up_end, user_name)
            if user_gantt.empty:
                st.info("Nessuna attività registrata nel periodo selezionato.")
            else:
                st.markdown("**Gantt temporale**")
                gantt_chart_user = alt.Chart(user_gantt).mark_bar().encode(
                    x="start:T", x2="end:T", y=alt.Y("Data:T", axis=alt.Axis(title="Data")),
                    color=alt.Color("Luogo:N"), tooltip=["Dipendente:N", "Data:T", "start:T", "end:T", "Luogo:N"]
                ).properties(height=40 * len(user_gantt["Data"].unique()) + 100)
                st.altair_chart(gantt_chart_user, use_container_width=True)

                # Statistiche personali
                df_daily = compute_daily_work(df)
                df_user_daily = df_daily[(df_daily["Data"] >= up_start) & (df_daily["Data"] <= up_end) & (df_daily["Dipendente"] == user_name)]
                total_hours = round(df_user_daily["Ore_lavorate"].sum(), 2) if not df_user_daily.empty else 0.0
                days_worked = int(df_user_daily.shape[0])
                avg_hours = round(df_user_daily["Ore_lavorate"].mean(), 2) if days_worked else 0.0
                dfn_all = normalize_datetime(df)
                tmp = dfn_all[(dfn_all["Data"] >= up_start) & (dfn_all["Data"] <= up_end) & (dfn_all["Dipendente"] == user_name)]
                timbrature_count = tmp.shape[0]
                phases_started = tmp[tmp["Azione"] == "Inizio fase"].shape[0]

                st.markdown("**Statistiche riepilogo**")
                c1, c2, c3, c4 = st.columns(4)
                c1.metric("Ore totali", f"{total_hours}")
                c2.metric("Giorni lavorati", f"{days_worked}")
                c3.metric("Media ore/giorno", f"{avg_hours}")
                c4.metric("Timbrature/azioni", f"{timbrature_count}")

                render_dettaglio_commesse_periodo(df, up_start, up_end, user_name)

                st.markdown("---")
                st.subheader("📥 Esportazione Rapporto")
                if PDF_AVAILABLE:
                    pdf_buffer = generate_pdf_report(user_name, up_start, up_end, prepare_registro_for_export(df, selected_user=user_name, start_date=up_start, end_date=up_end), df_ore_fasi_commessa=compute_ore_fasi_per_commessa(df, up_start, up_end, user_name))
                    if pdf_buffer:
                        st.download_button("📄 SCARICA RAPPORTO PDF", data=pdf_buffer.getvalue(), file_name=f"rapporto_{user_name}_{datetime.date.today()}.pdf", mime="application/pdf")
                else:
                    st.info("ℹ️ Per abilitare i report PDF, installa: pip install reportlab")

        elif pagina_utente == "Report mensile":
            render_report_mensile(dipendente_scelto, df, key_prefix="user")

        elif pagina_utente == "Le mie Commesse":
            render_le_mie_commesse(dipendente_scelto, user_info["area"], key_prefix="user")

        elif pagina_utente == PAGINA_MAPPA_IMPIANTI_VISTA:
            render_mappa_impianti_vista(key_prefix="user")

        elif pagina_utente == "📅 Pianificazione":
            render_pianificazione_commessa(df, key_prefix="user_pianificazione", puo_modificare=False)

        elif pagina_utente == PAGINA_REPORT_INTERVENTO:
            render_report_intervento(dipendente_scelto, df, key_prefix="user")

        elif pagina_utente == PAGINA_REPORT_RICEVUTI:
            render_report_interventi_ricevuti(key_prefix="user_service")

        elif pagina_utente == PAGINA_NUOVA_TRASFERTA:
            render_nuova_trasferta(user_info["name"], key_prefix="user_service")

        elif pagina_utente == PAGINA_TRASFERTE_PROGRAMMATE:
            render_trasferte_programmate(key_prefix="user_service", periodo="da_fare")

        elif pagina_utente == PAGINA_TRASFERTE_EFFETTUATE:
            render_trasferte_programmate(key_prefix="user_service_eff", periodo="effettuate")

        elif pagina_utente == "🛠️ Statistiche Assistenza":
            render_statistiche_assistenza(df, key_prefix="user_assistenza")

        elif pagina_utente == PAGINA_MAPPA_IMPIANTI:
            render_mappa_impianti(key_prefix="user_service")

        elif pagina_utente == PAGINA_DISPONIBILITA_TEAM:
            render_disponibilita_team(key_prefix="user_service")

        elif pagina_utente == PAGINA_SITUAZIONE_SERVICE:
            render_situazione_service(key_prefix="user")

        elif pagina_utente == "Richieste ferie/permessi":
            render_richieste_ferie_hr(user_info, key_prefix="user_hr")

        elif pagina_utente == "Cartellini dipendenti":
            render_risorse_umane(df, key_prefix="user_hr")

        elif pagina_utente == "💰 Costi commesse":
            render_gestione_costi(df, key_prefix="user_costi")

        elif pagina_utente == "Resoconto Commesse":
            render_resoconto_commesse(df, key_prefix="user_costi_resoconto")

        elif pagina_utente == PAGINA_BI:
            render_bi_commesse(df, key_prefix="user_bi")

        elif pagina_utente == "Grafici e Classifiche":
            render_grafici_classifiche(df, key_prefix="user_grafici")

        elif pagina_utente == "🌱 Sostenibilità (Smart Working)":
            render_sostenibilita(df, key_prefix="user_sostenibilita")

        elif pagina_utente == "Richiesta ferie/permessi":
            st.subheader("Richiesta ferie / permessi")
            tipo_richiesta = st.radio("Tipo", ["Ferie", "Permesso"])
            data_inizio = st.date_input("Inizio")
            data_fine = st.date_input("Fine") if tipo_richiesta == "Ferie" else data_inizio
            ore_permesso = st.number_input("Ore", 0.5, 8.0, 0.5) if tipo_richiesta == "Permesso" else 8
            if tipo_richiesta == "Ferie":
                st.caption(f"📅 Verranno scalati **{calculate_ferie_days(data_inizio, data_fine)}** giorni di ferie (sabati, domeniche e festivi non contano).")
            motivo = st.text_area("Motivo")
            
            if st.button("Invia richiesta"):
                salva_richiesta(dipendente_scelto, tipo_richiesta, data_inizio, data_fine, ore_permesso, motivo, ruolo_richiedente="user")
                st.rerun()

            st.write("### Le tue richieste")
            st.caption(LEGENDA_COLORI_RICHIESTE)
            mie_richieste = carica_richieste()
            mie_richieste = mie_richieste[mie_richieste["Dipendente"] == dipendente_scelto]
            st.dataframe(evidenzia_richieste_per_stato(mie_richieste), use_container_width=True)

        elif pagina_utente == "Richiesta rettifica":
            st.subheader("📝 Richiesta Rettifica Timbratura")
            st.info("Hai dimenticato di timbrare? Chiedi la correzione: la approva il tuo responsabile di reparto (l'amministratore se non ne hai uno) e ricevi l'esito per email.")
            
            azione_rettifica = st.selectbox("Azione dimenticata", ["Ingresso", "Uscita", "Inizio fase", "Fine fase"])
            commessa_rett, fase_rett = render_selettore_fase_rettifica(azione_rettifica, user_info["area"], "user_rett")
            data_rettifica = st.date_input("Data della timbratura dimenticata")
            ora_rettifica = st.time_input("Ora della timbratura dimenticata")
            motivo_rettifica = st.text_area("Motivo della dimenticanza")
            
            if st.button("Invia richiesta di rettifica"):
                if salva_richiesta_rettifica(dipendente_scelto, azione_rettifica, data_rettifica, ora_rettifica.strftime("%H:%M:%S"), motivo_rettifica, commessa_rett, fase_rett):
                    st.rerun()
            
            st.write("### Le tue richieste di rettifica")
            rettifiche_utente = carica_rettifiche()[carica_rettifiche()["Dipendente"] == dipendente_scelto]
            if rettifiche_utente.empty:
                st.info("Nessuna richiesta di rettifica inviata.")
            else:
                st.dataframe(rettifiche_utente, use_container_width=True)   