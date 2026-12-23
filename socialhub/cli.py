"""Command line: python -m socialhub <command>"""
import argparse
import random
import sys
import time
from datetime import datetime

from . import ai, analytics, interactions, posts
from .config import ROOT, Settings
from .db import connect
from .platforms import build
from .platforms.base import PlatformError, UncertainError
from .platforms.open_networks import PublicBluesky


def stamp(value, tz):
    return datetime.fromtimestamp(value, tz).strftime("%Y-%m-%d %H:%M")


def show(results):
    for item, platform, status, detail in results:
        print(f"  #{item} {platform}: {status}" + (f" ({detail})" if detail else ""))


def parser():
    p = argparse.ArgumentParser(prog="socialhub", description="Post, reply and measure across social networks.")
    s = p.add_subparsers(dest="command", required=True)

    s.add_parser("check", help="test the login for every platform, without posting")
    c = s.add_parser("add", help="write a post (saved as a draft)")
    c.add_argument("text")
    c.add_argument("--on", default="", help="platforms, separated by commas (default: all switched on)")
    c.add_argument("--at", default="now", help="'YYYY-MM-DD HH:MM' or now")
    c.add_argument("--image", help="file path or https link")
    c.add_argument("--alt", help="image description")
    c.add_argument("--campaign")
    c.add_argument("--approve", action="store_true", help="skip the draft step")
    s.add_parser("import", help="load many posts from a CSV file, as drafts").add_argument("file")
    s.add_parser("list", help="show posts").add_argument("--status", default="")
    for name, text in (("approve", "allow drafts to be published"), ("cancel", "stop posts")):
        s.add_parser(name, help=text).add_argument("ids", nargs="+", type=int)
    c = s.add_parser("resolve", help="settle an uncertain or failed post after checking the account")
    c.add_argument("target", type=int, help="the target number shown by 'list'")
    c.add_argument("outcome", choices=["sent", "retry"])

    s.add_parser("sync", help="collect mentions and comments")
    s.add_parser("inbox", help="show mentions and comments").add_argument("--all", action="store_true")
    c = s.add_parser("reply", help="write a reply (saved as a draft)")
    c.add_argument("id", type=int)
    c.add_argument("text", nargs="?")
    c.add_argument("--ai", action="store_true", help="let Claude suggest the text")
    for name, text in (("approve-reply", "allow replies to be sent"), ("ignore", "clear inbox items")):
        s.add_parser(name, help=text).add_argument("ids", nargs="+", type=int)

    s.add_parser("metrics", help="collect likes, comments, shares and views")
    c = s.add_parser("history", help="load the posts already on your accounts, with their real numbers")
    c.add_argument("--days", type=int, default=90)
    c.add_argument("--max", type=int, default=200, help="most posts per platform (X charges for each one)")
    c = s.add_parser("public", help="real report for a public Bluesky account, no password needed")
    c.add_argument("handle", help="for example yourname.bsky.social")
    c.add_argument("--days", type=int, default=90)
    c = s.add_parser("report", help="write the HTML report and CSV")
    c.add_argument("--days", type=int, default=30)
    s.add_parser("ai", help="let Claude write one draft per platform").add_argument("topic")
    s.add_parser("run", help="publish what is due now, then stop")
    s.add_parser("start", help="keep running: publish, collect, measure")
    s.add_parser("demo", help="build a sample report from made-up data")
    s.add_parser("mcp", help="run as a connector for the Claude desktop app")
    return p


def run_once(db, adapters, settings):
    show(posts.publish_due(db, adapters, settings))
    show(interactions.send_replies(db, adapters))


