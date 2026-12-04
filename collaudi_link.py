"""Collegamento Timbra -> Collaudi.

Pagina "🧪 Collaudi" di Timbra: per ogni commessa mostra se il collaudo è completato, la percentuale
e le statistiche di fine scheda (per ogni macchina), con i pulsanti che aprono l'app Collaudi già
autenticati (collegamento firmato con una chiave condivisa, valido 10 minuti).

Legge il database Turso di Collaudi in sola lettura, tramite la sua API HTTP (nessuna libreria in più).
Secrets di Timbra richiesti (in cima al file, come TURSO_DATABASE_URL):
    COLLAUDI_DATABASE_URL = "libsql://collaudi-....turso.io"
    COLLAUDI_AUTH_TOKEN   = "..."          # meglio un token di sola lettura
    COLLAUDI_APP_URL      = "https://....streamlit.app"
    COLLEGAMENTO_CHIAVE   = "..."          # la stessa chiave messa in Collaudi in [collegamento] chiave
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

FLAG_PAGINA = "_pagina_collaudi"
AREE_SCRITTURA = ["Automazione", "Ufficio Tecnico", "Produzione", "Service"]
NAVY = "#052341"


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
    return bool(_cfg("COLLAUDI_DATABASE_URL") and _cfg("COLLAUDI_AUTH_TOKEN"))


# ------------------------------------------------------------------ database di Collaudi (sola lettura)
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
    req = urllib.request.Request(_http_url(_cfg("COLLAUDI_DATABASE_URL")) + "/v2/pipeline", data=body, method="POST",
                                 headers={"Authorization": "Bearer " + _cfg("COLLAUDI_AUTH_TOKEN"),
                                          "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as r:
        data = json.loads(r.read().decode())
    res = data["results"][0]
    if res.get("type") != "ok":
        raise RuntimeError((res.get("error") or {}).get("message", "errore"))
    out = res["response"]["result"]
    cols = [c["name"] for c in out["cols"]]
    return [dict(zip(cols, (_valore(x) for x in row))) for row in out["rows"]]


@st.cache_data(ttl=60, show_spinner="Lettura dei collaudi…")
def carica_schede() -> list[dict]:
    rows = _query("SELECT id, commessa, cliente, macchina, tipo, luogo, stato, prop, finale, stats_json, "
                  "data_inizio, data_fine, updated_at FROM collaudi")
    for r in rows:
        r["stats"] = json.loads(r.pop("stats_json") or "{}")
        for k in ("commessa", "cliente", "macchina", "tipo", "luogo", "stato", "prop", "finale"):
            r[k] = r.get(k) or ""
    return rows


# ------------------------------------------------------------------ collegamento firmato
def _token(username: str) -> str:
    dati = f"{username}|{int(time.time())}".encode()
    sig = hmac.new(_cfg("COLLEGAMENTO_CHIAVE").encode(), dati, hashlib.sha256).hexdigest()
    return base64.urlsafe_b64encode(dati).decode().rstrip("=") + "." + sig


def link_collaudi(username: str | None = None, **params) -> str:
    base = _cfg("COLLAUDI_APP_URL").rstrip("/")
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
    """Pulsante '🧪 Collaudi' nel menu laterale di Timbra (stesso stile delle altre voci)."""
    st.sidebar.markdown('<span class="navv-titolo">Collaudi</span>', unsafe_allow_html=True)
    attiva = bool(st.session_state.get(FLAG_PAGINA))
    if st.sidebar.button("🧪 Collaudi", key="navv_collaudi", use_container_width=True,
                         type="primary" if attiva else "secondary"):
        st.session_state[FLAG_PAGINA] = True
        st.rerun()


def lascia_pagina():
    """Da chiamare quando si sceglie un'altra voce del menu di Timbra."""
    st.session_state.pop(FLAG_PAGINA, None)


def pagina_attiva() -> bool:
    return bool(st.session_state.get(FLAG_PAGINA))


# ------------------------------------------------------------------ pagina
_ORDINE_ESITO = {"COLLAUDO NEGATIVO": 3, "COLLAUDO CON RISERVE": 2, "COLLAUDO POSITIVO": 1}


