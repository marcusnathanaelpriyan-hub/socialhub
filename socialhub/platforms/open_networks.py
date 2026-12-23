"""Demo (offline), Bluesky and Mastodon."""
import hashlib
import html
import re
import time
from datetime import datetime, timezone

from ..config import env
from .base import Interaction, Metrics, PastPost, Platform, PlatformError, Published, epoch, load_image

URL_RE = re.compile(r"https?://[^\s<>\"]+[^\s<>\".,;:!?)\]]")
TAG_RE = re.compile(r"(?<!\w)#(\w*[^\W\d_]\w*)")


def plain(content):
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", content)).split())


class Demo(Platform):
    """Pretends to be a network. Never touches the internet."""
    name = "demo"

    def check(self):
        return "demo account (offline)"

    def publish(self, text, media=None, alt_text=None, key=None):
        return Published(f"demo-{key}", None)

    def metrics(self, remote_ids):
        out = {}
        for rid in remote_ids:
            seed = hashlib.sha256(rid.encode()).digest()
            out[rid] = Metrics(seed[0] // 4, seed[1] // 16, seed[2] // 20, 200 + seed[3] * 8)
        return out

    def interactions(self, cursor, post_ids):
        if cursor:
            return [], cursor
        return [Interaction("demo-1", "anna", "What is the price of your course?"),
                Interaction("demo-2", "ben", "Love this, thank you!")], "done"

    def reply(self, interaction, text, key=None):
        return f"demo-reply-{key}"


def bluesky_history(get, actor, since, limit):
    """Shared by the signed-in and the public version. `get` performs one page request."""
    found, cursor = [], None
    while len(found) < limit:
        params = {"actor": actor, "limit": 100, "filter": "posts_no_replies"}
        if cursor:
            params["cursor"] = cursor
        page = get("app.bsky.feed.getAuthorFeed", params)
        for item in page["feed"]:
            p = item["post"]
            if item.get("reason"):  # a repost of someone else, or a pinned copy
                continue
            sent = epoch(p["indexedAt"])
            if sent < since:
                return found[:limit]
            found.append(PastPost(p["uri"], p["record"].get("text", ""), sent, bluesky_metrics(p),
                                  f"https://bsky.app/profile/{p['author']['did']}/post/{p['uri'].rsplit('/', 1)[-1]}"))
        cursor = page.get("cursor")
        if not cursor or not page["feed"]:
            break
    return found[:limit]


def bluesky_metrics(p):
    return Metrics(p.get("likeCount", 0), p.get("replyCount", 0), p.get("repostCount", 0) + p.get("quoteCount", 0))


class PublicBluesky(Platform):
    """Read a public Bluesky profile. Needs no password and cannot post."""
    name = "bluesky"

    def read(self, handle, since, limit=200):
        def get(name, params):
            return self.request("GET", f"https://public.api.bsky.app/xrpc/{name}", params=params).json()
        return bluesky_history(get, handle.strip().lstrip("@"), since, limit)


class Bluesky(Platform):
    name = "bluesky"
    max_length = 300
    required_env = ("BLUESKY_HANDLE", "BLUESKY_APP_PASSWORD")

    def __init__(self):
        super().__init__()
        self.host = env("BLUESKY_HOST", "https://bsky.social").rstrip("/")
        self.did, self.handle, self.session_at = None, None, 0

    def login(self):
        if time.time() - self.session_at < 3000:
            return
        self.http.headers.pop("Authorization", None)
        data = self.request("POST", f"{self.host}/xrpc/com.atproto.server.createSession", json={
            "identifier": env("BLUESKY_HANDLE"), "password": env("BLUESKY_APP_PASSWORD")}).json()
        self.did, self.handle, self.session_at = data["did"], data["handle"], time.time()
        self.http.headers["Authorization"] = f"Bearer {data['accessJwt']}"

    def call(self, method, name, **kwargs):
        self.login()
        return self.request(method, f"{self.host}/xrpc/{name}", **kwargs).json()

    def check(self):
        self.login()
        return self.handle

    @staticmethod
    def facets(text):
        """Links and hashtags are only clickable with byte offsets attached."""
        found, spans = [], []

        def add(match, feature):
            start = len(text[:match.start()].encode())
            end = start + len(match.group(0).encode())
            found.append({"index": {"byteStart": start, "byteEnd": end}, "features": [feature]})

        for m in URL_RE.finditer(text):
            spans.append(m.span())
            add(m, {"$type": "app.bsky.richtext.facet#link", "uri": m.group(0)})
        for m in TAG_RE.finditer(text):
            if not any(a <= m.start() < b for a, b in spans):
                add(m, {"$type": "app.bsky.richtext.facet#tag", "tag": m.group(1)})
        return found

    def _record(self, text, **extra):
        record = {"$type": "app.bsky.feed.post", "text": text,
                  "createdAt": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"), **extra}
        facets = self.facets(text)
        if facets:
            record["facets"] = facets
        self.login()
        return self.call("POST", "com.atproto.repo.createRecord", publishes=True, json={
            "repo": self.did, "collection": "app.bsky.feed.post", "record": record})

    def publish(self, text, media=None, alt_text=None, key=None):
        extra = {}
        if media:
            data, mime = load_image(media)
            blob = self.call("POST", "com.atproto.repo.uploadBlob", data=data,
                             headers={"Content-Type": mime})["blob"]
            extra["embed"] = {"$type": "app.bsky.embed.images",
                              "images": [{"alt": alt_text or "", "image": blob}]}
        uri = self._record(text, **extra)["uri"]
        return Published(uri, f"https://bsky.app/profile/{self.did}/post/{uri.rsplit('/', 1)[-1]}")

    def metrics(self, remote_ids):
        out = {}
        for i in range(0, len(remote_ids), 25):
            data = self.call("GET", "app.bsky.feed.getPosts", params={"uris": remote_ids[i:i + 25]})
            for p in data["posts"]:
                out[p["uri"]] = bluesky_metrics(p)
        return out

    def history(self, since, limit=200):
        self.login()
        return bluesky_history(lambda name, params: self.call("GET", name, params=params), self.did, since, limit)

    def interactions(self, cursor, post_ids):
        data = self.call("GET", "app.bsky.notification.listNotifications", params={"limit": 100})
        items = []
        newest = cursor or ""
        for n in data["notifications"]:
            newest = max(newest, n["indexedAt"])
            if n["reason"] not in ("mention", "reply", "quote") or (cursor and n["indexedAt"] <= cursor):
                continue
            me = {"uri": n["uri"], "cid": n["cid"]}
            root = n["record"].get("reply", {}).get("root", me)
            items.append(Interaction(n["uri"], n["author"]["handle"], n["record"].get("text", ""),
                                     {"parent": me, "root": root}))
        return items, newest

    def reply(self, interaction, text, key=None):
        return self._record(text, reply={"root": interaction.meta["root"],
                                         "parent": interaction.meta["parent"]})["uri"]


class Mastodon(Platform):
    name = "mastodon"
    max_length = 500
    required_env = ("MASTODON_URL", "MASTODON_ACCESS_TOKEN")

    def __init__(self):
        super().__init__()
        self.host = env("MASTODON_URL").rstrip("/")
        self.max_length = int(env("MASTODON_MAX_LENGTH", "500"))
        self.http.headers["Authorization"] = f"Bearer {env('MASTODON_ACCESS_TOKEN')}"

    def check(self):
        return self.request("GET", f"{self.host}/api/v1/accounts/verify_credentials").json()["acct"]

    def _status(self, payload, key):
        # The Idempotency-Key makes the server ignore a repeat of the same post.
        return self.request("POST", f"{self.host}/api/v1/statuses", publishes=True, json=payload,
                            headers={"Idempotency-Key": f"socialhub-{key}"}).json()

    def publish(self, text, media=None, alt_text=None, key=None):
        payload = {"status": text, "visibility": "public"}
        if media:
            data, mime = load_image(media)
            upload = self.request("POST", f"{self.host}/api/v2/media", data={"description": alt_text or ""},
                                  files={"file": ("image", data, mime)})
            media_id = upload.json()["id"]
            for _ in range(20):
                if upload.status_code not in (202, 206):
                    break
                time.sleep(1.5)
                upload = self.request("GET", f"{self.host}/api/v1/media/{media_id}")
            else:
                raise PlatformError("mastodon: image is still processing", True)
            payload["media_ids"] = [media_id]
        data = self._status(payload, key)
        return Published(data["id"], data["url"])

    def metrics(self, remote_ids):
        out = {}
        for rid in remote_ids:
            s = self.request("GET", f"{self.host}/api/v1/statuses/{rid}").json()
            out[rid] = Metrics(s["favourites_count"], s["replies_count"], s["reblogs_count"])
        return out

    def history(self, since, limit=200):
        account = self.request("GET", f"{self.host}/api/v1/accounts/verify_credentials").json()["id"]
        found, params = [], {"limit": 40, "exclude_replies": "true", "exclude_reblogs": "true"}
        while len(found) < limit:
            rows = self.request("GET", f"{self.host}/api/v1/accounts/{account}/statuses", params=params).json()
            if not rows:
                break
            for s in rows:
                sent = epoch(s["created_at"])
                if sent < since:
                    return found[:limit]
                found.append(PastPost(s["id"], plain(s["content"]), sent, Metrics(
                    s["favourites_count"], s["replies_count"], s["reblogs_count"]), s["url"]))
            params["max_id"] = rows[-1]["id"]
        return found[:limit]

    def interactions(self, cursor, post_ids):
        params = {"types[]": "mention", "limit": 40}
        if cursor:
            params["min_id"] = cursor
        rows = self.request("GET", f"{self.host}/api/v1/notifications", params=params).json()
        items = []
        for n in rows:
            s = n["status"]
            items.append(Interaction(s["id"], n["account"]["acct"], plain(s["content"]), {"visibility": s["visibility"]}))
        return items, max([cursor or "0"] + [n["id"] for n in rows], key=int)

    def reply(self, interaction, text, key=None):
        return self._status({"status": f"@{interaction.author} {text}",
                             "in_reply_to_id": interaction.remote_id,
                             "visibility": interaction.meta.get("visibility", "unlisted")}, key)["id"]
