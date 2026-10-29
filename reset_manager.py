"""Account-bound reset automation. No inference turns or credential-file access."""

from __future__ import annotations

import hashlib
import math
import secrets
import time
import uuid
from typing import Any

import codex_status
from reset_policy import (
    StateStore,
    credit_view,
    due_at,
    effective_policy,
    parse_schedule,
    timestamp,
    update_policy,
)

OUTCOMES = {
    "reset": "consumato",
    "alreadyRedeemed": "consumo precedente confermato",
    "nothingToReset": "nessuna finestra da resettare; riprovero' prima della scadenza",
    "noCredit": "nessun reset disponibile",
}


def codex_bucket(snapshot: dict) -> dict | None:
    buckets = snapshot.get("rateLimitsByLimitId")
    bucket = buckets.get("codex") if isinstance(buckets, dict) else None
    if bucket is None:
        bucket = snapshot.get("rateLimits")
    return bucket if isinstance(bucket, dict) and bucket.get("limitId") in (None, "codex") else None


def quota_summary(snapshot: dict) -> str:
    bucket = codex_bucket(snapshot) or {}
    lines = []
    for name in ("primary", "secondary"):
        window = bucket.get(name)
        if not isinstance(window, dict):
            continue
        label = {300: "5h", 10080: "weekly"}.get(window.get("windowDurationMins"), name)
        value = window.get("usedPercent")
        remaining = (
            f"{max(0, 100 - value):g}%"
            if isinstance(value, (int, float)) and math.isfinite(value)
            else "n/a"
        )
        reset = codex_status.parse_iso_timestamp(window.get("resetsAt"))
        try:
            reset_label = timestamp(reset)
        except (ValueError, OverflowError, OSError):
            reset_label = "n/a"
        lines.append(f"{label}: {remaining} residuo · reset {reset_label}")
    return "\n".join(lines)


def rpc_result(payload: dict, request_id: int) -> dict:
    response = payload.get("responses", {}).get(request_id, {})
    result = response.get("result")
    if response.get("error") or not isinstance(result, dict):
        raise RuntimeError("Codex RPC unavailable; no new reset can be authorized")
    value = result.get("data", result)
    if not isinstance(value, dict):
        raise RuntimeError("Codex RPC returned an unexpected payload")
    return value


class CodexResetBackend:
    def __init__(self, shell: str = "bash", timeout: int = 20):
        self.shell, self.timeout = shell, timeout
        self.warning = None

    def read(self) -> dict:
        binary, self.warning = codex_status.resolve_codex_binary_with_warning(self.shell)
        payload = codex_status.call_codex_app_server(self.timeout, binary)
        if (rpc_result(payload, 2).get("account") or {}).get("type") != "chatgpt":
            raise RuntimeError("Reset management requires a ChatGPT login")
        return rpc_result(payload, 3)

    def consume(self, account_id: str, request: dict) -> tuple[str, dict]:
        binary, self.warning = codex_status.resolve_codex_binary_with_warning(self.shell)
        payload = codex_status.call_codex_app_server(
            self.timeout, binary, consume=request, expected_account_id=account_id
        )
        outcome = rpc_result(payload, 4).get("outcome")
        if not isinstance(outcome, str) or outcome not in OUTCOMES:
            raise RuntimeError("Unknown reset outcome; pending attempt retained")
        return outcome, rpc_result(payload, 5)


