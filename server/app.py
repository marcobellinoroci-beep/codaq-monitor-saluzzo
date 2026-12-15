"""CodaQ Monitor - backend multi-utente (SMS Skebby + Web Push opzionale).

Ogni dispositivo/persona ha un proprio utente (id + token casuali salvati nel browser).
Tutte le tabelle stanno nello schema PostgreSQL "codaq": le tabelle di altri schemi
(es. ricarica-ev in "public") non vengono mai toccate.

Variabili d'ambiente: DATABASE_URL, SKEBBY_USERNAME, SKEBBY_PASSWORD,
VAPID_PRIVATE_KEY, VAPID_PUBLIC_KEY, CRON_SECRET, ALLOWED_ORIGIN.
"""
import asyncio
import base64
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import time
import unicodedata
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Optional
from zoneinfo import ZoneInfo

import httpx
import psycopg
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from psycopg.rows import dict_row
from pydantic import BaseModel, Field

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("codaq")

ROME = ZoneInfo("Europe/Rome")
CQ_API = os.environ.get("CQ_API_URL", "https://service.codaq.it/api/webbook/service/list")
SKEBBY_BASE = os.environ.get("SKEBBY_API_URL", "https://api.skebby.it/API/v1.0/REST/")
SKEBBY_MESSAGE_TYPE = os.environ.get("SKEBBY_MESSAGE_TYPE", "TI")
ALLOWED_ORIGIN = os.environ.get("ALLOWED_ORIGIN", "https://marcobellinoroci-beep.github.io")
PAGES_URL = "https://marcobellinoroci-beep.github.io/codaq-monitor-saluzzo/"
VAPID_SUBJECT = os.environ.get("VAPID_SUBJECT", PAGES_URL)

FREQUENCIES = {"1", "10", "30", "60", "120", "morning", "day"}
OTP_TTL_MIN = 10
OTP_MAX_ATTEMPTS = 5
OTP_MAX_PER_PHONE_DAY = 3
OTP_MAX_PER_USER_DAY = 5
OTP_MIN_INTERVAL_SEC = 60
OTP_GLOBAL_PER_DAY = int(os.environ.get("OTP_GLOBAL_PER_DAY", "50"))

app = FastAPI(title="CodaQ Monitor API", docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[ALLOWED_ORIGIN],
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "Authorization"],
    max_age=600,
)


def env(name, default=""):
    v = os.environ.get(name)
    return v.strip() if v and v.strip() else default


def now_utc():
    return datetime.now(timezone.utc)


def mask_phone(p):
    p = str(p or "")
    if len(p) < 7:
        return "***"
    return p[:3] + "*" * (len(p) - 6) + p[-3:]


def sha(s):
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


# ---------------- DB ----------------

SCHEMA_SQL = """
CREATE SCHEMA IF NOT EXISTS codaq;
CREATE TABLE IF NOT EXISTS codaq.users (
  id TEXT PRIMARY KEY,
  token_hash TEXT NOT NULL,
  site_id INTEGER,
  site_name TEXT,
  service TEXT,
  frequency TEXT NOT NULL DEFAULT '1',
  active BOOLEAN NOT NULL DEFAULT FALSE,
  paused BOOLEAN NOT NULL DEFAULT FALSE,
  phone TEXT,
  phone_verified BOOLEAN NOT NULL DEFAULT FALSE,
  push_subscription JSONB,
  last_signature TEXT NOT NULL DEFAULT '',
  last_checked_at TIMESTAMPTZ,
  last_notified_at TIMESTAMPTZ,
  last_channel TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS codaq.otp (
  id BIGSERIAL PRIMARY KEY,
  user_id TEXT NOT NULL REFERENCES codaq.users(id) ON DELETE CASCADE,
  phone TEXT NOT NULL,
  code_hash TEXT NOT NULL,
  expires_at TIMESTAMPTZ NOT NULL,
  attempts INTEGER NOT NULL DEFAULT 0,
  used BOOLEAN NOT NULL DEFAULT FALSE,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS otp_phone_idx ON codaq.otp(phone, created_at);
CREATE INDEX IF NOT EXISTS otp_user_idx ON codaq.otp(user_id, created_at);
ALTER TABLE codaq.users ALTER COLUMN frequency SET DEFAULT '1';
ALTER TABLE codaq.users ADD COLUMN IF NOT EXISTS day_window TEXT NOT NULL DEFAULT '3';
CREATE TABLE IF NOT EXISTS codaq.rate (
  key TEXT PRIMARY KEY,
  window_start TIMESTAMPTZ NOT NULL DEFAULT now(),
  count INTEGER NOT NULL DEFAULT 0
);
"""

