"""Collect numbers, summarise them, and write CSV and HTML reports."""
import csv
import html
import time
from collections import defaultdict
from datetime import datetime, timedelta

from .platforms.base import PlatformError, UncertainError

DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def collect(db, adapters, days=30, now=None):
    """Snapshot current numbers for posts sent in the last `days`. Returns (count, errors)."""
    now, saved, errors = now or time.time(), 0, []
    for name, adapter in adapters.items():
        if not adapter.supports_metrics:
            continue
        ids = {r["remote_id"]: r["id"] for r in db.execute(
            "SELECT id, remote_id FROM targets WHERE platform = ? AND status = 'sent'"
            " AND remote_id <> '' AND sent_at > ?", (name, now - days * 86400))}
        if not ids:
            continue
        try:
            found = adapter.metrics(list(ids))
        except (PlatformError, UncertainError) as exc:
            errors.append(str(exc))
            continue
        for rid, m in found.items():
            if rid in ids:
                db.execute("INSERT OR REPLACE INTO metrics VALUES (?,?,?,?,?,?)",
                           (ids[rid], now, m.likes, m.comments, m.shares, m.views))
                saved += 1
    return saved, errors


def save_history(db, platform, past, now=None):
    """Store posts that already exist on the account, with their numbers. Returns how many were new."""
    now, new = now or time.time(), 0
    db.execute("BEGIN IMMEDIATE")
    try:
        for p in past:
            row = db.execute("SELECT id FROM targets WHERE platform = ? AND remote_id = ?",
                             (platform, p.remote_id)).fetchone()
            if row:
                target = row["id"]
            else:
                post = db.execute("INSERT INTO posts (text, campaign, status, scheduled_at, created_at)"
                                  " VALUES (?, 'imported', 'approved', ?, ?)",
                                  (p.text or "(no text)", p.sent_at, now)).lastrowid
                target = db.execute("INSERT INTO targets (post_id, platform, status, sent_at, remote_id, url)"
                                    " VALUES (?, ?, 'sent', ?, ?, ?)",
                                    (post, platform, p.sent_at, p.remote_id, p.url)).lastrowid
                new += 1
            m = p.metrics
            db.execute("INSERT OR REPLACE INTO metrics VALUES (?,?,?,?,?,?)",
                       (target, now, m.likes, m.comments, m.shares, m.views))
        db.execute("COMMIT")
    except BaseException:
        db.execute("ROLLBACK")
        raise
    return new


def latest(db, days=30, now=None, platforms=None):
    """Sent posts with their newest numbers, newest first. `platforms` limits which ones count."""
    rows = db.execute(
        "SELECT t.id, t.platform, t.sent_at, t.url, p.text, p.campaign, m.likes, m.comments, m.shares, m.views"
        " FROM targets t JOIN posts p ON p.id = t.post_id JOIN metrics m ON m.target_id = t.id"
        " AND m.captured_at = (SELECT MAX(captured_at) FROM metrics WHERE target_id = t.id)"
        " WHERE t.status = 'sent' AND t.sent_at > ? ORDER BY t.sent_at DESC",
        ((now or time.time()) - days * 86400,)).fetchall()
    return [dict(r, engagement=r["likes"] + r["comments"] + r["shares"]) for r in rows
            if platforms is None or r["platform"] in platforms]


def summary(db, tz, days=30, now=None, platforms=None):
    rows = latest(db, days, now, platforms)
    platforms = {}
    for name in sorted({r["platform"] for r in rows}):
        mine = [r for r in rows if r["platform"] == name]
        seen = [r for r in mine if r["views"]]
        views = sum(r["views"] for r in seen)
        platforms[name] = {
            "posts": len(mine), "likes": sum(r["likes"] for r in mine),
            "comments": sum(r["comments"] for r in mine), "shares": sum(r["shares"] for r in mine),
            "engagement": sum(r["engagement"] for r in mine),
            "average": round(sum(r["engagement"] for r in mine) / len(mine), 1),
            "rate": round(100 * sum(r["engagement"] for r in seen) / views, 2) if views else None}
    return {"days": days, "posts": len(rows), "engagement": sum(r["engagement"] for r in rows),
            "platforms": platforms, "best_times": best_times(rows, tz),
            "top": sorted(rows, key=lambda r: -r["engagement"])[:10], "rows": rows}


