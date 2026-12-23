import asyncio
import json
import time
from zoneinfo import ZoneInfo

import pytest
import requests

from socialhub import analytics, interactions, posts
from socialhub.config import Settings
from socialhub.db import connect
from socialhub.platforms import big_networks as big, open_networks as opn
from socialhub.platforms.base import (Interaction, Platform, PlatformError, Published, UncertainError, load_image)

TZ = ZoneInfo("Europe/Berlin")
PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 20


class Fake(Platform):
    name = "fake"

    def __init__(self, *outcomes):
        super().__init__()
        self.outcomes, self.sent, self.inbox = list(outcomes), [], []

    def publish(self, text, media=None, alt_text=None, key=None):
        outcome = self.outcomes.pop(0) if self.outcomes else None
        if outcome:
            raise outcome
        self.sent.append(text)
        return Published(f"r{key}", "https://example.test")

    def interactions(self, cursor, post_ids):
        return self.inbox, "1"

    def reply(self, item, text, key=None):
        self.sent.append(text)


class Reply:
    """Stand-in for a requests response."""

    def __init__(self, data=None, status=200, headers=None):
        self.data, self.status_code, self.headers = {} if data is None else data, status, headers or {}
        self.ok, self.text = status < 400, json.dumps(self.data)

    def json(self):
        return self.data


def wire(adapter, *replies):
    calls, queue = [], list(replies)

    def fake(method, url, **kwargs):
        calls.append((method, url, kwargs))
        item = queue.pop(0)
        if isinstance(item, Exception):
            raise item
        return item
    adapter.http.request = fake
    return calls


@pytest.fixture
def db():
    return connect(":memory:")


@pytest.fixture
def settings(tmp_path):
    rules = tmp_path / "rules.json"
    rules.write_text('[{"keywords": ["price"], "reply": "See our profile"}]')
    return Settings(platforms=["fake"], rules_path=rules, tz=TZ)


def status(db):
    return db.execute("SELECT status FROM targets").fetchone()[0]


def add(db, adapter, at=None, approved=True):
    return posts.create(db, {"fake": adapter}, "hello", ["fake"], at or time.time(), approved=approved)


# --- publishing -------------------------------------------------------------
def test_draft_needs_approval_and_is_sent_once(db, settings):
    fake = Fake()
    pid = add(db, fake, approved=False)
    assert posts.publish_due(db, {"fake": fake}, settings) == []
    assert posts.set_status(db, pid, "approved")
    posts.publish_due(db, {"fake": fake}, settings, time.time() + 1)
    posts.publish_due(db, {"fake": fake}, settings, time.time() + 1)
    assert fake.sent == ["hello"] and status(db) == "sent"
    assert not posts.set_status(db, pid, "cancelled")


def test_future_post_waits(db, settings):
    fake = Fake()
    add(db, fake, time.time() + 3600)
    assert posts.publish_due(db, {"fake": fake}, settings) == []


def test_late_approval_publishes_now(db, settings):
    fake = Fake()
    pid = add(db, fake, time.time() - 3 * 86400, approved=False)
    posts.set_status(db, pid, "approved")
    posts.publish_due(db, {"fake": fake}, settings, time.time() + 1)
    assert status(db) == "sent"


def test_retry_then_success(db, settings):
    fake, now = Fake(PlatformError("busy", retryable=True)), time.time()
    add(db, fake, now)
    posts.publish_due(db, {"fake": fake}, settings, now)
    assert status(db) == "pending"
    assert posts.publish_due(db, {"fake": fake}, settings, now + 30) == []
    posts.publish_due(db, {"fake": fake}, settings, now + 61)
    assert status(db) == "sent"


@pytest.mark.parametrize("error", [UncertainError("cut off"), KeyError("id")])
def test_uncertain_is_not_retried_until_resolved(db, settings, error):
    fake, now = Fake(error), time.time()
    add(db, fake, now)
    posts.publish_due(db, {"fake": fake}, settings, now)
    posts.publish_due(db, {"fake": fake}, settings, now + 9999)
    assert status(db) == "uncertain" and fake.sent == []
    assert posts.resolve(db, 1, "retry")
    posts.publish_due(db, {"fake": fake}, settings, now + 9 * 86400)
    assert status(db) == "sent"


def test_crash_while_sending_becomes_uncertain(db, settings):
    fake = Fake()
    add(db, fake)
    db.execute("UPDATE targets SET status = 'sending', claimed_at = ?", (time.time() - 3600,))
    posts.publish_due(db, {"fake": fake}, settings)
    assert status(db) == "uncertain" and fake.sent == []


def test_missed_post_is_not_published(db, settings):
    fake = Fake()
    add(db, fake, time.time() - 2 * 86400)
    posts.publish_due(db, {"fake": fake}, settings)
    assert status(db) == "failed" and fake.sent == []


