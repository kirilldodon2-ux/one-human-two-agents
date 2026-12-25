#!/usr/bin/env python3
"""One-shot, recoverable project-to-core transactions; Python standard library only.

The CSVs and project documents remain authoritative. Runtime journals contain only
transaction/retry evidence and must be ignored by Git. All shared-core writers must
use this command (or the same lock); a lock cannot stop an unrelated text editor.
"""
from __future__ import annotations

import argparse
import base64
import contextlib
import csv
import datetime as dt
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import tempfile
import unicodedata
from urllib.parse import urlsplit


ACTIVITY_FIELDS = "activity_id lead_id occurred_at actor event_type channel summary evidence_ref approval_ref next_action next_due".split()
LEAD_FIELDS = "lead_id company website country segment commercial_channel decision_role contact_route_url observed_signal signal_source_url observed_on verification_status inclusion_reason problem_hypothesis offer_id wave disqualifier do_not_contact".split()
CORE = ("ACTIVITY.csv", "LEADS.csv", "PROJECTS.md", "CURRENT.md")
AGENT_CO_AUTHORS = {
    "Claude": "Claude <noreply@anthropic.com>",
    "Codex": "Codex <codex@noreply.local>",
}
START = "<!-- core-sync:start -->"
END = "<!-- core-sync:end -->"
TOKEN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,95}$")
PROJECT_ID = re.compile(r"^[A-Z][A-Z0-9_-]{1,31}$")
ACTIVITY_PLACEHOLDER = "{activity_id}"
MARKDOWN_DESTINATION = re.compile(r"(?P<prefix>\]\()(?P<destination>[^)\s]+)(?P<suffix>\))")


class SyncError(Exception):
    pass


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical(value) -> bytes:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def row_version(row: dict) -> str:
    """SHA-256 of canonical JSON for the full string-valued CSV row."""
    return sha(canonical(row))


def company_key(value):
    return " ".join(value.casefold().split())


def website_key(value):
    value = value.strip()
    if not value:
        return ""
    parsed = urlsplit(value if "://" in value else "https://" + value)
    host = parsed.netloc.casefold()
    if host.startswith("www."):
        host = host[4:]
    return host + parsed.path.rstrip("/") + ("?" + parsed.query if parsed.query else "")


def require(condition, message):
    if not condition:
        raise SyncError(message)


def text(value, label, *, empty=False, limit=20000):
    require(isinstance(value, str), f"{label} must be a string")
    require(len(value) <= limit and "\x00" not in value, f"Invalid {label}")
    require(empty or value.strip(), f"{label} is required")
    return value


def keys(value, allowed, label):
    require(isinstance(value, dict), f"{label} must be an object")
    require(not set(value) - set(allowed), f"Unknown {label} keys: {sorted(set(value) - set(allowed))}")


def iso_date(value, label):
    require(re.fullmatch(r"\d{4}-\d{2}-\d{2}", value), f"{label} must be an ISO date (YYYY-MM-DD)")
    try:
        dt.date.fromisoformat(value)
    except ValueError:
        raise SyncError(f"Invalid {label} date") from None


def occurred_at(value):
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        iso_date(value, "occurred_at")
        return
    require(re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:[0-5]\d)", value), "occurred_at must be an ISO date or timezone-bearing ISO timestamp")
    try:
        timestamp = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        require(timestamp.utcoffset() is not None, "occurred_at timestamp requires a timezone")
    except ValueError:
        raise SyncError("Invalid occurred_at timestamp") from None


def git(root, *args, check=True):
    result = subprocess.run(["git", "-C", str(root), *args], capture_output=True)
    if check and result.returncode:
        raise SyncError(f"Git {' '.join(args[:2])} failed: {result.stderr.decode(errors='replace').strip()}")
    return result


def safe_path(root: Path, relative: str, *, exists=True) -> Path:
    text(relative, "path", limit=400)
    raw = PurePosixPath(relative)
    require(not raw.is_absolute() and ".." not in raw.parts and "." not in raw.parts, "Unsafe relative path")
    require(str(raw) == relative and "\\" not in relative, "Use a normalized POSIX relative path")
    target = root.joinpath(*raw.parts)
    cursor = root
    for part in raw.parts:
        cursor = cursor / part
        require(not cursor.is_symlink(), f"Symlink path rejected: {relative}")
    require(target.resolve().is_relative_to(root), f"Path leaves workspace: {relative}")
    if exists:
        require(target.is_file(), f"Missing file: {relative}")
    return target


def atomic_write(path: Path, data: bytes):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix=".core-sync-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def save_json(path, value):
    atomic_write(path, json.dumps(value, ensure_ascii=False, indent=2).encode("utf-8") + b"\n")


