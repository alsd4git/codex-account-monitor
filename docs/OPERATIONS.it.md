# Codex Account Monitor: riferimento operativo

Italiano | [English](OPERATIONS.en.md)

Questa guida conserva i dettagli operativi e di compatibilita'. Per iniziare,
consulta la [guida italiana](../README.it.md) o la [English guide](../README.en.md).

[![CI](https://github.com/alsd4git/codex-account-monitor/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/alsd4git/codex-account-monitor/actions/workflows/tests.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-yellow.svg)](../LICENSE)

Monitor Python per:

1. eseguire un ping Codex a basso costo dentro una shell Bash;
2. salvare stdout/stderr in un log temporaneo;
3. leggere da Codex il recap di autenticazione e rate limits;
4. leggere lo stato dei crediti quando Codex lo espone;
5. leggere i reset manuali settimanali disponibili quando il backend Codex li espone;
6. inviare un recap compatto su Telegram, con il log completo solo in modalità estesa.

## Requisiti

Per privacy degli output e segnalazioni di vulnerabilita', leggi
[SECURITY.md](../SECURITY.md). Licenze esterne in
[THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md); verifiche per la pubblicazione
in [PUBLICATION_AUDIT.md](PUBLICATION_AUDIT.md).

- Python 3.10 o successivo e [uv](https://docs.astral.sh/uv/getting-started/installation/).
- `codex` disponibile in PATH.
- Un account Codex autenticato per leggere i limiti ed eseguire il ping.
- Linux o macOS con Bash e supporto Python `fcntl`; Windows nativo non e' supportato. Le unit systemd richiedono Linux.
- Telegram è opzionale; se configuri `TELEGRAM_BOT_TOKEN` e `TELEGRAM_CHAT_ID`, il report viene spedito anche in chat.
- Il bot riusa sempre la stessa chat: non crea una chat nuova a ogni run.
- Il log temporaneo viene cancellato localmente a fine run, a meno di `--keep-log`.

## Primo avvio

```bash
git clone https://github.com/alsd4git/codex-account-monitor.git
cd codex-account-monitor
uv sync --locked
uv run python -m codex_account_monitor --help
```

Il comando `--help` non accede all'account e non invia messaggi. La repo e la
dipendenza Telegram devono essere accessibili a chi esegue il clone; la
dipendenza `telegram-bot-core` e' pubblica, MIT e bloccata in `uv.lock`.
Il file `.env` e' opzionale. Configuralo come segue solo se vuoi Telegram o
modificare i default. Per la prima lettura reale usa
`uv run python -m codex_account_monitor --status-only --dry-run`; legge l'account senza
eseguire un ping. Un semplice `--dry-run` esegue invece il ping e puo' consumare
usage.

## Env Locale

Il programma legge automaticamente `.env` dalla root del clone, anche quando viene
avviato come modulo Python. `CODEX_PING_ENV_FILE` permette di indicare un altro file.

Esempio:

```bash
cp .env.example .env
chmod 600 .env
```

Poi compila dentro `.env`:

```bash
CODEX_PING_COMMAND="codex exec --ephemeral --skip-git-repo-check --ignore-user-config --model gpt-6-luna -C /tmp -c 'model_reasoning_effort=\"low\"' ping"
TELEGRAM_BOT_TOKEN='...'
TELEGRAM_CHAT_ID='<chat_id>'
TELEGRAM_ALLOWED_USER_IDS='[123456789]'
TELEGRAM_ALLOWED_CHAT_IDS='[-1001234567890]'
CODEX_PING_REPORT_FORMAT='minimal'
CODEX_PING_KEEP_LOG='0'
CODEX_PING_LOG_RETENTION_DAYS='14'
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

Se `CODEX_BIN` e' valorizzato ma il file non esiste piu' o non e' eseguibile,
lo script prova automaticamente a risolvere `codex` dal PATH/login shell e
segnala nel report quale fallback ha usato. In questo caso aggiorna o rimuovi
`CODEX_BIN` per evitare l'avviso alle esecuzioni successive.

## Uso con `uv`

```bash
uv run python -m codex_account_monitor
```

Senza un `.env`, lo script stampa solo il recap locale e salva comunque il log temporaneo.

Per un test rapido senza inviare Telegram:

```bash
uv run python -m codex_account_monitor --dry-run
```

Per iniziare la diagnostica dei problemi di installazione o runtime:

```bash
uv run python -m codex_account_monitor --doctor
```

`--doctor` controlla CLI/login Codex, configurazione Telegram, unit systemd e
directory necessarie. Le verifiche sono in sola lettura: non eseguono un ping,
non riavviano servizi, non inviano messaggi e non creano file. Il controllo
dell'endpoint dei reset manuali è best-effort e richiede un'autenticazione locale.

Per leggere solo login, crediti e limiti senza lanciare il ping:

```bash
uv run python -m codex_account_monitor --status-only --dry-run
```

Per leggere crediti, reset manuali e limiti in formato JSON:

```bash
uv run python -m codex_account_monitor --status-only --dry-run --json
```

Nota operativa:

- `--status-only` non lancia `codex exec`, quindi non apre la finestra delle 5h.
- Senza `--status-only`, viene eseguito un turno reale con l'obiettivo di aprire/aggiornare la finestra delle 5h. L'apertura dipende dal backend: una risposta `pong` da sola non la garantisce.
- `--dry-run` evita solo l'invio Telegram; il ping reale viene comunque eseguito se non passi `--status-only`.
- `CODEX_PING_KEEP_LOG=1` conserva il log temporaneo indicato nel recap; utile quando vuoi verificare stdout/stderr completi.
- Per i ping reali il log retained include anche una sezione `[telemetry]` con binario risolto, session id e snapshot rate-limit 5h prima/dopo. Il campo `transition` vale `opened`, `changed`, `unchanged`, `disappeared` o `unavailable`.
- Se il ping riesce ma il backend non restituisce una finestra 5h verificabile nei probe prima/dopo, il report lo segnala esplicitamente; non viene dedotta un'apertura solo dal fatto che `codex exec` abbia risposto `pong`.
- `CODEX_PING_LOG_RETENTION_DAYS=14` elimina i log temporanei retained piu' vecchi; `0` disabilita la retention.
- `CODEX_RESET_CREDIT_WARN_DAYS` controlla l'alert quando un reset manuale disponibile e' vicino alla scadenza; usa `0` per disabilitarlo.

## Reset in scadenza

Per gli earned reset disponibili, oltre alla lettura nei report e' disponibile
la [gestione delle scadenze](RESET_AUTOMATION.md) con CLI e pulsanti Telegram.
La policy predefinita e' **automatica**: avviso circa 30 minuti prima, consumo
circa 5 minuti prima. Override per reset e account prevalgono sul default.
Il worker si installa separatamente e non viene avviato dai timer ping esistenti.

```bash
uv run python -m codex_account_monitor.cli.resets list
uv run python -m codex_account_monitor.cli.resets --dry-run simulate
uv run python -m codex_account_monitor.installers.systemd reset-watch --dry-run
```

`list` legge l'account e registra riferimenti locali; `simulate`/`--dry-run` non
consumano reset, non inviano notifiche e non modificano lo stato dei reset.
Questo `--dry-run` ha un significato diverso da quello del report ping.

## Ping programmati

Il timer systemd e' la soluzione canonica: conserva i log in `journalctl`, puo'
recuperare un'esecuzione persa al boot e sostituisce automaticamente il blocco cron
gestito dal progetto senza toccare altre entry dell'utente. Tiene inoltre traccia
dei fallimenti del timer e invia un alert aggiuntivo solo al secondo errore
consecutivo, evitando notifiche duplicate nella stessa sequenza.

Anteprima:

```bash
uv run python -m codex_account_monitor.installers.systemd ping --dry-run
```

Installa, abilita e avvia i ping alle 08:00, 13:05 e 18:10:

```bash
uv run python -m codex_account_monitor.installers.systemd ping
```

Per un env file fuori dal clone:

```bash
uv run python -m codex_account_monitor.installers.systemd ping --env-file "/path/con spazi/codex.env"
```

Comandi operativi:

```bash
systemctl --user list-timers codex-ping.timer
systemctl --user start codex-ping.service
journalctl --user -u codex-ping.service -f
```

Gli orari predefiniti sono `08:00`, `13:05` e `18:10`. I due orari pomeridiani
danno alcuni minuti di margine dopo i confini attesi delle finestre; systemd puo'
comunque slittare fino a `AccuracySec=1min`. Non vengono pianificati riavvii
automatici dei servizi.

### Watcher reset settimanale opzionale

Se vuoi controllare automaticamente il reset settimanale, puoi installare un
secondo timer `systemd --user` indipendente dai ping delle 08:00, 13:05 e 18:10. Il
watcher interroga ogni cinque minuti `account/rateLimits/read`, memorizza
l'ultimo reset osservato e rileva sia un avanzamento programmato sia uno
spostamento significativo della scadenza in anticipo. Riconosce anche un calo
netto dell'uso weekly. Quando rileva un reset esegue un ping reale e invia il
normale report Telegram; se il ping fallisce, ritenta al controllo successivo.
Il file di stato conserva timestamp e codice di esito dell'ultimo tentativo.
Conserva anche la transizione osservata sulla finestra 5h (`opened`, `changed`,
`unchanged` o `unavailable`).
Il primo ciclo
serve solo a inizializzare lo stato e non consuma una chiamata `codex exec`.

Anteprima senza modificare il sistema:

```bash
uv run python -m codex_account_monitor.installers.systemd weekly-watch --dry-run
```

Installazione, abilitazione e avvio:

```bash
uv run python -m codex_account_monitor.installers.systemd weekly-watch
```

Verifica e log:

```bash
systemctl --user list-timers codex-weekly-watch.timer
journalctl --user -u codex-weekly-watch.service -f
```

Per disabilitarlo senza toccare il timer giornaliero:

```bash
systemctl --user disable --now codex-weekly-watch.timer
```

Lo stato viene salvato in
`~/.local/state/codex_ping_report/weekly-reset.json`; il lock runtime impedisce
esecuzioni concorrenti. `Persistent=true` recupera un controllo perso durante
un riavvio, mentre `AccuracySec=30s` limita lo slittamento del timer. Il
watcher rileva il cambio della finestra settimanale, ma l'API non espone un
acknowledgement separato che garantisca l'apertura della finestra 5h: il ping
reale viene comunque eseguito e la telemetria pre/post resta disponibile nei
log retained del report.

## Cron legacy

Installa o aggiorna il blocco cron gestito:

```bash
uv run python -m codex_account_monitor.installers.install_cron
```

Anteprima senza installare:

```bash
uv run python -m codex_account_monitor.installers.install_cron --dry-run
```

Per usare un file di configurazione fuori dal repository, l'installer quota il
percorso e imposta `CODEX_PING_ENV_FILE` nella singola entry cron:

```bash
uv run python -m codex_account_monitor.installers.install_cron --env-file "/path/con spazi/codex.env"
```

Esempio manuale per le `08:00`:

```cron
0 8 * * * cd /path/to/codex-account-monitor && /path/to/uv run python -m codex_account_monitor >> /tmp/codex_ping.cron.log 2>&1
```

Se vuoi passare un env file diverso dal default:

```cron
0 8 * * * cd /path/to/codex-account-monitor && CODEX_PING_ENV_FILE=/path/to/.env /path/to/uv run python -m codex_account_monitor >> /tmp/codex_ping.cron.log 2>&1
5 13 * * * cd /path/to/codex-account-monitor && CODEX_PING_ENV_FILE=/path/to/.env /path/to/uv run python -m codex_account_monitor >> /tmp/codex_ping.cron.log 2>&1
10 18 * * * cd /path/to/codex-account-monitor && CODEX_PING_ENV_FILE=/path/to/.env /path/to/uv run python -m codex_account_monitor >> /tmp/codex_ping.cron.log 2>&1
```

Il report minimale è già formattato a blocchi con una sintesi leggibile in chat.

Per rimuovere solo il blocco cron gestito dal progetto:

```bash
uv run python -m codex_account_monitor.installers.install_cron --remove
```

Per il report completo invece:

```bash
CODEX_PING_REPORT_FORMAT=full uv run python -m codex_account_monitor
```

## Listener Telegram

Puoi avviare un listener Telegram con:

```bash
uv run python -m codex_account_monitor --listen
```

Comandi canonici:

- `/status [full]` legge login, crediti, reset manuali e limiti senza aprire la finestra 5h.
- `/credits [full]` legge saldo, allowance individuale e reset manuali; `full` aggiunge il dettaglio completo dei reset.
- `/resets` mostra policy e pulsanti per usare, escludere o programmare i reset; [sintassi completa](RESET_AUTOMATION.md).
- `/ping [full]` esegue il ping reale e verifica la transizione osservata della finestra 5h.
- `/services [diag]` mostra i servizi systemd, incluso Kittylitter e T3; `diag` aggiunge timer, lingering, streak errori e probe Kittylitter/T3.
- Il probe Kittylitter prova il collegamento Iroh con timeout. I probe T3 verificano servizio systemd, endpoint locale dell'ambiente e health globale del relay; non provano la raggiungibilita' end-to-end del tunnel autenticato.
- `/remote [status|restart]` verifica remote-control oppure ne richiede esplicitamente il riavvio.
- `/help` mostra i comandi.

Kittylitter e T3 sono opzionali: se non installati, la diagnostica lo indica e
salta i probe T3. Per una porta diversa o T3 avviato senza la unit locale,
imposta `CODEX_T3_ENVIRONMENT_URL` all'URL completo dell'endpoint ambiente, per
esempio `http://127.0.0.1:4773/.well-known/t3/environment`. Sono ammessi HTTP(S)
senza credenziali nell'URL; il probe non invia token. Il servizio opzionale
assente resta indicato come tale anche se l'endpoint personalizzato risponde.

Il modello predefinito deve essere disponibile sul tuo account. Puoi cambiare
`CODEX_PING_COMMAND` se il CLI o l'account non supportano il default. Il comando
e' configurazione locale fidata eseguita dalla shell con i permessi dell'utente:
non inserire input Telegram o valori non fidati. `/remote restart` e' limitato
alla unit nota e ai mittenti/chat in allowlist.

`/start` resta un alias di `/help`. I vecchi comandi `/limits`, `/fullstatus`,
`/fullping`, `/crediti`, `/fullresetcredits`, `/resetcredits`,
`/diagnostics`, `/diagnostica`, `/healthremote`, `/restartremote` e
`/restartcodex` continuano a funzionare per compatibilita', ma non vengono
pubblicizzati nel menu Telegram. Il vecchio alias ambiguo `/remote` non riavvia
piu' il servizio: senza argomenti equivale a `/remote status`; per il riavvio
usa `/remote restart`.

Registra automaticamente il menu comandi mostrato da Telegram e BotFather:

```bash
uv run --locked python -m codex_account_monitor --sync-telegram-commands
```

Il comando usa `TELEGRAM_BOT_TOKEN`, non avvia né il report né il listener ed è idempotente. In alternativa, puoi impostare manualmente gli stessi comandi in BotFather con `/mybots` → *Edit Bot* → *Edit Commands*.

```text
status - Legge login, crediti e limiti
credits - Legge crediti e reset manuali
resets - Gestisce reset e policy automatiche
ping - Esegue il ping Codex
services - Mostra servizi e diagnostica
remote - Gestisce Codex remote-control
help - Mostra la guida ai comandi
```

Il listener usa long polling `getUpdates`: non blocca `sendMessage`, quindi timer e run manuali possono continuare a spedire messaggi. Un lock locale impedisce due listener sullo stesso host; un secondo lock evita `codex exec` concorrenti tra timer, `/ping` e invocazioni manuali. Evita comunque di avviare un webhook o un listener su un secondo host con lo stesso bot.
Gli invii Telegram usano fino a tre tentativi per errori transitori di rete,
rate limit 429 e server 5xx; errori 400/403, richieste non valide e problemi
di autorizzazione non vengono ritentati. Con `telegram-bot-core v0.2.0` viene
rispettato il `retry_after` restituito da Telegram, se non supera 30 secondi:
se il server richiede un'attesa più lunga, l'invio fallisce subito senza
ritentare prematuramente e senza bloccare a lungo il listener. Negli altri
casi il backoff rimane breve (1 e 2 secondi). I messaggi oltre il limite
Telegram di 4096 caratteri vengono divisi automaticamente senza perdere
contenuto. Anche il polling `getUpdates` rispetta `retry_after` sui 429
strutturati (minimo 5 secondi, attese lunghe suddivise in intervalli fino
a 300 secondi); il semplice `--listen-once` non rimane in attesa dopo un errore.
Il listener riceve `message` e `callback_query`; i callback dei reset rispettano
le stesse allowlist dei comandi e la revisione/account del reset.
Per una prova veloce:

```bash
nohup uv run python -m codex_account_monitor --listen >> /tmp/codex_ping.listener.log 2>&1 &
```

Per un servizio permanente, `systemd --user` e' piu' affidabile di `nohup`.

## systemd user service

Il listener puo' essere installato come servizio dell'utente corrente. Continua a
caricare `.env` dalla root del clone.

Anteprima della unit generata:

```bash
uv run python -m codex_account_monitor.installers.systemd listener --dry-run
```

Installa, abilita e avvia il servizio:

```bash
uv run python -m codex_account_monitor.installers.systemd listener
```

Installa e abilita senza avviare subito:

```bash
uv run python -m codex_account_monitor.installers.systemd listener --no-start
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
uv run python -m codex_account_monitor.installers.systemd remote-control --dry-run
```

Installa, abilita e avvia:

```bash
uv run python -m codex_account_monitor.installers.systemd remote-control
```

La unit usa `Restart=on-failure`: se il processo crasha viene riavviato, ma non fa restart periodici. Se la macchina sparisce dall'app ChatGPT mentre il processo risulta ancora vivo, riavvia manualmente il servizio.
`/remote status` distingue il processo systemd da una verifica locale dell'app-server; il vecchio `/healthremote` resta un alias compatibile. Il CLI Codex non espone al momento un probe di raggiungibilita' del canale remote-control, quindi il bot non esegue restart automatici alla cieca.

Comandi utili:

```bash
systemctl --user status codex-remote-control.service
systemctl --user restart codex-remote-control.service
systemctl --user stop codex-remote-control.service
journalctl --user -u codex-remote-control.service -f
```

La unit avvia Codex in foreground, cosi' systemd puo' monitorare il processo e
riavviarlo se termina in errore. Il `--no-daemon` evita che il CLI avvii un
daemon separato e termini subito:

```bash
/bin/bash -lc 'exec codex remote-control --no-daemon'
```

Questo evita di fissare il path npm assoluto del binario, quindi resta piu' robusto se aggiorni Codex o cambi installazione Node. Se `remote-control` segnala socket gia' in uso o connessione in errore, ferma eventuali processi manuali `codex app-server`, `codex app-server proxy` e `codex remote-control`, poi riavvia il servizio.

## Cosa legge da Codex

Questo progetto non e' un prodotto ufficiale OpenAI. Le forme dei payload RPC,
i crediti individuali e l'endpoint dei reset possono cambiare tra versioni o
piani. L'endpoint ChatGPT dei reset e' un'integrazione non documentata come API
pubblica; viene letto in best-effort. I report non consumano reset; il gestore
dedicato puo' consumarli secondo le policy descritte sopra.
La sintassi del CLI puo' essere verificata con `codex exec --help`; la presenza
del modello e la contabilizzazione dell'usage richiedono un account compatibile.

Il recap usa `codex app-server` e in particolare:

- `account/read`
- `account/rateLimits/read`

Questo evita di parsare output testuale fragile del TUI e segnala anche i casi in cui il login sembra scaduto o non valido.
Quando disponibile, lo stesso payload include anche `credits`; alcuni piani espongono solo lo stato dei crediti e non un saldo numerico.
Quando presente, `individualLimit` espone l'allowance numerica: totale, utilizzato,
residuo calcolato e prossimo reset. Il report mostra questi valori separatamente
dai reset manuali e dalle finestre 5h/settimanale.

I reset manuali sono letti prima dal campo RPC `rateLimitResetCredits`, quando
disponibile. Solo per i report, se il campo manca, resta la lettura best-effort
dall'endpoint ChatGPT usato dalla desktop app:

```text
https://chatgpt.com/backend-api/wham/rate-limit-reset-credits
```

Per autenticarsi usa `~/.codex/auth.json` e invia solo gli header richiesti da Codex Desktop. Il token non viene stampato nei report o nei log. **I redirect HTTP sono rifiutati** per questa richiesta autenticata: le credenziali non vengono inoltrate automaticamente ad altre destinazioni. Se l'endpoint cambia, non risponde o il token e' scaduto, il report continua comunque a mostrare login, crediti e rate limits.
Il parser accetta inoltre i payload nudi e le envelope `data`/`result` osservate
nelle diverse superfici Codex. Il report JSON espone `compatibility_warnings`
quando deve usare una forma alternativa o incontra una forma sconosciuta.

## Sviluppo

```text
codex_account_monitor/
├── cli/                 # Report, comandi reset e watcher settimanale
├── installers/          # Installazione cron e unit systemd
├── codex_status.py      # Protocollo Codex, autenticazione e limiti
├── codex_doctor.py      # Diagnostica locale
├── reset_manager.py     # Esecuzione e pianificazione dei reset
├── reset_policy.py      # Policy e stato persistente dei reset
├── telegram_*.py        # Trasporto, autorizzazione e comandi Telegram
├── report_format.py     # Formattazione dei report
├── paths.py             # Percorsi del clone e del file .env
└── systemd_utils.py     # Scrittura e attivazione delle unit
tests/
├── test_*.py            # Test con risposte Codex e Telegram simulate
└── fixtures/            # Payload di protocollo anonimizzati
docs/                    # Documentazione operativa e verifiche di pubblicazione
```

I comandi principali sono `uv run python -m codex_account_monitor`,
`uv run python -m codex_account_monitor.cli.resets` e
`uv run python -m codex_account_monitor.cli.weekly_watch`.
L'installer systemd è unico:

```bash
uv run python -m codex_account_monitor.installers.systemd --help
uv run python -m codex_account_monitor.installers.systemd ping --dry-run
```

I sottocomandi sono `listener`, `ping`, `weekly-watch`, `reset-watch` e
`remote-control`. Ognuno supporta `--dry-run` e `--no-start`. Per esempio,
`systemd ping` sostituisce il precedente modulo `install_systemd_ping_timer`;
i vecchi moduli installer sono stati rimossi. Nomi delle unit, intervalli,
timeout e policy restano invariati. Cron conserva il proprio comando
`uv run python -m codex_account_monitor.installers.install_cron`.

I tre script `codex_ping_report.py`, `codex_resets.py` e `codex_weekly_watch.py`
in root delegano alle CLI del package. Mantengono funzionanti i comandi e i
servizi già installati; non contengono logica applicativa. I nuovi installer
generano comandi basati sui moduli. Il riordino non richiede di reinstallare
timer o servizi esistenti e non sposta `.env` né lo stato locale.

Il progetto resta eseguibile dal clone con `uv`, senza un nuovo backend di build.
`tests/__init__.py` mantiene la scoperta dei test con il comando seguente.

Check rapidi:

```bash
uv run ruff format --check .
uv run ruff check .
uv run python -m compileall -q codex_account_monitor tests codex_ping_report.py codex_resets.py codex_weekly_watch.py
uv run python -m unittest discover -v
uv run python -m codex_account_monitor --status-only --dry-run
```

## Affidabilità e log

Gli alert per almeno due ping programmati falliti consecutivamente vengono
considerati notificati **solo dopo la consegna Telegram riuscita**: se
l'invio fallisce o Telegram non è configurato, un errore programmato successivo
ritenterà l'avviso. Un ping programmato riuscito azzera la serie di errori.
Se la costruzione del report fallisce dopo la creazione del log temporaneo,
il file viene rimosso salvo `--keep-log`, che ne permette l'analisi manuale.

## Security

- Non committare `.env`, token Telegram, chat id personali o output dei log.
- Il token Telegram viene letto solo da ambiente o env file, mai dalla command line.
- Il listener richiede sia `TELEGRAM_ALLOWED_USER_IDS` sia chat autorizzate;
  `TELEGRAM_CHAT_ID` è il default per `TELEGRAM_ALLOWED_CHAT_IDS`.
- Evita comandi arbitrari via Telegram: aggiungi solo azioni esplicite e validate.
