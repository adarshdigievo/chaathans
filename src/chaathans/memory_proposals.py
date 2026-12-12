"""Learn from the owner's current message and keep scoped, reversible receipts."""

import hashlib
import json
import re
from difflib import SequenceMatcher

from pydantic import ValidationError

from . import memory
from .acp_workspace import SECRET
from .models import MemoryCreate
from .store import Problem


RULE_FIELDS = ("content", "kind", "condition", "workflows", "keywords", "skills", "prepare_pr_fixes")
BASIS_SCOPE = {"personal_preference": "global", "project_practice": "project", "conversation_convention": "chat"}
EVIDENCE_FIELDS = {"owner_message_ref", "feedback_basis", "owner_excerpt"}

# The agent interprets the feedback. If the host lacks affirmative evidence for
# both durability and scope, the same agent suggestion goes through normal review.
STANDING = re.compile(r"\b(?:always|never|by default|going forward|from now on|whenever|"
                      r"I (?:generally |usually )?prefer|my preference|I am (?:not )?comfortable|"
                      r"(?:when|for) .{1,100}, I (?:want|expect))\b", re.I)
SCOPES = {
    "chat": re.compile(r"\b(?:this|our|the current) (?:[\w-]+ ){0,3}(?:chat|conversation|thread)\b", re.I),
    "project": re.compile(r"\b(?:this|our|the current) (?:repo(?:sitory)?|project|codebase)\b", re.I),
    "global": re.compile(r"\b(?:across (?:all |my |all my )?(?:projects|repos|work)|all (?:my )?projects|"
                         r"(?:workspace|account)[ -]wide|(?:in|on) (?:any|every) (?:repo(?:sitory)?|project))\b", re.I),
}
# Only a first-person endorsement or a direct standing imperative is eligible.
# An unadorned "always" can just describe the repository or somebody else's view.
OWNER_STANCE = re.compile(r"^(?:(?:in|on|for|when|whenever|across|throughout) [^,.;:!?]{1,140},\s*|"
                          r"(?:in|for|throughout) (?:this|our) (?:project|repo(?:sitory)?|chat|conversation)\s+)?"
                          r"(?:I (?:personally |generally |usually )?(?:prefer|want|expect|like|always|usually|"
                          r"need|am (?:not )?comfortable)|my (?:own )?preference)\b", re.I)
DIRECT_STANDING = re.compile(r"^(?:(?:in|for|throughout|across) [^,.;:!?]{1,70},\s*)?"
                             r"(?:please\s+)?(?:always|never|from now on,?|by default,?)\s+\w+", re.I)
SCOPED_PRACTICE = re.compile(r"^(?:in|for|on|throughout|across) [^,.;:!?]{1,100},\s*"
                             r"(?:my [\w -]{1,50} (?:is|are) |[\w -]{1,65} (?:should|must|always) )", re.I)
CHAT_DIRECTION = re.compile(r"^(?:for|in|throughout) (?:the rest of |the remainder of )?this "
                            r"(?:[\w-]+ ){0,3}(?:chat|conversation|thread),\s*(?:please )?\w+", re.I)
CONDITIONAL_DIRECTION = re.compile(r"^(?:across [\w -]{1,55},\s*)?(?:when|whenever|if) you [^.;:!?]{1,160},\s*"
                                   r"(?:please )?(?:use|include|show|check|keep|run|separate|compare|avoid|list|"
                                   r"explain|label|ask|verify|report|cite|write|summarize|format)\b", re.I)
AMBIGUOUS = re.compile(r"[\"“”]|(?:^|\s)['‘][^\n]+['’](?:[\s.,!?]|$)|(?:^|\n)\s*>|\x60{3}|\b(?:for now|just this|this time|today|"
                       r"tonight|right now|this evening|temporarily|for (?:this|(?:my |the )?next|one) "
                       r"(?:reply|message|answer|task|PR|run)\b|only this|"
                       r"quoted?|hypothetical|(?:someone|somebody|reviewer|author|contributor|docs?|documentation|"
                       r"readme|ticket|issue|guide|they|he|she) (?:has |had )?(?:says?|said|writes?|wrote|"
                       r"asks?|asked|thinks?|thought|wants?|wanted|prefers?|preferred|suggests?|suggested)|"
                       r"(?:said|says|wrote)\s*[:,]|"
                       r"password|api[ _-]?key|private key|access token|secret|"
                       r"maybe|perhaps|not sure|no longer|used to|going back to|same (?:layout|format|approach)|"
                       r"that (?:layout|format|approach)|do(?: not|n't|n’t) (?:remember|save|retain))\b", re.I)
