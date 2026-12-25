"""Read/validation regression scenarios; synthetic data, no external services."""
import copy
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
SPEC = importlib.util.spec_from_file_location("core_read", SCRIPTS / "core_read.py")
read = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(read)


class CoreReadTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.root = self.base / "kernel"
        self.root.mkdir()
        self.ref = "../output/research-brief/status.json#marlo_check"
        self.receipt = self.base / "output/research-brief/status.json"
        self.receipt.parent.mkdir(parents=True)
        self.receipt.write_text(json.dumps({
            "marlo_check": {"checked_at": "2026-10-30", "source": "Human",
                             "verification_scope": "Human-reported check", "result": "No new reply"},
            "other_client": {"contact": "do-not-include@example.invalid"}}))
        def activity(identifier, project, summary, evidence=""):
            return {"activity_id": identifier, "occurred_at": "2026-10-26", "actor": "Codex",
                    "lead_id": "", "event_type": "client_reply_received", "channel": "message / Human screenshot",
                    "summary": f"[{project}] {summary}", "evidence_ref": f"project:{project}; {evidence}",
                    "approval_ref": "not requested", "next_action": "Wait for decision", "next_due": ""}
        self.rows = [activity("A354", "MAIN", "Marlo compares candidates"),
                     activity("A355", "KITE001", "Kite project"),
                     activity("A397", "MAIN", "Marlo: Human checked today; no new reply", self.ref)]
        self.rows[-1]["occurred_at"] = "2026-10-30"
        self.projects = {"KITE001": (3, "projects/kite"), "MOTH001": (4, "projects/moth")}
        self.request = {"schema_version": 1, "project_id": "MAIN", "activity_ids": ["A354", "A397"],
                        "fields": ["summary", "channel", "next_action"],
                        "documents": [{"activity_id": "A397", "ref": self.ref}]}
        self.claim = {"entity": "Marlo / Tallow", "claim": "Selection pending; Human reports no new reply",
                      "source_ids": ["A354", self.ref], "event_at": "2026-10-26", "verified_at": "2026-10-30",
                      "verification_source_id": self.ref, "checked_since": "2026-10-30",
                      "unknowns": ["Selection outcome"], "proposed_next_action": "Wait for decision"}

    def context(self, request=None):
        return read.build_context(self.root, self.rows, self.projects, "revision1", request or self.request)

    def validate(self, claim=None, packet=None, revision="revision1", as_of="2026-10-30"):
        return read.validate_claims(self.root, self.rows, self.projects, revision,
                                    packet or self.context(), {"claims": [claim or self.claim]}, as_of)

    def test_context_has_only_selected_fields_and_json_object(self):
        packet = self.context()
        self.assertEqual(len(packet["sources"]), 3)
        output = json.dumps(packet)
        for excluded in ("Kite project", "not requested", "do-not-include@example.invalid"):
            self.assertNotIn(excluded, output)
        self.assertNotIn("approval_ref", packet["sources"][0]["data"])
        self.assertEqual(packet["sources"][0]["event_at"], "2026-10-26")

    def test_wrong_project_activity_and_missing_id_are_rejected(self):
        for identifier, expected in (("A355", "outside project"), ("A999", "Unknown activity")):
            with self.subTest(identifier=identifier):
                request = dict(self.request, activity_ids=[identifier], documents=[])
                with self.assertRaisesRegex(ValueError, expected):
                    self.context(request)

    def test_no_entity_link_is_invented_from_unassigned_or_conflicting_row(self):
        self.rows[0]["summary"] = "Marlo unscoped legacy event"
        self.rows[0]["evidence_ref"] = "old.png"
        with self.assertRaisesRegex(ValueError, "unknown ownership"):
            self.context()
        self.rows[0]["summary"] = "[MAIN] Marlo"
        self.rows[0]["evidence_ref"] = "project:KITE001; evidence"
        with self.assertRaisesRegex(ValueError, "Conflicting"):
            self.context()

    def test_unlinked_receipt_is_not_opened(self):
        request = copy.deepcopy(self.request)
        request["documents"][0]["ref"] = self.ref.replace("marlo_check", "other_client")
        with self.assertRaisesRegex(ValueError, "exact evidence_ref"):
            self.context(request)

    def test_linked_receipt_file_allows_an_explicit_section_without_following_other_fields(self):
        self.rows[-1]["evidence_ref"] = "project:MAIN; " + self.ref.split("#")[0]
        packet = self.context()
        self.assertEqual(packet["sources"][-1]["data"]["source"], "Human")
        self.assertNotIn("other_client", json.dumps(packet))

    def test_related_project_reference_is_not_ownership(self):
        self.rows[0]["evidence_ref"] = "project:MAIN; project:KITE001"
        self.assertEqual(self.context()["sources"][0]["project_id"], "MAIN")

    def test_escaping_absolute_private_and_symlink_receipts_fail(self):
        for path in ("../output/research-brief/../../outside.json#part",
                     "../output/research-brief//tmp/outside.json#part",
                     "../output/research-brief/private/test.json#part",
                     "projects/kite/secret.json#part"):
            with self.subTest(path=path):
                self.rows[-1]["evidence_ref"] = f"project:MAIN; {path}"
                request = copy.deepcopy(self.request)
                request["documents"][0]["ref"] = path
                with self.assertRaises(ValueError):
                    self.context(request)
        link = self.receipt.parent / "link.json"
        link.symlink_to(self.receipt)
        self.rows[-1]["evidence_ref"] = "project:MAIN; ../output/research-brief/link.json#marlo_check"
        request["documents"][0]["ref"] = "../output/research-brief/link.json#marlo_check"
        with self.assertRaisesRegex(ValueError, "symlink"):
            self.context(request)

    def test_context_cannot_expand_silently_or_include_contact_fields(self):
        for request in (dict(self.request, fields=["approval_ref"]),
                        dict(self.request, activity_ids=["A354"] * 21)):
            with self.assertRaises(ValueError):
                self.context(request)
        self.rows[0]["summary"] = "[MAIN] " + "x" * read.MAX_CHARS
        with self.assertRaisesRegex(ValueError, "exceeds"):
            self.context()

    def test_registry_counts_two_projects_and_separates_hub(self):
        request = {"schema_version": 1, "project_id": "MAIN", "registry": True}
        source = self.context(request)["sources"][0]
        self.assertEqual([p["project_id"] for p in source["data"]], ["KITE001", "MOTH001"])
        self.assertNotIn("MAIN", [p["project_id"] for p in source["data"]])

    def test_dated_human_check_keeps_attribution_and_still_needs_review(self):
        result = self.validate()
        self.assertTrue(result["structural_checks_passed"])
        self.assertFalse(result["accepted"])
        self.assertTrue(result["requires_semantic_review"])
        basis = result["checks"][0]["recorded_check_basis"]
        self.assertEqual(basis["source"], "Human")
        self.assertEqual(basis["recorded_check_age_days"], 0)

    def test_event_date_never_becomes_a_channel_check(self):
        claim = dict(self.claim, source_ids=["A397"], event_at="2026-10-30", verification_source_id="A397")
        result = self.validate(claim)
        self.assertFalse(result["structural_checks_passed"])
        self.assertIn("does not prove channel freshness", result["checks"][0]["errors"][0])

    def test_unknown_is_allowed_but_cannot_meet_freshness_requirement(self):
        claim = dict(self.claim, source_ids=["A354"], verified_at=None, verification_source_id=None, checked_since=None)
        self.assertTrue(self.validate(claim)["structural_checks_passed"])
        claim["checked_since"] = "2026-10-30"
        self.assertFalse(self.validate(claim)["structural_checks_passed"])

    def test_wrong_date_future_date_and_outside_packet_id_fail(self):
        for changed in ({"event_at": "2026-10-25"}, {"verified_at": "2026-10-31"},
                        {"source_ids": ["A355"]}, {"checked_since": "2026-10-31"}):
            with self.subTest(changed=changed):
                self.assertFalse(self.validate(dict(self.claim, **changed))["structural_checks_passed"])
        with self.assertRaisesRegex(ValueError, "ISO date"):
            self.validate(as_of="today")

    def test_tampered_packet_changed_source_and_new_project_event_fail(self):
        packet = self.context()
        tampered = copy.deepcopy(packet)
        tampered["sources"][0]["data"]["summary"] = "Fabricated order"
        with self.assertRaisesRegex(ValueError, "changed or stale"):
            self.validate(packet=tampered)
        old_format = copy.deepcopy(packet)
        old_format["schema_version"] = 1
        old_format.pop("scope_revision")
        with self.assertRaisesRegex(ValueError, "changed or stale"):
            self.validate(packet=old_format)
        next_event = dict(self.rows[-1], activity_id="A398", summary="[MAIN] New reply recorded")
        self.rows.append(next_event)
        with self.assertRaisesRegex(ValueError, "changed or stale"):
            self.validate(packet=packet, revision="revision2")
        self.rows.pop()
        self.rows[0]["next_action"] = "New authoritative action"
        with self.assertRaisesRegex(ValueError, "changed or stale"):
            self.validate(packet=packet)

    def test_foreign_project_changes_do_not_invalidate_main_packet(self):
        packet = self.context()
        self.rows[1]["summary"] = "[KITE001] Unrelated project update"
        self.rows.append(dict(self.rows[1], activity_id="A398"))
        self.projects["NEW001"] = (5, "projects/new")
        result = self.validate(packet=packet, revision="revision2")
        self.assertTrue(result["structural_checks_passed"])
        self.assertTrue(result["unrelated_core_changes"])

    def test_selected_receipt_change_invalidates_even_without_ledger_change(self):
        packet = self.context()
        data = json.loads(self.receipt.read_text())
        data["marlo_check"]["result"] = "New authoritative receipt content"
        self.receipt.write_text(json.dumps(data))
        with self.assertRaisesRegex(ValueError, "changed or stale"):
            self.validate(packet=packet)

    def test_selected_registry_change_invalidates_registry_packet(self):
        request = {"schema_version": 1, "project_id": "MAIN", "registry": True}
        packet = self.context(request)
        self.projects["NEW001"] = (5, "projects/new")
        with self.assertRaisesRegex(ValueError, "changed or stale"):
            self.validate(packet=packet)

    def test_search_aliases_filters_compact_and_cursor_find_original_events(self):
        class Args:
            registry = False
            project = "MAIN"
            query = ["Marl", "Tallow"]
            activity = []
            field = ["summary"]
            limit = 1
            exclude_type = ["operational_review"]
            event_type = []
            compact = True
            before = None
        self.rows[-1]["event_type"] = "operational_review"
        extra = dict(self.rows[0], activity_id="A398", summary="[MAIN] Tallow update")
        self.rows.append(extra)
        result = read.read_records(self.rows, self.projects, "revision1", Args())
        self.assertEqual(result["matching_records"], 2)
        self.assertEqual(result["next_before"], "A398")
        self.assertEqual(result["records"][0]["activity_id"], "A398")
        self.assertNotIn("sources", result)
        self.assertNotIn("sha256", json.dumps(result))
        args = Args()
        args.before = result["next_before"]
        older = read.read_records(self.rows, self.projects, "revision1", args)
        self.assertEqual(older["records"][0]["activity_id"], "A354")
        self.assertIsNone(older["next_before"])
        args.before = "A355"
        with self.assertRaisesRegex(ValueError, "outside project"):
            read.read_records(self.rows, self.projects, "revision1", args)

    def test_conflicting_filters_and_empty_alias_are_rejected(self):
        class Args:
            registry = False
            project = "MAIN"
            query = ["Marlo", " "]
            activity = []
            field = None
            limit = 1
            exclude_type = []
            event_type = []
            compact = False
            before = None
        with self.assertRaisesRegex(ValueError, "query"):
            read.read_records(self.rows, self.projects, "revision1", Args())
        args = Args()
        args.query = []
        args.event_type = args.exclude_type = ["client_reply_received"]
        with self.assertRaisesRegex(ValueError, "Conflicting"):
            read.read_records(self.rows, self.projects, "revision1", args)

    def test_search_returns_candidates_without_claiming_status(self):
        class Args:
            registry = False
            project = "MAIN"
            query = "Marlo"
            activity = []
            field = None
            limit = 1
        result = read.read_records(self.rows, self.projects, "revision1", Args())
        self.assertEqual(result["matching_records"], 2)
        self.assertEqual(result["omitted_records"], 1)
        self.assertIsNone(result["verified_at"])
        self.assertFalse(result["live_checks_performed"])
        self.rows[0]["evidence_ref"] = "project:KITE001"
        result = read.read_records(self.rows, self.projects, "revision1", Args())
        self.assertEqual(result["ambiguous_records_excluded"], 1)
        self.assertEqual(result["matching_records"], 1)

    def test_real_cli_reads_without_modifying_canonical_files_and_rejects_pending(self):
        spec = importlib.util.spec_from_file_location("fixture_core_sync", SCRIPTS / "core_sync.py")
        core = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(core)
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        registry = "| ID | Project | Document | Chat | Sync |\n|---|---|---|---|---|\n"
        for project, (_, path) in self.projects.items():
            registry += f"| {project} | Example | [PROJECT.md]({path}/PROJECT.md) | Chat | sync |\n"
        (self.root / "ACTIVITY.csv").write_bytes(core.csv_bytes(self.rows, core.ACTIVITY_FIELDS))
        (self.root / "PROJECTS.md").write_text(registry)
        before = {p.name: p.read_bytes() for p in self.root.glob("*.csv")}
        before["PROJECTS.md"] = (self.root / "PROJECTS.md").read_bytes()
        def run(*args):
            return subprocess.run([sys.executable, str(SCRIPTS / "core_sync.py"), "--root", str(self.root), *args], capture_output=True)
        result = run("read", "--registry")
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.assertEqual(len(json.loads(result.stdout)["registered_projects"]), 2)
        request = self.base / "request.json"
        request.write_text(json.dumps(self.request))
        result = run("context", str(request))
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        packet = self.base / "context.json"
        packet.write_bytes(result.stdout)
        answer = self.base / "answer.json"
        answer.write_text(json.dumps({"claims": [self.claim]}))
        self.assertEqual(run("validate", str(packet), str(answer), "--as-of", "2026-10-30").returncode, 0)
        answer.write_text(json.dumps({"claims": [dict(self.claim, source_ids=["A355"])]}))
        self.assertEqual(run("validate", str(packet), str(answer), "--as-of", "2026-10-30").returncode, 2)
        (self.root / ".runtime/active.json").write_text("{}")
        result = run("read", "--registry")
        self.assertEqual(result.returncode, 2)
        self.assertIn("Pending transaction", result.stderr.decode())
        self.assertEqual(before, {name: (self.root / name).read_bytes() for name in before})


if __name__ == "__main__":
    unittest.main()
