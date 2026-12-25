#!/usr/bin/env python3
"""Claude Code Stop hook (user settings): keep the daily digest fresh and catch work that never reached the journal.

1. Regenerates today's `daily/YYYY-MM-DD.md` (at most every 10 min). It is a hook and not a background job because
   macOS blocks background jobs from ~/Desktop, while a hook runs inside Claude Code, which has access.
2. If Claude committed in the last 3 h in any repo of the studio after ACTIVITY.csv last changed, it blocks the
   stop once with a reminder to log milestones/decisions/ideas. Each commit triggers the reminder only once
   (state in ~/.claude/hooks-state/), and `stop_hook_active` is respected, so it can never loop.
Never fails the turn: any error exits 0 silently.
"""
from __future__ import annotations

import datetime as dt
import json
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import daily_digest as dd  # noqa: E402

STATE = Path.home() / ".claude" / "hooks-state" / "log-reminder.json"
WINDOW = 3 * 3600   # look back this far for Claude commits
GRACE = 300         # commits made right after ACTIVITY changed (core_sync's own commit) count as logged
REFRESH = 600       # digest refresh throttle, seconds


def refresh_digest() -> None:
    page = dd.OUT / f"{dt.date.today()}.md"
    if page.exists() and time.time() - page.stat().st_mtime < REFRESH:
        return
    subprocess.run([sys.executable, str(HERE / "daily_digest.py")], capture_output=True, timeout=60)


def unlogged_claude_commits() -> list[tuple[str, str, str]]:
    journal = (dd.KERNEL / "ACTIVITY.csv").stat().st_mtime
    since = dt.datetime.fromtimestamp(max(time.time() - WINDOW, journal + GRACE)).isoformat(timespec="seconds")
    sep, end = "\x1f", "\x1e"
    found = []
    for repo in dd.repos():
        r = subprocess.run(["git", "-C", str(repo), "log", "--all", f"--since={since}",
                            f"--format=%h{sep}%s{sep}%b{end}"], capture_output=True, text=True, timeout=20)
        for rec in r.stdout.split(end):
            parts = rec.strip("\n").split(sep)
            if len(parts) == 3 and "co-authored-by: claude" in parts[2].lower():
                found.append((repo.name, parts[0], parts[1]))
    return found


def main() -> int:
    try:
        data = json.load(sys.stdin)
    except Exception:
        data = {}
    try:
        refresh_digest()
    except Exception:
        pass
    if data.get("stop_hook_active"):
        return 0
    try:
        pending = unlogged_claude_commits()
        state = json.loads(STATE.read_text()) if STATE.exists() else {}
        seen = list(state.get("seen", []))
        new = [c for c in pending if c[1] not in seen]
        if not new:
            return 0
        STATE.parent.mkdir(parents=True, exist_ok=True)
        STATE.write_text(json.dumps({"seen": (seen + [c[1] for c in new])[-500:]}))
    except Exception:
        return 0
    lines = "\n".join(f"- {repo} {h} {subj}" for repo, h, subj in new[:8])
    reason = (
        "Journal: Claude made these commits in the last 3 h and ACTIVITY.csv has not changed since:\n"
        f"{lines}\n"
        "If one of them is a milestone, a decision, a plan or an idea, write it down now: a milestone through "
        "scripts/core_sync.py, an idea as a line `idea · Human · date: …` in the project's roadmap. If it is small and "
        "the daily digest covers it, just finish and say so in one line. This reminder comes once."
    )
    print(json.dumps({"decision": "block", "reason": reason}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
