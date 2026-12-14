#!/usr/bin/env node
// Controllo disponibilità CodaQ + avvisi SMS (Skebby, canale principale) e Web Push (opzionale).
//
// Usa la stessa API della pagina (PUT https://service.codaq.it/api/webbook/service/list,
// parametro site) e invia gli avvisi solo quando la disponibilità compare
// o cambia (numero di posti o primo slot).
//
// Ogni canale funziona solo se ci sono i suoi secrets:
//   SMS:  SKEBBY_USERNAME, SKEBBY_PASSWORD, SMS_TO (uno o più numeri separati da virgola, formato +39...)
//   Push: VAPID_PUBLIC_KEY, VAPID_PRIVATE_KEY, PUSH_SUBSCRIPTION
//
// Altre variabili:
//   CQ_SITE_ID     id sede CodaQ (default 1001110 = Ospedale Civile, Saluzzo)
//   CQ_SITE_NAME   nome sede nel testo (default "Ospedale Civile di Saluzzo")
//   CQ_SERVICE     nome servizio, confronto senza maiuscole (default "PRELIEVI")
//   STATE_FILE     file JSON con l'ultimo stato (default .monitor-state/push-state.json)
//   SKEBBY_MESSAGE_TYPE  GP (Classic+), TI (Classic, default), SI (Basic)
//   SKEBBY_SENDER  alias mittente registrato (solo con GP); vuoto = nessun alias
//   SKEBBY_API_URL base API Skebby (default https://api.skebby.it/API/v1.0/REST/)
//   VAPID_SUBJECT, PAGES_URL
//
// La disponibilità è considerata segnalata se almeno un canale è riuscito; altrimenti si riprova.
// Non stampa mai password, chiavi, endpoint o numeri di telefono completi.

'use strict';

const fs = require('fs');
const path = require('path');

const API_URL = process.env.CQ_API_URL || 'https://service.codaq.it/api/webbook/service/list';
const TIMEOUT_MS = 20000;
const DEFAULT_PAGES = 'https://marcobellinoroci-beep.github.io/codaq-monitor-saluzzo/';

function log(msg) { console.log(msg); }

function env(name, def = '') {
  const v = process.env[name];
  return v && v.trim() ? v.trim() : def;
}

async function fetchWithTimeout(url, options) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), TIMEOUT_MS);
  try {
    return await fetch(url, Object.assign({}, options, { signal: controller.signal }));
  } finally {
    clearTimeout(timer);
  }
}

async function fetchServices(siteId) {
  const resp = await fetchWithTimeout(API_URL, {
    method: 'PUT',
    body: new URLSearchParams({ site: String(siteId) }),
    headers: { 'Content-Type': 'application/x-www-form-urlencoded', 'User-Agent': 'codaq-monitor-saluzzo (GitHub Actions)' },
  });
  if (!resp.ok) throw new Error('HTTP ' + resp.status);
  const payload = await resp.json();
  if (!payload || payload.code !== 'OK' || !Array.isArray(payload.result)) throw new Error('risposta CodaQ non valida');
  return payload.result;
}

function findService(services, name) {
  const wanted = name.trim().toLowerCase();
  return services.find((s) => String(s.name || '').trim().toLowerCase() === wanted) || null;
}

function loadState(file) {
  try {
    const st = JSON.parse(fs.readFileSync(file, 'utf8'));
    return st && typeof st === 'object' && !Array.isArray(st) ? st : {};
  } catch (err) {
    return {};
  }
}

function saveState(file, st) {
  const dir = path.dirname(file);
  if (dir) fs.mkdirSync(dir, { recursive: true });
  const tmp = file + '.tmp';
  fs.writeFileSync(tmp, JSON.stringify(st, Object.keys(st).sort(), 2) + '\n');
  fs.renameSync(tmp, file);
}

function formatFirstBook(value) {
  const m = String(value || '').match(/^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})/);
  return m ? m[3] + '/' + m[2] + '/' + m[1] + ' ' + m[4] + ':' + m[5] : String(value || '');
}

function firstBookTime(value) {
  const m = String(value || '').match(/[ T](\d{2}):(\d{2})/);
  return m ? m[1] + ':' + m[2] : '';
}

