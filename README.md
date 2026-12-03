# Bot Telegram – Albo Ufficiale Poliba

Controlla ogni 15 minuti l'[Albo Ufficiale del Politecnico di Bari](https://titulus-poliba.cineca.it/albo/) e per ogni nuova pubblicazione ti manda su Telegram:

- numero, tipologia/ambito, ufficio, date di pubblicazione e oggetto;
- il **documento principale e gli allegati come file scaricabili** (i `.p7m` firmati vengono convertiti in PDF);
- i link al documento e all'albo (anche come pulsanti);
- un avviso quando una pubblicazione viene **annullata**.

Comandi del bot: `/start` (attiva le notifiche), `/ultimo` (ultima pubblicazione), `/stato`, `/stop`.

Gira gratis su **GitHub Actions**: non serve un server né tenere il PC acceso.

---

## Installazione (circa 5 minuti)

### 1. Crea il bot su Telegram
1. Apri [@BotFather](https://t.me/BotFather) → `/newbot` → scegli nome e username (es. `albo_poliba_davide_bot`).
2. Copia il **token** che ti restituisce (tipo `123456:ABC-...`). Non condividerlo.
3. Apri il tuo nuovo bot e scrivigli `/start`.

### 2. Crea il repository su GitHub
1. [github.com/new](https://github.com/new) → nome `albo-poliba-bot` → **Public** (su un repo pubblico i minuti di Actions sono illimitati; su uno privato i 2.000 minuti gratuiti al mese non bastano per un controllo ogni 15 minuti).
2. Carica i file. Con git:
   ```bash
   cd albo-poliba-bot
   git init && git add . && git commit -m "Bot albo Poliba"
   git branch -M main
   git remote add origin https://github.com/TUO-UTENTE/albo-poliba-bot.git
   git push -u origin main
   ```
   Dal browser: **Add file → Upload files** per `bot.py`, `requirements.txt` e `README.md`; poi **Add file → Create new file**, come nome scrivi `.github/workflows/albo.yml` e incolla il contenuto del file omonimo. Dal browser bisogna crearlo a mano perché la cartella `.github` è nascosta e di solito non viene caricata.

### 3. Inserisci il token
Repository → **Settings → Secrets and variables → Actions → New repository secret**
- Name: `TELEGRAM_TOKEN`
- Secret: il token di BotFather

### 4. Avvia
Tab **Actions** → (se richiesto) *I understand… enable workflows* → **Albo Poliba bot** → **Run workflow**.

Alla prima esecuzione il bot segna come già viste le pubblicazioni presenti e ti scrive "✅ Bot avviato". Da quel momento ricevi solo le novità. Scrivi `/ultimo` per vedere subito un esempio: la risposta arriva al controllo successivo, entro 15 minuti.

---

## Note
- **Tempi:** GitHub avvia i job programmati "circa" ogni 15 minuti; nelle ore di punta possono esserci ritardi di qualche minuto.
- **Chi riceve le notifiche:** chiunque scriva `/start` al bot. Per renderlo privato aggiungi il secret `TELEGRAM_CHAT_ID` con il tuo chat id (lo trovi in `state.json`, alla voce `subscribers`, dopo il primo `/start`). Puoi metterne più di uno, separati da virgola.
- **Stato:** `state.json` viene aggiornato e salvato nel repository dal workflow. Contiene solo le pubblicazioni già viste e i chat id iscritti; i chat id da soli non permettono di scriverti senza il token.
- **Limiti di Telegram:** i file sopra i 50 MB non si possono inviare come file; in quel caso resta il link.
- **Opzioni** (come variabili d'ambiente nel workflow): `SEND_FILES=0` invia solo i link; `MAX_NEW_PER_RUN` (default 25) limita gli invii per esecuzione.
- **Prova in locale:** `pip install -r requirements.txt && python bot.py`. Senza token stampa le ultime 3 pubblicazioni; con `TELEGRAM_TOKEN=... python bot.py` funziona come su GitHub.
- **Se il push dello stato fallisce:** Settings → Actions → General → *Workflow permissions* → **Read and write permissions**.