def read_csv(data, fields, prefix):
    reader = csv.DictReader(io.StringIO(data.decode("utf-8-sig")))
    require(reader.fieldnames == fields, f"Unexpected {prefix} CSV schema")
    rows = list(reader)
    seen = set()
    for row in rows:
        require(set(row) == set(fields) and all(isinstance(v, str) for v in row.values()), f"Malformed {prefix} CSV row")
        identifier = row[fields[0]]
        require(re.fullmatch(prefix + r"\d{3,}", identifier), f"Malformed {prefix} ID: {identifier}")
        require(identifier not in seen, f"Duplicate {prefix} ID: {identifier}")
        seen.add(identifier)
    return rows


def csv_bytes(rows, fields):
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=fields, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return output.getvalue().encode("utf-8")


def next_number(rows, field):
    return max((int(row[field][1:]) for row in rows), default=0) + 1


def registry_rows(content):
    found = {}
    for index, line in enumerate(content.splitlines(keepends=True)):
        columns = [column.strip() for column in line.strip().split("|")[1:-1]]
        if len(columns) != 5 or columns[0] == "ID" or not PROJECT_ID.fullmatch(columns[0]):
            continue
        match = re.search(r"\[PROJECT\.md\]\((projects/[^)]+?)/PROJECT\.md\)", columns[2])
        require(match, f"Project registry row has no valid PROJECT.md: {columns[0]}")
        require(columns[0] not in found, f"Duplicate project ID: {columns[0]}")
        require(match.group(1) not in [row[1] for row in found.values()], "Project path registered twice")
        found[columns[0]] = (index, match.group(1))
    return found


def validate_packet(packet):
    keys(packet, {"schema_version", "operation_id", "project_id", "register_project", "activities", "leads", "checkpoints", "reference_relocations"}, "packet")
    require(type(packet.get("schema_version")) is int and packet["schema_version"] == 1, "schema_version must be 1")
    require(isinstance(packet.get("operation_id"), str) and TOKEN.fullmatch(packet["operation_id"]), "Invalid operation_id")
    require(isinstance(packet.get("project_id"), str) and PROJECT_ID.fullmatch(packet["project_id"]), "Invalid project_id")
    for name in ("activities", "leads", "checkpoints"):
        require(isinstance(packet.get(name, []), list) and len(packet.get(name, [])) <= 100, f"{name} must be a list, max 100")
    relocations = packet.get("reference_relocations", {})
    require(isinstance(relocations, dict), "reference_relocations must be an object")
    require(len(relocations) <= 32, "reference_relocations max 32")
    if relocations:
        require(packet["project_id"] == "MAIN", "reference_relocations are MAIN-only")
        require(bool(packet.get("activities")), "reference_relocations require a meaningful activity")
        for old, new in relocations.items():
            validate_archive_reference(old, target=False)
            validate_archive_reference(new, target=True)
    registration = packet.get("register_project")
    if registration is not None:
        keys(registration, {"name", "path", "chat"}, "registration")
        for name in ("name", "path", "chat"):
            value = text(registration.get(name), "registration " + name, limit=500)
            require(not any(c in value for c in "|\r\n[]"), "Unsafe registry cell")
        require(re.fullmatch(r"projects/[a-z0-9][a-z0-9-]{0,79}", registration["path"]), "Project must use projects/<slug>")
    for index, activity in enumerate(packet.get("activities", [])):
        keys(activity, ACTIVITY_FIELDS[1:], f"activity {index}")
        for name in ACTIVITY_FIELDS[1:]:
            text(activity.get(name, ""), "activity " + name, empty=name in {"lead_id", "approval_ref", "next_action", "next_due"})
        require(activity["actor"] in {"Work", "Codex", "Claude", "Human"}, "activity actor must be Work, Codex, Claude or Human")
        occurred_at(activity["occurred_at"])
        if activity.get("next_due"):
            iso_date(activity["next_due"], "next_due")
    local_keys = set()
    updated = set()
    for mutation in packet.get("leads", []):
        keys(mutation, {"action", "key", "lead_id", "expected_version", "fields"}, "lead mutation")
        require(mutation.get("action") in {"create", "update"}, "Lead action must be create/update")
        fields = mutation.get("fields")
        keys(fields, LEAD_FIELDS[1:], "lead fields")
        for name, value in fields.items():
            text(value, "lead " + name, empty=True)
        if mutation["action"] == "create":
            key = mutation.get("key")
            require(isinstance(key, str) and TOKEN.fullmatch(key) and key not in local_keys, "Unique create key required")
            require(not set(mutation) & {"lead_id", "expected_version"}, "New lead ID is allocated by the transaction")
            require(fields.get("company", "").strip(), "New lead company required")
            local_keys.add(key)
        else:
            identifier = mutation.get("lead_id")
            require(isinstance(identifier, str) and re.fullmatch(r"L\d{3,}", identifier), "Update lead_id required")
            require(identifier not in updated and "key" not in mutation, "A lead can be updated once per packet")
            require(isinstance(mutation.get("expected_version"), str) and re.fullmatch(r"[0-9a-f]{64}", mutation["expected_version"]), "expected_version required")
            updated.add(identifier)
        if "do_not_contact" in fields:
            require(fields["do_not_contact"] in {"true", "false"}, "do_not_contact must be true/false")
    checkpoint_paths = set()
    for checkpoint in packet.get("checkpoints", []):
        keys(checkpoint, {"path", "expected_sha256"}, "checkpoint")
        text(checkpoint.get("path"), "checkpoint path")
        require(checkpoint["path"] not in checkpoint_paths, "Duplicate checkpoint")
        require(isinstance(checkpoint.get("expected_sha256"), str) and re.fullmatch(r"[0-9a-f]{64}", checkpoint["expected_sha256"]), "Checkpoint hash required")
        checkpoint_paths.add(checkpoint["path"])
    require(registration is not None or packet.get("activities") or packet.get("leads") or packet.get("checkpoints"), "Empty transaction")


