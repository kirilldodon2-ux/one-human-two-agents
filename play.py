#!/usr/bin/env python3
"""Watch the system work on an invented studio. Nothing outside a temporary folder is touched.

  python3 play.py                 # play it and throw it away
  python3 play.py --keep studio   # play it and keep the folder to look around in
"""
import argparse
import csv
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(HERE / "scripts"))
import core_sync as core  # noqa: E402

PROJECTS = (("KITE", "Paper Kite", "a tea shop that sells three teas"), ("MOTH", "Moth Hotel", "a film about a lamp"),
            ("SOUP", "Soup Radio", "a radio that only plays kitchens"))
DAY = (  # who, project, what kind of thing, what happened, what comes next. All of it is invented.
    ("Human", "KITE", "idea", "The price should steam, like the cup does", "Try it on one tea first"),
    ("Codex", "KITE", "milestone", "Checkout takes an order and survives a double tap", "Claude reviews the order numbers"),
    ("Claude", "KITE", "review", "Found one order counted twice when the clock changes", "Codex fixes it with a test"),
    ("Codex", "KITE", "milestone", "The hour that happens twice no longer counts twice", "Look at it on a real phone"),
    ("Claude", "MOTH", "milestone", "Draft 3: the lamp blinks on the cut, not after it", "Human listens to the sound"),
    ("Human", "MOTH", "decision", "No music. Only the lamp and the fridge", "Record the fridge"),
    ("Claude", "MOTH", "mistake", "The end title covered the moth. Moved it below the lamp", "Check every title on a phone"),
    ("Codex", "SOUP", "milestone", "Eleven kitchens on air, one of them is always frying", "Find a quiet kitchen"),
    ("Claude", "SOUP", "handoff", "The volume dial is with Codex now, start from PROJECT.md", "Codex says yes or no"),
    ("Codex", "SOUP", "accepted", "Took the volume dial", "Dial works with a thumb"),
    ("Human", "SOUP", "decision", "Not public yet", "Ask again after the holidays"),
    ("Claude", "SOUP", "milestone", "A kitchen that goes silent is skipped after nine seconds", "Leave it running all night"),
)
TODAY = subprocess.run(["date", "+%Y-%m-%d"], capture_output=True, text=True).stdout.strip()


EARLIER = int(time.time()) - 600  # the journal was written ten minutes ago, so scene 4 does not have to wait


def say(title, text=""):
    print(f"\n\033[1m{title}\033[0m" + (f"\n{text}" if text else ""))


def git(folder, *args):
    subprocess.run(["git", "-C", str(folder), *args], check=True, capture_output=True)


def repo(folder, message):
    git(folder, "init", "-q")
    git(folder, "config", "user.name", "The Human")
    git(folder, "config", "user.email", "human@example.com")
    git(folder, "add", "-A")
    git(folder, "commit", "-qm", message)


def build(studio):
    hall = studio / "hall"
    shutil.copytree(HERE / "starter", hall)
    shutil.copytree(HERE / "scripts", hall / "scripts", ignore=shutil.ignore_patterns("__pycache__"))
    rows = (hall / "PROJECTS.md").read_text(encoding="utf-8")
    for key, name, what in PROJECTS:
        folder = hall / "projects" / key.lower()
        folder.mkdir(parents=True)
        (folder / "PROJECT.md").write_text(f"# {name}\n\n{what[0].upper() + what[1:]}. Invented.\n")
        rows += f"| {key} | {name} | [PROJECT.md](projects/{key.lower()}/PROJECT.md) | Its own chat | Milestones only |\n"
    (hall / "PROJECTS.md").write_text(rows)
    repo(hall, "The hall opens")
    shop = studio / "paper-kite"
    shop.mkdir()
    (shop / "index.html").write_text("<h1>Three teas</h1>\n")
    repo(shop, "Three teas")
    return hall, shop