function firstBookDay(value) {
  const m = String(value || '').match(/^(\d{4})-(\d{2})-(\d{2})/);
  return m ? m[3] + '/' + m[2] : '';
}

function errReason(err) {
  if (err && err.name === 'AbortError') return 'timeout';
  return (err && err.message) || String(err);
}

// ---------------- SMS (Skebby) ----------------

function maskNumber(n) {
  const s = String(n || '');
  if (s.length <= 6) return '***';
  return s.slice(0, 3) + '*'.repeat(Math.max(3, s.length - 6)) + s.slice(-3);
}

// Normalizza in formato internazionale: "+39...", "0039..." restano; un numero che inizia con 3 diventa +39...
function normalizeNumber(raw) {
  let s = String(raw || '').replace(/[\s.\-()]/g, '');
  if (!s) return null;
  if (s.startsWith('00')) s = '+' + s.slice(2);
  if (/^3\d{8,10}$/.test(s)) s = '+39' + s;
  if (!/^\+\d{8,15}$/.test(s)) return null;
  return s;
}

function parseRecipients(raw) {
  const out = [];
  let invalid = 0;
  for (const part of String(raw || '').split(/[,;\n]/)) {
    if (!part.trim()) continue;
    const n = normalizeNumber(part);
    if (!n) { invalid++; continue; }
    if (!out.includes(n)) out.push(n);
  }
  return { numbers: out, invalid };
}

// Testo SMS breve, solo caratteri GSM base (niente accenti/emoji), massimo 160 caratteri.
function buildSmsText(service, slots, firstBook) {
  const svc = String(service || '').normalize('NFD').replace(/[\u0300-\u036f]/g, '').replace(/[^\x20-\x7e]/g, '').toUpperCase();
  let text = 'CodaQ: posto libero ' + svc + ' Osp. Saluzzo, ' + slots + ' ' + (slots === 1 ? 'posto' : 'posti');
  const t = firstBookTime(firstBook);
  const d = firstBookDay(firstBook);
  if (t) text += ', primo ' + (d ? d + ' ' : '') + t;
  text += '. Prenota: book.codaq.it';
  if (text.length > 160) text = text.slice(0, 160);
  return text;
}

async function skebbyLogin(base, username, password) {
  const auth = Buffer.from(username + ':' + password, 'utf8').toString('base64');
  const resp = await fetchWithTimeout(base + 'login', {
    method: 'GET',
    headers: { Authorization: 'Basic ' + auth, 'Content-Type': 'application/json' },
  });
  if (resp.status !== 200) throw new Error('login HTTP ' + resp.status);
  const text = (await resp.text()).trim();
  const parts = text.split(';');
  if (parts.length < 2 || !parts[0] || !parts[1]) throw new Error('risposta login non valida');
  return { userKey: parts[0].trim(), sessionKey: parts[1].trim() };
}

