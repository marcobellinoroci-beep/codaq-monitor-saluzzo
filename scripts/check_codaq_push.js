#!/usr/bin/env node
// Controllo disponibilità CodaQ + notifica Web Push (GitHub Actions).
//
// Usa la stessa API della pagina (PUT https://service.codaq.it/api/webbook/service/list,
// parametro site) e invia una notifica push solo quando la disponibilità compare
// o cambia (numero di posti o primo slot).
//
// Variabili d'ambiente:
//   CQ_SITE_ID     id sede CodaQ (default 1001110 = Ospedale Civile, Saluzzo)
//   CQ_SITE_NAME   nome sede nel testo (default "Ospedale Civile di Saluzzo")
//   CQ_SERVICE     nome servizio, confronto senza maiuscole (default "PRELIEVI")
//   STATE_FILE     file JSON con l'ultimo stato (default .monitor-state/state.json)
//   VAPID_PUBLIC_KEY    chiave pubblica VAPID
//   VAPID_PRIVATE_KEY   secret: chiave privata VAPID
//   VAPID_SUBJECT       mailto: o https: (default URL dell'app su Pages)
//   PUSH_SUBSCRIPTION   secret: una subscription push JSON, oppure un array JSON di subscription
//   PAGES_URL      pagina aperta toccando la notifica
//
// Non stampa mai chiavi, endpoint o subscription.

'use strict';

const fs = require('fs');
const path = require('path');
const webpush = require('web-push');

const API_URL = process.env.CQ_API_URL || 'https://service.codaq.it/api/webbook/service/list';
const TIMEOUT_MS = 20000;
const DEFAULT_PAGES = 'https://marcobellinoroci-beep.github.io/codaq-monitor-saluzzo/';

function log(msg) { console.log(msg); }

function env(name, def = '') {
  const v = process.env[name];
  return v && v.trim() ? v.trim() : def;
}

async function fetchServices(siteId) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), TIMEOUT_MS);
  try {
    const resp = await fetch(API_URL, {
      method: 'PUT',
      body: new URLSearchParams({ site: String(siteId) }),
      headers: { 'Content-Type': 'application/x-www-form-urlencoded', 'User-Agent': 'codaq-monitor-saluzzo (GitHub Actions)' },
      signal: controller.signal,
    });
    if (!resp.ok) throw new Error('HTTP ' + resp.status);
    const payload = await resp.json();
    if (!payload || payload.code !== 'OK' || !Array.isArray(payload.result)) throw new Error('risposta CodaQ non valida');
    return payload.result;
  } finally {
    clearTimeout(timer);
  }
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

// Accetta una subscription singola, un array, oppure più oggetti JSON separati da virgola.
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

async function main() {
  const siteId = env('CQ_SITE_ID', '1001110');
  const siteName = env('CQ_SITE_NAME', 'Ospedale Civile di Saluzzo');
  const serviceName = env('CQ_SERVICE', 'PRELIEVI');
  const stateFile = env('STATE_FILE', '.monitor-state/state.json');

  let services;
  try {
    services = await fetchServices(siteId);
  } catch (err) {
    const reason = err && err.name === 'AbortError' ? 'timeout' : (err && err.message) || String(err);
    log('::warning::CodaQ non raggiungibile o risposta non valida (' + reason + '). Riprovo al prossimo controllo.');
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
    log(lastSig ? 'Disponibilità terminata: stato azzerato, nessuna notifica.' : 'Nessun posto disponibile: nessuna notifica.');
    newState.notified_signature = '';
    saveState(stateFile, newState);
    return 0;
  }

  if (signature === lastSig) {
    log('Posti disponibili, ma già segnalati con la stessa situazione: nessuna nuova notifica.');
    saveState(stateFile, newState);
    return 0;
  }

  const publicKey = env('VAPID_PUBLIC_KEY');
  const privateKey = env('VAPID_PRIVATE_KEY');
  const subject = env('VAPID_SUBJECT', DEFAULT_PAGES);
  const rawSubs = env('PUSH_SUBSCRIPTION');
  const missing = [];
  if (!publicKey) missing.push('VAPID_PUBLIC_KEY');
  if (!privateKey) missing.push('VAPID_PRIVATE_KEY');
  if (!rawSubs) missing.push('PUSH_SUBSCRIPTION');
  if (missing.length) {
    log('::warning::Posto disponibile, ma mancano: ' + missing.join(', ') + '. Notifica non inviata. Aggiungili in Settings → Secrets and variables → Actions.');
    newState.notified_signature = lastSig;
    saveState(stateFile, newState);
    return 0;
  }

  const subs = parseSubscriptions(rawSubs);
  if (subs === null || subs.length === 0) {
    log('::warning::PUSH_SUBSCRIPTION non contiene una subscription valida. Copia di nuovo il codice dalla pagina e aggiorna il secret.');
    newState.notified_signature = lastSig;
    saveState(stateFile, newState);
    return 0;
  }

  try {
    webpush.setVapidDetails(subject, publicKey, privateKey);
  } catch (err) {
    log('::warning::Chiavi VAPID o VAPID_SUBJECT non validi. Notifica non inviata.');
    saveState(stateFile, newState);
    return 0;
  }

  const payload = buildPayload(String(svc.name || serviceName).toUpperCase(), siteName, slots, firstBook);
  let sent = 0;
  let gone = 0;
  let failed = 0;
  for (let i = 0; i < subs.length; i++) {
    const label = 'dispositivo ' + (i + 1) + '/' + subs.length;
    try {
      await webpush.sendNotification(subs[i], payload, { TTL: 60 * 60, urgency: 'high' });
      sent++;
      log('Notifica push inviata (' + label + ').');
    } catch (err) {
      const code = err && err.statusCode;
      if (code === 404 || code === 410) {
        gone++;
        log('::warning::Subscription scaduta o rimossa (' + label + ', HTTP ' + code + '): riattiva «Attiva notifiche anche ad app chiusa» sull\'app e aggiorna il secret PUSH_SUBSCRIPTION.');
      } else {
        failed++;
        log('::warning::Invio push non riuscito (' + label + (code ? ', HTTP ' + code : '') + '). Riprovo al prossimo controllo.');
      }
    }
  }

  if (sent > 0) {
    newState.notified_signature = signature;
    newState.last_push_utc = now;
  } else {
    // Nessun invio riuscito: non segniamo come notificato, così si riprova.
    newState.notified_signature = lastSig;
    if (gone > 0 && failed === 0) log('::warning::Nessuna subscription attiva: nessuna notifica inviata.');
  }
  saveState(stateFile, newState);
  return 0;
}

main().then((code) => process.exit(code)).catch((err) => {
  log('::warning::Errore imprevisto (' + (err && err.name ? err.name : 'errore') + '). Riprovo al prossimo controllo.');
  process.exit(0);
});
