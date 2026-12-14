#!/usr/bin/env python3
"""Controllo disponibilità CodaQ + avviso via email (GitHub Actions).

Solo libreria standard. Legge la disponibilità con la stessa API usata dalla
pagina (PUT https://service.codaq.it/api/webbook/service/list, parametro site)
e invia una email solo quando la disponibilità compare o cambia
(numero di posti o primo slot).

Variabili d'ambiente:
  CQ_SITE_ID     id sede CodaQ (default 1001110 = Ospedale Civile, Saluzzo)
  CQ_SITE_NAME   nome sede per oggetto/testo (default "Ospedale Civile di Saluzzo")
  CQ_SERVICE     nome servizio, confronto senza maiuscole (default "PRELIEVI")
  STATE_FILE     file JSON con l'ultimo stato (default .monitor-state/state.json)
  SMTP_HOST      default smtp.gmail.com
  SMTP_PORT      default 465
  SMTP_SECURITY  ssl (default per porta 465), starttls (default altre porte), none (solo test)
  SMTP_USER, SMTP_PASSWORD  secrets (password per app Gmail)
  MAIL_TO        destinatario/i separati da virgola (default = SMTP_USER)
  PAGES_URL      link all'app (default https://marcobellinoroci-beep.github.io/codaq-monitor-saluzzo/)
  BOOK_URL       link prenotazione (default https://book.codaq.it)

Non stampa mai password, utenti o indirizzi email.
"""
import json
import os
import smtplib
import ssl
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from email.message import EmailMessage
from email.utils import formatdate

API_URL = os.environ.get("CQ_API_URL", "https://service.codaq.it/api/webbook/service/list")
TIMEOUT = 20


def log(msg):
    print(msg, flush=True)


def env(name, default=""):
    v = os.environ.get(name)
    return v.strip() if v and v.strip() else default


def fetch_services(site_id):
    data = urllib.parse.urlencode({"site": site_id}).encode()
    req = urllib.request.Request(
        API_URL,
        data=data,
        method="PUT",
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "User-Agent": "codaq-monitor-saluzzo (GitHub Actions)",
        },
    )
    with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
        raw = resp.read()
    payload = json.loads(raw.decode("utf-8"))
    if not isinstance(payload, dict) or payload.get("code") != "OK":
        raise ValueError("risposta CodaQ non valida")
    result = payload.get("result")
    if not isinstance(result, list):
        raise ValueError("elenco servizi mancante")
    return result


def find_service(services, name):
    wanted = name.strip().lower()
    for s in services:
        if str(s.get("name", "")).strip().lower() == wanted:
            return s
    return None


def load_state(path):
    try:
        with open(path, encoding="utf-8") as f:
            st = json.load(f)
        return st if isinstance(st, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(path, st):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, indent=2, sort_keys=True)
        f.write("\n")
    os.replace(tmp, path)


def format_first_book(value):
    s = str(value or "")
    try:
        dt = datetime.strptime(s[:16], "%Y-%m-%d %H:%M")
        return dt.strftime("%d/%m/%Y %H:%M")
    except ValueError:
        return s


def build_email(sender, recipients, service, site_name, slots, first_book):
    pages_url = env("PAGES_URL", "https://marcobellinoroci-beep.github.io/codaq-monitor-saluzzo/")
    book_url = env("BOOK_URL", "https://book.codaq.it")
    posti = "1 posto disponibile" if slots == 1 else f"{slots} posti disponibili"
    lines = [
        f"Si è liberato un posto per {service} — {site_name}.",
        "",
        f"Posti liberi: {slots} ({posti}).",
    ]
    if first_book:
        lines.append(f"Primo slot disponibile: {format_first_book(first_book)}.")
    lines += [
        "",
        f"Prenota su CodaQ: {book_url}",
        f"App CodaQ Monitor: {pages_url}",
        "",
        "Controllo automatico ogni 10 minuti da GitHub Actions.",
    ]
    msg = EmailMessage()
    msg["Subject"] = f"CodaQ: posto disponibile {service} – {site_name}"
    msg["From"] = sender
    msg["To"] = ", ".join(recipients)
    msg["Date"] = formatdate(localtime=True)
    msg.set_content("\n".join(lines))
    return msg


