#!/usr/bin/env python3
"""Feed for the Session Tokens widget.

Adds up the tokens in Claude Code's logs on this Mac, writes the daily
totals to usage.json beside this script, and pushes it to the GitHub
repo that this folder belongs to. Only daily totals leave the Mac, in all
and by model and kind of token: no prompts, no project names.

  python3 usage_feed.py            write usage.json and push it
  python3 usage_feed.py --install  also repeat this every hour
"""
import glob
import json
import os
import plistlib
import subprocess
import sys
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
ROOTS = [os.path.expanduser("~/.claude/projects"), os.path.expanduser("~/.config/claude/projects")]
# Only what was newly read and written. Cache writes and cache reads are left out of these totals on purpose.
KINDS = ["input_tokens", "output_tokens"]
DAYS = 182
LABEL = "com.claude-usage-feed"
# The lifetime total is an estimate: everything up to and including BASE_DAY is taken as LIFETIME_BASE
# (the older logs are gone), and what the logs show after that day is added to it.
LIFETIME_BASE = 47_000_000_000
BASE_DAY = date(2026, 12, 21)
HISTORY = "history.json"   # every day ever counted, so a day stays when Claude Code deletes its old logs
# For the price: each day's tokens by model, as [input, output, cache write 5 min, cache write 1 h, cache read].
# The widget holds the prices. Haiku 5.5 costs more in a request over 100,000 tokens, so those go under "+long".
LONG = 100_000


def number(value):
    return int(value) if isinstance(value, (int, float)) else 0


def parts(usage):
    """One request's tokens as [input, output, cache write 5 min, cache write 1 h, cache read]."""
    made, split = number(usage.get("cache_creation_input_tokens")), usage.get("cache_creation")
    hour = number(split.get("ephemeral_1h_input_tokens")) if isinstance(split, dict) else 0
    short = number(split.get("ephemeral_5m_input_tokens")) if isinstance(split, dict) else 0
    if short + hour == 0:
        short = made
    return [number(usage.get("input_tokens")), number(usage.get("output_tokens")), short, hour, number(usage.get("cache_read_input_tokens"))]


def remembered(days, detail):
    """Merge today's count of the logs with the days kept in history.json, and save the result."""
    path, kept, more = os.path.join(HERE, HISTORY), {}, {}
    try:
        with open(path, encoding="utf-8") as fh:
            old = json.load(fh)
        if old.get("kinds") == KINDS:
            kept = {date.fromisoformat(k): int(v) for k, v in old["days"].items()}
            for k, models in (old.get("detail") or {}).items():
                more[date.fromisoformat(k)] = {str(m): [int(n) for n in row][:5] for m, row in models.items() if len(row) == 5}
    except (OSError, ValueError, KeyError, AttributeError, TypeError):
        kept, more = {}, {}
    for day, n in days.items():
        kept[day] = max(kept.get(day, 0), n)
    for day, models in detail.items():
        had = more.setdefault(day, {})
        for model, row in models.items():   # logs only ever lose rows, so the larger count is the true one
            if sum(row) >= sum(had.get(model, [0])):
                had[model] = row
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({"kinds": KINDS, "days": {d.isoformat(): n for d, n in sorted(kept.items()) if n},
                   "detail": {d.isoformat(): {m: r for m, r in sorted(models.items()) if sum(r)} for d, models in sorted(more.items()) if models}}, fh, separators=(",", ":"))
    return kept, more


def collect():
    days, detail, seen = defaultdict(int), defaultdict(dict), set()
    for root in ROOTS:
        for path in glob.glob(os.path.join(root, "**", "*.jsonl"), recursive=True):
            try:
                with open(path, encoding="utf-8", errors="replace") as fh:
                    for line in fh:
                        try:
                            row = json.loads(line)
                        except ValueError:
                            continue
                        msg = row.get("message") if isinstance(row, dict) else None
                        usage = msg.get("usage") if isinstance(msg, dict) else None
                        stamp = row.get("timestamp") if isinstance(row, dict) else None
                        if not isinstance(usage, dict) or not isinstance(stamp, str):
                            continue
                        key = (msg.get("id"), row.get("requestId"))
                        if key != (None, None):
                            if key in seen:
                                continue
                            seen.add(key)
                        try:
                            when = datetime.fromisoformat(stamp.replace("Z", "+00:00")).astimezone()
                        except ValueError:
                            continue
                        days[when.date()] += sum(int(usage[k]) for k in KINDS if isinstance(usage.get(k), (int, float)))
                        counts, model = parts(usage), msg.get("model")
                        if not sum(counts):
                            continue
                        model = model[:60] if isinstance(model, str) and model else "unknown"
                        if "haiku-5-5" in model and counts[0] + counts[2] + counts[3] + counts[4] > LONG:
                            model += "+long"
                        had = detail[when.date()].setdefault(model, [0, 0, 0, 0, 0])
                        for i, n in enumerate(counts):
                            had[i] += n
            except OSError:
                continue
    return days, detail