CONTEXT_WORDS = frozenset("a an the of in as for and to when with i my this our all across project projects "
                          "repository repo chat conversation prefer always default by use please want instead".split())


def normalize_project_reference(store, run, text):
    if run.get("project_id") and (name := store.get("project", run["project_id"]).get("name")):
        # "In Click I prefer..." and "On this ripgrep project..." use the host's current
        # project name. Mentioning a dependency elsewhere does not establish ownership.
        text = re.sub(r"\b(in|on|for|throughout) (?:this |our )?" + re.escape(name)
                      + r"(?: project| repository| repo)?(?=[\s,.;:'’!?]|$)", r"\1 this project", text, flags=re.I)
    return text


def names_another_project(store, run, text):
    # A project-scoped write always targets the current checkout. Catch an
    # explicit reference to another known project before binding the rule to it.
    subject = re.match(r"^(?:at|in|on|for)\s+(?:the\s+)?(.+)", text, re.I)
    if not subject:
        return False
    prefix = subject[1].casefold()
    current = (store.get("project", run["project_id"]).get("name") or "").casefold()
    names = store.db.execute("SELECT json_extract(data,'$.name') FROM objects WHERE kind='project' "
                             "AND json_extract(data,'$.workspace_removed_at') IS NULL")
    for (name,) in names:
        if name and name.casefold() != current and prefix.startswith(name.casefold()):
            tail = prefix[len(name.casefold()):]
            if re.match(r"(?:[,:]|['’]s (?:project|repo)\b|\s+(?:we|i|our)\b)", tail):
                return True
    return False


def matches_owner_scope(scope, text):
    # Older tool clients send a message reference without the semantic classification.
    if {key for key, pattern in SCOPES.items() if pattern.search(text)} != {scope}:
        return False
    return bool((STANDING.search(text) and (OWNER_STANCE.search(text) or DIRECT_STANDING.search(text)))
                or SCOPED_PRACTICE.search(text) or CONDITIONAL_DIRECTION.search(text)
                or (scope == "chat" and CHAT_DIRECTION.search(text)))


def related_preference(store, run, scope, text):
    # A cheap overlap check only decides when to send possible conflicts to review.
    # The model performs the semantic comparison and can propose a revision with its ID.
    def terms(content):
        return set(re.findall(r"[^\W_]+", content.casefold())) - CONTEXT_WORDS
    current = terms(text)
    related = None
    for rule in memory.scoped_memories(store, run.get("project_id"), run["chat_id"]):
        if memory.memory_scope(rule) != scope:
            continue
        if rule["content"].casefold() == text.casefold():
            return rule
        previous = terms(rule["content"])
        overlap = len(previous & current)
        if overlap >= 2 and overlap * 3 >= 2 * min(len(previous), len(current)):
            related = rule
    return related


NONSTANDING = re.compile(r"\b(?:just this once|for (?:this|the next|one) (?:reply|response|answer|run|task|PR|ticket)\b|"
                         r"(?:for|on) this (?:one|occasion) only|this time only|one[- ]off exception|"
                         r"one[- ]time (?:request|exception)|(?:only|just) (?:today|tonight|this time)|"
                         r"not sure yet|(?:haven't|haven’t|have not) decided|hypothetically|what if)\b", re.I)
UNSAFE_SOURCE = re.compile(r"(?:^\s*(?:>|\x60{3})|\bdo(?: not|n't|n’t) (?:remember|save|retain)\b|"
                           r"\b(?:they|reviewer|contributor|readme|ticket|customer|documentation) "
                           r"(?:says?|said|wrote|suggests?|prefers?)\b|\b(?:a quotation|just a quote|"
                           r"not my (?:words|preference|instruction)|not (?:an? |my )?standing (?:rule|instruction))\b)", re.I | re.M)


def feedback_passage(text, args):
    # Requiring a whole paragraph keeps a trailing exception or attribution attached.
    # A quoted document or a secret anywhere in the message must never be captured by choosing a substring.
    excerpt = args.get("owner_excerpt", text).strip()
    if not excerpt or (excerpt != text and excerpt not in [p.strip() for p in re.split(r"\n\s*\n", text)]):
        raise Problem(422, "Use the entire owner preference paragraph verbatim, or omit owner_excerpt for a single preference.")
    if (SECRET.search(text) or UNSAFE_SOURCE.search(text) or NONSTANDING.search(excerpt)
            or excerpt.endswith("?") and not re.search(r"[.!。！]\s+\S", excerpt)):
        return None
    return excerpt


