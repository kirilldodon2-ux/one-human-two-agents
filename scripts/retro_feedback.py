#!/usr/bin/env python3
"""Pick the human's feedback lines from local Claude and Codex chats for the weekly retro.

Usage: python3 -I scripts/retro_feedback.py [--days 7]
Writes .runtime/retro/feedback-YYYY-MM-DD.json (ignored by Git) and prints counts.
Each entry: src, proj, ts, kind (critique|praise), user, prev (agent reply before), next (agent reply after).
Read-only over transcripts; it never prints message text. The word lists are in Russian because the human is:
put in the words you use when something is ugly or great.
"""
import argparse, glob, json, os, re, time
from collections import Counter

CRIT = re.compile(r"слоп|slop|халтур|не нрав|некрасив|криво|странн|тупо|тупой|бред|ужас|не то\b|не так|опять|снова|"
                  r"зачем|почему|лаг|не работает|сломал|шаблон|generic|дешев|скучн|переделай|убери|не похоже|"
                  r"разочар|кринж|верни|хуже|плох|не надо|нафиг|рамк|стык", re.I)
PRAISE = re.compile(r"круто|крутo|нрав|топ\b|кайф|огонь|вау|идеально|супер|класс", re.I)


def texts(content):
    if isinstance(content, str):
        return [content]
    out = []
    if isinstance(content, list):
        for c in content:
            if isinstance(c, dict) and c.get("type") == "text":
                out.append(c.get("text", ""))
    return out


def keep(text):
    t = text.strip()
    return len(t) >= 6 and not t.startswith("<") and not t.startswith("Caveat:") and "pasted_content" not in t[:40]


def claude_turns(since):
    for f in glob.glob(os.path.expanduser("~/.claude/projects/*/*.jsonl")):
        if "scratchpad" in f or os.path.getmtime(f) < since:
            continue
        proj = os.path.basename(os.path.dirname(f)).lstrip("-")
        turns = []
        for line in open(f, errors="ignore"):
            try:
                e = json.loads(line)
            except ValueError:
                continue
            m = e.get("message") or {}
            if e.get("type") == "assistant":
                t = " ".join(texts(m.get("content"))).strip()
                if t:
                    turns.append(("a", t, ""))
            elif e.get("type") == "user" and not e.get("isMeta") and m.get("role") == "user":
                c = m.get("content")
                if isinstance(c, list) and any(isinstance(x, dict) and x.get("type") == "tool_result" for x in c):
                    continue
                for t in texts(c):
                    turns.append(("u", t, e.get("timestamp", "")[:16]))
        yield "claude", proj, turns


def codex_turns(since):
    for f in glob.glob(os.path.expanduser("~/.codex/sessions/*/*/*/*.jsonl")):
        if os.path.getmtime(f) < since:
            continue
        proj, turns = "codex", []
        for line in open(f, errors="ignore"):
            try:
                e = json.loads(line)
            except ValueError:
                continue
            p = e.get("payload") or {}
            if e.get("type") == "session_meta":
                proj = "codex:" + os.path.basename(p.get("cwd", "") or "")
            if e.get("type") == "response_item" and p.get("type") == "message":
                t = " ".join(c.get("text", "") for c in p.get("content", []) if isinstance(c, dict))
                if p.get("role") == "assistant":
                    turns.append(("a", t, ""))
                elif p.get("role") == "user" and not any(k in t for k in ("<environment_context>", "<user_instructions>")):
                    turns.append(("u", t, e.get("timestamp", "")[:16]))
        yield "codex", proj, turns


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=7)
    args = ap.parse_args()
    since = time.time() - args.days * 86400
    cutoff = time.strftime("%Y-%m-%dT%H:%M", time.gmtime(since))
    out = []
    for src, proj, turns in list(claude_turns(since)) + list(codex_turns(since)):
        for i, (role, text, ts) in enumerate(turns):
            if role != "u" or not keep(text) or (ts and ts < cutoff):
                continue
            kind = "critique" if CRIT.search(text) else "praise" if PRAISE.search(text) else None
            if not kind:
                continue
            prev = next((t for r, t, _ in reversed(turns[:i]) if r == "a"), "")
            nxt = next((t for r, t, _ in turns[i + 1:] if r == "a"), "")
            out.append({"src": src, "proj": proj, "ts": ts, "kind": kind,
                        "user": text.strip()[:900], "prev": prev[:300], "next": nxt[:300]})
    out.sort(key=lambda x: x["ts"])
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    dest = os.path.join(root, ".runtime", "retro")
    os.makedirs(dest, exist_ok=True)
    path = os.path.join(dest, "feedback-%s.json" % time.strftime("%Y-%m-%d"))
    with open(path, "w") as fh:
        json.dump(out, fh, ensure_ascii=False, indent=0)
    print(path)
    print(Counter(o["kind"] for o in out))
    print(Counter(o["proj"] for o in out).most_common(15))


if __name__ == "__main__":
    main()
