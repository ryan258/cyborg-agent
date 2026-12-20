"""Synthetic persistence regressions. Never opens a live session or provider."""
import contextlib
from dataclasses import asdict
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import cyborg_agent as agent
import cyborg_support as support


class PersistenceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="cyborg-persistence-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.blog = self.root / "blog"
        self.blog.mkdir()
        self.session = self.root / "session"
        self.work = self.root / "work"
        work_root = patch.object(agent, "resolve_cyborg_work_root", return_value=self.work)
        work_root.start()
        self.addCleanup(work_root.stop)
        self.state = agent.SessionState(session_id="synthetic-session", version=agent.SESSION_VERSION,
                                        created_at="synthetic", updated_at="synthetic", blog_root=str(self.blog),
                                        session_dir=str(self.session), cwd=str(self.root), source_text="PRESERVE INPUT")
        self.instance = agent.CyborgAgent(self.state, ai_client=None, interactive=False)

    def save_fixture(self, root, session_id):
        session = root / session_id
        session.mkdir(parents=True)
        data = asdict(self.state)
        data.update(session_id=session_id, session_dir=str(session))
        (session / "session.json").write_text(json.dumps(data), encoding="utf-8")
        return session

    def test_resume_latest_ignores_interrupted_session_directories(self):
        primary = agent.primary_session_root(self.blog)
        saved = self.save_fixture(primary, "20260101-saved")
        (primary / "20260102-interrupted").mkdir()
        (primary / "20260103-not-a-record" / "session.json").mkdir(parents=True)

        self.assertEqual(agent.list_sessions(self.blog), [saved])
        restored = agent.load_session(self.blog, None, interactive=False)
        self.assertEqual(restored.session_id, saved.name)
        self.assertEqual(restored.source_text, "PRESERVE INPUT")

    def test_incomplete_primary_does_not_hide_saved_legacy_session(self):
        saved = self.save_fixture(agent.legacy_session_root(self.blog), "20260101-saved")
        (agent.primary_session_root(self.blog) / saved.name / "session.json").mkdir(parents=True)

        self.assertEqual(agent.list_sessions(self.blog), [saved])
        restored = agent.load_session(self.blog, None, interactive=False)
        self.assertEqual(restored.source_text, "PRESERVE INPUT")
        explicit = agent.load_session(self.blog, saved.name, interactive=False)
        self.assertEqual(Path(explicit.session_dir), saved)

    def test_saved_primary_session_keeps_precedence_over_legacy_duplicate(self):
        saved = self.save_fixture(agent.primary_session_root(self.blog), "20260101-saved")
        self.save_fixture(agent.legacy_session_root(self.blog), saved.name)

        self.assertEqual(agent.list_sessions(self.blog), [saved])
        restored = agent.load_session(self.blog, saved.name, interactive=False)
        self.assertEqual(Path(restored.session_dir), saved)

    def test_resumed_session_saves_to_discovered_location_after_move(self):
        original = self.save_fixture(agent.primary_session_root(self.blog), "20260101-moved")
        moved = agent.legacy_session_root(self.blog) / original.name
        moved.parent.mkdir(parents=True)
        original.rename(moved)

        restored = agent.load_session(self.blog, moved.name, interactive=False)
        self.assertEqual(Path(restored.session_dir), moved)
        restored.source_text = "REVISED AFTER MOVE"
        resumed = agent.CyborgAgent(restored, ai_client=None, interactive=False)
        with patch.object(agent, "save_desk_checkpoint", return_value=False):
            resumed.save(include_previews=False)
        self.assertFalse(original.exists())
        saved = json.loads((moved / "session.json").read_text())
        self.assertEqual(saved["source_text"], "REVISED AFTER MOVE")

    def test_atomic_failure_keeps_previous_file_and_cleans_temporary(self):
        path = self.root / "record.json"
        path.write_text('{"version":"before"}')
        with patch.object(support.os, "replace", side_effect=OSError("injected before publication")):
            with self.assertRaises(OSError):
                support.atomic_write_text(path, '{"version":"after"}')
        self.assertEqual(path.read_text(), '{"version":"before"}')
        self.assertEqual(list(self.root.glob(".record.json.cyborg-*")), [])

    def test_new_record_is_private_and_existing_mode_is_preserved(self):
        path = self.root / "record.json"
        support.atomic_write_text(path, "one")
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        path.chmod(0o640)
        support.atomic_write_text(path, "two")
        self.assertEqual(path.stat().st_mode & 0o777, 0o640)

    def test_symlink_record_is_refused_without_changing_target(self):
        target = self.root / "target"
        target.write_text("KEEP")
        link = self.root / "record.json"
        link.symlink_to(target)
        with self.assertRaises(ValueError):
            support.atomic_write_text(link, "REPLACE")
        self.assertEqual(target.read_text(), "KEEP")

    def test_failed_save_keeps_previous_complete_resumable_state(self):
        with patch.object(agent, "save_desk_checkpoint", return_value=False):
            self.instance.save(include_previews=False)
        previous = (self.session / "session.json").read_bytes()
        self.state.source_text = "NEW UNSAVED INPUT"
        with patch.object(support.os, "replace", side_effect=OSError("injected")):
            with self.assertRaises(OSError):
                self.instance.save(include_previews=False)
        self.assertEqual((self.session / "session.json").read_bytes(), previous)
        self.assertEqual(json.loads(previous)["source_text"], "PRESERVE INPUT")

    def test_desk_failure_retains_session_and_reports_projection_failure(self):
        output = io.StringIO()
        with patch.object(agent, "save_desk_checkpoint", side_effect=subprocess.TimeoutExpired("synthetic",1)), contextlib.redirect_stderr(output):
            self.instance.save(include_previews=False)
        self.assertEqual(json.loads((self.session / "session.json").read_text())["source_text"], "PRESERVE INPUT")
        self.assertIn("Session saved. Desk restart note could not be updated", output.getvalue())

    def test_saving_pending_edit_does_not_apply_it_to_source(self):
        source = self.root / "source.txt"
        source.write_text("ORIGINAL")
        self.state.repo_path = str(self.root)
        self.state.pending_repo_edits = {"source.txt":{"content":"PROPOSED"}}
        with patch.object(agent, "save_desk_checkpoint", return_value=False):
            self.instance.save(include_previews=False)
        self.assertEqual(source.read_text(), "ORIGINAL")
        saved = json.loads((self.session / "session.json").read_text())
        self.assertEqual(saved["pending_repo_edits"]["source.txt"]["content"], "PROPOSED")


if __name__ == "__main__":
    unittest.main()
