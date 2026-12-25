"""Bounded, stateless selections and evidence checks for core_sync's read commands.

No discovery outside the selected ledger records, network calls or model calls.
Passing structural checks never means a claim has been accepted as true.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import sys


FIELDS = {"lead_id", "actor", "event_type", "channel", "summary", "evidence_ref", "next_action", "next_due"}
DEFAULT_FIELDS = ["actor", "event_type", "channel", "summary", "evidence_ref", "next_action"]
MAX_CHARS = 24000


def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


def object_keys(value, allowed, label):
    require(isinstance(value, dict), f"{label} must be an object")
    require(not set(value) - set(allowed), f"Unknown {label} fields")


def date(value):
    require(isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value), "Expected ISO date")
    return dt.date.fromisoformat(value)


def owner(row):
    # Only explicit provenance assigns ownership; legacy untagged rows stay unknown.
    # core_sync prepends the owning project. Later project: tokens can cite a
    # related project; they are references, not competing ownership labels.
    evidence_tag = re.match(r"project:([A-Z][A-Z0-9_-]+)(?=;|$)", row["evidence_ref"])
    tags = {evidence_tag[1]} if evidence_tag else set()
    match = re.match(r"\[([A-Z][A-Z0-9_-]+)\] ", row["summary"])
    if match:
        tags.add(match[1])
    require(len(tags) <= 1, f"Conflicting project tags: {row['activity_id']}")
    return next(iter(tags), None)


def project_known(project, projects):
    require(project == "MAIN" or project in projects, f"Unknown project: {project}")


def selected_fields(fields):
    require(isinstance(fields, list) and fields and all(isinstance(f, str) for f in fields), "fields must be a nonempty list")
    require(len(fields) == len(set(fields)) and set(fields) <= FIELDS, "Unsupported or duplicate activity fields")
    return fields


def activity_source(row, project, fields):
    require(owner(row) == project, f"Activity {row['activity_id']} is outside project {project} or has unknown ownership")
    return {"source_id": row["activity_id"], "kind": "activity", "project_id": project,
            "ref": "ACTIVITY.csv#" + row["activity_id"], "event_at": row["occurred_at"],
            "sha256": digest(row), "data": {field: row[field] for field in fields}}


def registry_source(projects):
    data = [{"project_id": key, "path": value[1]} for key, value in projects.items()]
    return {"source_id": "PROJECTS.md", "kind": "registry", "project_id": None,
            "ref": "PROJECTS.md", "event_at": None,
            "sha256": digest(data), "data": data}


def scope_revision(rows, projects, project, with_activities):
    """Keep all owned events as freshness dependencies, not unrelated projects.

    Entity matching is not reliable enough to depend only on selected IDs: a new
    reply anywhere in this project's ledger must still force a refreshed packet.
    """
    scoped = []
    if with_activities:
        for row in rows:
            try:
                belongs = owner(row) == project
            except ValueError:
                # A newly conflicting owner involving this project must also
                # invalidate its snapshot, even if that row cannot be selected.
                belongs = (row["summary"].startswith(f"[{project}] ")
                           or row["evidence_ref"].split(";", 1)[0] == f"project:{project}")
            if belongs:
                scoped.append(row)
    return digest({"project_id": project, "path": None if project == "MAIN" else projects[project][1],
                   "activities": scoped})


def json_section(root, ref, row, project, projects):
    """Only an explicitly linked JSON object; never follow its nested references."""
    require(isinstance(ref, str) and 0 < len(ref) <= 600, "Invalid document ref")
    name, separator, fragment = ref.partition("#")
    require(separator and fragment and "#" not in fragment and name.endswith(".json"), "Select a JSON section with file.json#key or #/pointer")
    linked = {item.strip() for item in row["evidence_ref"].split(";")}
    require(ref in linked or name in linked, "Document section must match an exact evidence_ref file or section of its selected activity")
    # Output receipts are an existing sibling of the kernel, not arbitrary parent paths.
    prefix = "../output/research-brief/" if project == "MAIN" else projects[project][1] + "/"
    require(project == "MAIN" or re.fullmatch(r"projects/[a-z0-9][a-z0-9-]{0,79}/", prefix), "Unsafe project path")
    require(name.startswith(prefix), "Receipt is outside the selected project's permitted location")
    relative = name[len(prefix):]
    parts = PurePosixPath(relative).parts
    require(parts and not PurePosixPath(relative).is_absolute()
            and str(PurePosixPath(relative)) == relative and "\\" not in relative,
            "Receipt path must be normalized")
    require(all(part not in {".", "..", "private", "sources", "assets"} and not part.startswith(".") for part in parts),
            "Private or escaping receipt path rejected")
    base = root.parent if project == "MAIN" else root
    walk_parts = ("output", "research-brief", *parts) if project == "MAIN" else (*PurePosixPath(prefix).parts, *parts)
    target = base
    for part in walk_parts:
        target /= part
        require(not target.is_symlink(), "Receipt symlink rejected")
    require(target.is_file() and target.stat().st_size <= 512000, "Receipt missing or too large")
    data = json.loads(target.read_text())
    # RFC6901 object keys/list indices; legacy #key means a single top-level key.
    pointer = fragment[1:].split("/") if fragment.startswith("/") else [fragment]
    for part in pointer:
        require(not re.search(r"~(?![01])", part), "Invalid JSON pointer escape")
        part = part.replace("~1", "/").replace("~0", "~")
        if isinstance(data, list):
            require(re.fullmatch(r"0|[1-9]\d*", part), "Invalid JSON array index")
            require(int(part) < len(data), "JSON array index out of bounds")
            data = data[int(part)]
        else:
            require(isinstance(data, dict) and part in data, "Unknown JSON section")
            data = data[part]
    require(isinstance(data, dict), "Select one JSON object, not an entire receipt/list")
    return {"source_id": ref, "kind": "receipt_section", "project_id": project,
            "ref": ref, "event_at": None, "sha256": digest(data), "data": data}


def build_context(root, rows, projects, revision, request):
    object_keys(request, {"schema_version", "project_id", "activity_ids", "fields", "documents", "registry"}, "context request")
    require(type(request.get("schema_version")) is int and request["schema_version"] == 1, "schema_version must be 1")
    project = request.get("project_id")
    require(isinstance(project, str), "project_id required")
    project_known(project, projects)
    fields = selected_fields(request.get("fields", DEFAULT_FIELDS))
    ids = request.get("activity_ids", [])
    require(isinstance(ids, list) and len(ids) <= 20 and all(isinstance(i, str) for i in ids), "activity_ids must be a list, max20")
    require(len(set(ids)) == len(ids), "Duplicate activity ID")
    indexed = {row["activity_id"]: row for row in rows}
    sources = []
    for identifier in ids:
        require(identifier in indexed, "Unknown activity: " + identifier)
        sources.append(activity_source(indexed[identifier], project, fields))
    documents = request.get("documents", [])
    require(isinstance(documents, list) and len(documents) <= 10, "documents must be a list, max10")
    for document in documents:
        object_keys(document, {"activity_id", "ref"}, "document selection")
        require(document.get("activity_id") in ids, "Document requires a selected parent activity")
        sources.append(json_section(root, document.get("ref"), indexed[document["activity_id"]], project, projects))
    require(type(request.get("registry", False)) is bool, "registry must be boolean")
    if request.get("registry"):
        sources.append(registry_source(projects))
    require(sources, "Empty context")
    require(len({s["source_id"] for s in sources}) == len(sources), "Duplicate source")
    packet = {"schema_version": 2, "project_id": project, "core_revision": revision,
              "scope_revision": scope_revision(rows, projects, project, bool(ids)),
              "request": request, "sources": sources,
              "limits": ["Explicit selection, not a complete entity history or live channel check.",
                         "Event time is not verification time; file modification time is not used.",
                         "Mixed-topic records and claim relevance require Main review.",
                         "This packet restricts delivered context, not the recipient's other tools or filesystem access."]}
    require(len(json.dumps(packet, ensure_ascii=False)) <= MAX_CHARS, "Context exceeds24000characters; select fewer records/fields")
    return packet


def read_records(rows, projects, revision, args):
    queries = args.query if isinstance(args.query, list) else ([args.query] if args.query else [])
    include = getattr(args, "event_type", []) or []
    exclude = getattr(args, "exclude_type", []) or []
    before = getattr(args, "before", None)
    compact = getattr(args, "compact", False)
    require(len(queries) <= 10 and all(isinstance(q, str) and 2 <= len(q.strip()) <= 200 for q in queries),
            "Each query must contain2..200characters; max10aliases")
    require(not set(include) & set(exclude), "Conflicting event-type filters")
    if args.registry:
        require(not queries and not args.activity and not include and not exclude and not before and not args.field,
                "Registry selection cannot mix with activity filters")
        return {"core_revision": revision, "registered_projects": registry_source(projects)["data"],
                "hub": "MAIN (reserved, not a registered project)", "live_checks_performed": False}
    project_known(args.project, projects)
    selected_fields(args.field or DEFAULT_FIELDS)
    require(1 <= args.limit <= 20, "limit must be1..20")
    require(not (args.activity and (queries or include or exclude or before)), "Use search filters or exact activity IDs")
    if args.activity:
        request = {"schema_version": 1, "project_id": args.project, "activity_ids": args.activity,
                   "fields": args.field or DEFAULT_FIELDS}
        packet = build_context(None, rows, projects, revision, request)
        if compact:
            return {"core_revision": revision, "project_id": args.project,
                    "records": compact_records(packet["sources"]), "live_checks_performed": False}
        return packet
    candidates, unscoped, ambiguous = [], 0, []
    for row in rows:
        try:
            project = owner(row)
        except ValueError:
            ambiguous.append(row["activity_id"])
            continue
        unscoped += project is None
        if project == args.project:
            candidates.append(row)
    if include:
        candidates = [r for r in candidates if r["event_type"] in include]
    if exclude:
        candidates = [r for r in candidates if r["event_type"] not in exclude]
    if queries:
        aliases = [q.casefold().strip() for q in queries]
        candidates = [r for r in candidates if any(q in (r["summary"] + "\n" + r["next_action"]).casefold() for q in aliases)]
    if before:
        indexed = {r["activity_id"]: (i, r) for i, r in enumerate(rows)}
        require(before in indexed, "Unknown --before activity")
        require(owner(indexed[before][1]) == args.project, "--before activity is outside project")
        candidates = [r for r in candidates if indexed[r["activity_id"]][0] < indexed[before][0]]
    # Ledger order is recording order; never call the last mention the current status.
    selected = candidates[-args.limit:]
    sources = [activity_source(r, args.project, args.field or DEFAULT_FIELDS) for r in selected]
    result = {"core_revision": revision, "project_id": args.project, "matching_records": len(candidates),
              "omitted_records": len(candidates) - len(selected), "sources": sources,
              "next_before": selected[0]["activity_id"] if len(candidates) > len(selected) else None,
              "unscoped_records_excluded": unscoped,
              "ambiguous_records_excluded": len(ambiguous), "ambiguous_id_sample": ambiguous[:20],
              "live_checks_performed": False, "verified_at": None,
              "notice": "Search candidates in recording order, not an entity status or proof of no reply. Use context for exact IDs."}
    if compact:
        result["records"] = compact_records(result.pop("sources"))
    require(len(json.dumps(result, ensure_ascii=False)) <= MAX_CHARS, "Selection too large; reduce limit/fields")
    return result


def compact_records(sources):
    return [{"activity_id": s["source_id"], "event_at": s["event_at"], **s["data"]} for s in sources]


def validate_claims(root, rows, projects, revision, packet, answer, as_of):
    day = date(as_of)
    require(isinstance(packet, dict) and isinstance(packet.get("request"), dict), "Context request missing")
    rebuilt = build_context(root, rows, projects, revision, packet["request"])
    # Full core hash remains diagnostic. Selected sources, the owning project's
    # entire event history, and an explicitly selected registry must still match.
    comparable = lambda value: {k: v for k, v in value.items() if k != "core_revision"}
    require(comparable(packet) == comparable(rebuilt), "Context changed or stale; rebuild from current canonical sources")
    object_keys(answer, {"claims"}, "answer")
    claims = answer.get("claims")
    require(isinstance(claims, list) and 0 < len(claims) <= 20, "claims must be a nonempty list, max20")
    sources = {s["source_id"]: s for s in rebuilt["sources"]}
    checks = []
    for index, claim in enumerate(claims):
        errors = []
        basis = None
        try:
            object_keys(claim, {"entity", "claim", "source_ids", "event_at", "verified_at", "verification_source_id", "checked_since", "unknowns", "proposed_next_action"}, "claim")
            for key in ("entity", "claim", "proposed_next_action"):
                require(isinstance(claim.get(key), str) and 0 < len(claim[key].strip()) <= 4000, f"{key} required")
            for key in ("event_at", "verified_at", "unknowns"):
                require(key in claim, f"{key} required (use null for unknown dates)")
            require(isinstance(claim["unknowns"], list) and all(isinstance(v, str) for v in claim["unknowns"]), "unknowns must be a list of strings")
            ids = claim.get("source_ids")
            require(isinstance(ids, list) and ids and all(isinstance(i, str) and i in sources for i in ids), "Unknown or out-of-context source ID")
            if claim["event_at"] is not None:
                event = date(claim["event_at"])
                require(event <= day, "Event is after as-of date")
                require(any(sources[i]["event_at"] and sources[i]["event_at"][:10] == str(event) for i in ids), "Event date not supported by cited activity")
            verified = claim["verified_at"]
            check_id = claim.get("verification_source_id")
            if verified is not None:
                verified_day = date(verified)
                require(verified_day <= day, "Check is after as-of date")
                require(isinstance(check_id, str) and check_id in ids, "Dated check requires a cited verification_source_id")
                source = sources[check_id]
                data = source["data"]
                require(source["kind"] == "receipt_section" and isinstance(data, dict), "An activity date does not prove channel freshness")
                require(data.get("checked_at") == verified and isinstance(data.get("source"), str) and data["source"].strip()
                        and isinstance(data.get("verification_scope"), str) and data["verification_scope"].strip(),
                        "Check requires recorded checked_at, source and verification_scope")
                basis = {"source": data["source"], "verification_scope": data["verification_scope"],
                         "recorded_check_age_days": (day - verified_day).days}
            else:
                require(check_id is None, "Unknown verified_at cannot have verification_source_id")
            if claim.get("checked_since") is not None:
                threshold = date(claim["checked_since"])
                require(threshold <= day, "checked_since is after as-of date")
                require(verified is not None and date(verified) >= threshold, "No recorded check meeting checked_since")
        except (ValueError, TypeError) as error:
            errors.append(str(error))
        checks.append({"claim_index": index, "structural_checks_passed": not errors, "errors": errors,
                       "recorded_check_basis": basis, "requires_semantic_review": True})
    return {"structural_checks_passed": all(c["structural_checks_passed"] for c in checks),
            "accepted": False, "requires_semantic_review": True, "as_of": as_of, "checks": checks,
            "unrelated_core_changes": packet.get("core_revision") != revision,
            "notice": "Existence, scope, snapshot and date checks only. Main must check entity relevance, meaning and proposed actions; no external check was performed."}


def load_json(name):
    if name == "-":
        raw = sys.stdin.read(MAX_CHARS * 4 + 1)
    else:
        with Path(name).open() as handle:
            raw = handle.read(MAX_CHARS * 4 + 1)
    require(len(raw) <= MAX_CHARS * 4, "Input JSON too large")
    return json.loads(raw)


def configure(commands):
    read = commands.add_parser("read", help="Bounded recorded evidence; does not infer live status")
    read.add_argument("--project", default="MAIN")
    read.add_argument("--query", action="append", help="Literal alias; repeat for OR matching, no automatic entity linking")
    read.add_argument("--activity", action="append", default=[])
    read.add_argument("--field", action="append")
    read.add_argument("--limit", type=int, default=5)
    read.add_argument("--registry", action="store_true")
    read.add_argument("--compact", action="store_true", help="Flat records without context/source-hash wrappers")
    read.add_argument("--event-type", action="append", help="Include only these exact event types")
    read.add_argument("--exclude-type", action="append", help="Exclude these exact event types")
    read.add_argument("--before", help="Read older records before this activity ID; use next_before for pagination")
    context = commands.add_parser("context", help="Build a narrow context from exact IDs and linked JSON sections")
    context.add_argument("request", help="JSON file or - for stdin")
    validate = commands.add_parser("validate", help="Check answer structure/evidence; semantic acceptance stays with Main")
    validate.add_argument("context")
    validate.add_argument("answer")
    validate.add_argument("--as-of", required=True, help="Explicit ISO date; no hidden freshness threshold")


def dispatch(root, args, rows, projects, revision):
    if args.command == "read":
        return read_records(rows, projects, revision, args)
    if args.command == "context":
        return build_context(root, rows, projects, revision, load_json(args.request))
    return validate_claims(root, rows, projects, revision, load_json(args.context), load_json(args.answer), args.as_of)
