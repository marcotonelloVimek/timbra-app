"""Collegamento Timbra -> Ordini materiale (gemello di collaudi_link.py).

Pagina "📦 Ordini materiale" di Timbra: per ogni commessa mostra gli ordini di materiale (quanti, stato,
pezzi, ultimo aggiornamento), con i pulsanti che aprono l'app Ordini già autenticati (collegamento
firmato con la stessa chiave condivisa di Collaudi, valido 10 minuti).

Legge il database Turso di Ordini in sola lettura, tramite la sua API HTTP (nessuna libreria in più).
Secrets di Timbra richiesti (in cima al file, come TURSO_DATABASE_URL):
    ORDINI_DATABASE_URL = "libsql://ordini-....turso.io"
    ORDINI_AUTH_TOKEN   = "..."          # meglio un token di sola lettura
    ORDINI_APP_URL      = "https://....streamlit.app"
    COLLEGAMENTO_CHIAVE = "..."          # la stessa di Collaudi, messa anche in Ordini in [collegamento] chiave
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

import pandas as pd
import streamlit as st

FLAG_PAGINA = "_pagina_ordini"
FLAG_COLLAUDI = "_pagina_collaudi"  # quello di collaudi_link: una sola delle due pagine è aperta
AREE_SCRITTURA = ["Ufficio Tecnico", "Automazione", "Acquisti"]
AREE_STATO = ["Magazzino"]  # non fanno ordini, ma in Ordini segnano l'arrivo del materiale in sede  # chi fa gli ordini (oltre all'admin), diverso da Collaudi
STATI = ["Bozza", "Inviato", "Ricevuto parziale", "Ricevuto", "Annullato"]


# ------------------------------------------------------------------ configurazione
def _cfg(nome: str) -> str:
    v = os.getenv(nome, "")
    if not v:
        try:
            v = st.secrets.get(nome, "") or ""
        except Exception:  # noqa: BLE001 - nessun file secrets
            v = ""
    return str(v).strip()


def configurato() -> bool:
    return bool(_cfg("ORDINI_DATABASE_URL") and _cfg("ORDINI_AUTH_TOKEN"))


# ------------------------------------------------------------------ database di Ordini (sola lettura)
def _http_url(u: str) -> str:
    for a, b in (("libsql://", "https://"), ("wss://", "https://"), ("ws://", "http://")):
        if u.startswith(a):
            u = b + u[len(a):]
    return u.rstrip("/")


def _valore(v):
    t = v.get("type")
    if t == "null":
        return None
    if t == "integer":
        return int(v["value"])
    if t == "float":
        return float(v["value"])
    return v.get("value")


def _query(sql: str) -> list[dict]:
    body = json.dumps({"requests": [{"type": "execute", "stmt": {"sql": sql}}, {"type": "close"}]}).encode()
    req = urllib.request.Request(_http_url(_cfg("ORDINI_DATABASE_URL")) + "/v2/pipeline", data=body, method="POST",
                                 headers={"Authorization": "Bearer " + _cfg("ORDINI_AUTH_TOKEN"),
                                          "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as r:
        data = json.loads(r.read().decode())
    res = data["results"][0]
    if res.get("type") != "ok":
        raise RuntimeError((res.get("error") or {}).get("message", "errore"))
    out = res["response"]["result"]
    cols = [c["name"] for c in out["cols"]]
    return [dict(zip(cols, (_valore(x) for x in row))) for row in out["rows"]]


@st.cache_data(ttl=60, show_spinner="Lettura degli ordini…")
def carica_ordini() -> list[dict]:
    base = ("SELECT o.id, o.commessa, o.impianto, o.richiedente, o.stato, o.note, o.creato_il, o.modificato_il, {} "
            "COUNT(r.id) AS articoli, COALESCE(SUM(r.quantita), 0) AS pezzi "
            "FROM ordini o LEFT JOIN righe_ordine r ON r.ordine_id = o.id GROUP BY o.id")
    try:
        rows = _query(base.format("o.arrivato_il, o.nota_arrivo, "
                                  "COALESCE(SUM(MIN(COALESCE(r.qta_arrivata, 0), r.quantita)), 0) AS arrivati,"))
    except RuntimeError as e:  # archivio di Ordini non ancora aggiornato (senza data di arrivo)
        if "no such column" not in str(e).lower():
            raise
        rows = _query(base.format(""))
    for r in rows:
        for k in ("commessa", "impianto", "richiedente", "stato", "note", "creato_il", "modificato_il",
                  "arrivato_il", "nota_arrivo"):
            r[k] = r.get(k) or ""
    return rows


@st.cache_data(ttl=60, show_spinner=False)
def carica_righe(ids: tuple[int, ...]) -> list[dict]:
    """Materiale degli ordini indicati (per il dettaglio di una commessa)."""
    if not ids:
        return []
    elenco = ",".join(str(int(i)) for i in ids)
    try:
        return _query("SELECT ordine_id, gruppo, sezione, modello, codice, quantita, qta_arrivata, arrivato_il "
                      f"FROM righe_ordine WHERE ordine_id IN ({elenco}) ORDER BY ordine_id, id")
    except RuntimeError:  # archivio di Ordini senza gli arrivi per riga
        pass
    try:
        return _query("SELECT ordine_id, gruppo, sezione, modello, codice, quantita FROM righe_ordine "
                      f"WHERE ordine_id IN ({elenco}) ORDER BY ordine_id, id")
    except RuntimeError:  # archivio di Ordini non ancora aggiornato (manca la colonna gruppo)
        return _query("SELECT ordine_id, sezione, modello, codice, quantita FROM righe_ordine "
                      f"WHERE ordine_id IN ({elenco}) ORDER BY ordine_id, id")


# ------------------------------------------------------------------ collegamento firmato (come collaudi_link)
def _token(username: str) -> str:
    dati = f"{username}|{int(time.time())}".encode()
    sig = hmac.new(_cfg("COLLEGAMENTO_CHIAVE").encode(), dati, hashlib.sha256).hexdigest()
    return base64.urlsafe_b64encode(dati).decode().rstrip("=") + "." + sig


def link_ordini(username: str | None = None, **params) -> str:
    base = _cfg("ORDINI_APP_URL").rstrip("/")
    if not base:
        return ""
    q = {k: v for k, v in params.items() if v}
    if username and _cfg("COLLEGAMENTO_CHIAVE"):
        q["sso"] = _token(username)
    return base + "/" + (("?" + urllib.parse.urlencode(q)) if q else "")


def puo_scrivere(user_info: dict) -> bool:
    if str(user_info.get("role", "")).strip().lower() == "admin":
        return True
    return " ".join(str(user_info.get("area") or "").lower().split()) in {a.lower() for a in AREE_SCRITTURA}


# ------------------------------------------------------------------ menu
def voce_menu(username: str):
    """Pulsante '📦 Ordini materiale' nel menu laterale di Timbra (stesso stile delle altre voci)."""
    st.sidebar.markdown('<span class="navv-titolo">Ordini</span>', unsafe_allow_html=True)
    if st.sidebar.button("📦 Ordini materiale", key="navv_ordini", use_container_width=True,
                         type="primary" if pagina_attiva() else "secondary"):
        st.session_state[FLAG_PAGINA] = True
        st.session_state.pop(FLAG_COLLAUDI, None)   # si esce dalla pagina Collaudi
        st.rerun()


def lascia_pagina():
    """Da chiamare quando si sceglie un'altra voce del menu di Timbra."""
    st.session_state.pop(FLAG_PAGINA, None)


