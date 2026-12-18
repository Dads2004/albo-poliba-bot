#!/usr/bin/env python3
"""
Bot Telegram per l'Albo Ufficiale del Politecnico di Bari.

Ad ogni esecuzione (pensato per girare ogni 15 minuti, es. con GitHub Actions):
  1. legge i comandi ricevuti dal bot (/start, /stop, /ultimo, /stato);
  2. scarica l'albo (https://titulus-poliba.cineca.it/albo/);
  3. per ogni nuova pubblicazione invia un messaggio con le informazioni
     essenziali, il link e i file (documento principale + allegati);
  4. segnala le pubblicazioni annullate;
  5. salva lo stato in state.json.

Variabili d'ambiente:
  TELEGRAM_TOKEN     token del bot (da @BotFather)              [obbligatoria]
  TELEGRAM_CHAT_ID   uno o più chat id separati da virgola       [facoltativa]
                     se assente, riceve le notifiche chi scrive /start al bot
  ALBO_URL           default https://titulus-poliba.cineca.it/albo/
  STATE_FILE         default state.json
  MAX_NEW_PER_RUN    default 25 (le altre vengono inviate al giro successivo)
  SEND_FILES         default 1 (0 = solo messaggio con link, senza file)
  LISTEN_SECONDS     default 0; se > 0 dopo il controllo resta in ascolto dei comandi
                     per questi secondi, ricontrollando l'albo ogni RECHECK_SECONDS
"""
from __future__ import annotations

import html
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

ALBO_URL = os.environ.get("ALBO_URL", "https://titulus-poliba.cineca.it/albo/")
STATE_FILE = Path(os.environ.get("STATE_FILE", "state.json"))
TOKEN = os.environ.get("TELEGRAM_TOKEN", "").strip()
TG_API = os.environ.get("TELEGRAM_API", "https://api.telegram.org")
FIXED_CHATS = [c.strip() for c in os.environ.get("TELEGRAM_CHAT_ID", "").split(",") if c.strip()]
MAX_NEW_PER_RUN = int(os.environ.get("MAX_NEW_PER_RUN", "25"))
SEND_FILES = os.environ.get("SEND_FILES", "1") != "0"
LISTEN_SECONDS = int(os.environ.get("LISTEN_SECONDS", "0"))  # resta in ascolto dei comandi
RECHECK_SECONDS = int(os.environ.get("RECHECK_SECONDS", "300"))  # ricontrollo albo durante l'ascolto
START_TIME = time.time()
TG_MAX_UPLOAD = 49 * 1024 * 1024  # limite Bot API: 50 MB
UA = "Mozilla/5.0 (compatible; AlboPolibaBot/1.0)"

session = requests.Session()
session.headers["User-Agent"] = UA


def log(*a):
    print(time.strftime("[%H:%M:%S]"), *a, flush=True)


# --------------------------------------------------------------------------- #
# Parsing dell'albo
# --------------------------------------------------------------------------- #
@dataclass
class Atto:
    numero: str
    anno: str
    data_registrazione: str
    richiedente: str
    oggetto: str
    inizio: str
    fine: str
    tipologia: str
    ambito: str
    url: str | None
    allegati: list[tuple[str, str]] = field(default_factory=list)
    annullato: bool = False
    nota_annullamento: str = ""

    @property
    def key(self) -> str:
        return f"{self.anno}-{int(self.numero):06d}"


def _clean(s: str) -> str:
    return re.sub(r"\s+", " ", s or "").strip()


def parse_albo(page_html: str, base_url: str = ALBO_URL) -> list[Atto]:
    soup = BeautifulSoup(page_html, "html.parser")
    atti: list[Atto] = []
    for tr in soup.find_all("tr"):
        tds = tr.find_all("td", recursive=False)
        if len(tds) < 7:
            continue
        numero = _clean(tds[0].get_text())
        if not numero.isdigit():
            continue  # intestazione
        data_reg = _clean(tds[1].get_text())
        cella_ogg = tds[3]
        link_principale = None
        oggetto = ""
        allegati: list[tuple[str, str]] = []
        for a in cella_ogg.find_all("a", href=True):
            href = urljoin(base_url, a["href"])
            if a.find_parent("li") is not None:
                allegati.append((_clean(a.get_text()) or "allegato", href))
            elif link_principale is None:
                link_principale = href
                oggetto = _clean(a.get_text())
        if not oggetto:
            # atti annullati: l'oggetto non è un link
            first_span = cella_ogg.find("span")
            oggetto = _clean((first_span or cella_ogg).get_text())
        fine = _clean(tds[5].get_text())
        tip_amb = _clean(tds[6].get_text())
        tipologia, _, ambito = tip_amb.partition("/")
        annullato = "ANNULLAT" in fine.upper() or "error" in (tr.get("class") or [])
        anno_m = re.search(r"(\d{4})$", data_reg)
        atti.append(
            Atto(
                numero=numero,
                anno=anno_m.group(1) if anno_m else "0000",
                data_registrazione=data_reg,
                richiedente=_clean(tds[2].get_text()),
                oggetto=oggetto,
                inizio=_clean(tds[4].get_text()),
                fine="" if annullato else fine,
                tipologia=_clean(tipologia),
                ambito=_clean(ambito),
                url=link_principale,
                allegati=allegati,
                annullato=annullato,
                nota_annullamento=fine if annullato else "",
            )
        )
    return atti


