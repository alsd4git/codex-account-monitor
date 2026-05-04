# codex_ping

Template minimale in Python per:

1. eseguire `codex exec --skip-git-repo-check --model gpt-5.4-mini -c model_reasoning_effort=medium ping` dentro una shell Bash;
2. salvare stdout/stderr in un log temporaneo;
3. leggere da Codex il recap di autenticazione e rate limits;
4. inviare un recap compatto su Telegram, con il log completo solo in modalità estesa.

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
CODEX_PING_COMMAND='codex exec --skip-git-repo-check --model gpt-5.4-mini -c model_reasoning_effort=medium ping'
TELEGRAM_BOT_TOKEN='...'
TELEGRAM_CHAT_ID='<chat_id>'
CODEX_PING_REPORT_FORMAT='minimal'
```

Se vuoi usare un path diverso:

```bash
export CODEX_PING_ENV_FILE=/path/assoluto/al/tuo/envfile
```

Se il `PATH` del cron fosse troppo povero, puoi forzare il binario:

```bash
export CODEX_BIN=/home/dietpi/.nvm/versions/node/v24.15.0/bin/codex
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

## Cron

Esempio base per le `08:05`:

```cron
5 8 * * * cd /home/dietpi/projects/codex_ping && /home/dietpi/.local/bin/uv run --script /home/dietpi/projects/codex_ping/codex_ping_report.py >> /tmp/codex_ping.cron.log 2>&1
```

Se vuoi passare un env file diverso dal default:

```cron
5 8 * * * cd /home/dietpi/projects/codex_ping && CODEX_PING_ENV_FILE=/path/assoluto/.env /home/dietpi/.local/bin/uv run --script /home/dietpi/projects/codex_ping/codex_ping_report.py >> /tmp/codex_ping.cron.log 2>&1
```

Il report minimale è già formattato a blocchi con una sintesi leggibile in chat.

Per il report completo invece:

```bash
CODEX_PING_REPORT_FORMAT=full uv run --script codex_ping_report.py
```

## Cosa legge da Codex

Il recap usa `codex app-server` e in particolare:

- `account/read`
- `account/rateLimits/read`

Questo evita di parsare output testuale fragile del TUI e segnala anche i casi in cui il login sembra scaduto o non valido.