def validate_archive_reference(value, *, target):
    text(value, "archive reference", limit=500)
    require(not any(unicodedata.category(char) == "Cc" for char in value), "Control character in archive reference")
    path, separator, fragment = value.partition("#")
    require(not separator or (target and re.fullmatch(r"a\d{3,}", fragment)), "Invalid archive reference anchor")
    require(path.startswith("../output/closing-cards/"), "Archive reference must stay under ../output/closing-cards/")
    require("\\" not in path and not path.startswith("/") and str(PurePosixPath(path)) == path, "Use a normalized POSIX archive path")
    require(" " not in path and ";" not in path, "Spaces and semicolons are not allowed in archive paths")
    parts = PurePosixPath(path).parts
    require(len(parts) >= 4 and parts[:3] == ("..", "output", "closing-cards") and all(part not in {"", ".", ".."} for part in parts[3:]), "Unsafe archive reference path")
    require(path.endswith((".png", ".md")), "Archive reference must end in .png or .md")
    return path, fragment if separator else None


def validate_archive_target(root, value):
    path, _ = validate_archive_reference(value, target=True)
    parent = root.parent
    archive_root = parent / "output" / "closing-cards"
    require(not (parent / "output").is_symlink() and not archive_root.is_symlink(), "Archive directory symlink rejected")
    target = root.joinpath(*PurePosixPath(path).parts)
    try:
        resolved_root = archive_root.resolve(strict=True)
        resolved_target = target.resolve(strict=True)
    except OSError:
        raise SyncError(f"Missing archive target: {value}") from None
    require(resolved_target.is_relative_to(resolved_root), f"Archive target leaves closing-cards: {value}")
    require(resolved_target.is_file(), f"Archive target is not a file: {value}")


def replace_archive_paths(value, mapping):
    """Replace old archive paths in one pass, with longest paths taking priority."""
    if not mapping:
        return value
    alternatives = "|".join(re.escape(old) for old in sorted(mapping, key=len, reverse=True))
    pattern = re.compile(r"(?<![A-Za-z0-9_./#-])(?:" + alternatives + r")(?![A-Za-z0-9_./#-])")
    return pattern.sub(lambda match: mapping[match.group(0)], value)


def qualify_legacy_archive_names(value):
    """Qualify only legacy Prompt.md/README.md evidence tokens beside an archive file."""
    parts = value.split(";")
    archive_path = None
    for token in parts:
        candidate = token.strip()
        candidate_path = candidate.partition("#")[0]
        if candidate_path.startswith("../output/closing-cards/") and candidate_path.endswith((".png", ".md")):
            archive_path = candidate_path
            break
    if archive_path is None:
        return value
    parent = PurePosixPath(archive_path).parent
    for index, token in enumerate(parts):
        candidate = token.strip()
        if candidate not in {"Prompt.md", "README.md"}:
            continue
        leading = token[:len(token) - len(token.lstrip())]
        trailing = token[len(token.rstrip()):]
        parts[index] = leading + str(parent / candidate) + trailing
    return ";".join(parts)


def relocate_markdown_destinations(value, mapping):
    if not mapping:
        return value
    def relocate(match):
        destination = match.group("destination")
        new = mapping.get(destination)
        if new is None:
            return match.group(0)
        return match.group("prefix") + new + match.group("suffix")
    return MARKDOWN_DESTINATION.sub(relocate, value)