def pagina_attiva() -> bool:
    # se nel frattempo è stata aperta la pagina Collaudi, è quella la pagina attiva
    return bool(st.session_state.get(FLAG_PAGINA)) and not st.session_state.get(FLAG_COLLAUDI)


# ------------------------------------------------------------------ pagina
def _commesse_timbra(db_connect) -> list[dict]:
    with db_connect() as conn:
        c = conn.cursor()
        try:
            c.execute("SELECT nome, cliente, tipologia_impianto, stato FROM commesse")
            return [{"nome": r[0], "cliente": r[1] or "", "tipologia": r[2] or "", "stato": r[3] or ""} for r in c.fetchall()]
        except Exception:  # noqa: BLE001 - database senza colonna stato
            c.execute("SELECT nome, cliente, tipologia_impianto FROM commesse")
            return [{"nome": r[0], "cliente": r[1] or "", "tipologia": r[2] or "", "stato": ""} for r in c.fetchall()]


def _badge(stato: str) -> str:
    col = {"Bozza": ("#eef3f8", "#5f6b78"), "Inviato": ("#fbeed2", "#8d5b00"),
           "Ricevuto parziale": ("#e6eefb", "#1f4e9c"), "Ricevuto": ("#e0f2e7", "#1b7440"),
           "Annullato": ("#fbe3df", "#b42318")}.get(stato, ("#eef3f8", "#5f6b78"))
    return (f'<span style="background:{col[0]};color:{col[1]};padding:3px 10px;border-radius:999px;'
            f'font-weight:700;font-size:.9rem">{stato or "Bozza"}</span>')