def packet(number, who, project, kind, what, then):
    return {"schema_version": 1, "operation_id": f"{project.lower()}-{number:02d}", "project_id": project, "activities": [{
        "occurred_at": TODAY, "actor": who, "event_type": kind, "channel": "local_files", "summary": what,
        "evidence_ref": f"projects/{project.lower()}/PROJECT.md", "next_action": then}]}


def write(hall, one):
    run = subprocess.run([sys.executable, "-B", str(hall / "scripts/core_sync.py"), "apply", "-"], input=json.dumps(one),
                         capture_output=True, text=True, env={**os.environ, "GIT_COMMITTER_DATE": f"{EARLIER} +0000"})
    return run.returncode, json.loads(run.stdout or run.stderr)


def books(hall):
    with (hall / "ACTIVITY.csv").open(encoding="utf-8", newline="") as file:
        return list(csv.DictReader(file))


def play(studio):
    hall, shop = build(studio)
    packets = [packet(n, *line) for n, line in enumerate(DAY, 1)]

    say("1. Everybody writes at the same second", f"{len(packets)} separate programs, one journal, no server.")
    with ThreadPoolExecutor(len(packets)) as crowd:
        results = list(crowd.map(lambda one: write(hall, one), packets))
    rows = books(hall)
    numbers = [row["activity_id"] for row in rows]
    assert all(code == 0 for code, _ in results), results
    assert len(rows) == len(packets) == len(set(numbers)), numbers
    print(f"   {len(rows)} rows, {len(set(numbers))} different numbers, {numbers[0]} to {numbers[-1]}. Nothing lost, nothing written twice.")

    say("2. An agent is cut off, forgets, and sends the same thing again")
    code, answer = write(hall, packets[3])
    assert code == 0 and len(books(hall)) == len(packets), answer
    assert answer["replayed"] is True, answer
    print(f"   \"I have this one already.\" It hands back the same number, and there are still {len(books(hall))} rows.")

    say("3. Somebody edits the journal by hand")
    before = (hall / "ACTIVITY.csv").read_bytes()
    (hall / "ACTIVITY.csv").write_bytes(before + b"oops\n")
    code, answer = write(hall, packet(99, "Codex", "KITE", "milestone", "On top of the mess", "None"))
    assert code == 2, answer
    print(f"   Refused: {answer['error']}")
    (hall / "ACTIVITY.csv").write_bytes(before)

    say("4. Ten minutes later Claude ships something and forgets to write it down")
    (shop / "index.html").write_text("<h1>Three teas</h1>\n<p>They steam.</p>\n")
    os.utime(hall / "ACTIVITY.csv", (EARLIER, EARLIER))
    git(shop, "commit", "-qam", "The price steams\n\nCo-Authored-By: Claude <noreply@anthropic.com>")
    home = studio / ".home"
    home.mkdir()
    hook = subprocess.run([sys.executable, "-B", str(hall / "scripts/log_reminder_hook.py")], input="{}", capture_output=True,
                          text=True, env={**os.environ, "HOME": str(home), "STUDIO_ROOT": str(studio)})
    reason = json.loads(hook.stdout)["reason"]
    print("   " + "\n   ".join(reason.splitlines()[:2]))
    shutil.rmtree(home)

    say("5. The day writes itself down")
    subprocess.run([sys.executable, "-B", str(hall / "scripts/daily_digest.py")], check=True, capture_output=True,
                   env={**os.environ, "STUDIO_ROOT": str(studio)})
    page = (hall / "daily" / f"{TODAY}.md").read_text(encoding="utf-8")
    print("   " + "\n   ".join(page.splitlines()[:18]) + "\n   ...")


def main():
    ask = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ask.add_argument("--keep", metavar="FOLDER", help="a new folder to leave the invented studio in")
    keep = ask.parse_args().keep
    if keep:
        folder = Path(keep).resolve()
        folder.mkdir(parents=True)  # stops if it is already there
        play(folder)
        say(f"Kept in {folder}")
    else:
        with tempfile.TemporaryDirectory(prefix="studio-") as folder:
            play(Path(folder).resolve())
    say("One human, two agents, plain files.")


if __name__ == "__main__":
    main()