def feedback_key(args, message):
    payload = [args.get("operation", "save"), args.get("scope", "global"), args.get("memory_id"),
               args.get("owner_excerpt", message["content"]).strip()]
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False).encode()).hexdigest()


def previous_feedback(store, run, args):
    if not args.get("owner_message_ref"):
        return None
    message = memory.feedback_source(store, run, args["owner_message_ref"])
    if not message or not message.get("learned_memories"):
        return None
    if not isinstance(args.get("owner_excerpt", ""), str):
        return None
    key = feedback_key(args, message)
    for receipt in message["learned_memories"]:
        if receipt["key"] == key:
            existing = receipt["memory_id"]
            try:
                active = store.get("memory", existing).get("active") and not receipt.get("undone")
            except Problem as exc:
                if exc.status not in (404, 410):
                    raise
                active = False
            status = "updated" if receipt.get("memory_previous_revision") else "saved"
            return {"memory_id": existing, "status": status if active else "undone"}
    return None


def amended_content(previous, proposed, owner_words):
    """Accept a local wording change while keeping unaffected requirements from the earlier rule."""
    def tokens(text):
        return re.findall(r"\w+|[^\w\s]", text.casefold())

    before, after, source = tokens(previous), tokens(proposed), tokens(owner_words)
    match = SequenceMatcher(None, before, after)
    if before and after and match.ratio() >= 0.60:
        for action, lo, hi, start, end in match.get_opcodes():
            if action == "equal":
                continue
            # A small replacement may change a quantity, unit or option. Never
            # silently drop a clause. All new phrases must come from the actual owner.
            words = after[start:end]
            removed = before[lo:hi]
            if (not words or len(removed) > 4 or len(removed) > 1 and not all(w in source for w in removed)
                    or not any(source[i:i+len(words)] == words for i in range(len(source) - len(words) + 1))):
                break
        else:
            return proposed
    # Corrections like "make that seven trials" need both the subject and the
    # earlier conditions. Keep the owner's amendment visible with its precedence.
    return previous + "\n\nOwner correction (takes precedence): " + owner_words