def checkpoint_path(root, name, project_path):
    target = safe_path(root, name)
    privacy_file = name == (project_path + "/.gitignore" if project_path else ".gitignore")
    shared_skill = re.fullmatch(r"\.agents/skills/[a-z0-9]+(?:-[a-z0-9]+)*/SKILL\.md", name) is not None
    if project_path:
        require(name.startswith(project_path + "/"), "Checkpoint must belong to this project")
        require(name.endswith(".md") or privacy_file, "Only project Markdown or its root .gitignore may enter the core commit")
    else:
        admin_path = (privacy_file or (len(PurePosixPath(name).parts) == 1 and name.endswith(".md"))
                      or (name.startswith(("scripts/", "tests/")) and name.endswith(".py"))
                      or shared_skill)
        require(admin_path and name not in CORE,
                "MAIN checkpoints support root Markdown/.gitignore, scripts/tests Python, or shared skills only")
    require(not any((part.startswith(".") and not (privacy_file and part == ".gitignore") and not (shared_skill and part == ".agents")) or part in {"sources", "assets", "private", "deliverables"} for part in PurePosixPath(name).parts), "Private/runtime asset checkpoint rejected")
    ignored = git(root, "check-ignore", "--no-index", "-q", "--", name, check=False)
    require(ignored.returncode in (0, 1), "Cannot check checkpoint ignore rules")
    require(ignored.returncode == 1, "Ignored checkpoint rejected: " + name)
    return target