def git(*args):
    return subprocess.run(["git", "-C", HERE, *args], capture_output=True, text=True)


def install():
    path = os.path.expanduser(f"~/Library/LaunchAgents/{LABEL}.plist")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        plistlib.dump({"Label": LABEL, "ProgramArguments": [sys.executable, os.path.abspath(__file__)],
                       "StartInterval": 3600, "RunAtLoad": True,
                       "StandardOutPath": os.path.join(HERE, "feed.log"), "StandardErrorPath": os.path.join(HERE, "feed.log")}, fh)
    target = f"gui/{os.getuid()}"
    subprocess.run(["launchctl", "bootout", target, path], capture_output=True)
    done = subprocess.run(["launchctl", "bootstrap", target, path], capture_output=True, text=True)
    print("Hourly update installed." if done.returncode == 0 else "Could not start the hourly update: " + done.stderr.strip())


def main():
    # Take over changes made on GitHub first, so that the push below is never refused.
    if git("rev-parse", "--is-inside-work-tree").returncode == 0:
        before = git("rev-parse", "HEAD").stdout
        if git("-c", "user.name=claude-usage-feed", "-c", "user.email=claude-usage-feed@users.noreply.github.com", "pull", "--rebase", "--autostash", "-q").returncode != 0:
            git("rebase", "--abort")
        # If the pull brought a newer version of this script, go on with that one right away.
        if "--pulled" not in sys.argv and git("diff", "--quiet", before.strip(), "HEAD", "--", os.path.basename(__file__)).returncode == 1:
            os.execv(sys.executable, [sys.executable, os.path.abspath(__file__), *sys.argv[1:], "--pulled"])
    (days, detail), today = remembered(*collect()), date.today()
    first = today - timedelta(days=DAYS - 1)
    measured, since = sum(days.values()), sum(n for d, n in days.items() if d > BASE_DAY)
    data = {"at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "first": first.isoformat(),
            "tokens": [days.get(first + timedelta(days=i), 0) for i in range(DAYS)],
            "all": LIFETIME_BASE + since, "base": LIFETIME_BASE, "measured": measured, "baseDay": BASE_DAY.isoformat(),
            "by": {d.isoformat(): models for d, models in sorted(detail.items()) if first <= d <= today and models}}
    with open(os.path.join(HERE, "usage.json"), "w", encoding="utf-8") as fh:
        json.dump(data, fh, separators=(",", ":"))
    print(f"usage.json written: {data['tokens'][-1]:,} tokens today, {measured:,} in the logs, {data['all']:,} as the estimated lifetime total.")
    if git("rev-parse", "--is-inside-work-tree").returncode != 0:
        print("This folder is not a git repo, so nothing was pushed.")
        return 1
    with open(os.path.join(HERE, ".gitignore"), "a+", encoding="utf-8") as fh:
        fh.seek(0)
        if "feed.log" not in fh.read():
            fh.write("feed.log\n")
    git("add", "usage.json", HISTORY, ".gitignore", os.path.basename(__file__))
    # Commit with a fixed name, so it also works on a Mac where git has no user.name and user.email yet.
    if git("diff", "--cached", "--quiet").returncode != 0:
        commit = git("-c", "user.name=claude-usage-feed", "-c", "user.email=claude-usage-feed@users.noreply.github.com", "commit", "-m", "Update usage")
        if commit.returncode != 0:
            print("Commit failed: " + (commit.stderr.strip() or commit.stdout.strip()))
            return 1
    push = git("push")
    print("Pushed to GitHub." if push.returncode == 0 else "Push failed: " + push.stderr.strip())
    if "--install" in sys.argv:
        install()
    return push.returncode


if __name__ == "__main__":
    sys.exit(main())