_schema_ready = False


@contextmanager
def db():
    url = env("DATABASE_URL")
    if not url:
        raise HTTPException(status_code=503, detail="Database non configurato")
    conn = psycopg.connect(url, row_factory=dict_row, connect_timeout=15)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def ensure_schema():
    global _schema_ready
    if _schema_ready:
        return
    with db() as conn:
        conn.execute(SCHEMA_SQL)
    _schema_ready = True


# ---------------- helpers ----------------

def normalize_phone(raw):
    s = re.sub(r"[\s.\-()/]", "", str(raw or ""))
    if s.startswith("00"):
        s = "+" + s[2:]
    if re.fullmatch(r"3\d{8,9}", s):
        s = "+39" + s
    if re.fullmatch(r"39\d{9,10}", s):
        s = "+" + s
    # Cellulari italiani: +39 seguito da 3 e 8 o 9 cifre.
    if not re.fullmatch(r"\+393\d{8,9}", s):
        return None
    return s


def get_user(conn, authorization):
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Autenticazione mancante")
    parts = authorization[7:].strip().split(".", 1)
    if len(parts) != 2:
        raise HTTPException(status_code=401, detail="Autenticazione non valida")
    uid, token = parts
    row = conn.execute("SELECT * FROM codaq.users WHERE id=%s", (uid,)).fetchone()
    if not row or not hmac.compare_digest(row["token_hash"], sha(token)):
        raise HTTPException(status_code=401, detail="Autenticazione non valida")
    return row


def iso(dt):
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z") if dt else None


def public_user(u):
    return {
        "user_id": u["id"],
        "site_id": u["site_id"],
        "site_name": u["site_name"],
        "service": u["service"],
        "frequency": u["frequency"],
        "day_window": (u.get("day_window") or DEFAULT_DAY_WINDOW),
        "active": u["active"],
        "paused": u["paused"],
        "phone_masked": mask_phone(u["phone"]) if u["phone"] else None,
        "phone_verified": bool(u["phone_verified"]),
        "push_enabled": bool(u["push_subscription"]),
        "last_checked_at": iso(u["last_checked_at"]),
        "last_notified_at": iso(u["last_notified_at"]),
        "last_channel": u["last_channel"],
    }


def bump_rate(conn, key, limit, window_seconds):
    """Conta le richieste per chiave in una finestra. Ritorna False se oltre il limite."""
    row = conn.execute("SELECT * FROM codaq.rate WHERE key=%s FOR UPDATE", (key,)).fetchone()
    now = now_utc()
    if not row or (now - row["window_start"]).total_seconds() > window_seconds:
        conn.execute(
            "INSERT INTO codaq.rate(key, window_start, count) VALUES (%s, %s, 1) "
            "ON CONFLICT (key) DO UPDATE SET window_start=EXCLUDED.window_start, count=1",
            (key, now),
        )
        return True
    if row["count"] >= limit:
        return False
    conn.execute("UPDATE codaq.rate SET count=count+1 WHERE key=%s", (key,))
    return True


def client_ip(request: Request):
    fwd = request.headers.get("x-forwarded-for", "")
    return (fwd.split(",")[0].strip() if fwd else (request.client.host if request.client else "?")) or "?"


# ---------------- SMS / push ----------------

