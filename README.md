# Codex Account Monitor

Template minimale in Python per:

1. eseguire un ping Codex a basso costo dentro una shell Bash;
2. salvare stdout/stderr in un log temporaneo;
3. leggere da Codex il recap di autenticazione e rate limits;
4. leggere lo stato dei crediti quando Codex lo espone;
5. leggere i reset manuali settimanali disponibili quando il backend Codex li espone;
6. inviare un recap compatto su Telegram, con il log completo solo in modalità estesa.

## Requisiti

- `codex` disponibile in PATH.
- Telegram è opzionale; se configuri `TELEGRAM_BOT_TOKEN` e `TELEGRAM_CHAT_ID`, il report viene spedito anche in chat.
- Il bot riusa sempre la stessa chat: non crea una chat nuova a ogni run.
- Il log temporaneo viene cancellato localmente a fine run, a meno di `--keep-log`.

## Env Locale

Lo script legge automaticamente un file `.env` nella stessa directory del file `codex_ping_report.py`.

Esempio:

```bash
cp .env.example .env
chmod 600 .env
```

Poi compila dentro `.env`:

```bash
CODEX_PING_COMMAND="codex exec --ephemeral --skip-git-repo-check --ignore-user-config --model gpt-5.6-luna -C /tmp -c 'model_reasoning_effort=\"low\"' ping"
TELEGRAM_BOT_TOKEN='...'
TELEGRAM_CHAT_ID='<chat_id>'
TELEGRAM_ALLOWED_USER_IDS='[123456789]'
TELEGRAM_ALLOWED_CHAT_IDS='[-1001234567890]'
CODEX_PING_REPORT_FORMAT='minimal'
CODEX_PING_KEEP_LOG='0'
CODEX_RESET_CREDITS_TIMEOUT='20'
CODEX_PRIMARY_WARN_PERCENT='90'
CODEX_WEEKLY_WARN_PERCENT='95'
CODEX_RESET_CREDIT_WARN_DAYS='7'
```

Per compatibilita' con release future puoi sovrascrivere `CODEX_ACCOUNT_METHOD`
e `CODEX_RATE_LIMITS_METHOD`. `CODEX_RESET_CREDITS_URL` accetta solo HTTPS su
`chatgpt.com` e sottodomini: per un proxy fidato richiede anche
`CODEX_ALLOW_CUSTOM_RESET_CREDITS_URL=true`, perché riceve un bearer token.

Se vuoi usare un path diverso:

```bash
export CODEX_PING_ENV_FILE=/path/assoluto/al/tuo/envfile
```

Se il `PATH` del cron fosse troppo povero, puoi forzare il binario:

```bash
export CODEX_BIN=/path/to/codex
```

## Uso con `uv`

```bash
uv run --script codex_ping_report.py
```

Senza un `.env`, lo script stampa solo il recap locale e salva comunque il log temporaneo.

Per un test rapido senza inviare Telegram:

```bash
uv run --script codex_ping_report.py --dry-run
```

Per leggere solo login, crediti e limiti senza lanciare il ping:

```bash
uv run --script codex_ping_report.py --status-only --dry-run
```

Per leggere crediti, reset manuali e limiti in formato JSON:

```bash
uv run --script codex_ping_report.py --status-only --dry-run --json
```

Nota operativa:

- `--status-only` non lancia `codex exec`, quindi non apre la finestra delle 5h.
- Senza `--status-only`, il ping reale apre/aggiorna la finestra delle 5h.
- `--dry-run` evita solo l'invio Telegram; il ping reale viene comunque eseguito se non passi `--status-only`.
- `CODEX_PING_KEEP_LOG=1` conserva il log temporaneo indicato nel recap; utile quando vuoi verificare stdout/stderr completi del cron.
- `CODEX_RESET_CREDIT_WARN_DAYS` controlla l'alert quando un reset manuale disponibile e' vicino alla scadenza; usa `0` per disabilitarlo.

## Cron

Installa o aggiorna il blocco cron gestito:

