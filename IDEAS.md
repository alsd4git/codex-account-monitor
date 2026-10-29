# Codex Account Monitor Notes

## Stato attuale

- Il ping programmato usa come soluzione canonica un timer `systemd --user` alle `08:00`, `13:05` e `18:10`.
- Il supporto cron resta disponibile solo come percorso legacy/migrazione.
- Il comando di ping predefinito usa `gpt-6-luna` con reasoning `low`.
- Il recap Telegram di default e' compatto; i report completi restano disponibili con `full`.
- Il bot Telegram usa un registry unico dei comandi, allowlist utente/chat e splitting automatico dei messaggi oltre il limite Telegram.
- Il watcher settimanale opzionale controlla il reset ogni cinque minuti e puo' eseguire il ping subito dopo un reset osservato.
- Un worker opzionale gestisce i reset in scadenza con default automatico, override account/reset, avviso a 30m e consumo a 5m. CLI e Telegram condividono le operazioni; i callback sono autorizzati e vincolati a revisione/account.
- `codex remote-control` puo' essere gestito con un servizio `systemd --user` separato.

## Idee future

### Telegram UX

Possibili miglioramenti, da valutare solo se portano un beneficio concreto:

- estendere i pulsanti inline gia' usati per i reset agli altri report;
- conferma esplicita per azioni distruttive come il restart di remote-control;
- eventuale cooldown per comandi costosi se il bot viene usato da piu' utenti.

`telegram-bot-core v0.2.0` supporta già `callback_query`, tastiere inline e
`retry_after`. Il monitor usa `retry_after` per invii e polling; i callback
sono abilitati nel listener per gestire i reset in scadenza.
I pulsanti elencati sopra sono quindi una scelta UX, non un blocco del core.

### Packaging

Il repository e' ancora intenzionalmente organizzato come raccolta di script
(`[tool.uv] package = false`). Se il numero di entrypoint cresce, si puo'
valutare un package `src/codex_account_monitor/` con console scripts. Non e'
necessario per il funzionamento attuale.

### Scheduling

I timer correnti coprono i ping fissi alle `08:00`, `13:05`, `18:10` e il
watcher settimanale. Orari diversi restano configurabili tramite
`uv run python -m codex_account_monitor.installers.install_systemd_ping_timer --time ...`.

## Note sui costi del ping

Confronto manuale storico del 2026-05-28 usando `codex exec --json`:

- comando storico: `10816` input token, `49` output token, `42` reasoning output token;
- comando minimo misurato allora: `5304` input token, `5` output token, `0` reasoning output token.

Questi numeri sono una misura storica e non vanno considerati rappresentativi
dei modelli o del backend attuali. Il vecchio output testuale `tokens used`
non era inoltre direttamente confrontabile con il breakdown JSON.
