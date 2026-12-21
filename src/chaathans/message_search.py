"""Local full-text lookup of visible chat messages."""

import json
import re
import secrets
import sqlite3
import unicodedata

from . import elicitation, portable_search
from .acp_workspace import SECRET


def has_fts5(db):
    try:
        db.execute("CREATE VIRTUAL TABLE temp.message_probe USING fts5(body)")
        db.execute("DROP TABLE temp.message_probe")
        return True
    except sqlite3.OperationalError as exc:
        if "no such module: fts5" in str(exc).lower():
            return False
        raise


def _fts_has_prefix(body, term):
    if portable_search.has_prefix(body, term):
        return True
    # unicode61 may start a token immediately after a combining mark.
    # Folding removes that mark, so retain its position when checking that
    # the decomposed phrase is contiguous rather than two separate words.
    folded = portable_search.normalized(body)
    if term not in folded:
        return False
    offset = 0
    for char in body:
        offset += len(portable_search.normalized(char))
        if unicodedata.combining(char) and folded.startswith(term, offset):
            return True
    return False


def install(db):
    if not has_fts5(db):
        portable_search.install(db)
        return False
    db.create_function("chaathans_has_prefix", 2, _fts_has_prefix, deterministic=True)
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='index_message_insert'").fetchone():
        return True
    try:
        # External content stores the inverted index once, with the original JSON as the
        # source for snippets. The initial build and all future edits are transactional.
        db.executescript("""
            BEGIN IMMEDIATE;
            DROP TRIGGER IF EXISTS term_insert;
            DROP TRIGGER IF EXISTS term_update;
            DROP TRIGGER IF EXISTS term_delete;
            DROP TABLE IF EXISTS message_terms;
            CREATE VIEW IF NOT EXISTS searchable_messages AS
                SELECT seq AS rowid, json_extract(data, '$.content') AS body FROM objects
                WHERE kind='message' AND json_extract(data, '$.role') IN ('user','assistant');
            CREATE VIRTUAL TABLE IF NOT EXISTS message_index USING fts5(
                body, content=searchable_messages, content_rowid=rowid,
                tokenize='unicode61 remove_diacritics 2'
            );
            CREATE TRIGGER index_message_insert AFTER INSERT ON objects WHEN new.kind='message'
                AND json_extract(new.data, '$.role') IN ('user','assistant') BEGIN
                INSERT INTO message_index(rowid,body) VALUES(new.seq,json_extract(new.data,'$.content'));
            END;
            CREATE TRIGGER index_message_delete AFTER DELETE ON objects WHEN old.kind='message'
                AND json_extract(old.data, '$.role') IN ('user','assistant') BEGIN
                INSERT INTO message_index(message_index,rowid,body) VALUES('delete',old.seq,json_extract(old.data,'$.content'));
            END;
            CREATE TRIGGER index_message_update AFTER UPDATE OF data ON objects WHEN new.kind='message'
                AND (json_extract(old.data,'$.content') IS NOT json_extract(new.data,'$.content')
                    OR json_extract(old.data,'$.role') IS NOT json_extract(new.data,'$.role')) BEGIN
                INSERT INTO message_index(message_index,rowid,body)
                    SELECT 'delete',old.seq,json_extract(old.data,'$.content')
                    WHERE json_extract(old.data,'$.role') IN ('user','assistant');
                INSERT INTO message_index(rowid,body)
                    SELECT new.seq,json_extract(new.data,'$.content')
                    WHERE json_extract(new.data,'$.role') IN ('user','assistant');
            END;
            INSERT INTO message_index(message_index) VALUES('rebuild');
            COMMIT;
        """)
    except sqlite3.OperationalError:
        db.rollback()
        raise
    return True


