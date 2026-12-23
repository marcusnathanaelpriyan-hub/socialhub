"""Create, approve and publish posts."""
import csv
import time
from datetime import datetime

from .platforms.base import PlatformError, UncertainError

STALE_CLAIM = 15 * 60


def parse_time(value, tz):
    """'now' or 'YYYY-MM-DD HH:MM' in the configured time zone."""
    if not value or value.strip().lower() == "now":
        return time.time()
    when = datetime.fromisoformat(value.strip())
    return (when if when.tzinfo else when.replace(tzinfo=tz)).timestamp()


def create(db, adapters, text, platforms, scheduled_at, media=None, alt_text=None, campaign=None,
           approved=False):
    platforms = list(dict.fromkeys(platforms or adapters))
    for name in platforms:
        if name not in adapters:
            raise ValueError(f"'{name}' is not switched on. Add it to PLATFORMS in .env")
        adapters[name].validate(text, media)
    db.execute("BEGIN IMMEDIATE")
    try:
        post_id = db.execute(
            "INSERT INTO posts (text, media, alt_text, campaign, status, scheduled_at, created_at)"
            " VALUES (?,?,?,?,?,?,?)",
            (text, media or None, alt_text or None, campaign or None,
             "approved" if approved else "draft", scheduled_at, time.time())).lastrowid
        db.executemany("INSERT INTO targets (post_id, platform) VALUES (?,?)",
                       [(post_id, name) for name in platforms])
        db.execute("COMMIT")
    except BaseException:
        db.execute("ROLLBACK")
        raise
    return post_id


def import_csv(db, adapters, path, tz):
    """Import rows as drafts. Returns (created ids, error messages)."""
    created, errors = [], []
    with open(path, newline="", encoding="utf-8-sig") as handle:
        for number, row in enumerate(csv.DictReader(handle), 2):
            try:
                names = [p.strip().lower() for p in (row.get("platforms") or "").split("|") if p.strip()]
                if not (row.get("time") or "").strip():
                    raise ValueError("the time column is empty")
                created.append(create(db, adapters, row.get("text") or "", names,
                                      parse_time(row["time"], tz), row.get("media"),
                                      row.get("alt_text"), row.get("campaign")))
            except ValueError as exc:
                errors.append(f"line {number}: {exc}")
    return created, errors


def set_status(db, post_id, status):
    """Approve or cancel. Returns False if the post is missing or already finished."""
    allowed = ("draft",) if status == "approved" else ("draft", "approved")
    marks = ",".join("?" * len(allowed))
    # Approving a draft whose time has passed means "publish it now".
    floor = time.time() if status == "approved" else 0
    return db.execute("UPDATE posts SET status = ?, scheduled_at = MAX(scheduled_at, ?)"
                      f" WHERE id = ? AND status IN ({marks})"
                      " AND EXISTS (SELECT 1 FROM targets WHERE post_id = posts.id AND status = 'pending')",
                      (status, floor, post_id, *allowed)).rowcount == 1


def resolve(db, target_id, outcome, now=None):
    """Settle an 'uncertain' or 'failed' item after a person has looked at the account."""
    if outcome == "sent":
        sql, args = "status = 'sent', sent_at = COALESCE(sent_at, claimed_at, ?)", (now or time.time(),)
    else:
        sql, args = "status = 'pending', attempts = 0, next_at = 0, error = 'manual retry'", ()
    return db.execute(f"UPDATE targets SET {sql} WHERE id = ? AND status IN ('uncertain', 'failed')",
                      (*args, target_id)).rowcount == 1


def publish_due(db, adapters, settings, now=None):
    """Publish everything that is due. Safe to run from several processes at once."""
    now = now or time.time()
    # A crash mid-send leaves 'sending' behind. We cannot know if it went out, so a person decides.
    db.execute("UPDATE targets SET status = 'uncertain', error = 'Interrupted while sending. Check the account'"
               " WHERE status = 'sending' AND claimed_at < ?", (now - STALE_CLAIM,))
    rows = db.execute(
        "SELECT t.id, t.platform, t.attempts, t.error, p.id AS post_id, p.text, p.media, p.alt_text,"
        " p.scheduled_at FROM targets t JOIN posts p ON p.id = t.post_id"
        " WHERE p.status = 'approved' AND t.status = 'pending' AND p.scheduled_at <= ? AND t.next_at <= ?"
        " ORDER BY p.scheduled_at", (now, now)).fetchall()
    results = []

    def finish(row, status, **values):
        columns = "".join(f", {name} = ?" for name in values)
        db.execute(f"UPDATE targets SET status = ?{columns} WHERE id = ?",
                   (status, *values.values(), row["id"]))
        results.append((row["post_id"], row["platform"], status, values.get("error") or values.get("url")))

    for row in rows:
        adapter = adapters.get(row["platform"])
        if not adapter:
            continue
        claimed = db.execute("UPDATE targets SET status = 'sending', claimed_at = ?, attempts = attempts + 1"
                             " WHERE id = ? AND status = 'pending'", (time.time(), row["id"])).rowcount
        if not claimed:
            continue
        attempts = row["attempts"] + 1
        if attempts == 1 and row["error"] != "manual retry" \
                and now - row["scheduled_at"] > settings.max_late_hours * 3600:
            finish(row, "failed", error="Missed: the scheduler was not running at the planned time")
            continue
        try:
            done = adapter.publish(row["text"], row["media"], row["alt_text"], key=row["id"])
        except UncertainError as exc:
            finish(row, "uncertain", error=str(exc))
        except PlatformError as exc:
            if exc.retryable and attempts < settings.max_attempts:
                wait = exc.retry_after or 60 * 4 ** (attempts - 1)
                finish(row, "pending", next_at=now + wait, error=str(exc))
            else:
                finish(row, "failed", error=str(exc))
        except Exception as exc:  # an unexpected reply after sending: do not guess
            finish(row, "uncertain", error=f"Unexpected {type(exc).__name__}. Check the account")
        else:
            finish(row, "sent", sent_at=time.time(), remote_id=done.remote_id, url=done.url, error=None)
    return results
