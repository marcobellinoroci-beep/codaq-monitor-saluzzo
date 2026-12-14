# codaq-monitor-saluzzo
Monitor disponibilità prenotazioni CodaQ per Ospedale Civile di Saluzzo - Prelievi

## Avvisi personali via SMS (multi-utente)

Ogni persona che usa l'app <https://marcobellinoroci-beep.github.io/codaq-monitor-saluzzo/> ha i propri avvisi personali: sceglie sede, servizio e frequenza, inserisce il proprio numero di cellulare nella sezione **«I miei avvisi»** e lo verifica con un codice ricevuto via SMS. Riceve SMS solo per il proprio monitoraggio, anche ad app chiusa.

Il server è il servizio Render **codaq-monitor** (cartella `server/`, FastAPI). I dati sono nel database PostgreSQL `ricarica-db`, nello schema separato `codaq`.

### Come attivare gli SMS nell'app
1. Scegli categoria, posto, servizio e frequenza, poi premi **Attiva monitoraggio**.
2. In **I miei avvisi** scrivi il tuo cellulare e premi **Invia codice**.
3. Scrivi il codice di 6 cifre ricevuto via SMS e premi **Verifica**.
4. Con **Sospendi** fermi gli avvisi, con **Elimina i miei dati** cancelli numero e impostazioni dal server.

Il numero viene usato solo per il codice di verifica e per gli SMS di avviso.

### Controllo automatico
Il workflow **Controllo avvisi personali CodaQ** chiama ogni 10 minuti `POST /cron` sul server (secrets `CODAQ_API_URL` e `CRON_SECRET`). Il server controlla CodaQ una volta per sede e invia gli SMS (Skebby, tipo TI) solo quando la disponibilità compare o cambia, rispettando la frequenza scelta da ogni persona. Le notifiche push sono facoltative.

Variabili del server: `DATABASE_URL`, `SKEBBY_USERNAME`, `SKEBBY_PASSWORD`, `VAPID_PRIVATE_KEY`, `VAPID_PUBLIC_KEY`, `CRON_SECRET`, `ALLOWED_ORIGIN`.

Note:
- Ogni SMS, compresi i codici di verifica, usa il credito Skebby. Limiti: 3 codici al giorno per numero, 5 per utente, 1 al minuto.
- Il controllo automatico parte solo dopo che il workflow è su `main`.
- GitHub può ritardare i controlli programmati; il servizio gratuito Render può impiegare fino a un minuto per riattivarsi.
- GitHub disattiva i workflow programmati dopo 60 giorni senza attività nel repository.
- Il vecchio workflow a destinatario singolo (**Avvisi SMS e push disponibilità CodaQ**) non è più programmato: resta solo l'avvio manuale.
