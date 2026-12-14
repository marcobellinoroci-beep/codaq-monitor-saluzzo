# codaq-monitor-saluzzo
Monitor disponibilità prenotazioni CodaQ per Ospedale Civile di Saluzzo - Prelievi

## Notifiche anche ad app chiusa (Web Push)

GitHub Actions controlla CodaQ ogni 10 minuti (workflow **Notifiche push disponibilità CodaQ**) e invia una notifica push quando per **PRELIEVI** all'**Ospedale Civile di Saluzzo** ci sono posti liberi, anche se l'app è chiusa. La notifica parte solo quando la disponibilità compare o cambia (numero di posti o primo slot).

### Sul telefono (iPhone/iPad)
1. In Safari apri <https://marcobellinoroci-beep.github.io/codaq-monitor-saluzzo/>, tocca **Condividi** → **Aggiungi alla schermata Home**.
2. Apri **CodaQ Monitor** dall'icona sulla schermata Home (serve iOS/iPadOS 16.4 o successivo).
3. Premi **Attiva notifiche anche ad app chiusa** e consenti le notifiche.
4. Premi **Copia** sotto il codice che compare.

### Su GitHub
1. Repository → **Settings** → **Secrets and variables** → **Actions**.
2. **New repository secret**: nome `PUSH_SUBSCRIPTION`, valore = il codice copiato. Salva.
3. Per più telefoni: salva un array JSON, per esempio `[codice1, codice2]`.
4. Il secret `VAPID_PRIVATE_KEY` deve contenere la chiave privata VAPID (la chiave pubblica è già nella pagina e nel workflow).
5. Se il salvataggio dello stato fallisce: **Settings** → **Actions** → **General** → **Workflow permissions** → **Read and write permissions**.

### Prova
**Actions** → **Notifiche push disponibilità CodaQ** → **Run workflow**. Nel log vedi i posti liberi e se è stata inviata una notifica. Una notifica arriva solo se in quel momento ci sono posti liberi.

Note:
- Il controllo automatico parte solo dopo che il workflow è su `main`.
- GitHub può ritardare i controlli programmati di qualche minuto.
- GitHub disattiva i workflow programmati dopo 60 giorni senza attività nel repository: in quel caso riattivalo da **Actions**.
- Se nel log compare "Subscription scaduta", ripeti i passaggi sul telefono e aggiorna `PUSH_SUBSCRIPTION`.
- L'ultimo stato è salvato nel branch `monitor-state` (file `push-state.json`), così non arrivano notifiche doppie.