def send_email(msg, user, password):
    host = env("SMTP_HOST", "smtp.gmail.com")
    port = int(env("SMTP_PORT", "465"))
    security = env("SMTP_SECURITY", "ssl" if port == 465 else "starttls").lower()
    ctx = ssl.create_default_context()
    if security == "ssl":
        server = smtplib.SMTP_SSL(host, port, timeout=30, context=ctx)
    else:
        server = smtplib.SMTP(host, port, timeout=30)
    try:
        if security == "starttls":
            server.starttls(context=ctx)
        if security != "none" or password:
            server.login(user, password)
        server.send_message(msg)
    finally:
        try:
            server.quit()
        except Exception:
            pass


def main():
    site_id = env("CQ_SITE_ID", "1001110")
    site_name = env("CQ_SITE_NAME", "Ospedale Civile di Saluzzo")
    service_name = env("CQ_SERVICE", "PRELIEVI")
    state_file = env("STATE_FILE", ".monitor-state/state.json")

    try:
        services = fetch_services(site_id)
    except Exception as err:
        reason = getattr(err, "reason", None) or err
        log(f"::warning::CodaQ non raggiungibile o risposta non valida ({type(err).__name__}: {reason}). Riprovo al prossimo controllo.")
        return 0

    svc = find_service(services, service_name)
    if svc is None:
        names = ", ".join(str(s.get("name")) for s in services)
        log(f"::warning::Servizio '{service_name}' non trovato nella sede {site_id}. Servizi presenti: {names}")
        return 0

    try:
        slots = int(svc.get("slots") or 0)
    except (TypeError, ValueError):
        slots = 0
    first_book = str(svc.get("firstBook") or "") if slots > 0 else ""
    available = slots > 0
    signature = f"{slots}|{first_book}" if available else ""

    state = load_state(state_file)
    last_sig = str(state.get("notified_signature") or "")
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    log(f"CodaQ {site_name} / {svc.get('name')}: slots={slots}" + (f", primo slot {first_book}" if first_book else ""))

    new_state = dict(state)
    new_state.update({
        "site_id": site_id,
        "service": service_name,
        "slots": slots,
        "first_book": first_book,
        "available": available,
        "last_check_utc": now,
    })

    if not available:
        if last_sig:
            log("Disponibilità terminata: stato azzerato, nessuna email.")
        else:
            log("Nessun posto disponibile: nessuna email.")
        new_state["notified_signature"] = ""
        save_state(state_file, new_state)
        return 0

    if signature == last_sig:
        log("Posti disponibili, ma già segnalati con la stessa situazione: nessuna nuova email.")
        save_state(state_file, new_state)
        return 0

    user = env("SMTP_USER")
    password = env("SMTP_PASSWORD")
    mail_to = env("MAIL_TO", user)
    if not user or not password or not mail_to:
        missing = [n for n, v in (("SMTP_USER", user), ("SMTP_PASSWORD", password)) if not v]
        log("::warning::Posto disponibile, ma mancano i secrets " + ", ".join(missing) +
            ". Email non inviata. Aggiungili in Settings → Secrets and variables → Actions.")
        # Non segniamo come notificato: appena i secrets ci sono, l'avviso parte.
        new_state["notified_signature"] = last_sig
        save_state(state_file, new_state)
        return 0

    recipients = [a.strip() for a in mail_to.split(",") if a.strip()]
    msg = build_email(user, recipients, str(svc.get("name") or service_name).upper(), site_name, slots, first_book)
    try:
        send_email(msg, user, password)
    except smtplib.SMTPAuthenticationError:
        log("::warning::Login SMTP rifiutato: controlla SMTP_USER e la password per app (SMTP_PASSWORD). Email non inviata.")
        save_state(state_file, new_state)
        return 0
    except Exception as err:
        log(f"::warning::Invio email non riuscito ({type(err).__name__}). Riprovo al prossimo controllo.")
        save_state(state_file, new_state)
        return 0

    log(f"Email di avviso inviata a {len(recipients)} destinatario/i.")
    new_state["notified_signature"] = signature
    new_state["last_email_utc"] = now
    save_state(state_file, new_state)
    return 0


if __name__ == "__main__":
    sys.exit(main())