// Ritorna true se l'SMS è stato accettato da Skebby.
async function sendSmsChannel(service, slots, firstBook) {
  const username = env('SKEBBY_USERNAME');
  const password = env('SKEBBY_PASSWORD');
  const smsTo = env('SMS_TO');
  if (!username && !password && !smsTo) {
    log('SMS: non configurato (mancano SKEBBY_USERNAME, SKEBBY_PASSWORD, SMS_TO): canale saltato.');
    return false;
  }
  const missing = [];
  if (!username) missing.push('SKEBBY_USERNAME');
  if (!password) missing.push('SKEBBY_PASSWORD');
  if (!smsTo) missing.push('SMS_TO');
  if (missing.length) {
    log('::warning::SMS: configurazione incompleta, mancano i secrets ' + missing.join(', ') + '. SMS non inviato.');
    return false;
  }
  const { numbers, invalid } = parseRecipients(smsTo);
  if (invalid) log('::warning::SMS: ' + invalid + ' numero/i in SMS_TO non validi (usa il formato +39...), ignorati.');
  if (!numbers.length) {
    log('::warning::SMS: nessun numero valido in SMS_TO. SMS non inviato.');
    return false;
  }

  let base = env('SKEBBY_API_URL', 'https://api.skebby.it/API/v1.0/REST/');
  if (!base.endsWith('/')) base += '/';
  const messageType = env('SKEBBY_MESSAGE_TYPE', 'TI').toUpperCase();
  const sender = env('SKEBBY_SENDER');

  let auth;
  try {
    auth = await skebbyLogin(base, username, password);
  } catch (err) {
    log('::warning::SMS: login Skebby non riuscito (' + errReason(err) + '). Controlla SKEBBY_USERNAME e SKEBBY_PASSWORD.');
    return false;
  }

  const body = {
    message: buildSmsText(service, slots, firstBook),
    message_type: messageType,
    recipient: numbers,
    returnCredits: false,
  };
  if (sender) body.sender = sender;

  try {
    const resp = await fetchWithTimeout(base + 'sms', {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        user_key: auth.userKey,
        Session_key: auth.sessionKey,
      },
      body: JSON.stringify(body),
    });
    let data = null;
    try { data = await resp.json(); } catch (e) { data = null; }
    if (resp.status === 201 && data && data.result === 'OK') {
      log('SMS: inviato a ' + numbers.length + ' numero/i (' + numbers.map(maskNumber).join(', ') + '), tipo ' + messageType + '.');
      return true;
    }
    const detail = data && data.result && data.result !== 'OK' ? ', risultato ' + String(data.result).slice(0, 80) : '';
    log('::warning::SMS: invio non riuscito (HTTP ' + resp.status + detail + '). Riprovo al prossimo controllo.');
    return false;
  } catch (err) {
    log('::warning::SMS: invio non riuscito (' + errReason(err) + '). Riprovo al prossimo controllo.');
    return false;
  }
}

// ---------------- Web Push (opzionale) ----------------

function parseSubscriptions(raw) {
  if (!raw) return [];
  let parsed = null;
  try {
    parsed = JSON.parse(raw);
  } catch (err) {
    try {
      parsed = JSON.parse('[' + raw.replace(/,\s*$/, '') + ']');
    } catch (err2) {
      return null; // formato non valido
    }
  }
  const list = Array.isArray(parsed) ? parsed : [parsed];
  return list.filter((s) => s && typeof s === 'object' && typeof s.endpoint === 'string' && s.keys && s.keys.p256dh && s.keys.auth);
}

function buildPayload(service, siteName, slots, firstBook) {
  const posti = slots === 1 ? '1 posto disponibile' : slots + ' posti disponibili';
  let body = service + ' — ' + siteName + ': ' + posti;
  if (firstBook) body += ', primo slot ' + formatFirstBook(firstBook);
  body += '. Tocca per aprire.';
  return JSON.stringify({
    title: 'CodaQ Monitor: posto disponibile!',
    body,
    url: env('PAGES_URL', DEFAULT_PAGES),
    tag: 'codaq-disponibilita',
  });
}

// Ritorna true se almeno una notifica push è stata inviata.
async function sendPushChannel(service, siteName, slots, firstBook) {
  const publicKey = env('VAPID_PUBLIC_KEY');
  const privateKey = env('VAPID_PRIVATE_KEY');
  const subject = env('VAPID_SUBJECT', DEFAULT_PAGES);
  const rawSubs = env('PUSH_SUBSCRIPTION');
  if (!privateKey && !rawSubs) {
    log('Push: non configurato (facoltativo): canale saltato.');
    return false;
  }
  const missing = [];
  if (!publicKey) missing.push('VAPID_PUBLIC_KEY');
  if (!privateKey) missing.push('VAPID_PRIVATE_KEY');
  if (!rawSubs) missing.push('PUSH_SUBSCRIPTION');
  if (missing.length) {
    log('::warning::Push: configurazione incompleta, mancano ' + missing.join(', ') + '. Push non inviata.');
    return false;
  }
  const subs = parseSubscriptions(rawSubs);
  if (subs === null || subs.length === 0) {
    log('::warning::PUSH_SUBSCRIPTION non contiene una subscription valida. Copia di nuovo il codice dalla pagina e aggiorna il secret.');
    return false;
  }
  let webpush;
  try {
    webpush = require('web-push');
    webpush.setVapidDetails(subject, publicKey, privateKey);
  } catch (err) {
    log('::warning::Push: web-push non disponibile o chiavi VAPID/VAPID_SUBJECT non validi. Push non inviata.');
    return false;
  }
  const payload = buildPayload(service, siteName, slots, firstBook);
  let sent = 0;
  for (let i = 0; i < subs.length; i++) {
    const label = 'dispositivo ' + (i + 1) + '/' + subs.length;
    try {
      await webpush.sendNotification(subs[i], payload, { TTL: 60 * 60, urgency: 'high' });
      sent++;
      log('Notifica push inviata (' + label + ').');
    } catch (err) {
      const code = err && err.statusCode;
      if (code === 404 || code === 410) {
        log('::warning::Subscription scaduta o rimossa (' + label + ', HTTP ' + code + '): riattiva «Attiva notifiche anche ad app chiusa» sull\'app e aggiorna il secret PUSH_SUBSCRIPTION.');
      } else {
        log('::warning::Invio push non riuscito (' + label + (code ? ', HTTP ' + code : '') + ').');
      }
    }
  }
  return sent > 0;
}

