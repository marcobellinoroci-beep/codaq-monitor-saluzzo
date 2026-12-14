# codaq-monitor-saluzzo
Monitor disponibilità prenotazioni CodaQ per Ospedale Civile di Saluzzo - Prelievi

## Avvisi via email (anche con l'app chiusa)

GitHub Actions controlla CodaQ ogni 10 minuti (workflow **Avvisi email disponibilità CodaQ**) e manda una email quando per **PRELIEVI** all'**Ospedale Civile di Saluzzo** ci sono posti liberi. L'email parte solo quando la disponibilità compare o cambia (numero di posti o primo slot); se non c'è nessun posto non viene inviato nulla.

### 1. Crea una password per app Gmail
1. Attiva la **verifica in due passaggi** sul tuo account Google (necessaria per le password per app).
2. Vai su <https://myaccount.google.com/apppasswords>.
3. Dai un nome (es. "CodaQ Monitor") e premi **Crea**.
4. Copia la password di 16 caratteri (puoi togliere gli spazi). Non condividerla.

### 2. Aggiungi i secrets su GitHub
Nel repository: **Settings → Secrets and variables → Actions → New repository secret**. Aggiungi:
- `SMTP_USER`: il tuo indirizzo Gmail.
- `SMTP_PASSWORD`: la password per app creata sopra (non la password normale di Gmail).
- `MAIL_TO` (facoltativo): indirizzo che riceve gli avvisi. Se manca, gli avvisi arrivano a `SMTP_USER`.

Se i secrets mancano, il controllo non fallisce: scrive solo un avviso nel log.

### 3. Prova
Vai su **Actions → Avvisi email disponibilità CodaQ → Run workflow**. Poi apri l'esecuzione e leggi il log: vedrai quanti posti risultano liberi e se è stata inviata un'email. Un'email arriva solo se in quel momento ci sono posti liberi.

Note:
- Il controllo automatico parte solo dopo che il workflow è su `main`.
- GitHub può ritardare i controlli programmati di qualche minuto.
- GitHub disattiva i workflow programmati dopo 60 giorni senza attività nel repository: in quel caso riattivalo da **Actions**.
- L'ultimo stato viene salvato nel branch `monitor-state` (file `state.json`), così non arrivano email doppie.