def build(root, packet):
    before = {name: safe_path(root, name).read_bytes() for name in CORE}
    activities = read_csv(before["ACTIVITY.csv"], ACTIVITY_FIELDS, "A")
    leads = read_csv(before["LEADS.csv"], LEAD_FIELDS, "L")
    relocations = packet.get("reference_relocations") or {}
    for target in relocations.values():
        validate_archive_target(root, target)
    for row in activities:
        evidence_ref = qualify_legacy_archive_names(row["evidence_ref"]) if relocations else row["evidence_ref"]
        row["evidence_ref"] = replace_archive_paths(evidence_ref, relocations)
    content = before["PROJECTS.md"].decode("utf-8")
    projects = registry_rows(content)
    project_id = packet["project_id"]
    registration = packet.get("register_project")
    if registration:
        path = registration["path"]
        safe_path(root, path + "/PROJECT.md")
        if project_id in projects:
            require(projects[project_id][1] == path, "Cannot move a registered project in a sync packet")
        require(not any(identifier != project_id and value[1] == path for identifier, value in projects.items()), "Project path belongs to another ID")
        line = f'| {project_id} | {registration["name"]} | [PROJECT.md]({path}/PROJECT.md) | {registration["chat"]} | Project agent via `scripts/core_sync.py` |\n'
        lines = content.splitlines(keepends=True)
        if project_id in projects:
            lines[projects[project_id][0]] = line
        else:
            table_lines = [i for i, value in enumerate(lines) if value.startswith("|")]
            require(table_lines, "Project registry table missing")
            lines.insert(max(table_lines) + 1, line)
        content = "".join(lines)
        projects = registry_rows(content)
    require(project_id == "MAIN" or project_id in projects, "Register project before writing its events")
    require(project_id != "MAIN" or registration is None, "MAIN is reserved and must not be registered")
    project_path = None if project_id == "MAIN" else projects[project_id][1]
    if project_path:
        require(re.fullmatch(r"projects/[a-z0-9][a-z0-9-]{0,79}", project_path), "Unsafe registered project path")
        safe_path(root, project_path + "/PROJECT.md")
    indexed = {row["lead_id"]: row for row in leads}
    local = {}
    changed_identity = set()
    lead_number = next_number(leads, "lead_id")
    for mutation in packet.get("leads", []):
        if mutation["action"] == "create":
            fields = mutation["fields"]
            for existing in leads:
                duplicate_name = company_key(existing["company"]) == company_key(fields["company"])
                duplicate_site = website_key(fields.get("website", "")) and website_key(existing["website"]) == website_key(fields.get("website", ""))
                require(not (duplicate_name or duplicate_site), f'Duplicate lead matches {existing["lead_id"]}; use row-version and update instead')
            identifier = f"L{lead_number:03d}"
            lead_number += 1
            row = {name: "" for name in LEAD_FIELDS}
            row.update(mutation["fields"], lead_id=identifier)
            row["do_not_contact"] = row["do_not_contact"] or "false"
            leads.append(row)
            indexed[identifier] = row
            local[mutation["key"]] = identifier
            changed_identity.add(identifier)
        else:
            identifier = mutation["lead_id"]
            require(identifier in indexed, f"Unknown lead: {identifier}")
            require(row_version(indexed[identifier]) == mutation["expected_version"], f"Lead changed since read: {identifier}")
            indexed[identifier].update(mutation["fields"])
            if {"company", "website"} & mutation["fields"].keys():
                changed_identity.add(identifier)
    # Updates must not quietly merge two independent contacts either.
    for identifier in changed_identity:
        row = indexed[identifier]
        require(row["company"].strip(), "Lead company must not be blank")
        for other in leads:
            if other["lead_id"] == identifier:
                continue
            same_company = company_key(row["company"]) == company_key(other["company"])
            same_site = website_key(row["website"]) and website_key(row["website"]) == website_key(other["website"])
            require(not (same_company or same_site), f'Duplicate lead matches {other["lead_id"]}; use row-version and update instead')
    number = next_number(activities, "activity_id")
    assigned = []
    for activity in packet.get("activities", []):
        row = {name: activity.get(name, "") for name in ACTIVITY_FIELDS[1:]}
        if row["lead_id"].startswith("$"):
            require(row["lead_id"][1:] in local, "Unknown local lead reference")
            row["lead_id"] = local[row["lead_id"][1:]]
        require(not row["lead_id"] or row["lead_id"] in indexed, "Activity refers to unknown lead")
        row["activity_id"] = f"A{number:03d}"
        number += 1
        # Audit F9 (14.12.2026): agents often write the tag themselves; add it only once.
        tag = f"[{project_id}] "
        if not row["summary"].startswith(tag):
            row["summary"] = tag + row["summary"]
        row["evidence_ref"] = row["evidence_ref"].replace(ACTIVITY_PLACEHOLDER, row["activity_id"])
        ref = f"project:{project_id};"
        if not row["evidence_ref"].startswith(ref):
            row["evidence_ref"] = f"{ref} {row['evidence_ref']}"
        activities.append(row)
        assigned.append(row["activity_id"])
    latest = activities[-1] if activities else None
    latest_text = "none" if latest is None else f'{latest["activity_id"]} · {latest["occurred_at"]} · {latest["summary"]}'
    latest_text = " ".join(latest_text.split()).replace("<", "&lt;").replace(">", "&gt;")
    # A project/maintenance event must not displace the last explicit hub review.
    # This is a view of ACTIVITY, not a second queue or a background inbox check.
    review = next((row for row in reversed(activities)
                   if row["event_type"] == "operational_review"
                   and row["summary"].startswith("[MAIN] ")), None)
    review_block = ""
    if review:
        def inline(value):
            return " ".join(value.split()).replace("<", "&lt;").replace(">", "&gt;")
        review_block = (
            f'### Hub review · {review["activity_id"]} · {inline(review["occurred_at"])}\n\n'
            f'{inline(review["summary"])}\n\n'
            f'Next action: {inline(review["next_action"])}\n\n'
            f'Evidence: {inline(review["evidence_ref"])}\n\n'
            "This review is dated; later project changes remain in their PROJECT.md. "
            "Older manual checkpoints below this generated block are historical, not the current queue.\n\n"
        )
        if latest and latest["activity_id"] == review["activity_id"]:
            latest_text = (f'{latest["activity_id"]} · {inline(latest["occurred_at"])} · '
                           f'{inline(latest["event_type"])} (details in Hub review below)')
    block = (f"{START}\n## Project sync — generated\n\n"
             f"Shared records: {len(activities)} activities; {len(leads)} leads; {len(projects)} registered projects.\n\n"
             f"Latest recorded event: {latest_text}\n\n"
             f"{review_block}"
             "[Project registry](PROJECTS.md) → each project's PROJECT.md owns its current stage and next action. "
             "This block summarizes recorded files; it does not monitor chats or authorize external actions.\n"
             f"{END}\n")
    current = relocate_markdown_destinations(before["CURRENT.md"].decode("utf-8"), relocations)
    require(current.count(START) == current.count(END) <= 1, "Malformed generated CURRENT block")
    if START in current:
        begin = current.index(START)
        end = current.index(END) + len(END)
        require(begin < end - len(END), "Malformed generated CURRENT block order")
        if current[end:end + 1] == "\n":
            end += 1
        current = current[:begin] + block + current[end:]
    else:
        first, separator, rest = current.partition("\n")
        require(separator and first.startswith("# "), "CURRENT must start with a title")
        current = first + "\n\n" + block + "\n" + rest
    after = {
        "ACTIVITY.csv": csv_bytes(activities, ACTIVITY_FIELDS),
        "LEADS.csv": csv_bytes(leads, LEAD_FIELDS),
        "PROJECTS.md": content.encode("utf-8"),
        "CURRENT.md": current.encode("utf-8"),
    }
    files = {}
    for name in CORE:
        if before[name] != after[name]:
            files[name] = {"before": base64.b64encode(before[name]).decode(), "after": base64.b64encode(after[name]).decode()}
    for checkpoint in packet.get("checkpoints", []):
        name = checkpoint["path"]
        data = checkpoint_path(root, name, project_path).read_bytes()
        require(sha(data) == checkpoint["expected_sha256"], f"Checkpoint changed: {name}")
        files[name] = {"before": base64.b64encode(data).decode(), "after": base64.b64encode(data).decode()}
    return files, {"activity_ids": assigned, "created_leads": local, "project_id": project_id}, project_path