async def skebby_send(numbers, message):
    username = env("SKEBBY_USERNAME")
    password = env("SKEBBY_PASSWORD")
    if not username or not password:
        log.warning("Skebby non configurato: SMS non inviato")
        return False
    base = SKEBBY_BASE if SKEBBY_BASE.endswith("/") else SKEBBY_BASE + "/"
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            r = await client.get(base + "login", auth=(username, password), headers={"Content-Type": "application/json"})
            if r.status_code != 200:
                log.warning("Login Skebby non riuscito (HTTP %s)", r.status_code)
                return False
            parts = r.text.strip().split(";")
            if len(parts) < 2:
                log.warning("Risposta login Skebby non valida")
                return False
            body = {"message": message, "message_type": SKEBBY_MESSAGE_TYPE, "recipient": list(numbers), "returnCredits": False}
            sender = env("SKEBBY_SENDER")
            if sender:
                body["sender"] = sender
            s = await client.post(base + "sms", json=body, headers={"user_key": parts[0].strip(), "Session_key": parts[1].strip()})
            data = {}
            try:
                data = s.json()
            except Exception:
                pass
            if s.status_code == 201 and data.get("result") == "OK":
                log.info("SMS inviato a %s", ", ".join(mask_phone(n) for n in numbers))
                return True
            log.warning("Invio SMS non riuscito (HTTP %s)", s.status_code)
            return False
    except Exception as err:
        log.warning("Errore Skebby (%s)", type(err).__name__)
        return False


def ascii_clean(s):
    s = unicodedata.normalize("NFD", str(s or ""))
    s = "".join(c for c in s if unicodedata.category(c) != "Mn")
    return "".join(c for c in s if 32 <= ord(c) < 127)


def build_alert_sms(service, place, slots, first_book):
    text = "CodaQ: posto libero %s %s, %d %s" % (
        ascii_clean(service).upper(), ascii_clean(place), slots, "posto" if slots == 1 else "posti")
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})", str(first_book or ""))
    if m:
        text += ", primo %s/%s %s:%s" % (m.group(3), m.group(2), m.group(4), m.group(5))
    text += ". Prenota: book.codaq.it"
    return text[:160]


def send_push(subscription, payload):
    priv = env("VAPID_PRIVATE_KEY")
    if not priv or not subscription:
        return False
    try:
        from pywebpush import webpush, WebPushException
        webpush(
            subscription_info=subscription,
            data=json.dumps(payload),
            vapid_private_key=priv,
            vapid_claims={"sub": VAPID_SUBJECT},
            ttl=3600,
        )
        return True
    except Exception as err:
        code = getattr(getattr(err, "response", None), "status_code", None)
        log.warning("Invio push non riuscito%s (%s)", (" (HTTP %s)" % code) if code else "", type(err).__name__)
        return "gone" if code in (404, 410) else False


# ---------------- models ----------------

class SettingsIn(BaseModel):
    site_id: Optional[int] = None
    site_name: str = Field(min_length=1, max_length=200)
    service: str = Field(min_length=1, max_length=200)
    frequency: str = "1"
    active: bool = True
    # Giorni da controllare: today | tomorrow | 3 | 7 | all. None = non cambiare.
    day_window: Optional[str] = None


class PhoneIn(BaseModel):
    phone: str = Field(min_length=5, max_length=30)


class VerifyIn(BaseModel):
    phone: str = Field(min_length=5, max_length=30)
    code: str = Field(min_length=4, max_length=10)


class PushIn(BaseModel):
    subscription: Optional[dict] = None


# ---------------- routes ----------------

@app.get("/health")
def health():
    return {"ok": True}


@app.post("/api/register")
def register(request: Request):
    ensure_schema()
    with db() as conn:
        if not bump_rate(conn, "register:" + sha(client_ip(request))[:16], 20, 3600):
            raise HTTPException(status_code=429, detail="Troppe richieste, riprova più tardi")
        uid = secrets.token_hex(8)
        token = secrets.token_urlsafe(32)
        conn.execute("INSERT INTO codaq.users(id, token_hash) VALUES (%s, %s)", (uid, sha(token)))
        u = conn.execute("SELECT * FROM codaq.users WHERE id=%s", (uid,)).fetchone()
    out = public_user(u)
    out["token"] = token
    return out


@app.get("/api/me")
def me(authorization: Optional[str] = Header(None)):
    ensure_schema()
    with db() as conn:
        u = get_user(conn, authorization)
    return public_user(u)


