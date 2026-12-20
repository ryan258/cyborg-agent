"""Optional projection of an existing Cyborg session into the private Desk ledger."""
from __future__ import annotations
import json
import subprocess
import sys
from pathlib import Path

DEFAULT_ROOT = Path.home() / "Projects" / "cyborg"


def save_checkpoint(state, root=DEFAULT_ROOT, runner=subprocess.run):
    root = Path(root)
    config_file = root / ".cyborg-local" / "config.json"
    if not config_file.is_file():
        return False
    config = json.loads(config_file.read_text())
    target = state.repo_path or state.markdown_file
    if not target:
        return False
    path = Path(target).resolve()
    repos = {Path(value).resolve() for value in config["repos"]}
    artifacts = Path(config["artifacts"]).resolve()
    if path not in repos and not (path.is_file() and path.is_relative_to(artifacts)):
        return False
    pending = []
    for field, label in (("pending_repo_edits", "source edits"), ("pending_drafts", "drafts"), ("pending_existing_edits", "reference edits")):
        count = len(getattr(state, field, {}))
        if count:
            pending.append(f"Review {count} pending {label} in the saved session.")
    payload = {
        "path": str(path),
        "title": state.repo_name or path.name,
        "status": "active",
        "done": [f"Saved Cyborg session at phase: {state.phase}. This records session state, not completion."],
        "remaining": pending or ["Review the saved session and choose whether to continue or leave paused."],
        "uncertain": ["This automatic checkpoint does not establish test, deployment, publication, or user-outcome success."],
        "next_action": f"Resume with cyborg resume {state.session_id}",
        "sources": [str(Path(state.session_dir) / "session.json"), str(Path(state.session_dir) / "transcript.md")],
    }
    runner([sys.executable, str(root / "scripts" / "cyborg_desk.py"), "checkpoint"],
           input=json.dumps(payload), text=True, capture_output=True, check=True, timeout=20)
    return True
