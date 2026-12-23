"""X, Facebook Pages, Instagram professional accounts and LinkedIn, through their official APIs."""
import re
import time
import unicodedata
from datetime import datetime, timezone
from urllib.parse import quote

from requests_oauthlib import OAuth1

from ..config import env
from .base import Interaction, Metrics, PastPost, Platform, PlatformError, Published, epoch, load_image
from .open_networks import URL_RE


class X(Platform):
    """Paid API: every post, reply and read is billed by X."""
    name = "x"
    max_length = 280
    required_env = ("X_API_KEY", "X_API_SECRET", "X_ACCESS_TOKEN", "X_ACCESS_SECRET")
    api = "https://api.x.com/2"

    def __init__(self):
        super().__init__()
        self.http.auth = OAuth1(*(env(k) for k in self.required_env))
        self._me = None

    def length(self, text):
        """X counts every link as 23, and emoji or CJK characters as 2."""
        links = len(URL_RE.findall(text))
        rest = unicodedata.normalize("NFC", URL_RE.sub("", text))
        return links * 23 + sum(1 if ord(c) < 0x1100 or 0x2000 <= ord(c) <= 0x201F else 2 for c in rest)

    @property
    def me(self):
        if not self._me:
            self._me = self.request("GET", f"{self.api}/users/me").json()["data"]
        return self._me

    def check(self):
        return "@" + self.me["username"]

    def _post(self, payload):
        return self.request("POST", f"{self.api}/tweets", publishes=True, json=payload).json()["data"]["id"]

    def publish(self, text, media=None, alt_text=None, key=None):
        payload = {"text": text}
        if media:
            data, mime = load_image(media)
            up = self.request("POST", f"{self.api}/media/upload", files={"media": ("image", data, mime)},
                              data={"media_category": "tweet_image", "media_type": mime}).json()
            payload["media"] = {"media_ids": [up["data"]["id"]]}
        post_id = self._post(payload)
        return Published(post_id, f"https://x.com/i/web/status/{post_id}")

    @staticmethod
    def _numbers(p):
        m = p["public_metrics"]
        return Metrics(m["like_count"], m["reply_count"], m["retweet_count"] + m["quote_count"],
                       m.get("impression_count"))

    def history(self, since, limit=200):
        """X bills every post read, so `limit` also caps the cost."""
        found = []
        params = {"start_time": datetime.fromtimestamp(since, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                  "exclude": "replies,retweets", "tweet.fields": "created_at,public_metrics"}
        while len(found) < limit:
            params["max_results"] = max(5, min(100, limit - len(found)))
            page = self.request("GET", f"{self.api}/users/{self.me['id']}/tweets", params=params).json()
            found += [PastPost(p["id"], p["text"], epoch(p["created_at"]), self._numbers(p),
                               f"https://x.com/i/web/status/{p['id']}") for p in page.get("data", [])]
            if not page.get("meta", {}).get("next_token"):
                break
            params["pagination_token"] = page["meta"]["next_token"]
        return found[:limit]

    def metrics(self, remote_ids):
        out = {}
        for i in range(0, len(remote_ids), 100):
            data = self.request("GET", f"{self.api}/tweets", params={
                "ids": ",".join(remote_ids[i:i + 100]), "tweet.fields": "public_metrics"}).json()
            for p in data.get("data", []):
                out[p["id"]] = self._numbers(p)
        return out

    def interactions(self, cursor, post_ids):
        params = {"max_results": 50, "expansions": "author_id"}
        if cursor:
            params["since_id"] = cursor
        data = self.request("GET", f"{self.api}/users/{self.me['id']}/mentions", params=params).json()
        names = {u["id"]: u["username"] for u in data.get("includes", {}).get("users", [])}
        items = [Interaction(p["id"], names.get(p["author_id"], p["author_id"]), p["text"])
                 for p in data.get("data", []) if p["author_id"] != self.me["id"]]
        return items, data.get("meta", {}).get("newest_id") or cursor

    def reply(self, interaction, text, key=None):
        return self._post({"text": text, "reply": {"in_reply_to_tweet_id": interaction.remote_id}})


class Meta(Platform):
    """Shared by Facebook and Instagram. The token goes in a header, never in the URL."""

    def __init__(self):
        super().__init__()
        self.api = f"https://graph.facebook.com/{env('META_API_VERSION', 'v26.0')}"
        self.http.headers["Authorization"] = f"Bearer {env('META_PAGE_TOKEN')}"

    def get(self, path, **params):
        return self.request("GET", f"{self.api}/{path}", params=params).json()

    def post(self, path, publishes=False, files=None, **data):
        return self.request("POST", f"{self.api}/{path}", publishes=publishes, data=data, files=files).json()


    def _history(self, path, fields, text_key, time_key, link_key, since, limit):
        found, params = [], {"fields": fields, "limit": 50}
        while len(found) < limit:
            page = self.get(path, **params)
            for p in page.get("data", []):
                sent = epoch(p[time_key])
                if sent < since:
                    return found[:limit]
                found.append(PastPost(p["id"], p.get(text_key, ""), sent, self._numbers(p), p.get(link_key)))
            paging = page.get("paging", {})
            if not paging.get("next"):
                break
            params["after"] = paging["cursors"]["after"]
        return found[:limit]


class Facebook(Meta):
    name = "facebook"
    max_length = 5000
    counts = "reactions.limit(0).summary(total_count),comments.limit(0).summary(total_count),shares"
    required_env = ("META_PAGE_TOKEN", "FACEBOOK_PAGE_ID")

    def __init__(self):
        super().__init__()
        self.page = env("FACEBOOK_PAGE_ID")

    def check(self):
        return self.get(self.page, fields="name")["name"]

    def publish(self, text, media=None, alt_text=None, key=None):
        if media:
            data, mime = load_image(media)
            res = self.post(f"{self.page}/photos", True, {"source": ("image", data, mime)},
                            message=text, alt_text_custom=alt_text or "")
            post_id = res.get("post_id") or res["id"]
        else:
            post_id = self.post(f"{self.page}/feed", True, message=text)["id"]
        return Published(post_id, f"https://www.facebook.com/{post_id}")

    def metrics(self, remote_ids):
        out = {}
        for rid in remote_ids:
            out[rid] = self._numbers(self.get(rid, fields=self.counts))
        return out

    @staticmethod
    def _numbers(p):
        return Metrics(p.get("reactions", {}).get("summary", {}).get("total_count", 0),
                       p.get("comments", {}).get("summary", {}).get("total_count", 0),
                       p.get("shares", {}).get("count", 0))

    def history(self, since, limit=200):
        return self._history(f"{self.page}/posts", "id,message,created_time,permalink_url," + self.counts,
                             "message", "created_time", "permalink_url", since, limit)

    def interactions(self, cursor, post_ids):
        items = []
        for pid in post_ids:
            for c in self.get(f"{pid}/comments", fields="id,message,from", limit=100,
                              order="reverse_chronological").get("data", []):
                author = c.get("from", {})
                if author.get("id") != self.page and c.get("message"):
                    items.append(Interaction(c["id"], author.get("name", "Facebook user"), c["message"]))
        return items, "started"

    def reply(self, interaction, text, key=None):
        return self.post(f"{interaction.remote_id}/comments", True, message=text)["id"]


class Instagram(Meta):
    """Images only. Instagram fetches the image itself, so it needs a public https JPEG URL."""
    name = "instagram"
    max_length = 2200
    needs_media = True
    required_env = ("META_PAGE_TOKEN", "INSTAGRAM_ACCOUNT_ID")

    def __init__(self):
        super().__init__()
        self.account = env("INSTAGRAM_ACCOUNT_ID")
        self._username = None

    def validate(self, text, media=None):
        super().validate(text, media)
        if not media.startswith("https://"):
            raise ValueError("instagram: the image must be a public https:// link, not a file on your computer")

    def check(self):
        self._username = self._username or self.get(self.account, fields="username")["username"]
        return "@" + self._username

    def publish(self, text, media=None, alt_text=None, key=None):
        data = {"image_url": media, "caption": text}
        if alt_text:
            data["alt_text"] = alt_text
        container = self.post(f"{self.account}/media", **data)["id"]
        for _ in range(20):
            status = self.get(container, fields="status_code")["status_code"]
            if status == "FINISHED":
                break
            if status in ("ERROR", "EXPIRED"):
                raise PlatformError(f"instagram: image was rejected ({status})")
            time.sleep(3)
        else:
            raise PlatformError("instagram: image is still processing", True)
        media_id = self.post(f"{self.account}/media_publish", True, creation_id=container)["id"]
        try:
            url = self.get(media_id, fields="permalink").get("permalink")
        except PlatformError:
            url = None  # the post is live; a missing link must not mark it as failed
        return Published(media_id, url)

    def metrics(self, remote_ids):
        out = {}
        for rid in remote_ids:
            out[rid] = self._numbers(self.get(rid, fields="like_count,comments_count"))
        return out

    @staticmethod
    def _numbers(p):
        return Metrics(p.get("like_count", 0), p.get("comments_count", 0))

    def history(self, since, limit=200):
        return self._history(f"{self.account}/media", "id,caption,timestamp,permalink,like_count,comments_count",
                             "caption", "timestamp", "permalink", since, limit)

    def interactions(self, cursor, post_ids):
        self.check()
        items = []
        for pid in post_ids:
            for c in self.get(f"{pid}/comments", fields="id,text,username", limit=50).get("data", []):
                if c.get("username") != self._username:
                    items.append(Interaction(c["id"], c.get("username", "instagram user"), c.get("text", "")))
        return items, "started"

    def reply(self, interaction, text, key=None):
        return self.post(f"{interaction.remote_id}/replies", True, message=text)["id"]


class LinkedIn(Platform):
    """Posting only. Reading comments and numbers needs a permission LinkedIn grants on request."""
    name = "linkedin"
    max_length = 3000
    required_env = ("LINKEDIN_ACCESS_TOKEN", "LINKEDIN_AUTHOR_URN")
    supports_interactions = False
    supports_metrics = False
    api = "https://api.linkedin.com"

    def __init__(self):
        super().__init__()
        self.author = env("LINKEDIN_AUTHOR_URN")
        self.http.headers.update({
            "Authorization": f"Bearer {env('LINKEDIN_ACCESS_TOKEN')}",
            "Linkedin-Version": env("LINKEDIN_VERSION", "202609"),
            "X-Restli-Protocol-Version": "2.0.0"})

    def check(self):
        if self.author.startswith("urn:li:person:"):
            me = self.request("GET", f"{self.api}/v2/userinfo").json()
            if self.author != f"urn:li:person:{me['sub']}":
                raise PlatformError(f"linkedin: LINKEDIN_AUTHOR_URN should be urn:li:person:{me['sub']}")
            return me.get("name", self.author)
        return self.author + " (company page, not verified until the first post)"

    @staticmethod
    def escape(text):
        """LinkedIn's text format cuts the post off at unescaped brackets and similar characters."""
        text = re.sub(r"([\\|{}@\[\]()<>*_~])", r"\\\1", text)
        return re.sub(r"#(?!\w)", r"\\#", text)

    def publish(self, text, media=None, alt_text=None, key=None):
        payload = {"author": self.author, "commentary": self.escape(text), "visibility": "PUBLIC",
                   "distribution": {"feedDistribution": "MAIN_FEED", "targetEntities": [],
                                    "thirdPartyDistributionChannels": []},
                   "lifecycleState": "PUBLISHED", "isReshareDisabledByAuthor": False}
        if media:
            data, mime = load_image(media)
            slot = self.request("POST", f"{self.api}/rest/images?action=initializeUpload", json={
                "initializeUploadRequest": {"owner": self.author}}).json()["value"]
            self.request("PUT", slot["uploadUrl"], data=data, headers={"Content-Type": mime})
            payload["content"] = {"media": {"id": slot["image"], "altText": alt_text or ""}}
        res = self.request("POST", f"{self.api}/rest/posts", publishes=True, json=payload)
        urn = res.headers.get("x-restli-id", "")
        return Published(urn, f"https://www.linkedin.com/feed/update/{quote(urn, safe=':')}" if urn else None)