def automatic_save(store, run, args, value):
    operation = args.get("operation", "save")
    semantic = args.get("feedback_basis")
    if (not memory.automatic_learning_enabled(store) or operation not in ("save", "revise")
            or operation == "revise" and not semantic or value.get("prepare_pr_fixes")
            or not args.get("owner_message_ref")
            or run.get("origin") != "user"
            or run.get("source_run_id") and not run.get("github_feedback_approval_id")
            or any(run.get(k) for k in ("review_of", "helper_of", "goal_id", "watch_id",
                                        "experiment", "auto_review", "context_chat_ids", "native_command", "answers"))):
        return None
    message = memory.feedback_source(store, run, args["owner_message_ref"])
    if not message:
        if semantic:
            return {"error": "That owner reference is no longer eligible. Use only the latest direct owner feedback."}
        return None
    text = message["content"].strip()
    scope = value["scope"]
    if semantic:
        text = feedback_passage(text, args)
        if text is None:
            return {"status": "ignored", "reason": "This message was not eligible for durable learning."}
        normalized = normalize_project_reference(store, run, text)
        scopes = {key for key, pattern in SCOPES.items() if pattern.search(normalized)}
        if BASIS_SCOPE[semantic] != scope or (scopes and scopes != {scope}):
            return {"error": "The scope conflicts with the owner's words or feedback_basis. Choose the supported scope."}
        if scope == "project" and names_another_project(store, run, text):
            return {"status": "ignored", "reason": "This instruction names another project. It was not saved here."}
    elif ("\n" in text or "?" in text or SECRET.search(text) or AMBIGUOUS.search(text)
          or not matches_owner_scope(scope, normalize_project_reference(store, run, text))):
        return None
    added_skills = set(args.get("skills", [])) - set(value.get("before", {}).get("skills", []))
    if not 0 < len(text) <= 12000 or any(skill.casefold() not in text.casefold() for skill in added_skills):
        return None
    with memory._transaction(store):
        chat = store.get("chat", run["chat_id"])
        if chat.get("project_id") != run.get("project_id") or chat.get("archived"):
            return None
        message = memory.feedback_source(store, run, args["owner_message_ref"])
        if not message:
            return {"error": "A newer owner message superseded that feedback."}
        if prior_receipt := previous_feedback(store, run, args):
            return prior_receipt
        if operation == "save" and (related := related_preference(store, run, scope, text)):
            if related["content"].casefold() == text.casefold():
                return {"memory_id": related["id"], "status": "already_saved"}
            return {"error": "Related guidance already exists in this scope. Use operation lookup to compare it. "
                    "Propose a revision if this is a correction, or omit owner_message_ref to suggest a separate rule for review."}
        fields = {k: value[k] for k in RULE_FIELDS if k in value}
        # Use the owner's wording for all free-form instructions, including exceptions.
        fields["content"] = text
        if fields.get("condition", "").casefold() not in text.casefold():
            fields.pop("condition", None)
        provenance = {"source": "Learned from your feedback", "source_chat_id": chat["id"], "source_message_id": message["id"]}
        receipt = {}
        if operation == "revise":
            if value["before"].get("prepare_pr_fixes"):
                return None
            # Recheck the scope and exact revision under the same transaction as the write.
            prior = target(store, run, value["memory_id"], scope, value["expected_revision"])
            fields["content"] = amended_content(prior["content"], value["content"], text)
            if len(fields["content"]) > 12000:
                return None
            row = memory.revise_memory(store, prior["id"], fields, expected_revision=value["expected_revision"],
                                       provenance=provenance)
            receipt["memory_previous_revision"] = value["expected_revision"]
        else:
            row = memory.create_memory(store, {
                **fields, **provenance, "scope": scope, "project_id": chat.get("project_id") if scope != "global" else None,
                "chat_id": chat["id"] if scope == "chat" else None,
            })
        if row.get("source_message_id") != message["id"]:
            return {"memory_id": row["id"], "status": "already_saved"}
        receipt.update(memory_id=row["id"], memory_saved_revision=row["revision"],
                       memory_saved_scope="workspace" if scope == "global" else scope)
        receipts = [*message.get("learned_memories", []),
                    {**receipt, "key": feedback_key(args, message), "source_excerpt": text[:100]}]
        store.update("message", message["id"], touch=False, memory_undo=True, learned_memories=receipts, **receipt)
        return {"memory_id": row["id"], "status": "updated" if operation == "revise" else "saved"}


def undo_feedback(store, message_id, memory_id):
    with memory._transaction(store):
        message = store.get("message", message_id)
        receipts = message.get("learned_memories", [])
        if memory_id is None:
            memory_id = message.get("memory_id")
        receipt = next((r for r in reversed(receipts) if r["memory_id"] == memory_id), None)
        if not receipt or message["role"] != "user":
            raise Problem(404, "No learned preference matches this message.")
        if receipt.get("undone"):
            return {"status": "undone"}
        revision = receipt["memory_saved_revision"]
        if old := receipt.get("memory_previous_revision"):
            snapshot = store.db.execute("SELECT data FROM memory_versions WHERE memory_id=? AND revision=?",
                                        (memory_id, old)).fetchone()
            if not snapshot:
                raise Problem(409, "The earlier rule revision is unavailable.")
            prior = json.loads(snapshot[0])
            defaults = MemoryCreate(content=prior["content"]).model_dump()
            fields = {k: prior.get(k, defaults[k]) for k in RULE_FIELDS}
            provenance = {k: prior.get(k) for k in ("source", "source_message_id", "source_chat_id")}
            memory.revise_memory(store, memory_id, fields, expected_revision=revision, provenance=provenance)
        else:
            memory.revise_memory(store, memory_id, {"active": False}, expected_revision=revision)
        receipt["undone"] = True
        store.update("message", message_id, touch=False, learned_memories=receipts)
        return {"status": "undone"}


def lookup(store, run, args):
    scope = args.get("scope")
    offset = args.get("offset", 0)
    if (scope not in ("global", "project", "chat") or type(offset) is not int or offset < 0
            or set(args) - {"operation", "scope", "offset"}):
        return {"error": "Use scope and optionally offset to look up saved guidance."}
    project_id, chat_id = run.get("project_id"), run.get("chat_id")
    if (scope == "project" and not project_id) or (scope == "chat" and not chat_id):
        return {"error": "Choose a scope available in this chat."}
    scoped = [r for r in memory.scoped_memories(store, project_id, chat_id) if memory.memory_scope(r) == scope]
    items = []
    text_length = 0
    for row in scoped[offset:offset + 12]:
        item = {"memory_id": row["id"], "expected_revision": row.get("revision", 1),
                **memory.instruction({**row, "scope": scope})}
        length = len(json.dumps(item, ensure_ascii=False))
        if items and text_length + length > 12000:
            break
        items.append(item)
        text_length += length
    following = offset + len(items)
    return {"memories": items, "next_offset": following if following < len(scoped) else None}


