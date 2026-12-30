import json

import pytest

from mobaide.acp.claude_transcript import claude_projects_dir, keep_fork_code_mode


def _entry(mode: bool, session_id: str) -> str:
    return json.dumps({"type": "repl-mode", "replMode": mode, "sessionId": session_id})


@pytest.mark.parametrize(
    ("source_lines", "keeps"),
    [
        ([_entry(True, "src"), '{"type": "user"}', _entry(True, "src")], True),
        ([_entry(True, "src"), '{"type": "user"}', _entry(False, "src")], False),
        (['{"type": "user", "text": "repl-mode"}'], False),
    ],
    ids=["code-mode", "dropped-later", "never"],
)
def test_a_fork_keeps_code_mode_only_from_a_source_in_it(tmp_path, source_lines, keeps):
    """The Agent SDK's fork leaves out the Code Mode entry; without it Claude
    Code runs the fork with the ordinary tools for good."""
    projects = claude_projects_dir({"CLAUDE_CONFIG_DIR": str(tmp_path)})
    folder = projects / "D--work"
    folder.mkdir(parents=True)
    (folder / "src.jsonl").write_text("\n".join(source_lines) + "\n", encoding="utf-8")
    fork = folder / "fork.jsonl"
    fork.write_bytes(b'{"type": "user"}')

    assert keep_fork_code_mode(projects, "src", "fork") is keeps

    lines = fork.read_text(encoding="utf-8").splitlines()
    if keeps:
        assert lines == ['{"type": "user"}', _entry(True, "fork")]
    else:
        assert lines == ['{"type": "user"}']


def test_a_fork_whose_transcripts_are_missing_is_left_alone(tmp_path):
    assert keep_fork_code_mode(tmp_path / "projects", "src", "fork") is False
