# Timbra: collegamento con Collaudi

1. Copia `collaudi_link.py` nel repository di Timbra, accanto a `Timbra.py`.
2. Sostituisci `Timbra.py` con quello di questa cartella. Rispetto al tuo cambiano solo 4 punti
   (cerca "collaudi_link"): l'import, l'uscita dalla pagina Collaudi quando scegli un'altra voce,
   la voce evidenziata nel menu, e la voce/pagina "🧪 Collaudi" dopo il menu laterale.
3. Nei Secrets di Timbra aggiungi:

```toml
COLLAUDI_DATABASE_URL = "libsql://collaudi-<account>.turso.io"
COLLAUDI_AUTH_TOKEN = "..."    # token di sola lettura del database collaudi
COLLAUDI_APP_URL = "https://<indirizzo-collaudi>.streamlit.app"
COLLEGAMENTO_CHIAVE = "..."    # identica a [collegamento] chiave nei Secrets di Collaudi
```

Se `collaudi_link.py` manca, Timbra funziona come prima. Nessuna tabella di Timbra viene modificata.