def _riassunto(schede: list[dict]) -> dict:
    T = {k: sum((s["stats"] or {}).get(k, 0) for s in schede) for k in ("ver", "done", "ok", "acc", "nok", "open", "blk")}
    finali = [s["finale"] for s in schede if s["finale"]]
    chiuse = len(finali)
    if not schede:
        completato, esito = "—", ""
    elif chiuse == len(schede):
        completato = "✅ Sì"
        esito = max(finali, key=lambda x: _ORDINE_ESITO.get(x, 0))
    else:
        completato = "❌ No"
        esito = f"In corso ({chiuse} di {len(schede)} chiuse)" if chiuse else "In corso"
    T["pct"] = round(T["done"] / T["ver"] * 100) if T["ver"] else 0
    return dict(T, completato=completato, esito=esito, n=len(schede))


def _commesse_timbra(db_connect) -> list[dict]:
    with db_connect() as conn:
        c = conn.cursor()
        try:
            c.execute("SELECT nome, cliente, tipologia_impianto, stato FROM commesse")
            return [{"nome": r[0], "cliente": r[1] or "", "tipologia": r[2] or "", "stato": r[3] or ""} for r in c.fetchall()]
        except Exception:  # noqa: BLE001 - database senza colonna stato
            c.execute("SELECT nome, cliente, tipologia_impianto FROM commesse")
            return [{"nome": r[0], "cliente": r[1] or "", "tipologia": r[2] or "", "stato": ""} for r in c.fetchall()]


def _badge(esito: str) -> str:
    col = {"COLLAUDO POSITIVO": ("#e0f2e7", "#1b7440"), "COLLAUDO CON RISERVE": ("#fbeed2", "#8d5b00"),
           "COLLAUDO NEGATIVO": ("#fbe3df", "#b42318")}.get(esito, ("#eef3f8", "#5f6b78"))
    return (f'<span style="background:{col[0]};color:{col[1]};padding:3px 10px;border-radius:999px;'
            f'font-weight:700;font-size:.9rem">{esito or "Da chiudere"}</span>')