# avanzamento di un ordine: bozza 0, inviato 1/3, poi i pezzi arrivati (segnati riga per riga dal magazzino)
_PESO = {"Bozza": 0.0, "Inviato": 1 / 3, "Ricevuto parziale": 2 / 3, "Ricevuto": 1.0}


def _avanzamento(o: dict) -> float:
    pezzi = int(o.get("pezzi") or 0)
    if o.get("arrivati") is None or o["stato"] in ("Bozza", "Annullato") or not pezzi:
        return _PESO.get(o["stato"], 0.0)  # archivio senza arrivi per riga
    return 1 / 3 + 2 / 3 * min(int(o["arrivati"] or 0), pezzi) / pezzi


def _riassunto(ordini: list[dict]) -> dict:
    vivi = [o for o in ordini if o["stato"] != "Annullato"]
    pezzi = sum(int(o["pezzi"] or 0) for o in vivi)
    R = {"n": len(ordini), "vivi": len(vivi), "articoli": sum(int(o["articoli"] or 0) for o in vivi), "pezzi": pezzi,
         "bozze": sum(1 for o in vivi if o["stato"] == "Bozza"),
         "ricevuti": sum(1 for o in vivi if o["stato"] == "Ricevuto"),
         "ultimo": max((o["modificato_il"] for o in ordini), default="")}
    # avanzamento pesato sui pezzi: un ordine grosso conta più di uno piccolo
    R["pct"] = round(sum(_avanzamento(o) * int(o["pezzi"] or 0) for o in vivi) / pezzi * 100) if pezzi else 0
    if not vivi:
        R["ordinato"], R["stato"] = "—", ("Annullato" if ordini else "")
    elif R["bozze"]:
        R["ordinato"] = "❌ No"
        R["stato"] = f"Da inviare ({R['bozze']} di {len(vivi)} in bozza)"
    else:
        R["ordinato"] = "✅ Sì"
        parziali = sum(1 for o in vivi if o["stato"] == "Ricevuto parziale")
        R["stato"] = "Ricevuto" if R["ricevuti"] == len(vivi) else \
            f"In arrivo ({R['ricevuti']} di {len(vivi)} ricevuti)" if R["ricevuti"] or parziali else "Inviato, in attesa"
    return R


def _per_gruppo(righe: list[dict]) -> list[dict]:
    g: dict[str, dict] = {}
    for r in righe:
        k = r.get("gruppo") or r.get("sezione") or "Altro"
        x = g.setdefault(k, {"Gruppo": k, "Articoli": 0, "Pezzi": 0})
        x["Articoli"] += 1
        x["Pezzi"] += int(r.get("quantita") or 0)
    return list(g.values())