def test_csv_reports_bad_lines(db, tmp_path):
    path = tmp_path / "c.csv"
    path.write_text("time,platforms,text\n2027-01-01 10:00,fake,ok\n,fake,no time\nbad,fake,x\n2027-01-01 10:00,nope,x\n")
    created, errors = posts.import_csv(db, {"fake": Fake()}, path, TZ)
    assert len(created) == 1 and [e[:6] for e in errors] == ["line 3", "line 4", "line 5"]


def test_time_zone():
    assert posts.parse_time("2027-07-01 12:00", TZ) - posts.parse_time("2027-07-01T10:00+00:00", TZ) == 0


# --- inbox ------------------------------------------------------------------
def test_first_sync_never_drafts_answers_to_old_messages(db, settings):
    fake = Fake()
    fake.inbox = [Interaction("1", "ann", "price?")]
    interactions.sync(db, {"fake": fake}, settings)
    assert db.execute("SELECT status FROM interactions").fetchone()[0] == "new"


def test_rules_once_per_person_and_opt_out(db, settings):
    settings.auto_reply, fake = True, Fake()
    interactions.sync(db, {"fake": fake}, settings)
    fake.inbox = [Interaction("1", "ann", "price?"), Interaction("2", "ann", "price??"),
                  Interaction("3", "bob", "please stop"), Interaction("4", "bob", "price"),
                  Interaction("5", "cat", "priceless!")]
    interactions.sync(db, {"fake": fake}, settings)
    interactions.sync(db, {"fake": fake}, settings)
    interactions.send_replies(db, {"fake": fake})
    interactions.send_replies(db, {"fake": fake})
    assert fake.sent == ["See our profile"]
    assert [r[0] for r in db.execute("SELECT status FROM interactions ORDER BY id")] == \
        ["replied", "new", "ignored", "new", "new"]


# --- analytics --------------------------------------------------------------
def test_report_escapes_text_and_uses_latest_snapshot(db, tmp_path):
    fake, now = Fake(), time.time()
    posts.create(db, {"fake": fake}, "<script>x</script>", ["fake"], now)
    db.execute("UPDATE targets SET status = 'sent', sent_at = ?, remote_id = 'r'", (now,))
    db.execute("INSERT INTO metrics VALUES (1, ?, 1, 0, 0, NULL), (1, ?, 5, 1, 1, 100)", (now - 9, now))
    data = analytics.write_html(db, tmp_path / "r.html", TZ)
    assert data["engagement"] == 7 and data["platforms"]["fake"]["rate"] == 7.0
    assert "<script>" not in (tmp_path / "r.html").read_text()


# --- platform adapters, with a fake network ---------------------------------
def test_error_kinds_and_no_secret_in_message():
    fake = Fake()
    wire(fake, requests.ReadTimeout("token=SECRET"), requests.ReadTimeout("token=SECRET"),
         Reply(status=429, headers={"Retry-After": "7"}), Reply(status=502), Reply(status=403))
    with pytest.raises(UncertainError) as e:
        fake.request("POST", "u", publishes=True)
    assert "SECRET" not in str(e.value)
    with pytest.raises(PlatformError) as e:
        fake.request("GET", "u")
    assert e.value.retryable
    with pytest.raises(PlatformError) as e:
        fake.request("POST", "u", publishes=True)
    assert e.value.retry_after == 7
    with pytest.raises(UncertainError):
        fake.request("POST", "u", publishes=True)
    with pytest.raises(PlatformError) as e:
        fake.request("POST", "u", publishes=True)
    assert not e.value.retryable


def test_only_real_images_load(tmp_path):
    (tmp_path / "a.png").write_bytes(PNG)
    (tmp_path / "b.png").write_text("password")
    assert load_image(str(tmp_path / "a.png"))[1] == "image/png"
    with pytest.raises(PlatformError):
        load_image(str(tmp_path / "b.png"))


def test_bluesky_post_and_byte_offsets():
    sky = opn.Bluesky()
    calls = wire(sky, Reply({"did": "did:1", "handle": "me", "accessJwt": "t"}),
                 Reply({"uri": "at://did:1/app.bsky.feed.post/abc"}))
    text = "Grüße 🎉 https://a.de/x#y. #Python"
    assert sky.publish(text).url.endswith("/post/abc")
    facets = calls[1][2]["json"]["record"]["facets"]
    raw = text.encode()
    assert [raw[f["index"]["byteStart"]:f["index"]["byteEnd"]].decode() for f in facets] == \
        ["https://a.de/x#y", "#Python"]


def test_mastodon_sends_idempotency_key():
    m = opn.Mastodon()
    calls = wire(m, Reply({"id": "1", "url": "u"}))
    m.publish("hi", key=5)
    assert calls[0][2]["headers"]["Idempotency-Key"] == "socialhub-5"