def fetch_albo() -> list[Atto]:
    last_err = None
    for tentativo in range(3):
        try:
            r = session.get(ALBO_URL, timeout=60)
            r.raise_for_status()
            r.encoding = r.encoding or "utf-8"
            atti = parse_albo(r.text, ALBO_URL)
            if not atti:
                raise RuntimeError("nessuna pubblicazione trovata: la struttura della pagina è cambiata?")
            return atti
        except Exception as e:  # noqa: BLE001
            last_err = e
            log(f"errore lettura albo (tentativo {tentativo + 1}/3): {e}")
            time.sleep(5 * (tentativo + 1))
    raise RuntimeError(f"Albo non raggiungibile: {last_err}")


# --------------------------------------------------------------------------- #
# Stato
# --------------------------------------------------------------------------- #
def load_state() -> dict:
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except Exception as e:  # noqa: BLE001
            log(f"state.json illeggibile ({e}), riparto da zero")
    return {"initialized": False, "seen": {}, "subscribers": [], "update_offset": 0}


def save_state(state: dict) -> None:
    # tiene solo le chiavi degli ultimi ~3 anni per non far crescere il file
    min_year = int(time.strftime("%Y")) - 2
    # modifica il dizionario sul posto: chi ne tiene un riferimento (es. process) resta allineato
    for k in [k for k in state["seen"] if int(k[:4] or 0) < min_year]:
        del state["seen"][k]
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")


# --------------------------------------------------------------------------- #
# Telegram
# --------------------------------------------------------------------------- #
class TelegramError(Exception):
    pass


def tg(method: str, data: dict | None = None, files: dict | None = None, timeout: int = 120) -> dict:
    url = f"{TG_API}/bot{TOKEN}/{method}"
    for tentativo in range(5):
        try:
            r = session.post(url, data=data, files=files, timeout=timeout)
        except requests.RequestException as e:
            log(f"telegram {method}: errore di rete {e}")
            time.sleep(3 * (tentativo + 1))
            continue
        try:
            j = r.json()
        except ValueError:
            j = {"ok": False, "description": r.text[:200]}
        if j.get("ok"):
            return j.get("result")
        params = j.get("parameters") or {}
        if r.status_code == 429 and params.get("retry_after"):
            time.sleep(int(params["retry_after"]) + 1)
            continue
        if params.get("migrate_to_chat_id"):
            raise TelegramError(f"MIGRATE:{params['migrate_to_chat_id']}")
        if r.status_code >= 500:
            time.sleep(3 * (tentativo + 1))
            continue
        raise TelegramError(f"{method}: {r.status_code} {j.get('description')}")
    raise TelegramError(f"{method}: troppi tentativi falliti")


def chats(state: dict) -> list[str]:
    return FIXED_CHATS or [str(c) for c in state.get("subscribers", [])]


def h(s: str) -> str:
    return html.escape(s or "", quote=False)


def short_office(s: str) -> str:
    return re.sub(r"^POLITECNICO DI BARI\s*[-–]\s*", "", s, flags=re.I)


