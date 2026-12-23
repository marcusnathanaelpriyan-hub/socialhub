"""Inbox: collect mentions and comments, draft replies, send approved ones.

Only people who contacted you first can get a reply. There is no mass liking,
following or unsolicited messaging: networks ban accounts for that.
"""
import json
import re
import time

from .db import get_state, set_state
from .platforms.base import Interaction, PlatformError, UncertainError

STOP_RE = re.compile(r"\b(stop|unsubscribe|opt[ -]?out|leave me alone|stopp|abmelden)\b", re.I)


def load_rules(path):
    if not path.exists():
        return []
    rules = json.loads(path.read_text(encoding="utf-8"))
    for rule in rules:
        if not rule.get("keywords") or not rule.get("reply"):
            raise ValueError("Each reply rule needs 'keywords' and 'reply'")
    return rules


def match_rule(rules, text):
    for rule in rules:
        if any(re.search(rf"(?<!\w){re.escape(word)}(?!\w)", text, re.I) for word in rule["keywords"]):
            return rule["reply"]
    return None


def sync(db, adapters, settings, now=None):
    """Fetch new interactions. Returns (number stored, error messages)."""
    now = now or time.time()
    rules, stored, errors = load_rules(settings.rules_path), 0, []
    for name, adapter in adapters.items():
        if not adapter.supports_interactions:
            continue
        cursor = get_state(db, f"cursor:{name}")
        recent = [r["remote_id"] for r in db.execute(
            "SELECT remote_id FROM targets WHERE platform = ? AND status = 'sent' AND remote_id <> ''"
            " AND sent_at > ? ORDER BY sent_at DESC LIMIT 50", (name, now - 14 * 86400))]
        try:
            items, new_cursor = adapter.interactions(cursor, recent)
        except (PlatformError, UncertainError) as exc:
            errors.append(str(exc))
            continue
        for item in items:
            cur = db.execute(
                "INSERT OR IGNORE INTO interactions (platform, remote_id, author, text, meta, seen_at)"
                " VALUES (?,?,?,?,?,?)",
                (name, item.remote_id, item.author, item.text, json.dumps(item.meta), now))
            if not cur.rowcount:
                continue
            stored += 1
            if STOP_RE.search(item.text):
                db.execute("INSERT OR IGNORE INTO opt_outs VALUES (?,?)", (name, item.author))
                db.execute("UPDATE interactions SET status = 'ignored' WHERE id = ?", (cur.lastrowid,))
                continue
            # The first sync brings in old messages; answering those automatically would look odd.
            answer = match_rule(rules, item.text) if cursor or name == "demo" else None
            if answer and not _recently_answered(db, name, item.author, now):
                db.execute("UPDATE interactions SET reply_text = ?, reply_source = 'rule', status = ? WHERE id = ?",
                           (answer, "approved" if settings.auto_reply else "draft", cur.lastrowid))
        if new_cursor:
            set_state(db, f"cursor:{name}", new_cursor)
    return stored, errors


def _recently_answered(db, platform, author, now):
    """At most one automatic answer per person per day."""
    return db.execute(
        "SELECT 1 FROM opt_outs WHERE platform = ? AND author = ? UNION ALL"
        " SELECT 1 FROM interactions WHERE platform = ? AND author = ? AND reply_source = 'rule'"
        " AND seen_at > ?", (platform, author, platform, author, now - 86400)).fetchone() is not None


def draft_reply(db, adapters, interaction_id, text, source="human", approved=False):
    row = db.execute("SELECT * FROM interactions WHERE id = ?", (interaction_id,)).fetchone()
    if not row:
        raise ValueError(f"No interaction {interaction_id}")
    if row["status"] not in ("new", "draft", "failed"):
        raise ValueError(f"Interaction {interaction_id} is already '{row['status']}'")
    if row["platform"] not in adapters:
        raise ValueError(f"'{row['platform']}' is not switched on")
    adapter = adapters[row["platform"]]
    prefix = f"@{row['author']} " if row["platform"] == "mastodon" else ""
    if not text.strip():
        raise ValueError("Reply text is empty")
    if adapter.length(prefix + text) > adapter.max_length:
        raise ValueError(f"Reply is too long for {row['platform']}")
    db.execute("UPDATE interactions SET reply_text = ?, reply_source = ?, status = ?, error = NULL WHERE id = ?",
               (text, source, "approved" if approved else "draft", interaction_id))


def set_status(db, interaction_id, status):
    allowed = "('draft')" if status == "approved" else "('new', 'draft', 'approved', 'failed', 'uncertain')"
    return db.execute(f"UPDATE interactions SET status = ? WHERE id = ? AND status IN {allowed}",
                      (status, interaction_id)).rowcount == 1


def send_replies(db, adapters, now=None):
    results = []
    for row in db.execute("SELECT * FROM interactions WHERE status = 'approved' ORDER BY id").fetchall():
        adapter = adapters.get(row["platform"])
        if not adapter or not db.execute(
                "UPDATE interactions SET status = 'sending' WHERE id = ? AND status = 'approved'",
                (row["id"],)).rowcount:
            continue
        item = Interaction(row["remote_id"], row["author"], row["text"], json.loads(row["meta"]))
        status, error = "replied", None
        try:
            adapter.reply(item, row["reply_text"], key=f"reply-{row['id']}")
        except PlatformError as exc:
            status, error = "failed", str(exc)
        except UncertainError as exc:
            status, error = "uncertain", str(exc)
        except Exception as exc:
            status, error = "uncertain", f"Unexpected {type(exc).__name__}. Check the account"
        db.execute("UPDATE interactions SET status = ?, error = ?, replied_at = ? WHERE id = ?",
                   (status, error, (now or time.time()) if status == "replied" else None, row["id"]))
        results.append((row["id"], row["platform"], status, error))
    return results