def staged(root):
    return set(git(root, "diff", "--cached", "--name-only", "-z").stdout.decode().split("\0")) - {""}


def clean_core(root):
    require(not staged(root), "Unrelated/preexisting staged changes: finish or unstage them before sync")
    for name in CORE:
        result = git(root, "diff", "HEAD", "--", name)
        require(not result.stdout, f"Uncommitted shared-core edit: {name}; resolve it before sync")
        require(git(root, "ls-files", "--error-unmatch", "--", name, check=False).returncode == 0, f"Core file must be tracked: {name}")


class CoreSync:
    def __init__(self, root):
        self.root = Path(root).resolve()
        require(self.root.is_dir(), "Workspace root missing")
        top = Path(git(self.root, "rev-parse", "--show-toplevel").stdout.decode().strip()).resolve()
        require(top == self.root, "--root must be the Git workspace root")
        common = git(self.root, "rev-parse", "--git-common-dir").stdout.decode().strip()
        self.common = (self.root / common).resolve() if not Path(common).is_absolute() else Path(common).resolve()
        self.runtime = self.root / ".runtime"
        require(not self.runtime.is_symlink(), "Runtime symlink rejected")
        self.active = self.runtime / "active.json"

    @contextlib.contextmanager
    def locked(self):
        lock_path = self.common / "core-sync.lock"
        with open(lock_path, "a+b") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            try:
                require(not self.runtime.is_symlink(), "Runtime symlink rejected")
                self.runtime.mkdir(exist_ok=True)
                receipts = self.runtime / "receipts"
                require(not receipts.is_symlink(), "Receipts symlink rejected")
                receipts.mkdir(exist_ok=True)
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)

    def receipt(self, operation_id):
        return self.runtime / "receipts" / (operation_id + ".json")

    def read_json(self, path):
        require(not path.is_symlink(), "Runtime file symlink rejected")
        return json.loads(path.read_text())

    def finish(self, journal):
        require(journal.get("schema_version") == 1 and type(journal.get("commit")) is bool, "Invalid recovery journal")
        require(isinstance(journal.get("operation_id"), str) and TOKEN.fullmatch(journal["operation_id"]), "Invalid recovery operation ID")
        require(isinstance(journal.get("files"), dict) and len(journal["files"]) <= 104, "Invalid recovery targets")
        project_path = journal.get("project_path")
        require((journal["project_id"] == "MAIN" and project_path is None) or (isinstance(project_path, str) and re.fullmatch(r"projects/[a-z0-9][a-z0-9-]{0,79}", project_path)), "Invalid recovery project path")
        names = sorted(journal["files"])
        versions_by_name = {}
        # Check every target BEFORE completing any pending replacement.
        for name, versions in journal["files"].items():
            if name not in CORE:
                checkpoint_path(self.root, name, project_path)
            require(isinstance(versions, dict) and set(versions) == {"before", "after"}, "Invalid recovery versions")
            before = base64.b64decode(versions["before"], validate=True)
            after = base64.b64decode(versions["after"], validate=True)
            observed = safe_path(self.root, name).read_bytes()
            require(observed in (before, after), f"Recovery conflict: {name}; no files changed")
            versions_by_name[name] = (before, after)
        head = git(self.root, "rev-parse", "HEAD").stdout.decode().strip()
        trailer = "Core-Sync-Operation: " + journal["operation_id"]
        committed = head != journal["base_head"]
        if committed:
            # A crash may occur after Git commits but before a receipt is durable.
            history = git(self.root, "log", "-1", "--format=%B").stdout.decode()
            parents = git(self.root, "rev-list", "--parents", "-n", "1", "HEAD").stdout.decode().split()
            require(journal["commit"] and trailer in history.splitlines() and parents == [head, journal["base_head"]], "Git HEAD moved during interrupted transaction; inspect before recovery")
            changed = set(git(self.root, "diff", "--name-only", "-z", journal["base_head"], "HEAD").stdout.decode().split("\0")) - {""}
            require(changed <= set(names), "Committed recovery includes unexpected files")
            for name, (_, after) in versions_by_name.items():
                require(git(self.root, "show", "HEAD:" + name).stdout == after, f"Committed recovery mismatch: {name}")
        require(staged(self.root) <= set(names), "Recovery blocked by unrelated staged changes")
        for name in staged(self.root):
            index_data = git(self.root, "show", ":" + name).stdout
            allowed = versions_by_name[name] if committed else (versions_by_name[name][1],)
            require(index_data in allowed, f"Recovery index conflict: {name}")
        for name, (_, after) in versions_by_name.items():
            target = safe_path(self.root, name)
            if target.read_bytes() != after:
                atomic_write(target, after)
        commit = head if committed else None
        if journal["commit"]:
            if names:
                git(self.root, "add", "--", *names)
                require(staged(self.root) <= set(names), "Unrelated changes staged during sync; recover after unstaging them")
                for name, (_, after) in versions_by_name.items():
                    require(git(self.root, "show", ":" + name).stdout == after, f"Staged bytes differ from transaction: {name}")
            changed = git(self.root, "diff", "--cached", "--quiet", "HEAD", "--", *names, check=False) if names else None
            require(changed is None or changed.returncode in (0, 1), "Cannot inspect staged transaction")
            if not committed and changed is not None and changed.returncode == 1:
                message = f'Project sync {journal["project_id"]}: {journal["operation_id"]}\n\n{trailer}'
                # Audit F11 (14.12.2026): receipts stay in the ignored runtime folder, so the commit carries
                # the minimum a fresh clone needs to recognise a replay: packet hash and the IDs it got.
                message += "\nCore-Sync-Packet: " + journal["packet_sha256"]
                ids = journal["result"]["activity_ids"] + sorted(journal["result"]["created_leads"].values())
                message += "\nCore-Sync-Ids: " + (",".join(ids) or "-")
                # Use the journal snapshot so interrupted transactions keep the same authors.
                assigned = set(journal["result"]["activity_ids"])
                if assigned:
                    activities = read_csv(versions_by_name["ACTIVITY.csv"][1], ACTIVITY_FIELDS, "A")
                    actors = {activity["actor"] for activity in activities if activity["activity_id"] in assigned}
                    for actor, co_author in AGENT_CO_AUTHORS.items():
                        if actor in actors:
                            message += f"\nCo-Authored-By: {co_author}"
                # --only is defense in depth: racing foreign staging cannot enter
                # this commit even if an unrelated tool ignores our shared lock.
                git(self.root, "commit", "--only", "-m", message, "--", *names)
                commit = git(self.root, "rev-parse", "HEAD").stdout.decode().strip()
        receipt = {**journal["result"], "operation_id": journal["operation_id"], "packet_sha256": journal["packet_sha256"], "commit_requested": journal["commit"], "commit": commit, "files": names, "completed_at": dt.datetime.now(dt.timezone.utc).isoformat()}
        require(not self.receipt(journal["operation_id"]).is_symlink(), "Receipt symlink rejected")
        save_json(self.receipt(journal["operation_id"]), receipt)
        self.active.unlink()
        return receipt

    def apply(self, packet, commit=True):
        validate_packet(packet)
        digest = sha(canonical(packet))
        with self.locked():
            receipt_path = self.receipt(packet["operation_id"])
            if receipt_path.exists() or receipt_path.is_symlink():
                receipt = self.read_json(receipt_path)
                require(receipt["packet_sha256"] == digest and receipt["commit_requested"] == commit, "operation_id already used with different packet/mode")
                return {**receipt, "replayed": True}
            if self.active.exists():
                journal = self.read_json(self.active)
                if journal["operation_id"] == packet["operation_id"]:
                    require(journal["packet_sha256"] == digest and journal["commit"] == commit, "operation_id reused with different packet/mode")
                self.finish(journal)
            if receipt_path.exists():
                receipt = self.read_json(receipt_path)
                return {**receipt, "replayed": True}
            found = self.committed_operation(packet["operation_id"])
            if found:
                require(found["packet_sha256"] is not None, "operation_id found in Git without a packet hash (older sync); inspect before reusing it")
                require(found["packet_sha256"] == digest and commit, "operation_id already used with different packet/mode (found in Git)")
                receipt = {"activity_ids": [i for i in found["ids"] if i.startswith("A")],
                           "created_lead_ids": [i for i in found["ids"] if i.startswith("L")],
                           "project_id": packet["project_id"], "operation_id": packet["operation_id"],
                           "packet_sha256": digest, "commit_requested": True, "commit": found["commit"],
                           "files": [], "source": "git", "completed_at": dt.datetime.now(dt.timezone.utc).isoformat()}
                save_json(receipt_path, receipt)
                return {**receipt, "replayed": True}
            clean_core(self.root)
            files, result, project_path = build(self.root, packet)
            journal = {"schema_version": 1, "operation_id": packet["operation_id"], "project_id": packet["project_id"], "project_path": project_path, "packet_sha256": digest, "base_head": git(self.root, "rev-parse", "HEAD").stdout.decode().strip(), "commit": commit, "files": files, "result": result}
            require(not self.active.is_symlink(), "Journal symlink rejected")
            save_json(self.active, journal)
            return self.finish(journal)

    def committed_operation(self, operation_id):
        """Find a committed sync of this operation in Git history (audit F11: receipts are local only).

        Only real trailers count, not the same words elsewhere in a message. Fails closed when the
        commit's rows are gone from the core files (for example after a revert) and when a shallow
        clone may hide the commit (audit F11 boundaries, 14.12.2026)."""
        keys = ("Core-Sync-Operation", "Core-Sync-Packet", "Core-Sync-Ids")
        fmt = "%H" + "".join(f"%x1f%(trailers:key={key},valueonly,separator=%x2c)" for key in keys) + "%x1e"
        out = git(self.root, "log", "--fixed-strings", "--grep", "Core-Sync-Operation: " + operation_id, "--format=" + fmt).stdout.decode()
        for record in out.split("\x1e"):
            parts = [part.strip() for part in record.strip().split("\x1f")]
            if len(parts) != 4 or parts[1] != operation_id:
                continue
            commit, _, packet_sha256, ids = parts
            ids = [] if ids in ("", "-") else ids.split(",")
            present = {row["activity_id"] for row in read_csv(safe_path(self.root, "ACTIVITY.csv").read_bytes(), ACTIVITY_FIELDS, "A")}
            present |= {row["lead_id"] for row in read_csv(safe_path(self.root, "LEADS.csv").read_bytes(), LEAD_FIELDS, "L")}
            missing = [identifier for identifier in ids if identifier not in present]
            require(not missing, f"operation_id committed in {commit[:7]}, but {', '.join(missing)} are not in the core files (reverted?); decide manually before reusing it")
            return {"commit": commit, "packet_sha256": packet_sha256 or None, "ids": ids}
        shallow = git(self.root, "rev-parse", "--is-shallow-repository").stdout.decode().strip()
        require(shallow != "true", "Shallow clone: Git history may hide an earlier sync of this operation; run git fetch --unshallow first")
        return None

    def recover(self):
        with self.locked():
            if not self.active.exists():
                return {"pending": False}
            return self.finish(self.read_json(self.active))

    def version(self, identifier):
        with self.locked():
            require(not self.active.exists(), "Pending transaction: run recover first")
            rows = read_csv(safe_path(self.root, "LEADS.csv").read_bytes(), LEAD_FIELDS, "L")
            for row in rows:
                if row["lead_id"] == identifier:
                    return {"lead_id": identifier, "version": row_version(row), "row": row}
            raise SyncError("Unknown lead: " + identifier)

    def status(self):
        with self.locked():
            pending = self.read_json(self.active) if self.active.exists() else None
            return {"pending": bool(pending), "operation_id": pending.get("operation_id") if pending else None,
                    "lock_path": str(self.common / "core-sync.lock"),
                    "receipt_count": len(list((self.runtime / "receipts").glob("*.json")))}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default=str(Path(__file__).resolve().parents[1]))
    commands = parser.add_subparsers(dest="command", required=True)
    apply = commands.add_parser("apply")
    apply.add_argument("packet", help="JSON file or - for stdin")
    apply.add_argument("--no-commit", action="store_true", help="Explicit manual/fixture mode; leaves changes uncommitted")
    commands.add_parser("recover")
    commands.add_parser("status")
    version = commands.add_parser("row-version")
    version.add_argument("lead_id")
    # Read commands share the writer lock and reject unfinished transactions.
    # Their output is a derived selection, never another manually maintained CRM.
    from core_read import configure, dispatch
    configure(commands)
    args = parser.parse_args(argv)
    try:
        sync = CoreSync(args.root)
        if args.command == "apply":
            packet = json.load(sys.stdin) if args.packet == "-" else json.loads(Path(args.packet).read_text())
            result = sync.apply(packet, commit=not args.no_commit)
        elif args.command == "recover":
            result = sync.recover()
        elif args.command == "status":
            result = sync.status()
        elif args.command == "row-version":
            result = sync.version(args.lead_id)
        else:
            with sync.locked():
                require(not sync.active.exists(), "Pending transaction: run recover first")
                activity_data = safe_path(sync.root, "ACTIVITY.csv").read_bytes()
                project_data = safe_path(sync.root, "PROJECTS.md").read_bytes()
                result = dispatch(sync.root, args,
                                  read_csv(activity_data, ACTIVITY_FIELDS, "A"),
                                  registry_rows(project_data.decode("utf-8")),
                                  sha(activity_data + b"\x00" + project_data))
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if args.command == "validate" and not result["structural_checks_passed"]:
            return 2
        return 0
    except (SyncError, OSError, ValueError, KeyError) as error:
        print(json.dumps({"error": str(error)}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
