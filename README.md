# codaq-monitor-saluzzo
Monitor disponibilità prenotazioni CodaQ per Ospedale Civile di Saluzzo - Prelievi

## Avvisi anche ad app chiusa (SMS Skebby + Web Push facoltativo)

GitHub Actions controlla CodaQ ogni 10 minuti (workflow **Avvisi SMS e push disponibilità CodaQ**) e avvisa quando per **PRELIEVI** all'**Ospedale Civile di Saluzzo** ci sono posti liberi, anche se l'app è chiusa. L'avviso parte solo quando la disponibilità compare o cambia (numero di posti o primo slot); con 0 posti non parte nulla.

Il canale principale è l'**SMS tramite Skebby**. Le **notifiche push** restano disponibili come canale facoltativo. Ogni canale funziona solo se i suoi secrets sono impostati.

### SMS con Skebby
1. Crea un account su <https://www.skebby.it> e conferma l'email. Username = email di registrazione.
2. Acquista credito SMS dal pannello Skebby.
3. Nel repository GitHub: **Settings → Secrets and variables → Actions → New repository secret**. Aggiungi:
   - `SKEBBY_USERNAME`: l'email dell'account Skebby.
   - `SKEBBY_PASSWORD`: la password dell'account Skebby.
   - `SMS_TO`: il numero che riceve gli SMS, in formato internazionale, es. `+393331234567`. Per più numeri separali con la virgola: `+39333...,+39347...`.
4. Tipo di SMS: il workflow usa `TI` (Classic), che non richiede un alias mittente registrato. `GP` (Classic+) permette un alias mittente solo se registrato e approvato da Skebby/AGCOM; in quel caso imposta `SKEBBY_MESSAGE_TYPE: 'GP'` e `SKEBBY_SENDER` nel file `.github/workflows/push-alerts.yml`.

### Notifiche push (facoltative)
Il pulsante **«Attiva notifiche anche ad app chiusa»** nella pagina resta disponibile, ma non serve se usi gli SMS.
1. iPhone/iPad: in Safari apri l'app, **Condividi → Aggiungi alla schermata Home**, poi aprila dall'icona (iOS 16.4+). Premi il pulsante, consenti le notifiche e premi **Copia**.
2. Aggiungi il secret `PUSH_SUBSCRIPTION` con il codice copiato (più telefoni: array JSON `[codice1, codice2]`).
3. Il secret `VAPID_PRIVATE_KEY` deve contenere la chiave privata VAPID.

### Permessi
Se il salvataggio dello stato fallisce: **Settings → Actions → General → Workflow permissions → Read and write permissions**.

### Prova
**Actions → Avvisi SMS e push disponibilità CodaQ → Run workflow**. Nel log vedi i posti liberi e se è stato inviato un SMS o una push. Un avviso arriva solo se in quel momento ci sono posti liberi; se ci sono, la prova invia un SMS vero (consuma credito).

Note:
- Il controllo automatico parte solo dopo che il workflow è su `main`.
- GitHub può ritardare i controlli programmati di qualche minuto.
- GitHub disattiva i workflow programmati dopo 60 giorni senza attività nel repository: in quel caso riattivalo da **Actions**.
- Se nessun canale riesce a inviare, il controllo riprova dopo 10 minuti.
- L'ultimo stato è salvato nel branch `monitor-state` (file `push-state.json`), così non arrivano avvisi doppi.