def search(store, query, *, project_id=None, exclude_chat=None, agent_chat=None):
    query = unicodedata.normalize("NFC", query)
    tokens = re.findall(r"[^\W_]+", query, re.UNICODE)
    if len("".join(tokens)) < 2:
        return []
    # Never accept raw FTS operators, field names, wildcards or NEAR expressions.
    # unicode61 indexes the original code points. A filename pasted from macOS
    # can contain decomposed Hangul or kana even when the search term is NFC.
    def prefix(term):
        # A pasted filename may mix composed and decomposed syllables.
        # Probe the index up to the next variable character, then verify
        # the entire folded prefix in SQL before applying the result limit.
        forms = [unicodedata.normalize("NFD", char) for char in term]
        changes = [i for i, form in enumerate(forms) if form != term[i]]
        if not changes:
            return f'"{term}"*'
        first = changes[0]
        stop = changes[1] if len(changes) > 1 else len(term)
        # Intermediate compositions include a Hangul LV plus a separate T.
        form = forms[first]
        variants = dict.fromkeys(
            unicodedata.normalize("NFC", form[:i]) + form[i:] for i in range(len(form), -1, -1)
        )
        probes = (term[:first] + variant + term[first+1:stop] for variant in variants)
        return "(" + " OR ".join(f'"{probe}"*' for probe in probes) + ")"

    match = " AND ".join(prefix(t) for t in tokens)
    scope = " AND json_extract(c.data,'$.project_id')=? AND c.id!=?" if project_id else ""
    scope_values = (project_id, exclude_chat or "") if project_id else ()
    if agent_chat:
        # Side questions are private to their conversation unless the owner explicitly attaches them.
        scope += " AND (json_extract(c.data,'$.parent_chat_id') IS NULL OR c.id=?)"
        scope_values += (agent_chat,)
    # unicode61 can split a decomposed kana at its combining mark. Reject
    # spurious multi-word hits before they displace genuine results.
    if store.uses_fts5:
        marker = secrets.token_hex(16)
        for term in dict.fromkeys(tokens):
            if unicodedata.normalize("NFD", term) != term:
                scope += " AND chaathans_has_prefix(json_extract(m.data,'$.content'),?)"
                scope_values += (portable_search.normalized(term),)
    rows = store.db.execute("""
        SELECT m.id, c.id, json_extract(m.data,'$.role'), json_extract(c.data,'$.title'),
               json_extract(c.data,'$.project_id'), CASE WHEN json_extract(m.data,'$.mode')='answer'
               AND (json_type(m.data,'$.requestedSchema')='object' OR json_type(m.data,'$.question.requestedSchema')='object') THEN m.data END,
               json_extract(m.data,'$.content'),
               CASE WHEN length(message_index.body) > 320
                    THEN highlight(message_index, 0, ?, '') END
        FROM message_index
        JOIN objects m ON m.seq=message_index.rowid
        JOIN objects c ON c.kind='chat' AND c.id=json_extract(m.data,'$.chat_id')
        WHERE message_index MATCH ? AND coalesce(json_extract(c.data,'$.archived'),0)=0
    """ + scope + " ORDER BY message_index.rowid DESC LIMIT 12",
        (marker, match, *scope_values)) if store.uses_fts5 else portable_search.rows(store.db, tokens, scope, scope_values)
    prefixes = tuple(portable_search.normalized(token) for token in tokens)
    # FTS token windows can hide nearby matches. Use the same character
    # window for both indexes, always redacting before cropping for agents.
    def excerpt(body, marked):
        starts = []
        if marked:
            starts = [hit.start() - i * len(marker) for i, hit in enumerate(re.finditer(marker, marked))]
        if agent_chat:
            if starts:
                # Redact the original text, never the marked copy. Shift later
                # hits by each replacement and drop hits inside secrets.
                secrets_in_text = iter(SECRET.finditer(body))
                secret = next(secrets_in_text, None)
                shift, visible = 0, []
                for start in starts:
                    while secret and secret.end() <= start:
                        shift += len("[redacted]") - len(secret[0])
                        secret = next(secrets_in_text, None)
                    if not secret or start < secret.start():
                        visible.append(start + shift)
                starts = visible
            body = SECRET.sub("[redacted]", body)
        return " ".join(portable_search.excerpt(body, prefixes, query, starts).split())

    return [
        dict(message_id=m, chat_id=c, role=role, chat_title=title, project_id=project,
             snippet=excerpt(snippet, marked))
        for m, c, role, title, project, answer, snippet, marked in rows
        if not answer or not elicitation.answer_restriction(json.loads(answer))
    ]
