# Reset in scadenza

Italiano | [English](RESET_AUTOMATION.en.md)

Il gestore usa gli earned reset Codex: non acquista crediti e non modifica
l'allowance monetaria dell'utente/workspace. CLI, bot e worker condividono
policy, stato, controlli account e consumo. Non richiede Refill e non ne include
codice. Il protocollo e gli esiti sono documentati da
[OpenAI](https://learn.chatgpt.com/docs/app-server#auth-endpoints).

## Default e precedenza

La modalita' predefinita e' **auto**, come richiesto per salvare i reset in
scadenza: avviso circa 30 minuti prima e tentativo di consumo circa 5 minuti
prima. L'avviso non richiede una risposta per autorizzare il tentativo auto.

La precedenza e': override del singolo reset, policy dell'account attualmente
autenticato, policy globale salvata, default env. Un reset programmato
esplicitamente mantiene il suo orario anche se cambia la modalita' dell'account.
`skip` disabilita quel reset; `mode TOKEN inherit` elimina la sua eccezione e
la sua programmazione. Le policy degli account sono ricordate quando si cambia
login/workspace; il worker agisce soltanto sull'account autenticato nel CLI.
Un nuovo account eredita il default globale, quindi normalmente `auto`.

Usa un solo sistema di consumo automatico per account. Il lock coordina questo
bot, CLI e worker, ma non coordina Refill o altri programmi con stato proprio.

```dotenv
CODEX_RESET_MODE=auto
CODEX_RESET_NOTICE_MINUTES=30
CODEX_RESET_MARGIN_MINUTES=5
```

Le modalita' sono `auto`, `confirm`, `off`. In `confirm` ricevi l'avviso e devi
usare o programmare il reset. In `off` non c'e' consumo automatico ne' preavviso
per quel reset, ma resta possibile un `use` manuale esplicito. I minuti sono
interi: `0 < margin < notice <= 10080`. Un override persistito prevale sull'env;
`inherit` lo rimuove. I reset senza scadenza sono visibili e utilizzabili
manualmente, ma non vengono consumati dal salvataggio automatico a scadenza.

La configurazione globale si puo' modificare anche senza login/RPC disponibile.
Quella account/reset richiede una lettura aggiornata per identificare il target.
Spegnere il default globale non elimina override gia' espliciti e non annulla un
tentativo incerto gia' autorizzato.

## CLI e Telegram

Esegui `uv run python -m codex_account_monitor.cli.resets list` oppure `/resets` per ottenere riferimenti
brevi stabili ai reset del login attuale. Questi riferimenti sono locali al
nostro gestore, non sono credenziali o ID da inventare a mano.

| Argomenti dopo `uv run python -m codex_account_monitor.cli.resets` | Messaggio Telegram | Effetto |
| --- | --- | --- |
| `list` | `/resets` o `/resets list` | Elenco, quota, scadenze e policy effettive |
| `use TOKEN` | `/resets use TOKEN` | Consuma subito quel reset |
| `skip TOKEN` | `/resets skip TOKEN` | Esclude il reset dall'automatismo |
| `auto TOKEN` | `/resets auto TOKEN` | Ripristina il consumo a scadenza per quel reset |
| `at TOKEN HH:MM` | `/resets at TOKEN HH:MM` | Programma oggi nell'orario locale |
| `at TOKEN DATA_ISO` | `/resets at TOKEN DATA_ISO` | Programma con data e offset esplicito |
| `in TOKEN MINUTI` | `/resets in TOKEN MINUTI` | Programma tra N minuti |
| `mode account off` | `/resets mode account off` | Override dell'account attuale |
| `mode global confirm` | `/resets mode global confirm` | Default globale con conferma |
| `mode TOKEN confirm` | `/resets mode TOKEN confirm` | Conferma per un singolo reset |
| `mode account inherit` | `/resets mode account inherit` | Torna al default globale |
| `config account margin 3` | `/resets config account margin 3` | Margine account di 3 minuti |
| `config global notice 45` | `/resets config global notice 45` | Preavviso globale di 45 minuti |
| `config account notice inherit` | `/resets config account notice inherit` | Rimuove l'override del preavviso |
| `simulate` | `/resets simulate` | Simula il ciclo corrente senza azioni/stato/notifiche |
| `tick` | `/resets tick` | Esegue un ciclo reale; puo' consumare reset |
| `reconcile` | `/resets reconcile` | Riconcilia il tentativo incerto con la stessa chiave |
| `resume` | `/resets resume` | Riabilita l'account sospeso, dopo verifica accesso |

I target `global`, `account` e `TOKEN` accettano `mode auto|confirm|off|inherit`.
`config global|account notice|margin VALORE` accetta un numero oppure `inherit`.
Tutti gli orari programmati devono essere futuri e precedere la scadenza.
Una data completa richiede un offset, per esempio `2026-12-01T09:00:00+01:00`;
`HH:MM` indica oggi, non sposta implicitamente una data passata a domani.
Per date vicine a un cambio DST, preferisci la data ISO con offset esplicito.

`list` salva soltanto riferimenti/stato locale; non consuma reset e non invia
notifiche. Le azioni `use` e `reconcile` stampano l'esito e, se configurato,
inviano la notifica Telegram. `tick` e' il ciclo operativo completo.
`--json` e' disponibile per l'output CLI. `--state-file` seleziona uno stato
alternativo. `--dry-run` simula anche le azioni mutanti senza consumare, inviare
Telegram o scrivere lo stato; non riutilizzare riferimenti creati soltanto in
una simulazione. Nel report ping storico `--dry-run` evita invece solo Telegram:
sono due entrypoint distinti.

## Pulsanti

I preavvisi e `/resets` mostrano `Usa ora`, `Non usare`, `Usa a scadenza (auto)` e
`Programma`. Quest'ultimo apre le scelte tra 1/5 minuti o un orario scritto con
`/resets at ...`. Nessuna Mini App o porta HTTP pubblica e' necessaria.

Anche i callback richiedono entrambe le allowlist utente/chat. Sono vincolati al
reset, all'account corrente e alla revisione dello stato. Click vecchi, doppi,
inviati da altre chat o su reset non piu' disponibili non avviano consumi.
Al riavvio il listener tratta i callback pendenti anche quando scarta i vecchi
comandi testuali. Una cancellazione e' efficace quando il bot ne conferma il
salvataggio: un click mentre il listener e' offline potrebbe arrivare dopo che
il worker ha gia' eseguito un'azione dovuta.

Il menu dei comandi si aggiorna con il comando esistente:

```sh
uv run python -m codex_account_monitor --sync-telegram-commands
```

Serve riavviare il listener per caricare il supporto ai nuovi callback.

## Worker systemd opzionale

Il nuovo worker e' separato da listener, ping giornalieri e watcher settimanale.
Installarlo/abilitarlo avvia la policy automatica e puo' consumare un reset gia'
vicino alla scadenza. Copiare codice o configurare l'env da soli non lo avvia.

Anteprima:

```sh
uv run python -m codex_account_monitor.installers.systemd reset-watch --dry-run
```

Per disabilitare prima l'automatismo sull'account attuale:

```sh
uv run python -m codex_account_monitor.cli.resets mode account off
```

Installazione e controllo su Linux con systemd user manager:

```sh
uv run python -m codex_account_monitor.installers.systemd reset-watch
systemctl --user list-timers codex-reset-watch.timer
journalctl --user -u codex-reset-watch.service -f
```

`--env-file /path/to/.env` mantiene la configurazione fuori dal clone;
altrimenti viene letto l'env accanto al file Python. `--no-start` installa e
abilita il timer senza avviarlo adesso: potra' avviarsi al boot successivo.

Il timer controlla ogni 30 secondi con `AccuracySec=1s`. Il worker usa la cache
per i cicli senza scadenze vicine e aggiorna il discovery RPC almeno ogni
cinque minuti; gli eventi dovuti fanno una lettura fresca. Non viene consumata
usage di inferenza per questi controlli. I preavvisi sono approssimativi per
discovery, rete e disponibilita' della macchina. Il margine di 5m non garantisce
un consumo se host/rete restano indisponibili fino alla scadenza.

Per fermare soltanto questo automatismo:

```sh
systemctl --user disable --now codex-reset-watch.timer
```

Un oneshot gia' avviato puo' essere ancora in corso; fermare il timer non annulla
un consumo gia' accettato dal backend. Il watcher settimanale esistente continua
a rilevare i reset e puo' mandare il ping al suo controllo successivo.

## Persistenza e fallimenti

Stato privato in `~/.local/state/codex_ping_report/resets.json`, file `0600`,
directory nuove `0700`, con lock tra CLI, bot e worker. `CODEX_RESET_STATE_FILE`
puo' cambiare il percorso. Non condividere il file: contiene riferimenti account,
crediti e chiavi di idempotenza. Non contiene token OAuth o Telegram.

Prima del consumo si verificano nuovamente account, credito e restrizioni
workspace/spesa. Il trasporto RPC verifica ancora il login/account prima di
inviare il consumo. Non c'e' consumo automatico tramite endpoint HTTP legacy:
se mancano i dettagli RPC o l'account, il gestore si ferma. Il report normale
mantiene il fallback HTTP di sola lettura per CLI vecchi.

La chiave di idempotenza e' salvata e sincronizzata su disco prima della
richiesta. Un timeout o esito ignoto mantiene il tentativo pendente; `reconcile`
e i cicli successivi riusano quella chiave senza scegliere un secondo credito.
Le modifiche di policy per l'account con tentativo pendente vengono rifiutate
finche' non e' riconciliato. Non cancellare lo stato per risolvere un timeout.

`reset` e `alreadyRedeemed` indicano consumo/conferma del medesimo tentativo.
`nothingToReset` e `noCredit` non sono presentati come consumi riusciti; se il
credito resta disponibile il worker ritenta dopo almeno un minuto, fino alla
scadenza. Se il consumo e' confermato ma l'accesso ordinario non risulta
ripristinato, gli altri consumi vengono sospesi. `resume` richiede una nuova
lettura che confermi accesso ordinario consentito.

Notifiche ed esiti hanno una coda persistente. Un errore Telegram non ritenta
il consumo: conserva il messaggio e ritenta la consegna successivamente. Un
invio dal risultato di rete incerto puo' produrre una notifica duplicata.
L'indisponibilita' di Telegram non disattiva la policy automatica gia' impostata;
le conferme richieste in modalita' `confirm` restano invece necessarie.

## Verifiche

I test dei reset usano backend e Telegram simulati, comprese azioni di consumo,
cambio account, timeout e riconciliazione, click duplicati/non autorizzati,
override persistenti, pianificazioni e mancata consegna delle notifiche.

```sh
uv sync --locked --dev
uv run ruff format --check .
uv run ruff check .
uv run python -m unittest discover -v
```

Per verificare solo il contratto di lettura del proprio CLI senza scrivere
stato o consumare reset:

```sh
uv run python -m codex_account_monitor.cli.resets --dry-run --json list
```
