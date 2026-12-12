"""Track native sign-in loss across host restarts without storing credentials."""

from uuid import uuid4

from . import provider_commands
from .store import now


COMMANDS = {name: " ".join([name, *provider_commands.SIGNIN[name]]) for name in provider_commands.PACKAGES}
COMMANDS["antigravity"] = "agy acp --login"


def _key(provider):
    return "provider_signin:" + provider


def connected(store, provider):
    if provider in COMMANDS and store.setting(_key(provider), {}) != {"status":"connected"}:
        store.set_setting(_key(provider), {"status":"connected"})


def reconnect_state(store, provider):
    return store.setting(_key(provider), {}) if provider in COMMANDS else {}


def needs_adapter_check(state):
    # Older hosts overwrote the status with "signed_out" while keeping last_rejection.
    return state.get("status") == "adapter" or bool(state.get("last_rejection"))


def accept_verification(store, provider, before):
    # A later rejection from another turn wins over an earlier in-flight check.
    current = reconnect_state(store, provider)
    if current == before:
        connected(store, provider)
        return True
    return not current.get("since")


def require_signin(store, provider, reason, chat_id=None):
    if provider not in COMMANDS:
        return
    state = store.setting(_key(provider), {})
    if state.get("status") != "connected" and not state.get("since"):
        return
    if reason == "signed_out" and needs_adapter_check(state):
        return
    updated = {**state, "status":reason, "since":state.get("since") or now()}
    if reason == "adapter":
        updated["last_rejection"] = now()
        updated["rejection_id"] = uuid4().hex
    if chat_id:
        updated["chat_id"] = chat_id
    if updated != state:
        store.set_setting(_key(provider), updated)


def annotate(store, row):
    provider = row["id"]
    if provider not in COMMANDS:
        return
    state = store.setting(_key(provider), {})
    ready = row.get("subscription_available", row["available"])
    if row.get("status") == "signed_out":
        if not state:
            # An upgraded workspace can already have successful native turns.
            prior = store.db.execute("""SELECT 1 FROM objects WHERE kind='run'
                AND json_extract(data,'$.provider')=? AND json_extract(data,'$.status')='completed'
                AND json_extract(data,'$.session_id') IS NOT NULL LIMIT 1""", (provider,)).fetchone()
            store.set_setting(_key(provider), {"status":"connected" if prior else "new"})
        require_signin(store, provider, "signed_out")
    elif ready and not needs_adapter_check(state):
        # Native account metadata may still exist after ACP rejects the login.
        connected(store, provider)
    state = store.setting(_key(provider), {})
    if state.get("since"):
        row["auth_recovery"] = {"since":state["since"], "command":COMMANDS[provider],
                                **({"chat_id":state["chat_id"]} if state.get("chat_id") else {})}
    if state.get("since") or row.get("status") == "signed_out":
        row["signin_action"] = provider_commands.command_info(provider + ".signin")
    if not ready and row.get("status") in {"unavailable", "unknown"}:
        row["setup_action"] = provider_commands.setup_action(provider)


def associate_chat(store, provider, chat_id):
    state = store.setting(_key(provider), {})
    if state.get("since") and state.get("chat_id") != chat_id:
        store.set_setting(_key(provider), {**state, "chat_id":chat_id})