@app.put("/api/settings")
def settings(body: SettingsIn, authorization: Optional[str] = Header(None)):
    ensure_schema()
    freq = body.frequency if body.frequency in FREQUENCIES else "1"
    with db() as conn:
        u = get_user(conn, authorization)
        old_window = u.get("day_window") or DEFAULT_DAY_WINDOW
        window = body.day_window if body.day_window in DAY_WINDOWS else old_window
        changed = (u["site_id"], u["site_name"], (u["service"] or "").lower(), old_window) != (body.site_id, body.site_name, body.service.lower(), window)
        conn.execute(
            "UPDATE codaq.users SET site_id=%s, site_name=%s, service=%s, frequency=%s, active=%s, day_window=%s, "
            "last_signature = CASE WHEN %s THEN '' ELSE last_signature END, last_checked_at = CASE WHEN %s THEN NULL ELSE last_checked_at END, "
            "updated_at=now() WHERE id=%s",
            (body.site_id, body.site_name.strip(), body.service.strip(), freq, body.active, window, changed, changed, u["id"]),
        )
        u = conn.execute("SELECT * FROM codaq.users WHERE id=%s", (u["id"],)).fetchone()
    return public_user(u)


@app.post("/api/phone/send-code")
async def send_code(body: PhoneIn, request: Request, authorization: Optional[str] = Header(None)):
    ensure_schema()
    phone = normalize_phone(body.phone)
    if not phone:
        raise HTTPException(status_code=400, detail="Numero non valido: inserisci un cellulare italiano (es. 333 1234567)")
    code = "%06d" % secrets.randbelow(1000000)
    with db() as conn:
        u = get_user(conn, authorization)
        if not bump_rate(conn, "otp-ip:" + sha(client_ip(request))[:16], 10, 86400):
            raise HTTPException(status_code=429, detail="Troppi codici richiesti, riprova domani")
        day_ago = now_utc() - timedelta(days=1)
        n_phone = conn.execute("SELECT count(*) AS n FROM codaq.otp WHERE phone=%s AND created_at > %s", (phone, day_ago)).fetchone()["n"]
        if n_phone >= OTP_MAX_PER_PHONE_DAY:
            raise HTTPException(status_code=429, detail="Hai già richiesto il numero massimo di codici oggi per questo numero")
        n_user = conn.execute("SELECT count(*) AS n FROM codaq.otp WHERE user_id=%s AND created_at > %s", (u["id"], day_ago)).fetchone()["n"]
        if n_user >= OTP_MAX_PER_USER_DAY:
            raise HTTPException(status_code=429, detail="Hai già richiesto il numero massimo di codici oggi")
        n_all = conn.execute("SELECT count(*) AS n FROM codaq.otp WHERE created_at > %s", (day_ago,)).fetchone()["n"]
        if n_all >= OTP_GLOBAL_PER_DAY:
            raise HTTPException(status_code=429, detail="Limite giornaliero di codici raggiunto, riprova domani")
        last = conn.execute("SELECT created_at FROM codaq.otp WHERE user_id=%s ORDER BY created_at DESC LIMIT 1", (u["id"],)).fetchone()
        if last and (now_utc() - last["created_at"]).total_seconds() < OTP_MIN_INTERVAL_SEC:
            raise HTTPException(status_code=429, detail="Attendi un minuto prima di richiedere un altro codice")
        conn.execute("UPDATE codaq.otp SET used=TRUE WHERE user_id=%s AND used=FALSE", (u["id"],))
        conn.execute(
            "INSERT INTO codaq.otp(user_id, phone, code_hash, expires_at) VALUES (%s, %s, %s, %s)",
            (u["id"], phone, sha(u["id"] + ":" + code), now_utc() + timedelta(minutes=OTP_TTL_MIN)),
        )
        uid = u["id"]
    ok = await skebby_send([phone], "CodaQ Monitor: il tuo codice di verifica e' %s. Scade tra 10 minuti." % code)
    if not ok:
        with db() as conn:
            conn.execute("UPDATE codaq.otp SET used=TRUE WHERE user_id=%s AND used=FALSE", (uid,))
        raise HTTPException(status_code=502, detail="Invio SMS non riuscito, riprova più tardi")
    return {"ok": True, "phone_masked": mask_phone(phone), "expires_in_minutes": OTP_TTL_MIN}