def format_atto(a: Atto) -> str:
    oggetto = a.oggetto if len(a.oggetto) <= 1200 else a.oggetto[:1200].rsplit(" ", 1)[0] + "…"
    righe = [
        f"🆕 <b>Albo Poliba · n. {h(a.numero)}/{h(a.anno)}</b>",
        "",
        f"📂 <b>{h(a.tipologia)}</b>" + (f" · {h(a.ambito)}" if a.ambito else ""),
        f"🏢 {h(short_office(a.richiedente))}",
        (f"❌ {h(a.nota_annullamento)}" if a.annullato
         else f"📅 In pubblicazione dal {h(a.inizio)} al {h(a.fine)}"),
        "",
        f"📝 {h(oggetto)}",
    ]
    if a.allegati:
        righe.append("")
        righe.append(f"📎 <b>Allegati ({len(a.allegati)})</b>")
        for nome, url in a.allegati[:20]:
            righe.append(f"• <a href=\"{h(url)}\">{h(nome)}</a>")
    righe.append("")
    if a.url:
        righe.append(f"🔗 <a href=\"{h(a.url)}\">Documento principale</a> · <a href=\"{h(ALBO_URL)}\">Albo</a>")
    else:
        righe.append(f"🔗 <a href=\"{h(ALBO_URL)}\">Albo</a>")
    testo = "\n".join(righe)
    return testo if len(testo) <= 4000 else testo[:3990] + "…"


def keyboard(a: Atto) -> str:
    row = []
    if a.url:
        row.append({"text": "📄 Apri documento", "url": a.url})
    row.append({"text": "🏛 Albo Poliba", "url": ALBO_URL})
    return json.dumps({"inline_keyboard": [row]})


def send_text(chat: str, text: str, reply_markup: str | None = None, reply_to: int | None = None) -> dict:
    data = {"chat_id": chat, "text": text, "parse_mode": "HTML", "disable_web_page_preview": "true"}
    if reply_markup:
        data["reply_markup"] = reply_markup
    if reply_to:
        data["reply_to_message_id"] = str(reply_to)
        data["allow_sending_without_reply"] = "true"
    return tg("sendMessage", data)


