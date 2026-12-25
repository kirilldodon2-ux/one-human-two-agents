#!/usr/bin/env python3
"""Daily digest: every commit of every repo in the studio plus the day's journal rows, in one Markdown page.

The human asked for it on 11.12.2026: "write down everything, even small commits, ideas, plans". Commits record
themselves here, so nothing small is lost even when an agent forgets the journal. ACTIVITY.csv stays the only source of
milestones; this page is a derived, disposable view (daily/YYYY-MM-DD.md). Read-only on every repo; standard library only.

The studio is the folder that holds all your projects. By default it is the parent of this folder, or set STUDIO_ROOT.

  python3 scripts/daily_digest.py               # today
  python3 scripts/daily_digest.py 2026-12-10    # a given day
  python3 scripts/daily_digest.py --check       # exit 1 when a repo has commits but the journal has no row that day
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import os
import subprocess
from pathlib import Path

KERNEL = Path(__file__).resolve().parent.parent                     # the folder with the journal
ROOT = Path(os.environ.get("STUDIO_ROOT", KERNEL.parent)).resolve()  # the folder with every project
OUT = KERNEL / "daily"
BACKFILL_DAYS = 14  # each default run also fills gaps up to two weeks back, so a day without any agent still gets its page
SKIP = {"node_modules", ".release", ".git", "vendor", ".venv", "dist", "build"}


def repos() -> list[Path]:
    found = []
    def walk(d: Path, depth: int) -> None:
        if depth > 5:
            return
        try:
            entries = list(d.iterdir())
        except OSError:
            return
        if (d / ".git").is_dir():
            found.append(d)
        for e in entries:
            if e.is_dir() and e.name not in SKIP and not e.name.startswith("."):
                walk(e, depth + 1)
    walk(ROOT, 0)
    return sorted(set(found))


def who(repo: Path, h: str, author: str, subject: str, body: str) -> str:
    """Who made a commit. All agents commit as the human's git account, so look past the author field:
    1) a Co-Authored-By trailer; 2) "Codex" in the message; 3) core_sync commits: the actor of the ACTIVITY rows
    the commit adds; 4) else the git author."""
    trailers = " ".join(l for l in body.lower().splitlines() if l.startswith("co-authored-by:"))
    if "claude" in trailers:
        return "Claude/Codex" if "codex" in trailers else "Claude"
    if "codex" in trailers or "codex" in body.lower() or "codex" in author.lower():
        return "Codex"
    if subject.startswith("Project sync "):
        diff = subprocess.run(["git", "-C", str(repo), "show", "--format=", "--unified=0", h, "--", "ACTIVITY.csv"],
                              capture_output=True, text=True).stdout
        added = [l[1:] for l in diff.splitlines() if l.startswith("+A")]
        actors = sorted({row[3] for row in csv.reader(added) if len(row) > 3})
        if actors:
            return "/".join(actors)
    return author


def commits(repo: Path, day: dt.date) -> list[dict]:
    since, until = f"{day} 00:00", f"{day + dt.timedelta(days=1)} 00:00"
    sep, end = "\x1f", "\x1e"
    r = subprocess.run(["git", "-C", str(repo), "log", "--all", f"--since={since}", f"--until={until}",
                        f"--format=%h{sep}%an{sep}%ad{sep}%s{sep}%b{end}", "--date=format:%H:%M"],
                       capture_output=True, text=True)
    out = []
    for rec in r.stdout.split(end):
        parts = rec.strip("\n").split(sep)
        if len(parts) < 5:
            continue
        h, author, time, subject, body = parts
        out.append({"hash": h, "time": time, "who": who(repo, h, author, subject, body), "subject": subject})
    return sorted(out, key=lambda c: c["time"])


def activity(day: dt.date) -> list[dict]:
    path = KERNEL / "ACTIVITY.csv"
    with path.open(newline="", encoding="utf-8") as f:
        return [r for r in csv.DictReader(f) if r.get("occurred_at", "").startswith(str(day))]


def build(day: dt.date) -> tuple[str, str, bool]:
    per_repo = {repo: commits(repo, day) for repo in repos()}
    per_repo = {k: v for k, v in per_repo.items() if v}
    rows = activity(day)
    total = sum(len(v) for v in per_repo.values())

    lines = [f"# {day}: what got done", "",
             f"{total} commits in {len(per_repo)} repositories · {len(rows)} journal rows (ACTIVITY.csv).", ""]
    lines += ["## Journal: milestones, ideas, decisions", ""]
    lines += [f"- **{r['activity_id']}** {r['actor']} · {r['event_type']}: {r['summary']}" for r in rows] or ["- (empty)"]
    lines += [""]
    for repo, cs in per_repo.items():
        lines += [f"## {repo.relative_to(ROOT)}", ""]
        lines += [f"- {c['time']} `{c['hash']}` {c['who']}: {c['subject']}" for c in cs]
        lines += [""]
    gap = bool(per_repo) and not rows
    if gap:
        lines += ["> There are commits today and not one journal row. Milestones, decisions and ideas go in through core_sync.py.", ""]
    text = "\n".join(lines)
    note = f"{total} commits, {len(per_repo)} repos, {len(rows)} journal rows"
    return text, note, gap


def backfill(today: dt.date, days: int = BACKFILL_DAYS) -> None:
    """Write past days whose page is missing or was written before that day ended. Days without commits are skipped."""
    for back in range(1, days + 1):
        day = today - dt.timedelta(days=back)
        page = OUT / f"{day}.md"
        day_end = dt.datetime.combine(day + dt.timedelta(days=1), dt.time()).timestamp()
        if page.exists() and page.stat().st_mtime >= day_end:
            continue
        text, note, _ = build(day)
        if note.startswith("0 commits"):
            continue
        OUT.mkdir(parents=True, exist_ok=True)
        page.write_text(text, encoding="utf-8")
        print(f"{page}: {note} (backfill)")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("day", nargs="?", help="YYYY-MM-DD (default: today)")
    ap.add_argument("--check", action="store_true", help="exit 1 if commits exist but ACTIVITY has no row that day")
    ap.add_argument("--stdout", action="store_true", help="print instead of writing the file")
    a = ap.parse_args()
    day = dt.date.fromisoformat(a.day) if a.day else dt.date.today()

    text, note, gap = build(day)
    if a.stdout:
        print(text)
    else:
        OUT.mkdir(parents=True, exist_ok=True)
        (OUT / f"{day}.md").write_text(text, encoding="utf-8")
        print(f"{OUT / f'{day}.md'}: {note}")
        if not a.day:
            backfill(day)
    return 1 if (a.check and gap) else 0


if __name__ == "__main__":
    raise SystemExit(main())