@app.post("/api/phone/verify")
def verify(body: VerifyIn, authorization: Optional[str] = Header(None)):
    ensure_schema()
    phone = normalize_phone(body.phone)
    code = re.sub(r"\D", "", body.code or "")
    if not phone or len(code) != 6:
        raise HTTPException(status_code=400, detail="Numero o codice non valido")
    with db() as conn:
        u = get_user(conn, authorization)
        row = conn.execute(
            "SELECT * FROM codaq.otp WHERE user_id=%s AND used=FALSE ORDER BY created_at DESC LIMIT 1 FOR UPDATE", (u["id"],)
        ).fetchone()
        if not row or row["phone"] != phone:
            raise HTTPException(status_code=400, detail="Nessun codice in attesa per questo numero: richiedi un nuovo codice")
        if row["expires_at"] < now_utc():
            raise HTTPException(status_code=400, detail="Codice scaduto: richiedi un nuovo codice")
        if row["attempts"] >= OTP_MAX_ATTEMPTS:
            conn.execute("UPDATE codaq.otp SET used=TRUE WHERE id=%s", (row["id"],))
            conn.commit()
            raise HTTPException(status_code=429, detail="Troppi tentativi: richiedi un nuovo codice")
        if not hmac.compare_digest(row["code_hash"], sha(u["id"] + ":" + code)):
            conn.execute("UPDATE codaq.otp SET attempts=attempts+1 WHERE id=%s", (row["id"],))
            conn.commit()
            raise HTTPException(status_code=400, detail="Codice errato")
        conn.execute("UPDATE codaq.otp SET used=TRUE WHERE id=%s", (row["id"],))
        conn.execute("UPDATE codaq.users SET phone=%s, phone_verified=TRUE, updated_at=now() WHERE id=%s", (phone, u["id"]))
        u = conn.execute("SELECT * FROM codaq.users WHERE id=%s", (u["id"],)).fetchone()
    return public_user(u)


@app.put("/api/push")
def set_push(body: PushIn, authorization: Optional[str] = Header(None)):
    ensure_schema()
    sub = body.subscription
    if sub is not None:
        if not isinstance(sub, dict) or not isinstance(sub.get("endpoint"), str) or not isinstance(sub.get("keys"), dict):
            raise HTTPException(status_code=400, detail="Subscription non valida")
        if not str(sub["endpoint"]).startswith("https://"):
            raise HTTPException(status_code=400, detail="Subscription non valida")
    with db() as conn:
        u = get_user(conn, authorization)
        conn.execute("UPDATE codaq.users SET push_subscription=%s, updated_at=now() WHERE id=%s",
                     (json.dumps(sub) if sub is not None else None, u["id"]))
        u = conn.execute("SELECT * FROM codaq.users WHERE id=%s", (u["id"],)).fetchone()
    return public_user(u)


def _set_paused(authorization, paused):
    ensure_schema()
    with db() as conn:
        u = get_user(conn, authorization)
        conn.execute("UPDATE codaq.users SET paused=%s, updated_at=now() WHERE id=%s", (paused, u["id"]))
        u = conn.execute("SELECT * FROM codaq.users WHERE id=%s", (u["id"],)).fetchone()
    return public_user(u)


@app.post("/api/pause")
def pause(authorization: Optional[str] = Header(None)):
    return _set_paused(authorization, True)


@app.post("/api/resume")
def resume(authorization: Optional[str] = Header(None)):
    return _set_paused(authorization, False)


@app.post("/api/push/test")
async def push_test(authorization: Optional[str] = Header(None)):
    """Invia una notifica push di prova al dispositivo dell'utente autenticato."""
    ensure_schema()
    with db() as conn:
        u = get_user(conn, authorization)
        if not bump_rate(conn, "pushtest:" + u["id"], 5, 600):
            raise HTTPException(status_code=429, detail="Troppe notifiche di prova, riprova tra qualche minuto")
        sub = u["push_subscription"]
    if not sub:
        raise HTTPException(status_code=400, detail="Notifiche non attive su questo dispositivo: premi «Attiva notifiche»")
    if not env("VAPID_PRIVATE_KEY"):
        raise HTTPException(status_code=503, detail="Notifiche push non configurate sul server")
    res = await asyncio.to_thread(send_push, sub, {
        "title": "CodaQ Monitor: notifica di prova",
        "body": "Le notifiche funzionano anche ad app chiusa. Quando si libera un posto per " + (u["service"] or "il servizio scelto") + " riceverai un avviso così.",
        "url": PAGES_URL, "tag": "codaq-prova"})
    if res is True:
        log.info("Push di prova inviata all'utente %s", u["id"])
        return {"ok": True}
    if res == "gone":
        with db() as conn:
            conn.execute("UPDATE codaq.users SET push_subscription=NULL WHERE id=%s", (u["id"],))
        raise HTTPException(status_code=410, detail="Iscrizione alle notifiche scaduta: premi «Attiva notifiche» di nuovo")
    raise HTTPException(status_code=502, detail="Invio della notifica di prova non riuscito")


