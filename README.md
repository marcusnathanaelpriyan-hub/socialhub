# SocialHub

Schedule posts, answer comments and measure results from one Python project.

| Platform | Post | Inbox and replies | Analytics | Notes |
|---|---|---|---|---|
| Bluesky | yes | yes | yes | Free. Easiest to start with |
| Mastodon | yes | yes | yes | Free |
| X | yes | mentions | yes, with views | Paid per request; links cost much more |
| Facebook Page | yes | comments | yes | Needs a Meta developer app |
| Instagram | images | comments | yes | Professional account; image must be a public JPEG link |
| LinkedIn | yes | no | no | Reading needs a permission LinkedIn grants on request |

## Set up

You need Python 3.10 or newer. In this folder:

```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env             # Windows: copy .env.example .env
```

Try it without any account:

```bash
python -m socialhub demo         # sample report from made-up data
python -m socialhub add "Hello world" --approve
python -m socialhub run
python -m socialhub list
```

## Use your real data

Quickest, for a public Bluesky account, with no password:

```bash
python -m socialhub public yourname.bsky.social
```

For your own accounts, put your keys in `.env`, set for example `PLATFORMS=bluesky`, and test the login:

```bash
python -m socialhub check
```

Load the posts already on your accounts with their real likes, comments and shares, then build the report:

```bash
python -m socialhub history --days 90
python -m socialhub report --days 90
```

LinkedIn does not allow this without special permission. X charges for each post read; `--max 50` limits the cost.
Take `demo` out of `PLATFORMS` and demo numbers disappear from the report.

**Once a real platform is listed in `PLATFORMS`, approved posts are published for real.**

## Every day

```bash
python -m socialhub add "New video is out" --on bluesky,x --at "2027-01-10 18:00"
python -m socialhub import examples/content_calendar.csv
python -m socialhub list
python -m socialhub approve 1 2 3

python -m socialhub sync          # collect comments and mentions
python -m socialhub inbox
python -m socialhub reply 4 "Thank you!"
python -m socialhub approve-reply 4

python -m socialhub metrics       # collect numbers
python -m socialhub report        # reports/report.html and report.csv

python -m socialhub ai "Our winter sale starts Monday"   # needs ANTHROPIC_API_KEY

python -m socialhub start         # keep running and do all of it on schedule
```

Posts only go out while `start` is running, so for daily use keep it on a computer or small server that stays on.
A post more than 12 hours late is marked as missed instead of being published at an odd time.

## When a post says "uncertain"

The connection broke while the post was being sent, so it may or may not be online. SocialHub does not retry
by itself, because that could publish it twice. Look at your account, then run one of:

```bash
python -m socialhub resolve 12 sent
python -m socialhub resolve 12 retry
```

An uncertain reply works the same way: check the account, then clear it with `ignore`.

## Connect it to Claude

In the Claude desktop app, open Settings > Developer > Edit Config and add this, with your own full paths:

```json
{
  "mcpServers": {
    "socialhub": {
      "command": "/full/path/socialhub/.venv/bin/python",
      "args": ["-m", "socialhub", "mcp"],
      "env": {"PYTHONPATH": "/full/path/socialhub"}
    }
  }
}
```

On Windows the command is `C:\\full\\path\\socialhub\\.venv\\Scripts\\python.exe`. Restart the app, then ask Claude
things like "draft next week's posts" or "which posts worked best?". Claude can only save drafts. You approve them.

## Rules it follows

- It answers only people who wrote to you first, with one rule-based answer per person per day.
- Anyone who writes "stop" gets no more automatic answers.
- It has no mass following, liking or unsolicited messages. Networks ban accounts for that.
- X asks automated accounts to say so in their profile, and to get approval before posting AI-written replies.

## Tests

```bash
python -m pytest
```