class ResetManager:
    def __init__(self, store: StateStore, backend: Any, *, clock=time.time, notify=None):
        self.store, self.backend, self.clock, self.notify = store, backend, clock, notify

    def save(self) -> None:
        if not self.dry_run:
            self.store.save(self.state)

    def sync(self, snapshot: dict) -> None:
        account_id = snapshot.get("accountId")
        if not isinstance(account_id, str) or not account_id:
            raise RuntimeError("RPC accountId unavailable; account policies cannot be bound safely")
        key = hashlib.sha256(account_id.encode()).hexdigest()
        self.account_id, self.account_key, self.snapshot = account_id, key, snapshot
        self.account = self.state["accounts"].setdefault(
            key, {"policy": {}, "credits": {}, "outbox": []}
        )
        self.account["limits"] = quota_summary(snapshot)
        self.state.update(active=key, last_poll=self.clock())
        records = self.account["credits"]
        for record in records.values():
            record["available"] = False
        summary = snapshot.get("rateLimitResetCredits")
        rows = summary.get("credits") if isinstance(summary, dict) else None
        for row in rows if isinstance(rows, list) else []:
            if (
                not isinstance(row, dict)
                or not isinstance(row.get("id"), str)
                or not row["id"]
                or row.get("resetType") != "codexRateLimits"
            ):
                continue
            expires = row.get("expiresAt")
            if expires is not None and (
                isinstance(expires, bool)
                or not isinstance(expires, (int, float))
                or not math.isfinite(expires)
            ):
                continue
            record = records.setdefault(
                row["id"], {"token": secrets.token_urlsafe(9), "revision": 0}
            )
            if "expires" in record and record["expires"] != expires:
                record["revision"] += 1
                record.pop("notice_sent", None)
            record.update(
                expires=expires,
                available=summary.get("availableCount") != 0
                and row.get("status") == "available"
                and (expires is None or expires > self.clock()),
            )

    def validate_policies(self) -> None:
        effective_policy(self.state, {})
        for account in self.state["accounts"].values():
            effective_policy(self.state, account)
            for credit in account["credits"].values():
                effective_policy(self.state, account, credit)

    def credit(self, token: str, revision: int | None = None) -> tuple[str, dict]:
        for credit_id, record in self.account["credits"].items():
            if record["token"] == token:
                if revision is not None and record["revision"] != revision:
                    raise ValueError("Questo pulsante e' superato; aggiorna con /resets")
                if record.get("done") or not record.get("available"):
                    raise ValueError("Reset non piu' disponibile; aggiorna con /resets")
                return credit_id, record
        raise ValueError("Reset sconosciuto per l'account attualmente autenticato")

    def flush(self) -> None:
        if (
            self.dry_run
            or self.notify is None
            or self.clock() < self.account.get("delivery_retry_at", 0)
        ):
            return
        queue = self.account["outbox"]
        while queue:
            event = queue[0]
            if event.get("notice"):
                record = next(
                    (r for r in self.account["credits"].values() if r["token"] == event["token"]),
                    None,
                )
                if (
                    record is None
                    or not record.get("available")
                    or record.get("done")
                    or effective_policy(self.state, self.account, record).mode == "off"
                ):
                    queue.pop(0)
                    self.save()
                    continue
                event = {**credit_view(self.state, self.account, record), "notice": True}
            try:
                self.notify(event)
            except Exception:
                # Delivery is independent of an already-authorized automatic reset.
                self.account["delivery_retry_at"] = self.clock() + 60
                self.save()
                return
            queue.pop(0)
            self.save()

    def consume(self, credit_id: str, *, reconcile: bool = False) -> str:
        record = self.account["credits"][credit_id]
        if self.account.get("halted") and not reconcile:
            raise RuntimeError("Account reset automation halted; inspect usage and run resume")
        if self.dry_run:
            return "Simulazione: consumerebbe il reset, nessuna richiesta inviata"
        pending = self.account.get("pending")
        if pending and pending["creditId"] != credit_id:
            raise RuntimeError(
                "Un tentativo incerto e' in attesa: esegui reconcile prima di modificare reset"
            )
        if not pending:
            fresh = self.backend.read()
            if fresh.get("accountId") != self.account_id:
                raise RuntimeError("Account cambiato; consumo annullato")
            self.sync(fresh)
            if not record.get("available"):
                raise RuntimeError("Reset scaduto o non piu' disponibile")
            bucket = codex_bucket(fresh)
            if bucket is None:
                raise RuntimeError("Quota Codex sconosciuta; consumo annullato")
            if bucket.get("spendControlReached") or bucket.get("rateLimitReachedType") not in (
                None,
                "rate_limit_reached",
            ):
                raise RuntimeError("Restrizione workspace/spesa; consumo annullato")
            pending = {"creditId": credit_id, "idempotencyKey": str(uuid.uuid4())}
            self.account["pending"] = pending
            self.save()  # Crash/timeout recovery must reuse this exact key.
        try:
            outcome, after = self.backend.consume(self.account_id, pending)
            if (
                not isinstance(outcome, str)
                or outcome not in OUTCOMES
                or after.get("accountId") != self.account_id
            ):
                raise RuntimeError("Esito/account non verificato; tentativo conservato")
        except Exception:
            if self.account.get("uncertain_key") != pending["idempotencyKey"]:
                self.account["uncertain_key"] = pending["idempotencyKey"]
                self.account["outbox"].append(
                    {
                        "text": f"⚠️ Reset {record['token']}: esito incerto. Il tentativo sara' riconciliato con la stessa chiave; non avvio un secondo consumo."
                    }
                )
                self.save()
                self.flush()
            raise
        self.sync(after)
        previous_result = record.get("result")
        record.update(result=outcome, revision=record["revision"] + 1)
        if outcome in {"reset", "alreadyRedeemed"}:
            record["done"] = True
        else:
            record["retry_after"] = self.clock() + 60
        if (
            outcome in {"reset", "alreadyRedeemed"}
            and after.get("ordinaryUsageAllowed") is not True
        ):
            self.account["halted"] = True
        self.account.pop("pending", None)
        text = f"🔁 Reset {record['token']}: {OUTCOMES[outcome]} ({outcome})"
        if self.account.get("limits"):
            text += "\n" + self.account["limits"]
        if self.account.get("halted"):
            text += "\n⚠️ Accesso ripristinato non confermato; altri consumi sospesi."
        if previous_result != outcome:
            self.account["outbox"].append({"text": text})
        self.save()
        return text

    def idle(self) -> bool:
        account = self.state["accounts"].get(self.state.get("active"))
        now = self.clock()
        if (
            not account
            or now - self.state.get("last_poll", 0) >= 300
            or account.get("pending")
            or (account.get("outbox") and now >= account.get("delivery_retry_at", 0))
        ):
            return False
        for record in account["credits"].values():
            if (
                not record.get("available")
                or record.get("done")
                or record.get("expires") is None
                or record["expires"] <= now
            ):
                continue
            policy = effective_policy(self.state, account, record)
            notice_due = record["expires"] - policy.notice * 60
            if policy.mode != "off" and not record.get("notice_sent") and now >= notice_due:
                return False
            due = due_at(self.state, account, record)
            if (
                not account.get("halted")
                and due is not None
                and now >= max(due, record.get("retry_after", 0))
            ):
                return False
        return True

    def tick(self) -> str:
        now = self.clock()
        for record in self.account["credits"].values():
            if record.get("done") or not record.get("available") or record.get("expires") is None:
                continue
            policy = effective_policy(self.state, self.account, record)
            if (
                policy.mode != "off"
                and not record.get("notice_sent")
                and record["expires"] - now <= policy.notice * 60
            ):
                self.account["outbox"].append(
                    {**credit_view(self.state, self.account, record), "notice": True}
                )
                record["notice_sent"] = True  # The queued event survives failed delivery.
        self.save()
        if self.account.get("pending"):
            return self.consume(self.account["pending"]["creditId"], reconcile=True)
        if self.account.get("halted"):
            return "Consumo automatico sospeso: usa resume dopo la verifica"
        ordered = sorted(
            self.account["credits"].items(), key=lambda item: item[1].get("expires") or math.inf
        )
        for credit_id, record in ordered:
            due = due_at(self.state, self.account, record)
            if due is not None and now >= max(due, record.get("retry_after", 0)):
                return self.consume(credit_id)
        return "Nessun reset da consumare ora"

    def command(self, words: list[str], revision: int | None) -> str:
        command = words[0] if words else "list"
        if command == "list" and len(words) <= 1:
            return "Reset e policy aggiornati"
        if command == "tick" and len(words) == 1:
            return self.tick()
        if command == "reconcile" and len(words) == 1:
            pending = self.account.get("pending")
            return (
                self.consume(pending["creditId"], reconcile=True)
                if pending
                else "Nessun tentativo incerto"
            )
        if command == "resume" and len(words) == 1:
            if self.snapshot.get("ordinaryUsageAllowed") is not True:
                raise ValueError("L'accesso ordinario non risulta ripristinato")
            self.account.pop("halted", None)
            return "Account riabilitato"
        if self.account.get("pending"):
            raise RuntimeError(
                "Tentativo incerto presente; esegui reconcile prima di modificare le policy"
            )
        if command == "mode" and len(words) == 3:
            target, mode = words[1:]
            if target in {"global", "account"}:
                policy = self.state["policy"] if target == "global" else self.account["policy"]
                update_policy(policy, "mode", mode)
            else:
                _, record = self.credit(target, revision)
                update_policy(record, "mode", mode)
                record.pop("at", None)
                record["revision"] += 1
            return "Modalita' aggiornata"
        if command == "config" and len(words) == 4:
            target, setting, value = words[1:]
            if target not in {"global", "account"} or setting not in {"notice", "margin"}:
                raise ValueError("config global|account notice|margin MINUTI|inherit")
            policy = self.state["policy"] if target == "global" else self.account["policy"]
            update_policy(policy, setting, value)
            return "Tempi aggiornati"
        if command in {"use", "skip", "auto", "at", "in"} and len(words) == (
            3 if command in {"at", "in"} else 2
        ):
            credit_id, record = self.credit(words[1], revision)
            if command == "use":
                return self.consume(credit_id)
            if command in {"auto", "skip"}:
                record.update(mode="auto" if command == "auto" else "off")
                record.pop("at", None)
            else:
                if record["expires"] is None:
                    raise ValueError("Reset senza scadenza: usa use oppure una policy manuale")
                target = (
                    parse_schedule(words[2], self.clock(), record["expires"])
                    if command == "at"
                    else self.clock() + int(words[2]) * 60
                )
                if not self.clock() < target < record["expires"]:
                    raise ValueError("Orario fuori dall'intervallo prima della scadenza")
                record.update(mode="confirm", at=target)
            record["revision"] += 1
            return "Scelta salvata"
        raise ValueError(
            "Uso: list | use/skip/auto TOKEN | at TOKEN HH:MM/ISO | in TOKEN MINUTI | mode global/account/TOKEN auto/confirm/off/inherit | config global/account notice/margin MINUTI/inherit | reconcile | resume"
        )

    def run(self, words: list[str], *, dry_run: bool = False, revision: int | None = None) -> dict:
        if words == ["simulate"]:
            words, dry_run = ["tick"], True
        self.dry_run = dry_run
        with self.store.locked(dry_run) as state:
            self.state = state
            if len(words) in {3, 4} and words[1] == "global" and words[0] in {"mode", "config"}:
                if words[0] == "mode" and len(words) == 3:
                    setting, value = "mode", words[2]
                elif words[0] == "config" and len(words) == 4 and words[2] in {"notice", "margin"}:
                    setting, value = words[2:]
                else:
                    raise ValueError("mode global MODE | config global notice/margin VALORE")
                update_policy(state["policy"], setting, value)
                self.validate_policies()
                self.save()
                policy = effective_policy(state, {})
                return {
                    "text": f"Policy globale: {policy.mode} · avviso {policy.notice}m · margine {policy.margin}m. Override account/reset prevalgono; tentativi incerti gia' autorizzati restano riconciliabili.",
                    "cards": [],
                    "dry_run": dry_run,
                }
            if not words or words[0] not in {"mode", "config"}:
                self.validate_policies()
            if words == ["tick"] and self.idle():
                return {
                    "text": "Scheduler in attesa",
                    "cards": [],
                    "idle": True,
                    "dry_run": dry_run,
                }
            self.sync(self.backend.read())
            message = self.command(words, revision)
            self.validate_policies()
            self.save()
            if words and words[0] in {"tick", "use", "reconcile"}:
                self.flush()
            policy = effective_policy(state, self.account)
            cards = [
                credit_view(state, self.account, record)
                for record in self.account["credits"].values()
                if record.get("available") and not record.get("done")
            ]
            if self.account.get("halted"):
                message += "\n⚠️ Consumi sospesi: accesso ripristinato non confermato."
            if self.account.get("pending"):
                message += "\n⚠️ Tentativo incerto: reconcile necessario."
            if self.account.get("outbox"):
                message += f"\nNotifiche in attesa: {len(self.account['outbox'])}"
            if getattr(self.backend, "warning", None):
                message += f"\n⚠️ {self.backend.warning}"
            count = (self.snapshot.get("rateLimitResetCredits") or {}).get("availableCount", "n/a")
            details = (self.snapshot.get("rateLimitResetCredits") or {}).get("credits")
            if not isinstance(details, list):
                message += (
                    "\n⚠️ Dettagli reset RPC assenti: nessun nuovo consumo automatico possibile."
                )
            return {
                "text": f"{message}\nAccount {self.account_key[:12]} · {policy.mode} · avviso {policy.notice}m · margine {policy.margin}m\nReset disponibili: {count}",
                "cards": cards,
                "dry_run": dry_run,
                "halted": bool(self.account.get("halted")),
                "pending": bool(self.account.get("pending")),
            }