@app.post("/cron")
async def cron(x_cron_secret: Optional[str] = Header(None)):
    secret = env("CRON_SECRET")
    if not secret or not x_cron_secret or not hmac.compare_digest(secret, x_cron_secret):
        raise HTTPException(status_code=401, detail="Non autorizzato")
    return await run_check()


# ---------------- ciclo interno (ogni minuto) + keep-alive ----------------

CHECK_INTERVAL_SEC = int(os.environ.get("CHECK_INTERVAL_SEC", "60"))
KEEPALIVE_INTERVAL_SEC = int(os.environ.get("KEEPALIVE_INTERVAL_SEC", "240"))
SELF_URL = env("RENDER_EXTERNAL_URL", "https://codaq-monitor.onrender.com").rstrip("/")
_bg_tasks = []


async def checker_loop():
    await asyncio.sleep(5)
    while True:
        started = time.monotonic()
        try:
            summary = await run_check()
            if summary.get("push_sent") or summary.get("errors"):
                log.info("ciclo interno: %s", json.dumps(summary))
        except asyncio.CancelledError:
            raise
        except Exception as err:
            log.warning("Ciclo interno: errore %s", type(err).__name__)
        await asyncio.sleep(max(5, CHECK_INTERVAL_SEC - (time.monotonic() - started)))


async def keepalive_loop():
    """Chiama il proprio URL pubblico ogni ~4 minuti: conta come traffico in ingresso e impedisce lo standby del piano gratuito."""
    await asyncio.sleep(30)
    while True:
        try:
            async with httpx.AsyncClient(timeout=60) as client:
                r = await client.get(SELF_URL + "/health", headers={"User-Agent": "codaq-monitor-keepalive"})
                if r.status_code != 200:
                    log.warning("Keep-alive: HTTP %s", r.status_code)
        except asyncio.CancelledError:
            raise
        except Exception as err:
            log.warning("Keep-alive non riuscito (%s)", type(err).__name__)
        await asyncio.sleep(KEEPALIVE_INTERVAL_SEC)


@app.on_event("startup")
async def _start_background_tasks():
    if env("DISABLE_INTERNAL_LOOP") == "1":
        return
    _bg_tasks.append(asyncio.create_task(checker_loop()))
    if env("DISABLE_KEEPALIVE") != "1":
        _bg_tasks.append(asyncio.create_task(keepalive_loop()))
    log.info("Ciclo interno avviato: controllo ogni %s s, keep-alive ogni %s s", CHECK_INTERVAL_SEC, KEEPALIVE_INTERVAL_SEC)


@app.on_event("shutdown")
async def _stop_background_tasks():
    for t in _bg_tasks:
        t.cancel()


@app.delete("/api/me")
def delete_me(authorization: Optional[str] = Header(None)):
    ensure_schema()
    with db() as conn:
        u = get_user(conn, authorization)
        conn.execute("DELETE FROM codaq.users WHERE id=%s", (u["id"],))
    return {"ok": True}


# ---------------- checker ----------------

async def cq_services(client, site_id):
    r = await client.request("PUT", CQ_API, data={"site": str(site_id)}, timeout=20)
    r.raise_for_status()
    data = r.json()
    if not isinstance(data, dict) or data.get("code") != "OK" or not isinstance(data.get("result"), list):
        raise ValueError("risposta CodaQ non valida")
    return data["result"]


CQ_BASE = CQ_API.rsplit("service/list", 1)[0] if CQ_API.endswith("service/list") else "https://service.codaq.it/api/webbook/"
# Quanti mesi in avanti guardare nel calendario di book.codaq.it (mese corrente incluso).
CQ_MONTHS_AHEAD = 3


async def cq_put(client, path, data):
    r = await client.request("PUT", CQ_BASE + path, data=data, timeout=20)
    r.raise_for_status()
    body = r.json()
    if not isinstance(body, dict) or body.get("code") != "OK" or not isinstance(body.get("result"), list):
        raise ValueError("risposta CodaQ non valida")
    return body["result"]


