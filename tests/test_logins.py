"""The login table: which logins this computer holds, and how one is staged for the copy."""

from pathlib import Path

from telos_experiments.logins import LOGINS, present


def write_login(home: Path, relative: str, text: str) -> Path:
    path = home / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def test_present_on_a_home_with_one_login_file_returns_that_login_only(tmp_path):
    home = tmp_path / "home"
    write_login(home, ".claude/.credentials.json", '{"token": "secret"}')
    # Other files of the two directories are not logins.
    write_login(home, ".codex/history.jsonl", "a session\n")
    write_login(home, ".claude/settings.json", "{}")
    logins = present(home)
    assert [login.name for login in logins] == ["claude"]
    [claude] = logins
    assert claude.file == home / ".claude/.credentials.json"
    assert claude.target == "/home/agent/.claude"


def test_present_on_a_home_with_both_files_returns_both_in_table_order(tmp_path):
    home = tmp_path / "home"
    write_login(home, ".claude/.credentials.json", "{}")
    write_login(home, ".codex/auth.json", "{}")
    assert [login.name for login in present(home)] == ["codex", "claude"]
    assert [login.name for login in LOGINS] == ["codex", "claude"]


def test_present_on_an_empty_home_returns_nothing(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    assert present(home) == ()


def test_stage_yields_a_directory_named_as_the_target_with_the_one_file_and_nothing_else(
    tmp_path,
):
    home = tmp_path / "home"
    write_login(home, ".codex/auth.json", '{"token": "secret"}')
    write_login(home, ".codex/history.jsonl", "a session\n")
    [codex] = present(home)
    staging = tmp_path / "staging"
    staging.mkdir()
    staged = codex.stage(staging)
    assert staged == staging / ".codex"
    assert [p.name for p in staged.iterdir()] == ["auth.json"]
    assert (staged / "auth.json").read_text() == '{"token": "secret"}'