def start(db, adapters, settings):
    print("Running. Press Ctrl+C to stop.")
    next_sync = next_metrics = 0
    while True:
        now = time.time()
        try:
            if now >= next_sync:
                next_sync = now + 15 * 60
                stored, errors = interactions.sync(db, adapters, settings)
                print(f"{stamp(now, settings.tz)} inbox: {stored} new", *errors, sep="\n  ")
            if now >= next_metrics:
                next_metrics = now + 6 * 3600
                saved, errors = analytics.collect(db, adapters)
                print(f"{stamp(now, settings.tz)} metrics: {saved} posts", *errors, sep="\n  ")
            run_once(db, adapters, settings)
        except Exception as exc:  # one bad round must not stop the scheduler
            print(f"{stamp(now, settings.tz)} problem: {type(exc).__name__}: {exc}", file=sys.stderr)
        time.sleep(20)


def demo(settings):
    """Made-up numbers in a separate in-memory database. Your real data is not touched."""
    db, rng, now = connect(":memory:"), random.Random(7), time.time()
    topics = ["New tutorial is live", "Behind the scenes this week", "Three tips for beginners",
              "Question of the day", "What we learned this month"]
    base = {"bluesky": 18, "mastodon": 12, "instagram": 42, "x": 25}
    for n in range(60):
        name, sent = rng.choice(list(base)), now - rng.random() * 29 * 86400
        pid = db.execute("INSERT INTO posts (text, status, scheduled_at, created_at) VALUES (?,'approved',?,?)",
                         (rng.choice(topics), sent, sent)).lastrowid
        tid = db.execute("INSERT INTO targets (post_id, platform, status, sent_at, remote_id)"
                         " VALUES (?,?,'sent',?,?)", (pid, name, sent, f"demo-{n}")).lastrowid
        likes = int(rng.gammavariate(3, base[name] / 3))
        views = likes * rng.randint(15, 40) + 50 if name == "x" else None
        db.execute("INSERT INTO metrics VALUES (?,?,?,?,?,?)",
                   (tid, now, likes, likes // 6, 0 if name == "instagram" else likes // 5, views))
    out = ROOT / "reports"
    out.mkdir(exist_ok=True)
    analytics.write_html(db, out / "demo-report.html", settings.tz, demo=True)
    print(f"Open {out / 'demo-report.html'}")


def public(settings, handle, days):
    """Real numbers in a temporary database, separate from your own."""
    past = PublicBluesky().read(handle, time.time() - days * 86400)
    db = connect(":memory:")
    analytics.save_history(db, "bluesky", past)
    out = ROOT / "reports"
    out.mkdir(exist_ok=True)
    analytics.write_html(db, out / "public-report.html", settings.tz, days)
    print(f"{len(past)} real posts from the last {days} days. Open {out / 'public-report.html'}")


def execute(args):
    if args.command == "mcp":
        from .mcp_server import main as serve
        return serve()
    settings = Settings.load()
    if args.command == "demo":
        return demo(settings)
    if args.command == "public":
        return public(settings, args.handle, args.days)
    adapters, db, tz = build(settings.platforms), connect(settings.db_path), settings.tz
    cmd = args.command

    if cmd == "check":
        failed = False
        for name, adapter in adapters.items():
            try:
                print(f"  {name}: OK, {adapter.check()}")
            except (PlatformError, UncertainError) as exc:
                failed = True
                print(f"  {exc}")
        return 1 if failed else 0
    if cmd == "add":
        names = [n.strip().lower() for n in args.on.split(",") if n.strip()]
        pid = posts.create(db, adapters, args.text, names, posts.parse_time(args.at, tz), args.image, args.alt,
                           args.campaign, args.approve)
        print(f"Post {pid} is approved." if args.approve else
              f"Draft {pid} saved. Approve it with: python -m socialhub approve {pid}")
    elif cmd == "import":
        created, errors = posts.import_csv(db, adapters, args.file, tz)
        print(f"{len(created)} drafts created", *errors, sep="\n  ")
        return 1 if errors else 0
    elif cmd == "list":
        for p in db.execute("SELECT * FROM posts WHERE ? IN ('', status) ORDER BY scheduled_at", (args.status,)):
            print(f"#{p['id']} {stamp(p['scheduled_at'], tz)} [{p['status']}] {p['text'][:70]}")
            for t in db.execute("SELECT * FROM targets WHERE post_id = ?", (p["id"],)):
                print(f"    target {t['id']} {t['platform']}: {t['status']} {t['error'] or t['url'] or ''}".rstrip())
    elif cmd in ("approve", "cancel", "approve-reply", "ignore"):
        status = {"approve": "approved", "cancel": "cancelled", "approve-reply": "approved", "ignore": "ignored"}[cmd]
        change = posts.set_status if cmd in ("approve", "cancel") else interactions.set_status
        ok = [change(db, i, status) for i in args.ids]
        for i, done in zip(args.ids, ok):
            print(f"#{i}: {status if done else 'not changed (not found, or already past that step)'}")
        return 0 if all(ok) else 1
    elif cmd == "resolve":
        if not posts.resolve(db, args.target, args.outcome):
            raise ValueError(f"Target {args.target} is not uncertain or failed")
        print("Updated")
    elif cmd == "sync":
        stored, errors = interactions.sync(db, adapters, settings)
        print(f"{stored} new", *errors, sep="\n  ")
    elif cmd == "inbox":
        where = "" if args.all else " WHERE status NOT IN ('replied', 'ignored')"
        for r in db.execute(f"SELECT * FROM interactions{where} ORDER BY id"):
            print(f"#{r['id']} {r['platform']} {r['author']} [{r['status']}]: {r['text'][:100]}")
            if r["reply_text"]:
                print(f"    reply: {r['reply_text']}")
            if r["error"]:
                print(f"    {r['error']}")
    elif cmd == "reply":
        text = args.text
        if args.ai:
            row = db.execute("SELECT * FROM interactions WHERE id = ?", (args.id,)).fetchone()
            if not row:
                raise ValueError(f"No interaction {args.id}")
            text = ai.suggest_reply(row)
        if not text:
            raise ValueError("Write the reply text, or use --ai")
        interactions.draft_reply(db, adapters, args.id, text, "ai" if args.ai else "human")
        print(f"Draft reply: {text}\nApprove it with: python -m socialhub approve-reply {args.id}")
    elif cmd == "metrics":
        saved, errors = analytics.collect(db, adapters)
        print(f"{saved} posts measured", *errors, sep="\n  ")
    elif cmd == "history":
        failed = False
        for name, adapter in adapters.items():
            try:
                past = adapter.history(time.time() - args.days * 86400, args.max)
                print(f"  {name}: {len(past)} posts read, {analytics.save_history(db, name, past)} new")
            except (PlatformError, UncertainError) as exc:
                failed = True
                print(f"  {exc}")
        print(f"Now run: python -m socialhub report --days {args.days}")
        return 1 if failed else 0
    elif cmd == "report":
        out = ROOT / "reports"
        out.mkdir(exist_ok=True)
        data = analytics.write_html(db, out / "report.html", tz, args.days, demo="demo" in settings.platforms,
                                    platforms=settings.platforms)
        analytics.write_csv(data["rows"], out / "report.csv", tz)
        print(f"Open {out / 'report.html'}")
    elif cmd == "ai":
        for name, text in ai.captions(args.topic, adapters).items():
            try:
                # Far-off date: a draft without a chosen time must not go out the moment it is approved.
                pid = posts.create(db, adapters, text, [name], time.time() + 86400)
                print(f"Draft {pid} for {name}, planned for this time tomorrow:\n{text}\n")
            except ValueError as exc:
                print(f"{name}: {exc}\nText was:\n{text}\n")
    elif cmd == "run":
        run_once(db, adapters, settings)
    elif cmd == "start":
        start(db, adapters, settings)
    return 0


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")  # emoji on old Windows terminals
    try:
        sys.exit(execute(parser().parse_args()) or 0)
    except (ValueError, OSError, PlatformError, UncertainError) as exc:
        sys.exit(f"Error: {exc}")
    except KeyboardInterrupt:
        print("\nStopped")