# --------------------------------------------------------------------------- #
# File
# --------------------------------------------------------------------------- #
def safe_name(s: str, maxlen: int = 80) -> str:
    s = re.sub(r"[\\/:*?\"<>|\r\n\t]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip(" .")
    return s[:maxlen].strip() or "documento"


def unwrap_p7m(data: bytes) -> bytes | None:
    """Estrae il contenuto da un file firmato .p7m (anche doppia busta)."""
    cur = data
    with tempfile.TemporaryDirectory() as td:
        for _ in range(4):
            if cur[:4] == b"%PDF":
                return cur
            src, dst = Path(td, "in"), Path(td, "out")
            src.write_bytes(cur)
            ok = False
            for inform in ("DER", "PEM"):
                for cmd in ("cms", "smime"):
                    p = subprocess.run(
                        ["openssl", cmd, "-verify", "-noverify", "-inform", inform, "-in", str(src), "-out", str(dst)],
                        capture_output=True,
                    )
                    if p.returncode == 0 and dst.exists() and dst.stat().st_size > 0:
                        ok = True
                        break
                if ok:
                    break
            if not ok:
                # alcune firme sono in base64 senza intestazioni PEM
                try:
                    import base64

                    dec = base64.b64decode(cur, validate=False)
                    if dec[:1] == b"\x30" and dec != cur:
                        cur = dec
                        continue
                except Exception:  # noqa: BLE001
                    pass
                return None
            cur = dst.read_bytes()
    return cur if cur[:4] == b"%PDF" else None


def download(url: str) -> tuple[bytes, str] | None:
    try:
        with session.get(url, timeout=120, stream=True) as r:
            r.raise_for_status()
            chunks, size = [], 0
            for c in r.iter_content(256 * 1024):
                size += len(c)
                if size > 200 * 1024 * 1024:
                    log(f"file troppo grande, salto: {url}")
                    return None
                chunks.append(c)
            return b"".join(chunks), r.headers.get("content-type", "")
    except Exception as e:  # noqa: BLE001
        log(f"download fallito {url}: {e}")
        return None


def prepare_file(nome: str, url: str) -> tuple[str, bytes, str] | None:
    """Restituisce (nome_file, contenuto, nota) pronto per Telegram."""
    got = download(url)
    if not got:
        return None
    data, _ctype = got
    nota = ""
    base = safe_name(re.sub(r"(\.p7m)+$", "", nome, flags=re.I))
    if data[:4] == b"%PDF":
        stem = re.sub(r"\.(pdf|docx?|odt|xlsx?|ods|rtf|txt)$", "", base, flags=re.I)
        filename = f"{stem}.pdf"
    elif data[:1] == b"\x30" or ".p7m" in url.lower() or nome.lower().endswith(".p7m"):
        inner = unwrap_p7m(data)
        if inner:
            stem = re.sub(r"\.(pdf)$", "", base, flags=re.I)
            filename, data, nota = f"{stem}.pdf", inner, "estratto dal file firmato .p7m"
        else:
            filename = base if base.lower().endswith(".p7m") else f"{base}.p7m"
            nota = "file firmato digitalmente (.p7m)"
    else:
        ext = Path(url.split("view=")[-1]).suffix or ".bin"
        filename = base if Path(base).suffix else f"{base}{ext}"
    if len(data) > TG_MAX_UPLOAD:
        log(f"{filename}: {len(data) // 1048576} MB, oltre il limite di Telegram")
        return None
    return filename, data, nota


def build_files(a: Atto) -> list[tuple[str, bytes, str, str]]:
    out = []
    if not SEND_FILES:
        return out
    elenco = []
    if a.url:
        elenco.append((f"Albo {a.numero}-{a.anno} {a.oggetto[:60]}", a.url, "Documento principale"))
    for i, (nome, url) in enumerate(a.allegati, 1):
        elenco.append((nome, url, f"Allegato {i}"))
    for nome, url, etichetta in elenco[:15]:
        f = prepare_file(nome, url)
        if f:
            out.append((f[0], f[1], f[2], etichetta))
        time.sleep(0.3)
    return out


def send_files(chat: str, files, reply_to: int | None, cache: dict) -> None:
    for filename, data, nota, etichetta in files:
        caption = f"{etichetta}" + (f" — {nota}" if nota else "")
        payload = {"chat_id": chat, "caption": caption}
        if reply_to:
            payload["reply_to_message_id"] = str(reply_to)
            payload["allow_sending_without_reply"] = "true"
        file_id = cache.get(filename)
        if file_id:  # stesso file già caricato per un'altra chat: riuso il file_id
            payload["document"] = file_id
            tg("sendDocument", payload)
        else:
            res = tg("sendDocument", payload, files={"document": (filename, data)})
            doc = (res or {}).get("document") or {}
            if doc.get("file_id"):
                cache[filename] = doc["file_id"]
        time.sleep(1.1)


# --------------------------------------------------------------------------- #
# Comandi del bot
# --------------------------------------------------------------------------- #
WELCOME = (
    "👋 Ciao! Da ora ti avviso di ogni nuova pubblicazione sull'"
    "<a href=\"{albo}\">Albo Ufficiale del Politecnico di Bari</a>.\n\n"
    "Controllo l'albo ogni 15 minuti circa e ti mando oggetto, ufficio, tipologia, date, "
    "link e file da scaricare.\n\n"
    "Comandi: /ultimo (ultima pubblicazione) · /stato · /stop"
)


def handle_updates(state: dict, atti: list[Atto] | None, poll: int = 0) -> None:
    try:
        updates = tg("getUpdates", {"offset": state.get("update_offset", 0), "timeout": poll,
                                    "allowed_updates": json.dumps(["message"])})
    except TelegramError as e:
        log(f"getUpdates: {e}")
        return
    subs = set(str(s) for s in state.get("subscribers", []))
    for u in updates or []:
        state["update_offset"] = u["update_id"] + 1
        msg = u.get("message") or {}
        text = (msg.get("text") or "").strip()
        chat_id = str((msg.get("chat") or {}).get("id", ""))
        if not chat_id or not text.startswith("/"):
            continue
        cmd = text.split()[0].split("@")[0].lower()
        allowed = not FIXED_CHATS or chat_id in FIXED_CHATS
        try:
            if not allowed:
                send_text(chat_id, "Questo bot è privato.")
                continue
            if cmd == "/start":
                subs.add(chat_id)
                send_text(chat_id, WELCOME.format(albo=h(ALBO_URL)))
            elif cmd == "/stop":
                subs.discard(chat_id)
                send_text(chat_id, "🔕 Notifiche disattivate. Scrivi /start per riattivarle.")
            elif cmd == "/stato":
                ultimo = max(atti, key=lambda x: x.key) if atti else None
                send_text(
                    chat_id,
                    f"✅ Bot attivo.\nPubblicazioni in albo: {len(atti or [])}\n"
                    + (f"Ultima: n. {ultimo.numero}/{ultimo.anno} del {ultimo.data_registrazione}\n" if ultimo else "")
                    + f"Ultimo controllo: {time.strftime('%d/%m/%Y %H:%M', time.localtime())}",
                )
            elif cmd == "/ultimo" and atti:
                ultimo = max((x for x in atti if not x.annullato), key=lambda x: x.key)
                m = send_text(chat_id, format_atto(ultimo), keyboard(ultimo))
                send_files(chat_id, build_files(ultimo), m.get("message_id"), {})
        except TelegramError as e:
            log(f"risposta a {chat_id} fallita: {e}")
    state["subscribers"] = sorted(subs)


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #
def main() -> int:
    os.environ.setdefault("TZ", "Europe/Rome")
    try:
        time.tzset()
    except AttributeError:
        pass

    state = load_state()
    atti = fetch_albo()
    log(f"albo letto: {len(atti)} pubblicazioni")

    if not TOKEN:
        log("TELEGRAM_TOKEN mancante: modalità prova, stampo le ultime 3 pubblicazioni")
        for a in sorted(atti, key=lambda x: x.key)[-3:]:
            print("-" * 60)
            print(format_atto(a))
        return 0

    handle_updates(state, atti)
    seen: dict = state.setdefault("seen", {})

    if not state.get("initialized"):
        for a in atti:
            seen[a.key] = {"a": a.annullato}
        state["initialized"] = True
        log(f"prima esecuzione: {len(atti)} pubblicazioni segnate come già viste")
        for chat in chats(state):
            try:
                send_text(chat, f"✅ Bot avviato. Monitoro l'albo ({len(atti)} pubblicazioni attuali): "
                                "da ora ti scrivo a ogni nuova pubblicazione. Usa /ultimo per vedere l'ultima.")
            except TelegramError as e:
                log(f"{chat}: {e}")
        save_state(state)
    else:
        process(state, atti)

    listen(state, atti)
    save_state(state)
    return 0


def process(state: dict, atti: list[Atto]) -> None:
    """Invia le nuove pubblicazioni e gli annullamenti."""
    seen: dict = state.setdefault("seen", {})
    destinatari = chats(state)
    nuovi = sorted((a for a in atti if a.key not in seen), key=lambda x: x.key)
    if not destinatari:
        log("nessun destinatario: scrivi /start al bot o imposta TELEGRAM_CHAT_ID")
        save_state(state)
        return

    log(f"nuove pubblicazioni: {len(nuovi)}")
    errori = 0
    for a in nuovi[:MAX_NEW_PER_RUN]:
        files = [] if a.annullato else build_files(a)
        cache: dict = {}
        consegnato = False
        for chat in list(destinatari):
            try:
                m = send_text(chat, format_atto(a), keyboard(a))
                consegnato = True
                send_files(chat, files, m.get("message_id"), cache)
            except TelegramError as e:
                errori += 1
                log(f"invio n.{a.numero} a {chat} fallito: {e}")
                if "blocked" in str(e) or "chat not found" in str(e):
                    state["subscribers"] = [s for s in state.get("subscribers", []) if s != chat]
        if consegnato:
            seen[a.key] = {"a": a.annullato}
        save_state(state)

    # annullamenti di pubblicazioni già notificate
    for a in atti:
        prev = seen.get(a.key)
        if prev is not None and a.annullato and not prev.get("a"):
            testo = (f"❌ <b>Pubblicazione annullata</b> · n. {h(a.numero)}/{h(a.anno)}\n"
                     f"{h(a.nota_annullamento)}\n\n📝 {h(a.oggetto[:600])}")
            for chat in destinatari:
                try:
                    send_text(chat, testo)
                except TelegramError as e:
                    log(f"{chat}: {e}")
            prev["a"] = True

    save_state(state)
    if len(nuovi) > MAX_NEW_PER_RUN:
        log(f"{len(nuovi) - MAX_NEW_PER_RUN} pubblicazioni rimandate al prossimo giro")
    if errori:
        log(f"invii falliti: {errori}")


def listen(state: dict, atti: list[Atto]) -> None:
    """Resta in ascolto dei comandi (long polling) fino a LISTEN_SECONDS dall'avvio."""
    if LISTEN_SECONDS <= 0:
        return
    fine = START_TIME + LISTEN_SECONDS
    prossimo_controllo = time.time() + RECHECK_SECONDS
    log(f"in ascolto dei comandi per {int(fine - time.time())} s")
    while (resto := fine - time.time()) > 5:
        t0 = time.time()
        handle_updates(state, atti, poll=int(min(50, resto - 3)))
        save_state(state)
        if time.time() >= prossimo_controllo:
            try:
                atti[:] = fetch_albo()
                process(state, atti)
            except Exception as e:  # noqa: BLE001
                log(f"ricontrollo albo fallito: {e}")
            prossimo_controllo = time.time() + RECHECK_SECONDS
        if time.time() - t0 < 1:
            time.sleep(1)

if __name__ == "__main__":
    sys.exit(main())
