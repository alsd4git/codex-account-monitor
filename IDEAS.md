# Codex Ping Notes

## Stato attuale

- Il ping giornaliero è attivo alle `08:00` e `18:00` via cron.
- Lo script principale resta `codex_ping_report.py`.
- Il recap Telegram di default è compatto.
- Il report completo resta disponibile con `CODEX_PING_REPORT_FORMAT=full` o `--report-format full`.

## Cosa fa ora

- Lancia `codex exec --skip-git-repo-check --model gpt-5.4-mini -c model_reasoning_effort=medium ping`.
- Legge lo stato di login via `codex app-server`.
- Legge i limiti `5h` e `weekly`.
- Stampa il tempo al reset.
- Invia il recap su Telegram usando sempre la stessa `chat_id`.
- Cancella il log temporaneo locale a fine run, salvo `--keep-log`.

## Idee future

### 1. Tre ping fissi al giorno

Possibile schema:

- `08:00` per aprire la giornata.
- `13:00` per separare il blocco mattina/pomeriggio.
- `18:00` per chiudere la giornata.

Vantaggi:

- comportamento semplice e prevedibile
- facile da debuggare
- nessuna logica di scheduling dinamico

### 2. Ping dinamico sul reset settimanale

Idea:

- dopo ogni ping, leggere il prossimo `reset_at` della quota settimanale
- programmare il ping successivo a `reset_at + 30s`

Vantaggi:

- il run cade subito dopo il reset
- il report riflette sempre un ciclo pulito

Tradeoff:

- richiede un helper che aggiorni lo scheduling in modo programmatico
- `cron` da solo non è il tool ideale per questo

### 3. Cron vs systemd

Per i job fissi, `cron` va bene.

Per il listener Telegram, `systemd --user` e' la strada pulita: mantiene un solo processo in ascolto, fa restart automatico e centralizza i log in journald.

Per i job dinamici, `systemd` è più adatto perché:

- gestisce meglio uno scheduling one-shot programmato a runtime
- ha logging più solido
- dà più controllo sull'ambiente di esecuzione

Conclusione pratica:

- tenere `cron` per i ping fissi
- valutare `systemd-run` o un timer user-level per il ping dinamico

## Decisione rimandata

Per ora lascio attivi solo i ping delle `08:00` e `18:00`.
Quando serve, si può aggiungere:

- il ping delle `13:00`
- il trigger dinamico dopo il reset settimanale

## Note sui costi del ping

Confronto manuale fatto il 2026-05-28 usando `codex exec --json`:

- comando storico: `10816` input token, `49` output token, `42` reasoning output token
- comando minimo attuale: `5304` input token, `5` output token, `0` reasoning output token

Il vecchio output testuale `tokens used` non e' direttamente confrontabile con il breakdown JSON, perche' non espone input/cached/reasoning separati.
