# Codex Account Monitor: guida italiana

Italiano | [English](README.en.md) | [Home](README.md)

[![CI](https://github.com/alsd4git/codex-account-monitor/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/alsd4git/codex-account-monitor/actions/workflows/tests.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-yellow.svg)](LICENSE)

Codex Account Monitor legge lo stato dell'account, i limiti, i crediti
individuali e i reset disponibili quando Codex li espone. Puo' eseguire un
ping reale, inviare report a Telegram, ascoltare comandi autorizzati e installare
servizi utente opzionali su Linux. Non e' un prodotto ufficiale OpenAI. Le API
e le funzionalita' possono cambiare tra versioni di Codex e piani account.

## Requisiti e installazione

- Python 3.10 o successivo, [uv](https://docs.astral.sh/uv/getting-started/installation/)
  e un eseguibile `codex` autenticato nel `PATH`.
- Linux o macOS con Bash e Python `fcntl`. Windows nativo non e' supportato.
  Gli installer systemd richiedono Linux e un bus utente funzionante.
- Telegram e' opzionale. Il modello configurato deve essere disponibile per
  l'account.

```sh
git clone https://github.com/alsd4git/codex-account-monitor.git
cd codex-account-monitor
uv sync --locked
uv run python -m codex_account_monitor --help
```

Copia l'esempio solo se vuoi usare Telegram o cambiare i valori predefiniti:

```sh
cp .env.example .env
chmod 600 .env
```

Il programma carica `.env` dalla root del clone, anche sotto systemd. Per un
altro file imposta `CODEX_PING_ENV_FILE` o passa `--env-file` agli installer.
Non committare token o informazioni private dell'account. La dipendenza
`telegram-bot-core` e' pubblica e bloccata in `uv.lock`.

## Report e diagnostica

```sh
# Legge l'account senza ping o invio Telegram.
uv run python -m codex_account_monitor --status-only --dry-run

# La stessa lettura in JSON. L'output puo' contenere identita' e percorsi locali.
uv run python -m codex_account_monitor --status-only --dry-run --json

# Diagnostica locale senza ping, invii o riavvii.
uv run python -m codex_account_monitor --doctor

# Ping Codex reale; invia il report a Telegram se configurato.
uv run python -m codex_account_monitor
```

Nel comando report, `--dry-run` disabilita solo l'invio Telegram: **senza
`--status-only` esegue un ping reale e puo' consumare usage**. Il backend puo'
non aprire una finestra di cinque ore anche dopo una risposta corretta. Quando
possibile il report confronta lo stato osservato prima e dopo il ping. Il
formato `full` include dettagli e output aggiuntivi; vedi `.env.example`.

Il log temporaneo viene eliminato a fine esecuzione salvo l'uso di `--keep-log`.
I log conservati possono contenere dati sensibili. `CODEX_PING_LOG_RETENTION_DAYS`
controlla la retention; `0` disabilita la pulizia per scadenza. Rivedi report e
log prima di condividerli. Vedi [SECURITY.md](SECURITY.md).

## Telegram

Imposta nel `.env` locale `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` e una lista
esplicita `TELEGRAM_ALLOWED_USER_IDS`. La lista delle chat usa
`TELEGRAM_ALLOWED_CHAT_IDS` e, se non impostata, `TELEGRAM_CHAT_ID`. Il
listener richiede l'autorizzazione sia dell'utente sia della chat. Per sintassi
e altre opzioni vedi `.env.example`.

```sh
# Registra il menu del bot senza avviare il listener.
uv run python -m codex_account_monitor --sync-telegram-commands

# Listener in primo piano; termina con Ctrl-C.
uv run python -m codex_account_monitor --listen
```

| Comando | Azione |
| --- | --- |
| `/status [full]` | Legge stato e limiti senza ping. |
| `/credits [full]` | Legge crediti e dettagli dei reset. |
| `/resets` | Mostra policy e azioni disponibili per i reset. |
| `/ping [full]` | Esegue un ping reale e controlla la transizione osservata. |
| `/services [diag]` | Mostra i servizi; `diag` aggiunge la diagnostica locale. |
| `/remote [status\|restart]` | Controlla o riavvia esplicitamente il servizio remote-control previsto. |
| `/help` | Mostra la guida. |

Il listener usa long polling e puo' coesistere con report manuali e timer. Usa
un solo listener per bot: non configurare anche un webhook o un listener su un
altro host. I lock locali impediscono listener duplicati e ping concorrenti
sullo stesso host. Telegram non permette di eseguire comandi arbitrari.

## Servizi programmati

L'installer systemd supporta `listener`, `ping`, `weekly-watch`, `reset-watch`
e `remote-control`. Controlla l'anteprima prima di installare:

```sh
uv run python -m codex_account_monitor.installers.systemd --help
uv run python -m codex_account_monitor.installers.systemd listener --dry-run
uv run python -m codex_account_monitor.installers.systemd ping --dry-run
```

Senza `--dry-run`, l'installer scrive e abilita il servizio o timer scelto e
normalmente lo avvia. `--no-start` installa senza avviare. Per esempio:

```sh
uv run python -m codex_account_monitor.installers.systemd listener
uv run python -m codex_account_monitor.installers.systemd ping
systemctl --user status codex-ping-bot.service
systemctl --user list-timers codex-ping.timer
journalctl --user -u codex-ping.service -f
```

I ping sono programmati alle 08:00, 13:05 e 18:10 locali. Systemd puo' ritardare
l'esecuzione secondo l'accuratezza del timer. Per avviare i servizi utente dopo
un riavvio anche senza login interattivo, abilita il lingering:

```sh
loginctl enable-linger "$USER"
```

Il watcher settimanale opzionale controlla ogni cinque minuti e puo' eseguire
un ping reale quando rileva un reset settimanale. Il primo ciclo inizializza
soltanto lo stato. Il watcher e' indipendente dal timer dei ping. Remote-control
usa un servizio separato. Un processo attivo non garantisce che il canale remoto
sia raggiungibile; non vengono installati riavvii periodici alla cieca. E'
disponibile anche un installer cron legacy:

```sh
uv run python -m codex_account_monitor.installers.install_cron --dry-run
```

## Scadenza dei reset

Il worker separato dei reset ha un **default automatico**: avvisa circa 30
minuti prima della scadenza e tenta di usare i reset idonei circa cinque minuti
prima. Le eccezioni per account o singolo reset possono cambiarne il
comportamento. Il timer dei ping non abilita il worker.

```sh
# Legge i reset e salva riferimenti locali, senza consumarli.
uv run python -m codex_account_monitor.cli.resets list

# Simula senza consumare reset, inviare notifiche o scrivere lo stato dei reset.
uv run python -m codex_account_monitor.cli.resets --dry-run simulate

# Mostra l'installazione del worker senza abilitarlo.
uv run python -m codex_account_monitor.installers.systemd reset-watch --dry-run
```

Il `--dry-run` della CLI reset e' diverso da quello del report. Le azioni reali
`use`, i cicli dovuti del worker e la riconciliazione possono consumare reset.
Usa un solo gestore automatico per account: i lock non coordinano altri
programmi. La [guida ai reset](docs/RESET_AUTOMATION.md) descrive modalita',
eccezioni, pulsanti Telegram e precauzioni operative.

## Compatibilita' e sviluppo

Il report usa le RPC dell'app-server Codex per account e limiti. Limiti
individuali e reset dipendono dall'account e dalla versione della CLI. Se la RPC
non espone i reset, i soli report usano come fallback un endpoint ChatGPT
autenticato e best-effort. I redirect vengono rifiutati. Non considerare questa
integrazione un'API pubblica stabile.

```sh
uv sync --locked --dev
uv run ruff format --check .
uv run ruff check .
uv run python -m unittest discover -v
```

I test usano risposte Codex e Telegram simulate. Per dettagli operativi,
alias di compatibilita' e risoluzione dei problemi vedi il
[riferimento operativo](docs/OPERATIONS.it.md). Le segnalazioni di sicurezza sono
descritte in [SECURITY.md](SECURITY.md); le licenze esterne in
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