def render_pagina(user_info: dict, username: str, db_connect):
    st.subheader("🧪 Collaudi")
    scrive = puo_scrivere(user_info)
    st.caption("Puoi creare e compilare le schede di collaudo." if scrive else
               "Consultazione: le schede le compilano " + ", ".join(AREE_SCRITTURA) + ".")
    if not configurato():
        st.warning("Il collegamento con l'app Collaudi non è configurato: mancano COLLAUDI_DATABASE_URL e "
                   "COLLAUDI_AUTH_TOKEN nei Secrets di Timbra.")
        return
    url_app = link_collaudi(username)
    if url_app:
        st.link_button("Apri l'app Collaudi", url_app, type="primary")
    try:
        schede = carica_schede()
    except (urllib.error.URLError, RuntimeError, KeyError, ValueError) as e:
        st.error(f"Non riesco a leggere i collaudi: {e}")
        return
    commesse = {c["nome"]: c for c in _commesse_timbra(db_connect)}
    per_commessa: dict[str, list] = {}
    for s in schede:
        per_commessa.setdefault(s["commessa"], []).append(s)
    nomi = sorted(set(commesse) | set(per_commessa), key=lambda x: str(x), reverse=True)

    R = {n: _riassunto(per_commessa.get(n, [])) for n in nomi}
    con = [n for n in nomi if R[n]["n"]]
    m = st.columns(5)
    m[0].metric("Commesse con collaudo", len(con))
    m[1].metric("Collaudi completati", sum(1 for n in con if R[n]["completato"] == "✅ Sì"))
    m[2].metric("In corso", sum(1 for n in con if R[n]["completato"] == "❌ No"))
    m[3].metric("Con NOK", sum(1 for n in con if R[n]["nok"]))
    m[4].metric("Anomalie aperte", sum(R[n]["open"] for n in con))

    f = st.columns([3, 1.4])
    q = f[0].text_input("Cerca commessa", placeholder="Commessa o cliente", label_visibility="collapsed",
                        key="coll_cerca").strip().lower()
    solo = f[1].checkbox("Solo commesse con schede", value=True, key="coll_solo")
    vis = [n for n in nomi if (not solo or R[n]["n"]) and
           (not q or q in f"{n} {commesse.get(n, {}).get('cliente', '')} {per_commessa.get(n, [{}])[0].get('cliente', '')}".lower())]
    if not vis:
        st.info("Nessuna commessa da mostrare." if not solo else
                "Nessuna commessa ha ancora una scheda di collaudo. Togli “Solo commesse con schede” per vederle tutte.")
        return
    df = pd.DataFrame([{
        "Commessa": n,
        "Cliente": commesse.get(n, {}).get("cliente") or per_commessa.get(n, [{}])[0].get("cliente", ""),
        "Impianto": commesse.get(n, {}).get("tipologia", ""),
        "Schede": R[n]["n"], "Collaudo completato": R[n]["completato"], "Completamento": R[n]["pct"],
        "Verifiche": R[n]["ver"], "Eseguite": R[n]["done"], "OK / N.A.": R[n]["ok"], "Accettabili": R[n]["acc"],
        "NOK": R[n]["nok"], "Anomalie aperte": R[n]["open"], "Esito": R[n]["esito"],
    } for n in vis])
    st.dataframe(df, hide_index=True, use_container_width=True, height=min(560, 38 + 35 * len(df)),
                 column_config={"Completamento": st.column_config.ProgressColumn(
                     "Completamento", min_value=0, max_value=100, format="%d%%")})

    st.markdown("#### Dettaglio commessa")
    n = st.selectbox("Commessa", vis, key="coll_sel",
                     format_func=lambda x: " · ".join(v for v in [str(x), commesse.get(x, {}).get("cliente", ""),
                                                                  commesse.get(x, {}).get("tipologia", "")] if v))
    sch = sorted(per_commessa.get(n, []), key=lambda s: (s["macchina"], s["tipo"]))
    c = st.columns([1, 1, 3])
    if url_app:
        c[0].link_button("Apri in Collaudi", link_collaudi(username, commessa=n), use_container_width=True)
        if scrive:
            c[1].link_button("➕ Nuova scheda", link_collaudi(username, p="nuovo", commessa=n), use_container_width=True)
    if not sch:
        st.info("Questa commessa non ha ancora schede di collaudo." + (" Creane una per ogni macchina." if scrive else ""))
        return
    for s in sch:
        st_ = s["stats"] or {}
        with st.container(border=True):
            a, b, cc = st.columns([3, 2, 1.3])
            a.markdown(f"**{s['macchina'] or 'Macchina non indicata'}** · {s['tipo']}  \n"
                       f"<span style='color:#5a6b7d'>{s['stato']}"
                       f"{' · ' + s['luogo'] if s['luogo'] else ''}</span>", unsafe_allow_html=True)
            pct = round(st_.get("done", 0) / st_["ver"] * 100) if st_.get("ver") else 0
            b.progress(pct / 100, text=f"{pct}% · {st_.get('done', 0)} di {st_.get('ver', 0)} verifiche")
            b.markdown(_badge(s["finale"] or (("Proposto: " + s["prop"].replace("COLLAUDO ", "").lower()) if s["prop"] else "")),
                       unsafe_allow_html=True)
            if url_app:
                cc.link_button("Apri scheda", link_collaudi(username, c=s["id"], s="esito"), use_container_width=True)
            per = st_.get("per") or []
            if per:
                righe = [{"Sezione": f"{p.get('code', '')} · {p.get('title', '')}", "Verifiche": p.get("ver", 0),
                          "Eseguite": p.get("done", 0), "OK / N.A.": p.get("ok", 0), "Accettabili": p.get("acc", 0),
                          "NOK": p.get("nok", 0),
                          "Completamento": round(p["done"] / p["ver"] * 100) if p.get("ver") else None} for p in per]
                righe.append({"Sezione": "TOTALE", "Verifiche": st_.get("ver", 0), "Eseguite": st_.get("done", 0),
                              "OK / N.A.": st_.get("ok", 0), "Accettabili": st_.get("acc", 0), "NOK": st_.get("nok", 0),
                              "Completamento": pct})
                with st.expander("Statistiche della scheda"):
                    st.dataframe(pd.DataFrame(righe), hide_index=True, use_container_width=True,
                                 height=38 + 35 * len(righe),
                                 column_config={"Completamento": st.column_config.ProgressColumn(
                                     "Completamento", min_value=0, max_value=100, format="%d%%")})
                    st.caption(f"Anomalie: {st_.get('anom', 0)} totali, {st_.get('open', 0)} aperte, "
                               f"{st_.get('blk', 0)} bloccanti aperte.")
    st.caption("I dati si aggiornano ogni minuto.")
