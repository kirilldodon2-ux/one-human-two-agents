"""Behavioral checks use temporary Git repos; no real records change."""
import copy
import csv
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "core_sync.py"
SPEC = importlib.util.spec_from_file_location("core_sync", SCRIPT)
core = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(core)


class CoreSyncTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="core-sync-test-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.run_git("init", "-q")
        self.run_git("config", "user.name", "Core Sync Test")
        self.run_git("config", "user.email", "core-sync@example.invalid")
        self.write(".gitignore", ".runtime/\n")
        self.write("ACTIVITY.csv", core.csv_bytes([], core.ACTIVITY_FIELDS))
        self.write("LEADS.csv", core.csv_bytes([], core.LEAD_FIELDS))
        self.write("CURRENT.md", "# Current\n\nManual context stays here.\n")
        registry = "# Projects\n\n| ID | Project | Document | Chat | Sync |\n|---|---|---|---|---|\n"
        for number in range(1, 5):
            slug = f"project-{number}"
            self.write(f"projects/{slug}/PROJECT.md", f"# Project {number}\n\nDetailed local truth.\n")
            registry += f"| P{number:03d} | Project {number} | [PROJECT.md](projects/{slug}/PROJECT.md) | Local project chat | Shared milestones |\n"
        self.write("PROJECTS.md", registry)
        self.write("POLICY.md", "Local policy.\n")
        self.run_git("add", ".")
        self.run_git("commit", "-qm", "Fixture")
        self.sync = core.CoreSync(self.root)

    def write(self, name, data):
        target = self.root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data.encode() if isinstance(data, str) else data)
        return target

    def run_git(self, *args, check=True):
        result = subprocess.run(["git", "-C", str(self.root), *args], capture_output=True)
        if check:
            self.assertEqual(result.returncode, 0, result.stderr.decode())
        return result.stdout.decode()

    def rows(self, name):
        return list(csv.DictReader(io.StringIO((self.root / name).read_text())))

    def snapshot(self):
        return {name: (self.root / name).read_bytes() for name in core.CORE}

    def packet(self, operation="milestone-1", project="P001", *, lead=False):
        packet = {
            "schema_version": 1,
            "operation_id": operation,
            "project_id": project,
            "activities": [{
                "occurred_at": "2026-10-15T12:00:00+03:00",
                "actor": "Codex",
                "event_type": "milestone",
                "channel": "local",
                "summary": "Local milestone completed",
                "evidence_ref": "projects/project-1/PROJECT.md",
            }],
        }
        if lead:
            packet["leads"] = [{
                "action": "create", "key": "shared-contact",
                "fields": {"company": operation, "website": f"https://{operation}.example.invalid/"},
            }]
            packet["activities"][0]["lead_id"] = "$shared-contact"
        return packet

    def checkpoint(self, name):
        return {"path": name, "expected_sha256": core.sha((self.root / name).read_bytes())}

    def archive_file(self, relative, content="archive"):
        target = self.root.joinpath(*Path(relative).parts)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)
        return target

    def archive_paths(self):
        prefix = f"../output/closing-cards/{self.root.name}"
        return prefix, self.root.parent / "output" / "closing-cards" / self.root.name

    def assert_rejected_unchanged(self, packet, message):
        before, head, index = self.snapshot(), self.run_git("rev-parse", "HEAD"), self.run_git("diff", "--cached", "--binary")
        with self.assertRaisesRegex(core.SyncError, message):
            self.sync.apply(packet)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.run_git("rev-parse", "HEAD"), head)
        self.assertEqual(self.run_git("diff", "--cached", "--binary"), index)
        self.assertFalse(self.sync.active.exists())

    def test_hub_review_survives_unrelated_events_and_is_replaced_by_next_review(self):
        packet = self.packet("main-review", "MAIN")
        packet["activities"][0].update(event_type="operational_review", summary="Outreach reconciled", next_action="Prepare studio follow-ups")
        self.sync.apply(packet)
        current = (self.root / "CURRENT.md").read_text()
        self.assertIn("Hub review · A001", current)
        self.assertIn("Prepare studio follow-ups", current)
        self.assertEqual(current.count("Outreach reconciled"), 1)
        self.sync.apply(self.packet("maintenance", "MAIN"))
        project = self.packet("project-review", "P001")
        project["activities"][0].update(event_type="operational_review", next_action="Project-local task")
        self.sync.apply(project)
        current = (self.root / "CURRENT.md").read_text()
        self.assertIn("Latest recorded event: A003", current)
        self.assertIn("Hub review · A001", current)
        self.assertNotIn("Project-local task", current)
        packet = self.packet("main-review-next", "MAIN")
        packet["activities"][0].update(event_type="operational_review", summary="New review", next_action="Review client response")
        self.sync.apply(packet)
        current = (self.root / "CURRENT.md").read_text()
        self.assertIn("Hub review · A004", current)
        self.assertNotIn("Prepare studio follow-ups", current)
        self.assertEqual(current.count("### Hub review"), 1)
        self.assertEqual(current.count("New review"), 1)
        self.assertIn("Manual context stays here.", current)

    def test_four_processes_allocate_unique_ids_and_retry_once(self):
        processes = []
        for number in range(1, 5):
            packet = self.packet(f"parallel-{number}", f"P{number:03d}", lead=True)
            packet_path = self.root / f"packet-{number}.json"
            packet_path.write_text(json.dumps(packet))
            processes.append(subprocess.Popen(
                [sys.executable, str(SCRIPT), "--root", str(self.root), "apply", str(packet_path)],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            ))
        outputs = []
        for process in processes:
            out, error = process.communicate(timeout=30)
            outputs.append((process, out, error))
        results = []
        for process, out, error in outputs:
            self.assertEqual(process.returncode, 0, error.decode())
            results.append(json.loads(out))
        self.assertEqual({r["activity_ids"][0] for r in results}, {"A001", "A002", "A003", "A004"})
        self.assertEqual({r["created_leads"]["shared-contact"] for r in results}, {"L001", "L002", "L003", "L004"})
        self.assertEqual(len(self.rows("ACTIVITY.csv")), 4)
        self.assertEqual(len(self.rows("LEADS.csv")), 4)
        self.assertEqual(self.run_git("rev-list", "--count", "HEAD").strip(), "5")
        self.assertIn("4 activities; 4 leads; 4 registered projects", (self.root / "CURRENT.md").read_text())
        self.assertIn("Manual context stays here.", (self.root / "CURRENT.md").read_text())
        for number in range(1, 5):
            self.assertTrue(self.sync.apply(self.packet(f"parallel-{number}", f"P{number:03d}", lead=True))["replayed"])
        self.assertEqual(self.run_git("rev-list", "--count", "HEAD").strip(), "5")
        self.assertEqual(self.run_git("status", "--porcelain", "--untracked-files=no"), "")

    def test_optimistic_lead_update_then_stale_retry_changes_nothing(self):
        self.sync.apply(self.packet("contact", lead=True))
        version = self.sync.version("L001")
        update = {"schema_version": 1, "operation_id": "update-contact", "project_id": "P002", "leads": [{
            "action": "update", "lead_id": "L001", "expected_version": version["version"],
            "fields": {"decision_role": "Founder", "do_not_contact": "true"},
        }]}
        self.sync.apply(update)
        self.assertEqual(self.sync.version("L001")["row"]["decision_role"], "Founder")
        stale = copy.deepcopy(update)
        stale["operation_id"] = "stale-contact"
        stale["leads"][0]["fields"]["decision_role"] = "Different role"
        self.assert_rejected_unchanged(stale, "Lead changed since read")

    def test_duplicate_company_website_and_update_rejected(self):
        self.sync.apply(self.packet("contact", lead=True))
        for number, fields in enumerate([
            {"company": "  CONTACT  "},
            {"company": "Other name", "website": "https://www.contact.example.invalid"},
        ]):
            packet = self.packet(f"duplicate-{number}", lead=True)
            packet["leads"][0]["fields"] = fields
            self.assert_rejected_unchanged(packet, "Duplicate lead")
        self.sync.apply(self.packet("second-contact", lead=True))
        packet = {"schema_version": 1, "operation_id": "duplicate-update", "project_id": "P001", "leads": [{
            "action": "update", "lead_id": "L002", "expected_version": self.sync.version("L002")["version"],
            "fields": {"company": "contact"},
        }]}
        self.assert_rejected_unchanged(packet, "Duplicate lead")

    def test_main_without_registration_and_exact_checkpoints(self):
        self.write("POLICY.md", "Updated local policy.\n")
        self.write("projects/project-2/NOTES.md", "Unrelated local work.\n")
        packet = self.packet("main-checkpoint", "MAIN")
        packet["checkpoints"] = [self.checkpoint("POLICY.md")]
        receipt = self.sync.apply(packet)
        changed = set(self.run_git("diff-tree", "--no-commit-id", "--name-only", "-r", receipt["commit"]).splitlines())
        self.assertEqual(changed, {"ACTIVITY.csv", "CURRENT.md", "POLICY.md"})
        self.assertIn("[MAIN] Local milestone", self.rows("ACTIVITY.csv")[0]["summary"])
        self.assertEqual(len(core.registry_rows((self.root / "PROJECTS.md").read_text())), 4)
        self.assertTrue((self.root / "projects/project-2/NOTES.md").exists())

    def test_main_can_checkpoint_only_canonical_shared_skill(self):
        skill = ".agents/skills/creative-web/SKILL.md"
        skill_content = "# Creative web\n"
        self.write(skill, skill_content)
        self.write("projects/project-2/NOTES.md", "Unrelated dirty project work.\n")
        packet = self.packet("main-shared-skill", "MAIN")
        packet["checkpoints"] = [self.checkpoint(skill)]
        receipt = self.sync.apply(packet)
        changed = set(self.run_git("diff-tree", "--no-commit-id", "--name-only", "-r", receipt["commit"]).splitlines())
        self.assertEqual(changed, {"ACTIVITY.csv", "CURRENT.md", skill})
        self.assertEqual(self.run_git("show", f"HEAD:{skill}"), skill_content)
        self.assertEqual(self.run_git("status", "--porcelain"), "?? projects/project-2/NOTES.md\n")

        hidden = ".agents/secrets.md"
        self.write(hidden, "Must remain local.\n")
        traversal = ".agents/skills/creative-web/../creative-web/SKILL.md"
        for project, path, message, operation in [
            ("P001", skill, "belong to this project", "project-cannot-checkpoint-shared-skill"),
            ("MAIN", hidden, "MAIN checkpoints", "main-cannot-checkpoint-hidden-file"),
            ("MAIN", traversal, "Unsafe relative path", "main-cannot-checkpoint-traversal"),
        ]:
            with self.subTest(path=path):
                digest = core.sha(skill_content.encode() if path == traversal else (self.root / path).read_bytes())
                packet = self.packet(operation, project)
                packet["checkpoints"] = [{"path": path, "expected_sha256": digest}]
                self.assert_rejected_unchanged(packet, message)

    def test_main_reference_relocations_touch_only_evidence_and_markdown_destinations(self):
        prefix, archive_root = self.archive_paths()
        self.addCleanup(lambda: __import__("shutil").rmtree(archive_root, ignore_errors=True))
        old = prefix + "/2026-10-15/Prompt.md"
        middle = prefix + "/2026-10-15/README.md"
        final = prefix + "/2026-10-15/archive.md"
        image_old = prefix + "/2026-10-15/session-close.png"
        image_new = prefix + "/2026-10-15/A133.png"
        for path in (middle, final, image_new):
            self.archive_file(path)
        historical = {name: "" for name in core.ACTIVITY_FIELDS}
        historical.update(activity_id="A133", occurred_at="2026-10-15T20:00:00+03:00", actor="Human",
                          event_type="session_close", channel="local", summary="Original historical summary",
                          evidence_ref=f"project:MAIN; {old}; {image_old}", approval_ref="approved as recorded",
                          next_action="Original next action", next_due="2026-10-16")
        self.write("ACTIVITY.csv", core.csv_bytes([historical], core.ACTIVITY_FIELDS))
        self.write("CURRENT.md", f"# Current\n\nManual text {old} stays literal. [closure]({old}) [other]({prefix}/other.md).\n")
        self.run_git("add", "ACTIVITY.csv", "CURRENT.md")
        self.run_git("commit", "-qm", "Historical archive fixture")
        packet = self.packet("archive-relocation", "MAIN")
        packet["activities"][0]["evidence_ref"] = "../output/closing-cards/{activity_id}.png"
        packet["reference_relocations"] = {old: middle, middle: final, image_old: image_new}
        self.sync.apply(packet)

        rows = self.rows("ACTIVITY.csv")
        self.assertEqual(rows[0]["evidence_ref"], f"project:MAIN; {middle}; {image_new}")
        for key in ("occurred_at", "actor", "event_type", "channel", "summary", "approval_ref", "next_action", "next_due"):
            self.assertEqual(rows[0][key], historical[key])
        self.assertEqual(rows[1]["evidence_ref"], "project:MAIN; ../output/closing-cards/A134.png")
        current = (self.root / "CURRENT.md").read_text()
        self.assertIn(f"Manual text {old} stays literal.", current)
        self.assertIn(f"[closure]({middle})", current)
        self.assertIn(f"[other]({prefix}/other.md)", current)
        self.assertIn("## Project sync — generated", current)

    def test_reference_relocations_are_main_only_bounded_and_require_real_targets(self):
        prefix, archive_root = self.archive_paths()
        self.addCleanup(lambda: __import__("shutil").rmtree(archive_root, ignore_errors=True))
        target = prefix + "/2026-10-15/README.md#a133"
        self.archive_file(prefix + "/2026-10-15/README.md")
        archive_root.mkdir(parents=True, exist_ok=True)
        (archive_root / "linked").symlink_to(self.root / "projects", target_is_directory=True)
        cases = [
            ("project-relocation", "P001", {prefix + "/old.md": target}, "MAIN-only"),
            ("traversal-relocation", "MAIN", {prefix + "/../outside.md": target}, "Unsafe archive reference path"),
            ("control-relocation", "MAIN", {prefix + "/bad\n.md": target}, "Control character"),
            ("space-relocation", "MAIN", {prefix + "/bad name.md": target}, "Spaces and semicolons"),
            ("semicolon-relocation", "MAIN", {prefix + "/bad;name.md": target}, "Spaces and semicolons"),
            ("missing-target", "MAIN", {prefix + "/old.md": prefix + "/missing.md"}, "Missing archive target"),
            ("symlink-escape", "MAIN", {prefix + "/old.md": prefix + "/linked/project-1/PROJECT.md"}, "leaves closing-cards"),
            ("no-activity", "MAIN", {prefix + "/old.md": target}, "require a meaningful activity"),
        ]
        for operation, project, mapping, message in cases:
            with self.subTest(operation=operation):
                packet = self.packet(operation, project)
                packet["reference_relocations"] = mapping
                if operation == "no-activity":
                    packet["activities"] = []
                self.assert_rejected_unchanged(packet, message)
        packet = self.packet("too-many-relocations", "MAIN")
        packet["reference_relocations"] = {f"{prefix}/old-{number}.md": target for number in range(33)}
        with self.assertRaisesRegex(core.SyncError, "max 32"):
            core.validate_packet(packet)

    def test_relocations_qualify_only_legacy_prompt_and_readme_evidence_tokens(self):
        prefix, archive_root = self.archive_paths()
        self.addCleanup(lambda: __import__("shutil").rmtree(archive_root, ignore_errors=True))
        image_old = prefix + "/2026-10-15/session-close.png"
        prompt_old = prefix + "/2026-10-15/Prompt.md"
        readme_old = prefix + "/2026-10-15/README.md"
        image_new = prefix + "/2026-10-15/A089.png"
        prompt_new = prefix + "/2026-10-15/PROMPTS.md#a089"
        readme_new = prefix + "/2026-10-15/README.md#a089"
        for path in (image_new, prefix + "/2026-10-15/PROMPTS.md", prefix + "/2026-10-15/README.md"):
            self.archive_file(path)
        historical = {name: "" for name in core.ACTIVITY_FIELDS}
        historical.update(activity_id="A089", occurred_at="2026-10-15", actor="Human", event_type="session_close",
                          channel="local", summary="Original archive facts", evidence_ref=
                          f"project:MAIN; {image_old}; Prompt.md; README.md; AGENTS.md; CURRENT.md; D39")
        self.write("ACTIVITY.csv", core.csv_bytes([historical], core.ACTIVITY_FIELDS))
        self.run_git("add", "ACTIVITY.csv")
        self.run_git("commit", "-qm", "Legacy archive evidence fixture")
        packet = self.packet("legacy-bare-archive-names", "MAIN")
        packet["reference_relocations"] = {image_old: image_new, prompt_old: prompt_new, readme_old: readme_new}
        self.sync.apply(packet)
        rows = self.rows("ACTIVITY.csv")
        self.assertEqual(rows[0]["evidence_ref"], f"project:MAIN; {image_new}; {prompt_new}; {readme_new}; AGENTS.md; CURRENT.md; D39")
        self.assertEqual(rows[0]["summary"], historical["summary"])

    def test_relocation_transaction_recovers_and_replays_with_same_result(self):
        prefix, archive_root = self.archive_paths()
        self.addCleanup(lambda: __import__("shutil").rmtree(archive_root, ignore_errors=True))
        old = prefix + "/2026-10-15/Prompt.md"
        new = prefix + "/2026-10-15/README.md#a133"
        self.archive_file(prefix + "/2026-10-15/README.md")
        historical = {name: "" for name in core.ACTIVITY_FIELDS}
        historical.update(activity_id="A133", occurred_at="2026-10-15", actor="Human", event_type="close",
                          channel="local", summary="Historic", evidence_ref=f"project:MAIN; {old}")
        self.write("ACTIVITY.csv", core.csv_bytes([historical], core.ACTIVITY_FIELDS))
        self.run_git("add", "ACTIVITY.csv")
        self.run_git("commit", "-qm", "Historical archive fixture")
        packet = self.packet("relocation-recovery", "MAIN")
        packet["reference_relocations"] = {old: new}
        real_write = core.atomic_write
        def interrupt_current(path, data):
            if path.name == "CURRENT.md":
                raise OSError("Simulated interruption")
            return real_write(path, data)
        with mock.patch.object(core, "atomic_write", side_effect=interrupt_current):
            with self.assertRaisesRegex(OSError, "Simulated interruption"):
                self.sync.apply(packet)
        recovered = self.sync.recover()
        self.assertEqual(self.rows("ACTIVITY.csv")[0]["evidence_ref"], f"project:MAIN; {new}")
        self.assertTrue(self.sync.apply(packet)["replayed"])
        self.assertEqual(recovered["activity_ids"], ["A134"])

    def test_register_and_checkpoint_new_project_then_checkpoint_only_noop(self):
        path = "projects/new-project/PROJECT.md"
        privacy_path = "projects/new-project/.gitignore"
        self.write(path, "# New project\n\nPrivate project tasks stay here.\n")
        self.write(privacy_path, ".env\nprivate/\nassets/\n")
        packet = {"schema_version": 1, "operation_id": "register-new", "project_id": "NEW001",
                  "register_project": {"name": "New project", "path": "projects/new-project", "chat": "New local chat"},
                  "checkpoints": [self.checkpoint(path), self.checkpoint(privacy_path)]}
        receipt = self.sync.apply(packet)
        self.assertEqual(self.run_git("show", "HEAD:" + path), (self.root / path).read_text())
        self.assertEqual(self.run_git("show", "HEAD:" + privacy_path), (self.root / privacy_path).read_text())
        self.assertIn("NEW001", core.registry_rows((self.root / "PROJECTS.md").read_text()))
        self.assertEqual(self.rows("ACTIVITY.csv"), [])
        before_head = receipt["commit"]
        noop = {"schema_version": 1, "operation_id": "unchanged-checkpoint", "project_id": "NEW001", "checkpoints": [self.checkpoint(path)]}
        self.assertIsNone(self.sync.apply(noop)["commit"])
        self.assertEqual(self.run_git("rev-parse", "HEAD").strip(), before_head)

    def test_privacy_checkpoints_allow_only_root_gitignore_and_reject_ignored_files(self):
        self.write(".gitignore", ".runtime/\n*.local\n")
        packet = self.packet("main-privacy", "MAIN")
        packet["checkpoints"] = [self.checkpoint(".gitignore")]
        self.sync.apply(packet)
        self.assertEqual(self.run_git("show", "HEAD:.gitignore"), (self.root / ".gitignore").read_text())
        self.write("projects/project-1/.gitignore", ".env\nIGNORED.md\n")
        packet = self.packet("project-privacy")
        packet["checkpoints"] = [self.checkpoint("projects/project-1/.gitignore")]
        self.sync.apply(packet)
        for path, message in [
            ("projects/project-1/.env", "Only project Markdown"),
            ("projects/project-1/IGNORED.md", "Ignored checkpoint"),
            ("projects/project-1/nested/.gitignore", "Only project Markdown"),
        ]:
            with self.subTest(path=path):
                self.write(path, "Local data.\n")
                packet = self.packet("private-file-rejected")
                packet["checkpoints"] = [self.checkpoint(path)]
                self.assert_rejected_unchanged(packet, message)

    def interrupted_apply(self, operation="interrupted"):
        real_write = core.atomic_write
        def stop_before_current(path, data):
            if path.name == "CURRENT.md":
                raise OSError("Simulated interruption")
            return real_write(path, data)
        packet = self.packet(operation, lead=True)
        with mock.patch.object(core, "atomic_write", side_effect=stop_before_current):
            with self.assertRaisesRegex(OSError, "Simulated interruption"):
                self.sync.apply(packet)
        self.assertTrue(self.sync.status()["pending"])
        self.assertEqual(len(self.rows("ACTIVITY.csv")), 1)
        return packet

    def test_interrupted_multifile_write_recovers_and_retry_does_not_duplicate(self):
        packet = self.interrupted_apply()
        recovered = core.CoreSync(self.root).recover()
        self.assertEqual(recovered["activity_ids"], ["A001"])
        self.assertEqual(recovered["created_leads"], {"shared-contact": "L001"})
        self.assertFalse(self.sync.status()["pending"])
        self.assertTrue(self.sync.apply(packet)["replayed"])
        self.assertEqual(len(self.rows("ACTIVITY.csv")), 1)
        self.assertEqual(self.run_git("rev-list", "--count", "HEAD").strip(), "2")

    def test_interrupted_recovery_fails_closed_on_third_party_bytes(self):
        original_current = (self.root / "CURRENT.md").read_bytes()
        self.interrupted_apply()
        self.write("CURRENT.md", "# Current\nThird-party change.\n")
        before = self.snapshot()
        with self.assertRaisesRegex(core.SyncError, "Recovery conflict"):
            self.sync.recover()
        self.assertEqual(self.snapshot(), before)
        self.write("CURRENT.md", original_current)
        self.sync.recover()

    def test_git_failure_retry_does_not_duplicate_and_foreign_stage_blocks(self):
        packet = self.packet("git-failed", lead=True)
        real_git = core.git
        def fail_commit(root, *args, **kwargs):
            if "commit" in args:
                raise core.SyncError("Simulated Git failure")
            return real_git(root, *args, **kwargs)
        with mock.patch.object(core, "git", side_effect=fail_commit):
            with self.assertRaisesRegex(core.SyncError, "Simulated Git failure"):
                self.sync.apply(packet)
        self.write("foreign.md", "Other agent's staged work.\n")
        self.run_git("add", "foreign.md")
        before = self.snapshot()
        with self.assertRaisesRegex(core.SyncError, "unrelated staged"):
            self.sync.recover()
        self.assertEqual(before, self.snapshot())
        self.run_git("reset", "--", "foreign.md")
        result = self.sync.apply(packet)
        self.assertTrue(result["replayed"])
        self.assertEqual(len(self.rows("ACTIVITY.csv")), 1)
        self.assertEqual(len(self.rows("LEADS.csv")), 1)
        self.assertNotIn("foreign.md", self.run_git("show", "--format=", "--name-only", "HEAD"))

    def test_configured_hook_rejection_is_respected_and_recoverable(self):
        hooks = self.root / ".git" / "configured-hooks"
        hooks.mkdir()
        hook = hooks / "pre-commit"
        hook.write_text("#!/bin/sh\necho 'Fixture hook rejected commit' >&2\nexit 1\n")
        hook.chmod(0o755)
        self.run_git("config", "core.hooksPath", str(hooks))
        packet = self.packet("hook-rejected", lead=True)
        with self.assertRaisesRegex(core.SyncError, "Fixture hook rejected commit"):
            self.sync.apply(packet)
        self.assertTrue(self.sync.status()["pending"])
        self.assertEqual(self.run_git("rev-list", "--count", "HEAD").strip(), "1")
        hook.write_text("#!/bin/sh\nexit 0\n")
        result = self.sync.recover()
        self.assertIsNotNone(result["commit"])
        self.assertEqual(self.run_git("log", "-1", "--format=%(trailers:key=Co-Authored-By,valueonly)").strip(),
                         "Codex <codex@noreply.local>")
        self.assertEqual(len(self.rows("ACTIVITY.csv")), 1)
        self.assertEqual(len(self.rows("LEADS.csv")), 1)
        self.assertTrue(self.sync.apply(packet)["replayed"])

    def test_crash_after_commit_before_receipt_recovers_without_second_commit(self):
        packet = self.packet("receipt-interrupted", lead=True)
        real_save = core.save_json
        def stop_receipt(path, value):
            if path.parent.name == "receipts":
                raise OSError("Receipt interrupted")
            return real_save(path, value)
        with mock.patch.object(core, "save_json", side_effect=stop_receipt):
            with self.assertRaisesRegex(OSError, "Receipt interrupted"):
                self.sync.apply(packet)
        head = self.run_git("rev-parse", "HEAD").strip()
        self.assertTrue(self.sync.status()["pending"])
        self.assertEqual(self.sync.recover()["commit"], head)
        self.assertEqual(self.run_git("rev-list", "--count", "HEAD").strip(), "2")
        self.assertTrue(self.sync.apply(packet)["replayed"])

    def test_head_movement_blocks_recovery_before_any_writes(self):
        packet = self.packet("head-interrupted", lead=True)
        real_write = core.atomic_write
        def stop_first_core(path, data):
            if path.name == "ACTIVITY.csv":
                raise OSError("Stop before any core writes")
            return real_write(path, data)
        with mock.patch.object(core, "atomic_write", side_effect=stop_first_core):
            with self.assertRaises(OSError):
                self.sync.apply(packet)
        self.write("other.md", "Unrelated local commit.\n")
        self.run_git("add", "other.md")
        self.run_git("commit", "-qm", "Other work")
        before = self.snapshot()
        with self.assertRaisesRegex(core.SyncError, "HEAD moved"):
            self.sync.recover()
        self.assertEqual(before, self.snapshot())

    def test_exact_commit_excludes_foreign_staging_that_races_final_check(self):
        real_git = core.git
        self.write("foreign.md", "Other work.\n")
        def race_before_commit(root, *args, **kwargs):
            if "commit" in args:
                self.run_git("add", "foreign.md")
            return real_git(root, *args, **kwargs)
        with mock.patch.object(core, "git", side_effect=race_before_commit):
            self.sync.apply(self.packet("racing-stage"))
        self.assertNotIn("foreign.md", self.run_git("show", "--format=", "--name-only", "HEAD"))
        self.assertEqual(self.run_git("diff", "--cached", "--name-only").strip(), "foreign.md")

    def test_stale_bad_foreign_and_symlink_payloads_write_nothing(self):
        cases = []
        invalid = self.packet("invalid-version")
        invalid["schema_version"] = 2
        cases.append((invalid, "schema_version"))
        invalid = self.packet("unknown-key")
        invalid["unexpected"] = "reject"
        cases.append((invalid, "Unknown packet keys"))
        invalid = self.packet("unknown-project", "UNKNOWN")
        cases.append((invalid, "Register project"))
        for operation, path, digest, message in [
            ("foreign-path", "projects/project-2/PROJECT.md", None, "belong to this project"),
            ("stale-checkpoint", "projects/project-1/PROJECT.md", "0" * 64, "Checkpoint changed"),
            ("traversal", "projects/project-1/../project-2/PROJECT.md", "0" * 64, "Unsafe relative path"),
        ]:
            invalid = self.packet(operation)
            invalid["checkpoints"] = [{"path": path, "expected_sha256": digest or core.sha((self.root / path).read_bytes())}]
            cases.append((invalid, message))
        outside = self.root.parent / (self.root.name + "-outside.md")
        outside.write_text("External file.\n")
        self.addCleanup(outside.unlink)
        (self.root / "projects/project-1/LINK.md").symlink_to(outside)
        invalid = self.packet("symlink")
        invalid["checkpoints"] = [{"path": "projects/project-1/LINK.md", "expected_sha256": core.sha(outside.read_bytes())}]
        cases.append((invalid, "Symlink path"))
        for packet, message in cases:
            with self.subTest(operation=packet["operation_id"]):
                self.assert_rejected_unchanged(packet, message)

    def test_preexisting_stage_and_dirty_core_rejected(self):
        self.write("POLICY.md", "Staged other work.\n")
        self.run_git("add", "POLICY.md")
        self.assert_rejected_unchanged(self.packet("pre-staged"), "preexisting staged")
        self.run_git("reset", "--", "POLICY.md")
        self.write("CURRENT.md", "# Current\nUncommitted core edit.\n")
        self.assert_rejected_unchanged(self.packet("dirty-core"), "Uncommitted shared-core")

    def test_claude_actor_is_preserved_in_a_committed_activity(self):
        packet = self.packet("claude-milestone", "MAIN")
        packet["activities"][0]["actor"] = "Claude"

        receipt = self.sync.apply(packet)

        self.assertEqual(self.rows("ACTIVITY.csv")[0]["actor"], "Claude")
        self.assertEqual(receipt["commit"], self.run_git("rev-parse", "HEAD").strip())

    def test_co_authors_follow_only_activities_added_by_this_packet(self):
        for operation, actors, expected in (
            ("claude-only", ["Claude"], ["Claude <noreply@anthropic.com>"]),
            ("human-and-work", ["Human", "Work"], []),
            ("mixed", ["Codex", "Claude", "Codex", "Human"], [
                "Claude <noreply@anthropic.com>", "Codex <codex@noreply.local>",
            ]),
        ):
            with self.subTest(operation=operation):
                packet = self.packet(operation, "MAIN")
                packet["activities"] = [dict(packet["activities"][0], actor=actor) for actor in actors]
                receipt = self.sync.apply(packet)
                trailers = self.run_git("show", "-s", "--format=%(trailers:key=Co-Authored-By,valueonly)",
                                         receipt["commit"])
                self.assertEqual(trailers.strip().splitlines(), expected)

    def test_invalid_actor_and_dates_write_nothing(self):
        for field, value, message in [
            ("actor", "Test project agent", "actor must be"),
            ("occurred_at", "2026-02-30", "Invalid occurred_at"),
            ("occurred_at", "2026-10-15T12:00:00", "timezone-bearing"),
            ("occurred_at", "2026-10-15T12:00:00+24:00", "Invalid occurred_at"),
            ("occurred_at", "2026-10-15T12:00:00+03:99", "timezone-bearing"),
            ("next_due", "tomorrow", "ISO date"),
            ("next_due", "2026-02-30", "Invalid next_due"),
        ]:
            with self.subTest(field=field, value=value):
                packet = self.packet("invalid-activity")
                packet["activities"][0][field] = value
                self.assert_rejected_unchanged(packet, message)
        packet = self.packet("date-only")
        packet["activities"][0].update(occurred_at="2026-10-15", next_due="2026-10-16", actor="Human")
        self.sync.apply(packet)
        packet = self.packet("utc-timestamp")
        packet["activities"][0].update(occurred_at="2026-10-15T12:00:00Z", actor="Work")
        self.sync.apply(packet)

    def test_operation_id_cannot_be_reused_for_different_packet_or_mode(self):
        packet = self.packet("stable-retry")
        self.sync.apply(packet)
        changed = copy.deepcopy(packet)
        changed["activities"][0]["summary"] = "Different event"
        self.assert_rejected_unchanged(changed, "different packet/mode")
        with self.assertRaisesRegex(core.SyncError, "different packet/mode"):
            self.sync.apply(packet, commit=False)

    def test_replay_in_fresh_clone_is_recognised_from_git(self):
        # Audit F11 (14.12.2026): receipts are local; a clone must still not write a duplicate.
        packet = self.packet("clone-replay", lead=True)
        first = self.sync.apply(packet)
        clone = Path(self.temporary.name + "-clone")
        self.addCleanup(lambda: subprocess.run(["rm", "-rf", str(clone)]))
        subprocess.run(["git", "clone", "-q", "--no-local", str(self.root), str(clone)], check=True)
        subprocess.run(["git", "-C", str(clone), "config", "user.name", "Clone"], check=True)
        subprocess.run(["git", "-C", str(clone), "config", "user.email", "clone@example.invalid"], check=True)
        other = core.CoreSync(clone)
        replay = other.apply(packet)
        self.assertTrue(replay["replayed"])
        self.assertEqual(replay["source"], "git")
        self.assertEqual(replay["activity_ids"], first["activity_ids"])
        self.assertEqual(replay["created_lead_ids"], sorted(first["created_leads"].values()))
        rows = list(csv.DictReader(io.StringIO((clone / "ACTIVITY.csv").read_text())))
        self.assertEqual(len(rows), 1)
        self.assertTrue(other.apply(packet)["replayed"])  # now answered by the local receipt
        changed = copy.deepcopy(packet)
        changed["activities"][0]["summary"] = "Different event"
        with self.assertRaisesRegex(core.SyncError, "different packet/mode"):
            other.apply(changed)
        with self.assertRaisesRegex(core.SyncError, "different packet/mode"):
            other.apply(packet, commit=False)

    def test_trailer_words_in_message_body_are_not_a_replay(self):
        # Audit F11 boundary: only a real trailer marks a committed sync.
        self.run_git("commit", "-q", "--allow-empty", "-m", "Note\n\nCore-Sync-Operation: body-only\nwas mentioned here.\n\nSigned-off-by: Someone <x@example.invalid>")
        result = self.sync.apply(self.packet("body-only"))
        self.assertFalse(result.get("replayed", False))
        self.assertEqual(len(self.rows("ACTIVITY.csv")), 1)

    def test_reverted_sync_fails_closed(self):
        # Audit F11 boundary: a reverted sync must not be answered as already written.
        packet = self.packet("reverted")
        self.sync.apply(packet)
        self.run_git("revert", "--no-edit", "HEAD")
        self.sync.receipt("reverted").unlink()
        with self.assertRaisesRegex(core.SyncError, "not in the core files"):
            self.sync.apply(packet)
        self.assertEqual(len(self.rows("ACTIVITY.csv")), 0)

    def test_shallow_clone_fails_closed(self):
        # Audit F11 boundary: a shallow clone may hide the earlier sync, so it must not write a duplicate.
        packet = self.packet("shallow-early")
        self.sync.apply(packet)
        self.sync.apply(self.packet("shallow-late"))
        clone = Path(self.temporary.name + "-shallow")
        self.addCleanup(lambda: subprocess.run(["rm", "-rf", str(clone)]))
        subprocess.run(["git", "clone", "-q", "--depth", "1", "file://" + str(self.root), str(clone)], check=True)
        other = core.CoreSync(clone)
        with self.assertRaisesRegex(core.SyncError, "Shallow clone"):
            other.apply(packet)
        self.assertEqual(len(list(csv.DictReader(io.StringIO((clone / "ACTIVITY.csv").read_text())))), 2)

    def test_tag_and_project_ref_are_added_once(self):
        # Audit F9 (14.12.2026): a summary or evidence that already carries the tag keeps a single copy.
        packet = self.packet("tagged-once")
        packet["activities"][0]["summary"] = "[P001] Already tagged"
        packet["activities"][0]["evidence_ref"] = "project:P001; projects/project-1/PROJECT.md"
        self.sync.apply(packet)
        row = self.rows("ACTIVITY.csv")[-1]
        self.assertEqual(row["summary"], "[P001] Already tagged")
        self.assertEqual(row["evidence_ref"], "project:P001; projects/project-1/PROJECT.md")
        plain = self.packet("tagged-plain")
        self.sync.apply(plain)
        row = self.rows("ACTIVITY.csv")[-1]
        self.assertEqual(row["summary"], "[P001] Local milestone completed")
        self.assertEqual(row["evidence_ref"], "project:P001; projects/project-1/PROJECT.md")

    def test_cli_help_status_row_version_and_json_error(self):
        self.sync.apply(self.packet("cli-lead", lead=True))
        for args in [["--help"], ["status"], ["row-version", "L001"]]:
            result = subprocess.run([sys.executable, str(SCRIPT), "--root", str(self.root), *args], capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr.decode())
            if args == ["status"]:
                self.assertFalse(json.loads(result.stdout)["pending"])
            if args[0] == "row-version":
                self.assertEqual(json.loads(result.stdout)["version"], self.sync.version("L001")["version"])
        result = subprocess.run([sys.executable, str(SCRIPT), "--root", str(self.root), "apply", "-"], input=b"{}", capture_output=True)
        self.assertEqual(result.returncode, 2)
        self.assertIn("error", json.loads(result.stderr))


if __name__ == "__main__":
    unittest.main()