// ---------------- Principale ----------------

async function main() {
  const siteId = env('CQ_SITE_ID', '1001110');
  const siteName = env('CQ_SITE_NAME', 'Ospedale Civile di Saluzzo');
  const serviceName = env('CQ_SERVICE', 'PRELIEVI');
  const stateFile = env('STATE_FILE', '.monitor-state/push-state.json');

  let services;
  try {
    services = await fetchServices(siteId);
  } catch (err) {
    log('::warning::CodaQ non raggiungibile o risposta non valida (' + errReason(err) + '). Riprovo al prossimo controllo.');
    return 0;
  }

  const svc = findService(services, serviceName);
  if (!svc) {
    const names = services.map((s) => String(s.name)).join(', ');
    log("::warning::Servizio '" + serviceName + "' non trovato nella sede " + siteId + '. Servizi presenti: ' + names);
    return 0;
  }

  let slots = parseInt(svc.slots, 10);
  if (!Number.isFinite(slots) || slots < 0) slots = 0;
  const firstBook = slots > 0 ? String(svc.firstBook || '') : '';
  const available = slots > 0;
  const signature = available ? slots + '|' + firstBook : '';

  const state = loadState(stateFile);
  const lastSig = String(state.notified_signature || '');
  const now = new Date().toISOString().replace(/\.\d{3}Z$/, 'Z');
  log('CodaQ ' + siteName + ' / ' + svc.name + ': slots=' + slots + (firstBook ? ', primo slot ' + firstBook : ''));

  const newState = Object.assign({}, state, {
    site_id: siteId,
    service: serviceName,
    slots,
    first_book: firstBook,
    available,
    last_check_utc: now,
  });

  if (!available) {
    log(lastSig ? 'Disponibilità terminata: stato azzerato, nessun avviso.' : 'Nessun posto disponibile: nessun avviso.');
    newState.notified_signature = '';
    saveState(stateFile, newState);
    return 0;
  }

  if (signature === lastSig) {
    log('Posti disponibili, ma già segnalati con la stessa situazione: nessun nuovo avviso.');
    saveState(stateFile, newState);
    return 0;
  }

  const serviceLabel = String(svc.name || serviceName).toUpperCase();
  const smsOk = await sendSmsChannel(serviceLabel, slots, firstBook);
  const pushOk = await sendPushChannel(serviceLabel, siteName, slots, firstBook);

  if (smsOk || pushOk) {
    newState.notified_signature = signature;
    newState.last_notify_utc = now;
    newState.last_channels = [smsOk ? 'sms' : null, pushOk ? 'push' : null].filter(Boolean).join('+');
    log('Disponibilità segnalata tramite: ' + newState.last_channels + '.');
  } else {
    newState.notified_signature = lastSig;
    log('::warning::Nessun avviso inviato (nessun canale configurato o tutti falliti). Riprovo al prossimo controllo.');
  }
  saveState(stateFile, newState);
  return 0;
}

main().then((code) => process.exit(code)).catch((err) => {
  log('::warning::Errore imprevisto (' + (err && err.name ? err.name : 'errore') + '). Riprovo al prossimo controllo.');
  process.exit(0);
});