def render_pagina(user_info: dict, username: str, db_connect):
    st.subheader("📦 Ordini materiale")
    scrive = puo_scrivere(user_info)
    magazzino = " ".join(str(user_info.get("area") or "").lower().split()) in {a.lower() for a in AREE_STATO}
    st.caption("Puoi creare gli ordini dalla lista utenze della commessa." if scrive else
               "Da «Apri ordine» segni, riga per riga, il materiale arrivato in sede (gli ordini li fanno "
               + ", ".join(AREE_SCRITTURA) + ")." if magazzino else
               "Consultazione: gli ordini li fanno " + ", ".join(AREE_SCRITTURA) + ".")
    if not configurato():
        st.warning("Il collegamento con l'app Ordini materiale non è configurato: mancano ORDINI_DATABASE_URL e "
                   "ORDINI_AUTH_TOKEN nei Secrets di Timbra.")
        return
    url_app = link_ordini(username)
    if url_app:
        st.link_button("Apri l'app Ordini materiale", url_app, type="primary")
    try:
        ordini = carica_ordini()
    except RuntimeError as e:
        if "no such table" not in str(e).lower():
            st.error(f"Non riesco a leggere gli ordini: {e}")
            return
        # database di Ordini ancora vuoto: le tabelle le crea l'app Ordini la prima volta che si apre
        ordini = []
        st.info("Nel database degli ordini non c'è ancora niente. Apri una volta l'app Ordini materiale: crea lei "
                "l'archivio. Se l'hai già aperta, controlla che nei Secrets di Ordini ci sia [turso] con lo stesso "
                "url e token messi qui in ORDINI_DATABASE_URL e ORDINI_AUTH_TOKEN (in Ordini, «Archivio e backup» "
                "deve dire «Archivio su Turso»).")
    except (urllib.error.URLError, KeyError, ValueError) as e:
        st.error(f"Non riesco a leggere gli ordini: {e}")
        return
    commesse = {c["nome"]: c for c in _commesse_timbra(db_connect)}
    per_commessa: dict[str, list] = {}
    for o in ordini:
        per_commessa.setdefault(o["commessa"], []).append(o)
    nomi = sorted(set(commesse) | set(per_commessa), key=lambda x: str(x), reverse=True)
    R = {n: _riassunto(per_commessa.get(n, [])) for n in nomi}
    con = [n for n in nomi if R[n]["n"]]

    m = st.columns(5)
    m[0].metric("Commesse con ordini", len(con))
    m[1].metric("Materiale tutto ordinato", sum(1 for n in con if R[n]["ordinato"] == "✅ Sì"))
    m[2].metric("Ordini da inviare", sum(R[n]["bozze"] for n in con))
    m[3].metric("Commesse con materiale arrivato", sum(1 for n in con if R[n]["stato"] == "Ricevuto"))
    m[4].metric("Pezzi ordinati", sum(R[n]["pezzi"] for n in con))

    f = st.columns([3, 1.4])
    q = f[0].text_input("Cerca commessa", placeholder="Commessa o cliente", label_visibility="collapsed",
                        key="ord_cerca").strip().lower()
    solo = f[1].checkbox("Solo commesse con ordini", value=True, key="ord_solo")
    vis = [n for n in nomi if (not solo or R[n]["n"]) and
           (not q or q in f"{n} {commesse.get(n, {}).get('cliente', '')} {per_commessa.get(n, [{}])[0].get('impianto', '')}".lower())]
    if not vis:
        st.info("Nessuna commessa da mostrare." if not solo else
                "Nessuna commessa ha ancora un ordine. Togli “Solo commesse con ordini” per vederle tutte.")
        return
    df = pd.DataFrame([{
        "Commessa": n,
        "Cliente": commesse.get(n, {}).get("cliente") or per_commessa.get(n, [{}])[0].get("impianto", ""),
        "Impianto": commesse.get(n, {}).get("tipologia", ""),
        "Ordini": R[n]["n"], "Materiale ordinato": R[n]["ordinato"], "Avanzamento": R[n]["pct"],
        "Articoli": R[n]["articoli"], "Pezzi": R[n]["pezzi"], "Stato": R[n]["stato"],
        "Ultima modifica": R[n]["ultimo"],
    } for n in vis])
    st.dataframe(df, hide_index=True, use_container_width=True, height=min(560, 38 + 35 * len(df)),
                 column_config={"Avanzamento": st.column_config.ProgressColumn(
                     "Avanzamento", min_value=0, max_value=100, format="%d%%",
                     help="Bozza 0% · inviato 33% · ricevuto in parte 67% · ricevuto 100%, pesato sui pezzi")})

    st.markdown("#### Dettaglio commessa")
    n = st.selectbox("Commessa", vis, key="ord_sel",
                     format_func=lambda x: " · ".join(v for v in [str(x), commesse.get(x, {}).get("cliente", ""),
                                                                  commesse.get(x, {}).get("tipologia", "")] if v))
    c = st.columns([1, 1.3, 2.7])
    if url_app:
        c[0].link_button("Apri in Ordini", link_ordini(username, p="storico", commessa=n), use_container_width=True)
        if scrive:
            c[1].link_button("➕ Ordine da lista utenze", link_ordini(username, p="lista", commessa=n),
                             use_container_width=True)
    ords = sorted(per_commessa.get(n, []), key=lambda o: o["modificato_il"], reverse=True)
    if not ords:
        st.info("Questa commessa non ha ancora ordini di materiale." +
                (" Crealo caricando la lista utenze." if scrive else ""))
        return
    try:
        righe = carica_righe(tuple(o["id"] for o in ords))
    except (urllib.error.URLError, RuntimeError, KeyError, ValueError) as e:
        righe = []
        st.warning(f"Non riesco a leggere il materiale degli ordini: {e}")
    per_ordine: dict[int, list] = {}
    for r in righe:
        per_ordine.setdefault(r["ordine_id"], []).append(r)

    # riepilogo del materiale di tutta la commessa (ordini non annullati)
    validi = {o["id"] for o in ords if o["stato"] != "Annullato"}
    tot = _per_gruppo([r for r in righe if r["ordine_id"] in validi])
    if tot:
        with st.expander(f"Materiale della commessa per gruppo · {R[n]['pezzi']} pezzi", expanded=True):
            st.dataframe(pd.DataFrame(tot), hide_index=True, use_container_width=True, height=38 + 35 * len(tot))

    for o in ords:
        with st.container(border=True):
            a, b, cc = st.columns([3, 2, 1.3])
            a.markdown(f"**Ordine #{o['id']}** · {o['articoli']} articoli, {o['pezzi']} pezzi  \n"
                       f"<span style='color:#5a6b7d'>{o['richiedente'] or ''}"
                       f"{' · ' + o['note'] if o['note'] else ''}</span>", unsafe_allow_html=True)
            pct = round(_avanzamento(o) * 100)
            arr = f" · arrivati {o['arrivati']} di {o['pezzi']} pezzi" if o.get("arrivati") is not None \
                and o["stato"] in ("Inviato", "Ricevuto parziale", "Ricevuto") else ""
            b.progress(pct / 100, text=f"{pct}%{arr} · modificato {o['modificato_il']}")
            b.markdown(_badge(o["stato"]) + (f"<span style='color:#5a6b7d'> arrivato tutto il {o['arrivato_il']}"
                                             "</span>" if o["arrivato_il"] else ""), unsafe_allow_html=True)
            if url_app:
                cc.link_button("Apri ordine", link_ordini(username, p="storico", commessa=n), use_container_width=True)
            mat = per_ordine.get(o["id"], [])
            if mat:
                with st.expander("Materiale dell'ordine"):
                    st.dataframe(pd.DataFrame(_per_gruppo(mat)), hide_index=True, use_container_width=True)
                    st.dataframe(pd.DataFrame([{"Gruppo": r.get("gruppo") or r.get("sezione") or "",
                                                "Modello": r.get("modello", ""), "Codice": r.get("codice", ""),
                                                "Qtà": r.get("quantita", 0),
                                                **({"Arrivati": r.get("qta_arrivata") or 0,
                                                    "Arrivato il": r.get("arrivato_il") or ""}
                                                   if "qta_arrivata" in r else {})} for r in mat]),
                                 hide_index=True, use_container_width=True, height=min(420, 38 + 35 * len(mat)))
    st.caption("I dati si aggiornano ogni minuto.")