```bash
uv run --script install_cron.py
```

Anteprima senza installare:

```bash
uv run --script install_cron.py --dry-run
```

Per usare un file di configurazione fuori dal repository, l'installer quota il
percorso e imposta `CODEX_PING_ENV_FILE` nella singola entry cron:

```bash
uv run --script install_cron.py --env-file "/path/con spazi/codex.env"
```

Esempio manuale per le `08:00`:

```cron
0 8 * * * cd /path/to/codex-account-monitor && /path/to/uv run --script /path/to/codex-account-monitor/codex_ping_report.py >> /tmp/codex_ping.cron.log 2>&1
```

Se vuoi passare un env file diverso dal default:

```cron
0 8 * * * cd /path/to/codex-account-monitor && CODEX_PING_ENV_FILE=/path/to/.env /path/to/uv run --script /path/to/codex-account-monitor/codex_ping_report.py >> /tmp/codex_ping.cron.log 2>&1
0 18 * * * cd /path/to/codex-account-monitor && /path/to/uv run --script /path/to/codex-account-monitor/codex_ping_report.py >> /tmp/codex_ping.cron.log 2>&1
```

Il report minimale è già formattato a blocchi con una sintesi leggibile in chat.

Per il report completo invece:

```bash
CODEX_PING_REPORT_FORMAT=full uv run --script codex_ping_report.py
```

## Listener Telegram

Puoi avviare un listener Telegram con:

```bash
uv run --script codex_ping_report.py --listen
```

Comandi supportati:

- `/status` legge login, crediti, reset manuali e limiti senza aprire la finestra 5h.
- `/credits` legge solo crediti e reset manuali.
- `/ping` esegue il ping reale e apre/aggiorna la finestra 5h.
- `/services` mostra lo stato dei servizi systemd utente.
- `/restartremote` riavvia `codex-remote-control.service` se la macchina sparisce dall'app ChatGPT.
- `/fullresetcredits` mostra grant e scadenza di tutti i reset manuali.
- `/fullstatus` e `/fullping` inviano il report completo.
- `/help` mostra i comandi.

Testo per BotFather con `/setcommands`:

```text
status - Legge login, crediti, reset manuali e limiti senza aprire la finestra 5h
credits - Legge crediti e reset manuali
ping - Esegue il ping reale e apre/aggiorna la finestra 5h
services - Mostra lo stato dei servizi locali
restartremote - Riavvia il servizio Codex remote-control
fullresetcredits - Mostra grant e scadenza dei reset manuali
fullstatus - Invia il report completo senza ping
fullping - Esegue il ping reale e invia il report completo
help - Mostra i comandi disponibili
```

Il listener usa long polling `getUpdates`: non blocca `sendMessage`, quindi cron e run manuali possono continuare a spedire messaggi. Evita pero' di avviare due listener o un webhook sullo stesso bot, perche' si contenderebbero gli update.
Gli alias operativi non pubblicizzati sono `/limits` per `/status`, `/remote` e `/restartcodex` per `/restartremote`, e `/resetcredits` per `/fullresetcredits`.

Per una prova veloce:

```bash
nohup uv run --script codex_ping_report.py --listen >> /tmp/codex_ping.listener.log 2>&1 &
```

Per un servizio permanente, `systemd --user` e' piu' affidabile di `nohup`.

## systemd user service

Il listener puo' essere installato come servizio dell'utente corrente. Continua a caricare `.env` dalla directory del clone, perche' lo script legge automaticamente il file accanto a `codex_ping_report.py`.

Anteprima della unit generata:

```bash
uv run --script install_systemd_user.py --dry-run
```

Installa, abilita e avvia il servizio:

```bash
uv run --script install_systemd_user.py
```

Installa e abilita senza avviare subito:

```bash
uv run --script install_systemd_user.py --no-start
```

Comandi utili:

```bash
systemctl --user status codex-ping-bot.service
systemctl --user restart codex-ping-bot.service
systemctl --user stop codex-ping-bot.service
journalctl --user -u codex-ping-bot.service -f
```