def best_times(rows, tz, minimum=3):
    """Average engagement per weekday and 3-hour block. Blocks with too few posts are left out."""
    slots = defaultdict(list)
    for r in rows:
        when = datetime.fromtimestamp(r["sent_at"], tz)
        slots[(r["platform"], when.weekday(), when.hour // 3 * 3)].append(r["engagement"])
    ranked = [{"platform": p, "day": DAYS[d], "hours": f"{h:02}:00 to {h + 3:02}:00", "posts": len(v),
               "average": round(sum(v) / len(v), 1)} for (p, d, h), v in slots.items() if len(v) >= minimum]
    return sorted(ranked, key=lambda s: -s["average"])[:5]


def write_csv(rows, path, tz):
    fields = ["sent", "platform", "campaign", "text", "likes", "comments", "shares", "views", "engagement", "url"]
    with open(path, "w", newline="", encoding="utf-8-sig") as handle:
        out = csv.DictWriter(handle, fields, extrasaction="ignore")
        out.writeheader()
        for r in rows:
            row = dict(r, sent=datetime.fromtimestamp(r["sent_at"], tz).strftime("%Y-%m-%d %H:%M"))
            for key in ("text", "campaign"):  # stop spreadsheets from running text as a formula
                if row[key] and row[key][0] in "=+-@\t\r":
                    row[key] = "'" + row[key]
            out.writerow(row)


STYLE = """
:root{color-scheme:light;--bg:#f6f6f4;--card:#fff;--ink:#191919;--muted:#666;--line:#e4e4e0;--mark:#257de0}
@media(prefers-color-scheme:dark){:root{color-scheme:dark;--bg:#111;--card:#191919;--ink:#efefef;
--muted:#9c9c9c;--line:#333;--mark:#338ced}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.5 system-ui,sans-serif}
main{max-width:1000px;margin:auto;padding:32px 20px}h1{font-size:28px;margin:0}h2{font-size:18px;margin:0 0 16px}
p{margin:4px 0;color:var(--muted)}section{background:var(--card);border:1px solid var(--line);border-radius:10px;
padding:20px;margin-top:16px}.tiles{display:flex;gap:40px;flex-wrap:wrap}.tiles b{display:block;font-size:30px;
line-height:1.2}.tiles span{color:var(--muted)}.scroll{overflow-x:auto}table{width:100%;border-collapse:collapse}
th,td{text-align:left;padding:8px 12px 8px 0;border-bottom:1px solid var(--line);vertical-align:top}
th{color:var(--muted);font-weight:500}.n{text-align:right;font-variant-numeric:tabular-nums}
.bar{display:grid;grid-template-columns:90px 1fr 56px;gap:12px;align-items:center;padding:5px 0}
.bar i{display:block;height:16px;background:var(--mark);border-radius:0 4px 4px 0;min-width:2px}
.cols{display:flex;gap:2px;height:180px;align-items:flex-end;border-bottom:1px solid var(--line)}
.cols div{flex:1;height:100%;display:flex;align-items:flex-end;justify-content:center;position:relative}
.cols i{display:block;width:100%;max-width:24px;background:var(--mark);border-radius:4px 4px 0 0}
.cols div:hover,.cols div:focus{background:var(--line);outline:0}
.cols em{display:none;position:absolute;top:0;left:50%;transform:translateX(-50%);background:var(--ink);
color:var(--card);font:13px/1.4 system-ui;padding:4px 8px;border-radius:5px;white-space:nowrap;z-index:1}
.cols div:hover em,.cols div:focus em{display:block}.cols div:nth-child(-n+4) em{left:0;transform:none}
.cols div:nth-last-child(-n+4) em{left:auto;right:0;transform:none}
.ends{display:flex;justify-content:space-between;color:var(--muted);font-size:14px;margin-top:6px}
"""


def write_html(db, path, tz, days=30, now=None, demo=False, platforms=None):
    data, e = summary(db, tz, days, now, platforms), html.escape
    end = datetime.fromtimestamp(now or time.time(), tz)
    label = "Demo data, not real results. " if demo else ""
    body = [f"<h1>Social media report</h1><p>{label}Last {days} days, to {end:%d %B %Y, %H:%M}</p>"]
    if not data["posts"]:
        body.append("<section><h2>No numbers yet</h2><p>Run the history command to load your existing posts.</p></section>")
    else:
        average = data["engagement"] / data["posts"]
        body.append(f"<section class=tiles><div><b>{data['posts']:,}</b><span>posts</span></div>"
                    f"<div><b>{data['engagement']:,}</b><span>likes, comments and shares</span></div>"
                    f"<div><b>{average:,.1f}</b><span>average per post</span></div></section>")

        daily = defaultdict(int)
        for r in data["rows"]:
            daily[datetime.fromtimestamp(r["sent_at"], tz).date()] += r["engagement"]
        span = [end.date() - timedelta(days=d) for d in range(days - 1, -1, -1)]
        peak = max(daily.values()) or 1
        cols = "".join(f"<div tabindex=0><em>{d:%d %b}: {daily[d]:,}</em>"
                       f"<i style='height:{100 * daily[d] / peak:.1f}%'></i></div>" for d in span)
        body.append("<section><h2>Engagement by the day a post went out</h2>"
                    f"<p>Tallest column: {peak:,}</p><div class=cols>{cols}</div>"
                    f"<div class=ends><span>{span[0]:%d %b}</span><span>{span[-1]:%d %b}</span></div></section>")

        ranked = sorted(data["platforms"].items(), key=lambda kv: -kv[1]["average"])
        top = ranked[0][1]["average"] or 1
        bars = "".join(f"<div class=bar><span>{e(n)}</span><i style='width:{100 * s['average'] / top:.1f}%'></i>"
                       f"<span class=n>{s['average']:,}</span></div>" for n, s in ranked)
        body.append(f"<section><h2>Average engagement per post</h2>{bars}</section>")

        table = "".join(f"<tr><td>{e(n)}</td>" + "".join(f"<td class=n>{s[k]:,}</td>" for k in
                        ("posts", "likes", "comments", "shares")) +
                        f"<td class=n>{str(s['rate']) + '%' if s['rate'] is not None else 'no view data'}</td></tr>"
                        for n, s in ranked)
        body.append("<section class=scroll><h2>By platform</h2><table><tr><th>Platform<th class=n>Posts<th class=n>Likes"
                    f"<th class=n>Comments<th class=n>Shares<th class=n>Engagement per view</tr>{table}</table></section>")

        if data["best_times"]:
            times = "".join(f"<tr><td>{e(t['platform'])}</td><td>{t['day']}</td><td>{t['hours']}</td>"
                            f"<td class=n>{t['average']:,}</td><td class=n>{t['posts']}</td></tr>"
                            for t in data["best_times"])
            body.append("<section class=scroll><h2>Best times so far</h2><table><tr><th>Platform<th>Day<th>Time"
                        f"<th class=n>Average engagement<th class=n>Based on posts</tr>{times}</table></section>")

        posts = "".join(f"<tr><td>{e(r['text'][:120])}</td><td>{e(r['platform'])}</td>"
                        f"<td class=n>{r['engagement']:,}</td></tr>" for r in data["top"])
        body.append("<section class=scroll><h2>Top posts</h2><table><tr><th>Post<th>Platform<th class=n>Engagement</tr>"
                    f"{posts}</table></section>")
    page = ("<!DOCTYPE html><html lang=en><meta charset=utf-8><meta name=viewport content='width=device-width'>"
            f"<title>Social media report</title><style>{STYLE}</style><main>{''.join(body)}</main></html>")
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(page)
    return data
