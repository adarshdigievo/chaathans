"""Keep the host's question envelope separate from provider-owned answer fields."""

import json

from jsonschema import Draft202012Validator
from referencing import Registry
from referencing.jsonschema import DRAFT202012

from .store import Problem


def form_question(provider, params):
    schema = params["requestedSchema"]
    form = {"kind": "elicitation", "message": params.get("message", ""), "requestedSchema": schema}
    # For asynchronous Codex requests the message describes delivery. The field titles
    # are the questions to show in the inbox and save with the answer.
    match provider, params:
        case "codex", {"_meta": {"codex": {"delivery": "async"}}, "message": str(note)} if note:
            titles = []
            for field in schema.get("properties", {}).values():
                match field:
                    case {"_meta": {"codex": {"role": "user_note"}}}:
                        continue
                    case {"title": str(title)} if title.strip():
                        titles.append(title)
            if titles:
                form.update(message="\n".join(titles), delivery_note=note)
    return form


def form_restriction(schema):
    """Only inspect schema keywords. Defaults, examples and extension metadata are data."""
    pending = [schema]
    while pending:
        node = pending.pop()
        if isinstance(node, bool):
            continue
        if not isinstance(node, dict):
            return "The provider supplied an invalid form schema."
        if node.get("writeOnly") is True:
            return "Write-only fields cannot be collected in chat."
        if node.get("format") not in (None, "email", "uri", "date", "date-time"):
            return "The provider requested an unsupported field format."
        try:
            pending.extend(DRAFT202012.subresources_of(node))
        except (AttributeError, TypeError):
            return "The provider supplied an invalid form schema."
    return None


def answer_restriction(record):
    question = record.get("question")
    schema = record.get("requestedSchema")
    if not schema and isinstance(question, dict):
        schema = question.get("requestedSchema")
    return form_restriction(schema) if schema else None


def public_answer(record):
    """Respect declarations retained with an answer, without guessing from its text."""
    if not answer_restriction(record):
        return record
    if record.get("mode") == "answer":
        return {**{k: record[k] for k in ("id", "role", "mode", "chat_id", "run_id", "created_at", "first_event_seq") if k in record},
                "content": "Private form answer omitted."}
    return {"answer_omitted": "Private form answer omitted."}


def public_run(run):
    question = run.get("question") or {}
    schema = question.get("requestedSchema")
    if schema and (reason := form_restriction(schema)):
        # Stale pending forms can contain private defaults. Keep only the fields
        # needed to decline/cancel them and route that response to the owner.
        run = {**run, "question": {k: question[k] for k in ("id", "kind", "message") if k in question}}
        run["question"]["form_restriction"] = reason
    if run.get("answers"):
        run = {**run, "answers": [public_answer(a) for a in run["answers"]]}
    return run


def parse_answer(question, body):
    permission = question.get("kind") == "permission"
    schema = question.get("requestedSchema") or {"type": "object"}
    if not isinstance(schema, dict):
        raise Problem(422, "The provider's form schema could not be validated.")
    properties = schema.get("properties", {})
    action = "accept"
    values = body
    # A legacy unwrapped form can itself ask for a scalar named "values" or
    # "action". Wrapped submissions always have the current ID and nested values.
    raw_fields = (
        not permission and body.get("question_id") != question.get("id")
        and isinstance(properties, dict) and set(body) <= properties.keys()
        and not isinstance(body.get("values"), dict)
    )
    if not raw_fields and "question_id" in body and ("values" in body or "action" in body):
        if body["question_id"] != question.get("id"):
            raise Problem(409, "The current question has changed.")
        action = body.get("action", "accept")
        if action in ("decline", "cancel"):
            if question.get("kind") != "elicitation" or set(body) != {"question_id", "action"}:
                raise Problem(422, "Choose one of the decisions offered for this question.")
            return action, None
        if action != "accept" or "values" not in body or body.keys() - {"action", "question_id", "values"}:
            raise Problem(422, "Choose an available action for this question.")
        values = body["values"]
    elif permission:
        raise Problem(409, "Choose an option for the current permission request.")
    if not isinstance(values, dict):
        raise Problem(422, "The answer must be a set of named fields.")
    if reason := form_restriction(schema):
        raise Problem(422, reason)
    if (permission or question.get("kind") == "elicitation") and (
        not isinstance(properties, dict) or not set(values) <= properties.keys()
    ):
        raise Problem(422, "Send only the fields requested by the agent.")
    try:
        error = next(Draft202012Validator(schema, registry=Registry()).iter_errors(values), None)
    except Exception as exc:
        raise Problem(422, "The provider's form schema could not be validated.") from exc
    if error:
        raise Problem(422, f"Invalid answer at {error.json_path}: {error.message[:400]}")
    if len(json.dumps(values, ensure_ascii=False)) > 64000:
        raise Problem(422, "The answer exceeds the 64,000 character limit.")
    return action, values
