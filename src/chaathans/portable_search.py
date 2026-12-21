"""SQLite word index for runtimes built without FTS5."""

from array import array
import json
import re
import unicodedata


def normalized(text):
    decomposed = unicodedata.normalize("NFD", text.casefold())
    return "".join(c for c in decomposed if not unicodedata.combining(c))


def index_words(body):
    return json.dumps(sorted({word[:160] for word in re.findall(r"[^\W_]+", normalized(body or ""))}))


def has_prefix(body, term):
    return any(word.startswith(term) for word in re.findall(r"[^\W_]+", normalized(body or "")))


def install(db):
    db.create_function("chaathans_words", 1, index_words, deterministic=True)
    db.create_function("chaathans_has_prefix", 2, has_prefix, deterministic=True)
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='message_terms'").fetchone():
        return
    db.executescript("""
        BEGIN IMMEDIATE;
        DROP TRIGGER IF EXISTS index_message_insert;
        DROP TRIGGER IF EXISTS index_message_delete;
        DROP TRIGGER IF EXISTS index_message_update;
        CREATE TABLE message_terms (term TEXT, message INTEGER, PRIMARY KEY(term,message)) WITHOUT ROWID;
        CREATE INDEX terms_for_message ON message_terms(message);
        INSERT INTO message_terms SELECT w.value,o.seq FROM objects o, json_each(chaathans_words(json_extract(o.data,'$.content'))) w
            WHERE o.kind='message' AND json_extract(o.data,'$.role') IN ('user','assistant');
        CREATE TRIGGER term_insert AFTER INSERT ON objects WHEN new.kind='message' AND json_extract(new.data,'$.role') IN ('user','assistant') BEGIN
            INSERT INTO message_terms SELECT value,new.seq FROM json_each(chaathans_words(json_extract(new.data,'$.content')));
        END;
        CREATE TRIGGER term_delete AFTER DELETE ON objects WHEN old.kind='message' BEGIN
            DELETE FROM message_terms WHERE message=old.seq;
        END;
        CREATE TRIGGER term_update AFTER UPDATE OF data ON objects WHEN new.kind='message'
            AND (json_extract(old.data,'$.content') IS NOT json_extract(new.data,'$.content')
                OR json_extract(old.data,'$.role') IS NOT json_extract(new.data,'$.role')) BEGIN
            DELETE FROM message_terms WHERE message=old.seq;
            INSERT INTO message_terms SELECT value,new.seq FROM json_each(chaathans_words(json_extract(new.data,'$.content')))
                WHERE json_extract(new.data,'$.role') IN ('user','assistant');
        END;
        COMMIT;
    """)


def rows(db, tokens, scope="", scope_values=()):
    terms = list(dict.fromkeys(normalized(t) for t in tokens))
    selection = "SELECT DISTINCT message FROM message_terms WHERE term >= ? AND term < ?"
    candidates = " INTERSECT ".join(selection for _ in terms)
    # Case folding and decomposition can expand a valid 160-character query
    # beyond the stored prefix. Verify the full term before limiting results.
    indexed = [term[:160] for term in terms]
    params = [bound for term in indexed for bound in (term,term+"\U0010ffff")]
    for term in terms:
        if len(term) > 160:
            scope += " AND chaathans_has_prefix(json_extract(m.data,'$.content'),?)"
            scope_values += (term,)
    return db.execute(f"""
        SELECT m.id, c.id, json_extract(m.data,'$.role'), json_extract(c.data,'$.title'),
            json_extract(c.data,'$.project_id'), CASE WHEN json_extract(m.data,'$.mode')='answer'
            AND (json_type(m.data,'$.requestedSchema')='object' OR json_type(m.data,'$.question.requestedSchema')='object') THEN m.data END,
            json_extract(m.data,'$.content'), NULL
        FROM ({candidates}) hits JOIN objects m ON m.seq=hits.message
        JOIN objects c ON c.kind='chat' AND c.id=json_extract(m.data,'$.chat_id')
        WHERE coalesce(json_extract(c.data,'$.archived'),0)=0 {scope} ORDER BY m.seq DESC LIMIT 12
    """, (*params, *scope_values))


def _word_starts(source, folded, starts):
    if not starts:
        yield from (match.start() for match in re.finditer(r"[^\W_]+", folded))
        return
    # FTS can start a word after a combining mark removed by folding.
    # Map all indexed starts into the folded string in one forward pass.
    previous = offset = 0
    for start in starts:
        offset += len(normalized(source[previous:start]))
        previous = start
        if offset < len(folded):
            yield offset


def excerpt(body, prefixes, query, starts=()):
    if len(body) <= 320:
        return body
    source = body
    body = unicodedata.normalize("NFC", body)
    # Match the same folded words as the index. Track source positions because
    # case folding and decomposition can expand or remove individual characters.
    if body.isascii():
        folded = body.lower()
        positions = range(len(body))
    else:
        folded = normalized(body)
        positions = array("I", (i for i, char in enumerate(body) for _ in normalized(char)))
    # Prefer the phrase the palette will highlight. Otherwise keep the latest
    # occurrence of each query prefix until they fit together in one window.
    phrase = re.search(r"(?<![^\W_])" + re.escape(normalized(query.strip())), folded)
    if phrase:
        start, end = positions[phrase.start()], positions[phrase.end()-1] + 1
    else:
        terms = set(prefixes)
        latest = {}
        start = end = None
        for index in _word_starts(source, folded, starts):
            if not folded.startswith(prefixes, index):
                continue
            if start is None:
                start = end = positions[index]
            length = 0
            for term in terms:
                if folded.startswith(term, index):
                    latest[term] = positions[index]
                    length = max(length, len(term))
            if len(latest) == len(terms):
                first = min(latest.values())
                last = positions[index+length-1] + 1
                if last - first <= 270:
                    start, end = first, last
                    break
        if start is None:
            offset = starts[0] if starts else 0
            start = end = len(unicodedata.normalize("NFC", source[:offset]))
    lo = max(0, start - 60, min(start, end - 270))
    return ("… " if lo else "") + body[lo:lo+270] + (" …" if lo+270 < len(body) else "")