def _month_start(d, add):
    m = d.month - 1 + add
    return d.replace(year=d.year + m // 12, month=m % 12 + 1, day=1)


# Giorni da controllare (impostazione per utente) -> giorni in avanti oltre oggi.
DAY_WINDOWS = {"today": 0, "tomorrow": 1, "3": 3, "7": 7, "all": None}
DEFAULT_DAY_WINDOW = "3"
DAY_WINDOW_TEXT = {
    "today": "oggi",
    "tomorrow": "oggi e domani",
    "3": "entro 3 giorni",
    "7": "entro 7 giorni",
    "all": "nei giorni prenotabili",
}


async def cq_bookable(client, svc, now_rome):
    """Orari davvero prenotabili online, letti dagli stessi dati usati da book.codaq.it.

    service/list riporta in `slots` un conteggio che puo' comprendere slot non prenotabili
    online (es. slot del giorno stesso riservati allo sportello/eliminacode) e in `firstBook`
    un orario che puo' non comparire tra gli orari prenotabili. book.codaq.it invece mostra
    i giorni con bookableday/list (service, date: giorni >= date nel mese di date) e gli
    orari liberi di un giorno con slot/list (service, bookableday).
    Restituisce la lista ordinata [(giorno "YYYY-MM-DD", ["HH:MM:SS", ...]), ...] dei soli
    orari futuri.
    """
    service_id = svc.get("id")
    if service_id is None:
        raise ValueError("servizio senza id")
    today = now_rome.date()
    days = {}
    for i in range(CQ_MONTHS_AHEAD + 1):
        start = today if i == 0 else _month_start(today, i)
        for d in await cq_put(client, "bookableday/list", {"service": str(service_id), "date": start.isoformat()}):
            day = str(d.get("day") or "")
            if day >= today.isoformat() and d.get("id") is not None:
                days[day] = d["id"]
    now_key = now_rome.strftime("%Y-%m-%d %H:%M:%S")
    out = []
    for day in sorted(days):
        times = []
        for sl in await cq_put(client, "slot/list", {"service": str(service_id), "bookableday": str(days[day])}):
            t = str(sl.get("time") or "")
            if not t:
                continue
            if len(t) == 5:
                t += ":00"
            if day + " " + t <= now_key:
                continue  # orario gia' passato
            times.append(t)
        if times:
            out.append((day, sorted(times)))
    return out


def window_last_day(window, today):
    ahead = DAY_WINDOWS.get(window, DAY_WINDOWS[DEFAULT_DAY_WINDOW])
    if ahead is None:
        return None
    return (today + timedelta(days=ahead)).isoformat()


def filter_window(by_day, window, today):
    """Tiene solo i giorni entro la finestra scelta. Restituisce (totale, primo orario, giorni)."""
    last = window_last_day(window, today)
    kept = [(d, t) for d, t in by_day if last is None or d <= last]
    count = sum(len(t) for _, t in kept)
    first = (kept[0][0] + " " + kept[0][1][0]) if kept else ""
    return count, first, kept


def frequency_due(u, now_rome):
    last = u["last_checked_at"]
    freq = u["frequency"] or "1"
    if freq == "morning":
        if not (6 <= now_rome.hour < 13):
            return False
        return last is None or (now_utc() - last) >= timedelta(minutes=9)
    if freq == "day":
        if last is None:
            return True
        return last.astimezone(ROME).date() < now_rome.date()
    try:
        minutes = int(freq)
    except ValueError:
        minutes = 1
    if last is None:
        return True
    if minutes <= 1:
        # ogni minuto: piccola tolleranza per la durata del giro
        return (now_utc() - last) >= timedelta(seconds=50)
    # tolleranza di 1 minuto per i ritardi del cron
    return (now_utc() - last) >= timedelta(minutes=minutes) - timedelta(minutes=1)


_check_lock = asyncio.Lock()


async def run_check():
    """Un giro di controllo per tutti gli utenti attivi (usato da /cron e dal ciclo interno)."""
    async with _check_lock:
        return await _run_check_locked()


async def _run_check_locked():
    await asyncio.to_thread(ensure_schema)
    with db() as conn:
        users = conn.execute(
            "SELECT * FROM codaq.users WHERE active=TRUE AND paused=FALSE AND site_id IS NOT NULL AND service IS NOT NULL"
        ).fetchall()
    now_rome = datetime.now(ROME)
    due = [u for u in users if frequency_due(u, now_rome)]
    summary = {"users_active": len(users), "users_due": len(due), "sites_checked": 0, "sms_sent": 0, "push_sent": 0, "errors": 0}
    by_site = {}
    for u in due:
        by_site.setdefault(u["site_id"], []).append(u)

    async with httpx.AsyncClient() as client:
        for site_id, group in by_site.items():
            try:
                services = await cq_services(client, site_id)
                summary["sites_checked"] += 1
            except Exception as err:
                summary["errors"] += 1
                log.warning("CodaQ non raggiungibile per la sede %s (%s)", site_id, type(err).__name__)
                continue
            bookable_cache = {}  # service id -> orari prenotabili (una lettura per servizio)
            for u in group:
                wanted = (u["service"] or "").strip().lower()
                svc = next((s for s in services if str(s.get("name", "")).strip().lower() == wanted), None)
                if svc is None:
                    log.warning("Servizio non trovato per utente %s nella sede %s", u["id"], site_id)
                    with db() as conn:
                        conn.execute("UPDATE codaq.users SET last_checked_at=now() WHERE id=%s", (u["id"],))
                    continue
                try:
                    slots = int(svc.get("slots") or 0)
                except (TypeError, ValueError):
                    slots = 0
                first_book = ""
                if slots > 0:
                    # `slots` di service/list non basta: conta solo gli orari che
                    # book.codaq.it propone davvero per la prenotazione online.
                    try:
                        sid = svc.get("id")
                        if sid not in bookable_cache:
                            bookable_cache[sid] = await cq_bookable(client, svc, datetime.now(ROME))
                        window = u.get("day_window") or DEFAULT_DAY_WINDOW
                        slots, first_book, _ = filter_window(bookable_cache[sid], window, datetime.now(ROME).date())
                    except Exception as err:
                        summary["errors"] += 1
                        log.warning("Orari prenotabili CodaQ non verificabili per il servizio %s (%s)",
                                    svc.get("id"), type(err).__name__)
                        with db() as conn:
                            conn.execute("UPDATE codaq.users SET last_checked_at=now() WHERE id=%s", (u["id"],))
                        continue
                signature = ("%d|%s" % (slots, first_book)) if slots > 0 else ""
                if slots <= 0 or signature == (u["last_signature"] or ""):
                    with db() as conn:
                        conn.execute("UPDATE codaq.users SET last_checked_at=now(), last_signature=%s WHERE id=%s",
                                     (signature if slots > 0 else "", u["id"]))
                    continue
                sms_ok = False  # SMS disattivati: gli avvisi usano solo le notifiche push.
                push_ok = False
                if u["push_subscription"]:
                    scope = DAY_WINDOW_TEXT.get(window, DAY_WINDOW_TEXT[DEFAULT_DAY_WINDOW])
                    posti = ("1 posto " if slots == 1 else "%d posti " % slots) + scope
                    body = "%s — %s: %s" % (str(svc.get("name") or u["service"]).strip(), u["site_name"] or "", posti)
                    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})", first_book)
                    if m:
                        body += ", primo %s/%s %s:%s" % (m.group(3), m.group(2), m.group(4), m.group(5))
                    res = await asyncio.to_thread(send_push, u["push_subscription"], {
                        "title": "CodaQ Monitor: posto disponibile!", "body": body + ". Tocca per aprire.",
                        "url": PAGES_URL, "tag": "codaq-disponibilita"})
                    if res is True:
                        push_ok = True
                        summary["push_sent"] += 1
                    elif res == "gone":
                        with db() as conn:
                            conn.execute("UPDATE codaq.users SET push_subscription=NULL WHERE id=%s", (u["id"],))
                with db() as conn:
                    if sms_ok or push_ok:
                        conn.execute(
                            "UPDATE codaq.users SET last_checked_at=now(), last_signature=%s, last_notified_at=now(), last_channel=%s WHERE id=%s",
                            (signature, "+".join([c for c, ok in (("sms", sms_ok), ("push", push_ok)) if ok]), u["id"]))
                    else:
                        # Nessun canale riuscito (o nessun canale configurato): riprova al prossimo giro.
                        conn.execute("UPDATE codaq.users SET last_checked_at=now() WHERE id=%s", (u["id"],))
    log.info("cron: %s", json.dumps(summary))
    return summary