Per far partire i servizi user anche dopo un reboot senza login interattivo, abilita il lingering per l'utente:

```bash
loginctl enable-linger "$USER"
```

Se `systemctl --user` non trova il bus utente in una sessione SSH minimale, rientra via SSH oppure verifica che `XDG_RUNTIME_DIR` punti a `/run/user/$(id -u)`.

## Codex remote-control

`codex remote-control` puo' essere tenuto su con un servizio `systemd --user` separato dal bot Telegram.

Anteprima della unit:

```bash
uv run --script install_codex_remote_control_systemd_user.py --dry-run
```

Installa, abilita e avvia:

```bash
uv run --script install_codex_remote_control_systemd_user.py
```

La unit usa `Restart=on-failure`: se il processo crasha viene riavviato, ma non fa restart periodici. Se la macchina sparisce dall'app ChatGPT mentre il processo risulta ancora vivo, riavvia manualmente il servizio.

Comandi utili:

```bash
systemctl --user status codex-remote-control.service
systemctl --user restart codex-remote-control.service
systemctl --user stop codex-remote-control.service
journalctl --user -u codex-remote-control.service -f
```

La unit avvia `codex remote-control` tramite:

```bash
/bin/bash -lc 'exec codex remote-control'
```

Questo evita di fissare il path npm assoluto del binario, quindi resta piu' robusto se aggiorni Codex o cambi installazione Node. Se `remote-control` segnala socket gia' in uso o connessione in errore, ferma eventuali processi manuali `codex app-server`, `codex app-server proxy` e `codex remote-control`, poi riavvia il servizio.

## Cosa legge da Codex

Il recap usa `codex app-server` e in particolare:

- `account/read`
- `account/rateLimits/read`

Questo evita di parsare output testuale fragile del TUI e segnala anche i casi in cui il login sembra scaduto o non valido.
Quando disponibile, lo stesso payload include anche `credits`; alcuni piani espongono solo lo stato dei crediti e non un saldo numerico.

I reset manuali settimanali non sono esposti dal protocollo `codex app-server` della versione testata. Lo script li legge quindi in modo best-effort dall'endpoint ChatGPT usato dalla desktop app:

```text
https://chatgpt.com/backend-api/wham/rate-limit-reset-credits
```

Per autenticarsi usa `~/.codex/auth.json` e invia solo gli header richiesti da Codex Desktop. Il token non viene stampato nei report o nei log. Se l'endpoint cambia, non risponde o il token e' scaduto, il report continua comunque a mostrare login, crediti e rate limits.
Il parser accetta inoltre i payload nudi e le envelope `data`/`result` osservate
nelle diverse superfici Codex. Il report JSON espone `compatibility_warnings`
quando deve usare una forma alternativa o incontra una forma sconosciuta.

## Sviluppo

Struttura principale:

- `codex_ping_report.py`: entrypoint CLI, cron e listener Telegram.
- `codex_status.py`: RPC `codex app-server`, auth state, rate limits e reset manuali.
- `telegram_client.py`: client stdlib per Telegram Bot API.
- `report_format.py`: formatter dei report minimal/full.

Check rapidi:

```bash
python3 -m py_compile codex_ping_report.py codex_status.py telegram_client.py report_format.py test_codex_ping.py install_cron.py install_systemd_user.py install_codex_remote_control_systemd_user.py
python3 -m unittest -v
uv run --script codex_ping_report.py --status-only --dry-run
```

## Security

- Non committare `.env`, token Telegram, chat id personali o output dei log.
- Il token Telegram viene letto solo da ambiente o env file, mai dalla command line.
- Il listener richiede sia `TELEGRAM_ALLOWED_USER_IDS` sia chat autorizzate;
  `TELEGRAM_CHAT_ID` è il default per `TELEGRAM_ALLOWED_CHAT_IDS`.
- Evita comandi arbitrari via Telegram: aggiungi solo azioni esplicite e validate.
