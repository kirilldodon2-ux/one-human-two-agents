"""The demo is a test too: it stops with an error when a row is lost, doubled or written over a hand edit."""
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

class PlayTest(unittest.TestCase):
    def test_the_invented_studio_plays_to_the_end(self):
        run = subprocess.run([sys.executable, "-B", str(ROOT / "play.py")], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)
        for line in ("12 rows, 12 different numbers", "there are still 12 rows", "Refused:", "paper-kite", "One human, two agents"):
            self.assertIn(line, run.stdout)
        self.assertNotIn("- hall ", run.stdout)

    def test_the_starter_takes_its_first_entry(self):
        with tempfile.TemporaryDirectory() as folder:
            hall = Path(folder).resolve() / "hall"
            shutil.copytree(ROOT / "starter", hall)
            shutil.copytree(ROOT / "scripts", hall / "scripts", ignore=shutil.ignore_patterns("__pycache__"))
            shutil.copytree(hall / "projects/_template", hall / "projects/kite")
            for command in (["init", "-q"], ["config", "user.name", "T"], ["config", "user.email", "t@example.com"], ["add", "-A"], ["commit", "-qm", "Open"]):
                subprocess.run(["git", "-C", str(hall), *command], check=True, capture_output=True)
            run = subprocess.run([sys.executable, "-B", "scripts/core_sync.py", "apply", "first-packet.json"], cwd=hall, capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertEqual(json.loads(run.stdout)["activity_ids"], ["A001"])
            self.assertIn("Paper Kite", (hall / "PROJECTS.md").read_text())


if __name__ == "__main__":
    unittest.main()