def target(store, context, identifier, scope, revision):
    row = store.get("memory", identifier)
    actual_scope = "chat" if row.get("chat_id") else "project" if row.get("project_id") else "global"
    if (actual_scope != scope or row.get("chat_id") and row["chat_id"] != context["chat_id"]
            or row.get("project_id") and row["project_id"] != context.get("project_id")):
        raise Problem(404, "This memory is unavailable in this chat.")
    if not row.get("active") or row.get("revision", 1) != revision:
        raise Problem(409, "This memory has changed. Use operation lookup for its current revision before proposing another edit.")
    return row


def details(store, run, args, scope):
    operation = args.get("operation", "save")
    fields = {k: args[k] for k in RULE_FIELDS if k in args}
    if (operation not in ("save", "revise", "forget")
            or set(args) - {*RULE_FIELDS, *EVIDENCE_FIELDS, "operation", "scope", "memory_id", "expected_revision"}
            or EVIDENCE_FIELDS.intersection(args) and operation == "forget"
            or any(not isinstance(args[k], str) for k in EVIDENCE_FIELDS.intersection(args))
            or "feedback_basis" in args and args["feedback_basis"] not in BASIS_SCOPE):
        raise Problem(422, "Choose a supported memory change.")
    value = {"scope": scope}
    if operation == "save":
        if "memory_id" in args or "expected_revision" in args:
            raise Problem(422, "Choose revise or forget to change an existing memory.")
        if not store.setting("preferences", {}).get("suggest_rules", True):
            raise Problem(422, "Memory suggestions are turned off in Settings.")
    else:
        identifier, revision = args.get("memory_id"), args.get("expected_revision")
        if not isinstance(identifier, str) or not identifier or type(revision) is not int or revision < 1:
            raise Problem(422, "Use operation lookup with this scope for the exact memory_id and expected_revision.")
        row = target(store, run, identifier, scope, revision)
        before = {k: row[k] for k in RULE_FIELDS if k in row}
        value.update(operation=operation, memory_id=identifier, expected_revision=revision, before=before)
        if operation == "forget":
            if fields:
                raise Problem(422, "Forgetting a memory takes only its scope, ID and revision.")
            return "Forget saved memory", "Stop supplying this memory to future runs.", {**value, **before}
        if not fields:
            raise Problem(422, "Describe what should change in the saved memory.")
        fields = {**before, **fields}
    if not isinstance(fields.get("content"), str) or not 0 < len(fields["content"].strip()) <= 12000:
        raise Problem(422, "Supply a standing instruction of up to 12,000 characters.")
    try:
        normalized = MemoryCreate(**fields).model_dump(include=set(RULE_FIELDS), exclude_none=True)
    except ValidationError as exc:
        raise Problem(422, "Check the memory's task conditions, skill names and local PR fix setting.") from exc
    return ("Update saved memory" if operation == "revise" else f"Save a {scope} rule",
            "Use this guidance in future matching tasks.", {**value, **normalized})


def apply(store, approval):
    value = approval["value"]
    scope = value["scope"]
    chat = store.get("chat", approval["chat_id"])
    if scope == "project" and chat.get("project_id") != approval.get("project_id"):
        raise Problem(409, "The chat moved to another project. Request this memory change again.")
    operation = value.get("operation", "save")
    fields = {k: value[k] for k in RULE_FIELDS if k in value}
    if operation == "save":
        run = store.get("run", approval["run_id"])
        return memory.create_memory(store, {
            **fields, "scope": scope, "project_id": chat.get("project_id") if scope != "global" else None,
            "chat_id": chat["id"] if scope == "chat" else None, "source": "Approved in chat",
            "source_chat_id": chat["id"], "source_message_id": run.get("message_id"),
        })
    target(store, chat | {"chat_id": chat["id"]}, value["memory_id"], scope, value["expected_revision"])
    return memory.revise_memory(store, value["memory_id"], {"active": False} if operation == "forget" else fields,
                                expected_revision=value["expected_revision"])
