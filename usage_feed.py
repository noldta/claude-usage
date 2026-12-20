#!/usr/bin/env python3
"""Feed for the Session Tokens widget.

Adds up the tokens in Claude Code's logs on this Mac, writes the daily
totals to usage.json beside this script, and pushes it to the GitHub
repo that this folder belongs to. Only daily totals leave the Mac:
no prompts, no project names.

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
# Only what was newly read and written. Cache writes and cache reads are left out on purpose.
KINDS = ["input_tokens", "output_tokens"]
DAYS = 182
LABEL = "com.claude-usage-feed"
# The lifetime total is an estimate: everything up to and including BASE_DAY is taken as LIFETIME_BASE
# (the older logs are gone), and what the logs show after that day is added to it.
LIFETIME_BASE = 47_000_000_000
BASE_DAY = date(2026, 12, 21)
HISTORY = "history.json"   # every day ever counted, so a day stays when Claude Code deletes its old logs


def remembered(days):
    """Merge today's count of the logs with the days kept in history.json, and save the result."""
    path, kept = os.path.join(HERE, HISTORY), {}
    try:
        with open(path, encoding="utf-8") as fh:
            old = json.load(fh)
        if old.get("kinds") == KINDS:
            kept = {date.fromisoformat(k): int(v) for k, v in old["days"].items()}
    except (OSError, ValueError, KeyError, AttributeError, TypeError):
        kept = {}
    for day, n in days.items():
        kept[day] = max(kept.get(day, 0), n)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({"kinds": KINDS, "days": {d.isoformat(): n for d, n in sorted(kept.items()) if n}}, fh, separators=(",", ":"))
    return kept


def collect():
    days, seen = defaultdict(int), set()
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
            except OSError:
                continue
    return days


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
        if git("-c", "user.name=claude-usage-feed", "-c", "user.email=claude-usage-feed@users.noreply.github.com", "pull", "--rebase", "--autostash", "-q").returncode != 0:
            git("rebase", "--abort")
    days, today = remembered(collect()), date.today()
    first = today - timedelta(days=DAYS - 1)
    measured, since = sum(days.values()), sum(n for d, n in days.items() if d > BASE_DAY)
    data = {"at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "first": first.isoformat(),
            "tokens": [days.get(first + timedelta(days=i), 0) for i in range(DAYS)],
            "all": LIFETIME_BASE + since, "base": LIFETIME_BASE, "measured": measured}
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