def test_x_length_image_and_reply(tmp_path):
    (tmp_path / "a.png").write_bytes(PNG)
    x = big.X()
    assert x.length("hi https://example.com/" + "a" * 90) == 26 and x.length("🎉") == 2
    calls = wire(x, Reply({"data": {"id": "m1"}}), Reply({"data": {"id": "p1"}}), Reply({"data": {"id": "p2"}}))
    assert x.publish("hi", str(tmp_path / "a.png")).remote_id == "p1"
    assert calls[1][2]["json"]["media"] == {"media_ids": ["m1"]}
    x.reply(Interaction("77", "ann", "?"), "yes")
    assert calls[2][2]["json"]["reply"] == {"in_reply_to_tweet_id": "77"}


def test_instagram_flow_survives_missing_link():
    ig = big.Instagram()
    calls = wire(ig, Reply({"id": "c"}), Reply({"status_code": "FINISHED"}), Reply({"id": "m"}), Reply(status=400))
    assert ig.publish("hi", "https://a.de/a.jpg") == Published("m", None)
    assert calls[2][1].endswith("/media_publish")
    with pytest.raises(ValueError):
        ig.validate("hi", "photo.jpg")


def test_facebook_metrics():
    fb = big.Facebook()
    wire(fb, Reply({"reactions": {"summary": {"total_count": 4}}, "comments": {"summary": {"total_count": 2}}}))
    m = fb.metrics(["1"])["1"]
    assert (m.likes, m.comments, m.shares) == (4, 2, 0)


def test_linkedin_escaping_and_id():
    li = big.LinkedIn()
    assert li.escape("New (big) #news_day # 1") == r"New \(big\) #news\_day \# 1"
    wire(li, Reply(headers={"x-restli-id": "urn:li:share:1"}))
    assert li.publish("hi").url.endswith("urn:li:share:1")


# --- connector --------------------------------------------------------------
def test_connector_cannot_publish():
    from socialhub.mcp_server import server
    names = {t.name for t in asyncio.run(server.list_tools())}
    assert names == {"create_draft", "list_posts", "get_analytics", "list_inbox", "draft_reply"}


# --- real history -----------------------------------------------------------
def sky_post(n, when, **extra):
    return {"post": {"uri": f"at://d/app.bsky.feed.post/{n}", "indexedAt": when, "author": {"did": "d"},
                     "record": {"text": f"post {n}"}, "likeCount": n}, **extra}


def test_public_bluesky_pages_skips_reposts_and_stops_at_date():
    sky = opn.PublicBluesky()
    calls = wire(sky, Reply({"cursor": "c", "feed": [sky_post(1, "2026-12-20T10:00:00.123Z"),
                                                     sky_post(2, "2026-12-19T10:00:00Z", reason={"x": 1})]}),
                 Reply({"cursor": "d", "feed": [sky_post(3, "2026-12-18T10:00:00Z"), sky_post(4, "2026-01-01T10:00:00Z")]}))
    past = sky.read("@me.bsky.social", posts.parse_time("2026-12-01 00:00", TZ))
    assert [p.text for p in past] == ["post 1", "post 3"]
    assert calls[0][2]["params"]["actor"] == "me.bsky.social" and calls[1][2]["params"]["cursor"] == "c"


def test_meta_and_mastodon_history():
    ig = big.Instagram()
    wire(ig, Reply({"data": [{"id": "1", "timestamp": "2026-12-20T10:00:00+0000", "like_count": 3}],
                    "paging": {"next": "u", "cursors": {"after": "a"}}}), Reply({"data": []}))
    past = ig.history(0)
    assert past[0].metrics.likes == 3 and past[0].sent_at == posts.parse_time("2026-12-20T10:00:00+00:00", TZ)
    m = opn.Mastodon()
    wire(m, Reply({"id": "9"}), Reply([{"id": "5", "created_at": "2026-12-20T10:00:00.000Z", "content": "<p>a &amp; b</p>",
                                       "favourites_count": 1, "replies_count": 2, "reblogs_count": 3, "url": "u"}]),
         Reply([]))
    assert m.history(0)[0].text == "a & b"


def test_x_history_respects_limit():
    x = big.X()
    x._me = {"id": "1"}
    row = {"id": "2", "text": "t", "created_at": "2026-12-20T10:00:00.000Z", "public_metrics": {
        "like_count": 1, "reply_count": 0, "retweet_count": 0, "quote_count": 0, "impression_count": 50}}
    calls = wire(x, Reply({"data": [row] * 5, "meta": {"next_token": "n"}}))
    assert len(x.history(0, limit=3)) == 3 and len(calls) == 1


def test_history_is_not_duplicated_republished_or_mixed_with_demo(db, settings):
    past = opn.bluesky_history(lambda n, p: {"feed": [sky_post(7, "2026-12-20T10:00:00Z")]}, "a", 0, 9)
    now = past[0].sent_at + 60
    assert analytics.save_history(db, "bluesky", past, now) == 1
    past[0].metrics.likes = 9
    assert analytics.save_history(db, "bluesky", past, now + 1) == 0
    analytics.save_history(db, "demo", past, now)
    assert analytics.summary(db, TZ, now=now + 2, platforms=["bluesky"])["engagement"] == 9
    assert posts.publish_due(db, {"bluesky": Fake()}, settings, now + 5) == []
