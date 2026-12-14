"""The one caller of git on a checkout. Each test makes a real repository on `tmp_path`."""

import pytest
from conftest import commit_files, git, make_repository

from telos_experiments import checkout


@pytest.fixture
def repository(tmp_path):
    """Two commits on `main` and a branch `work` at the second."""
    path = tmp_path / "repo"
    first = make_repository(path, {"Dockerfile": "FROM a\n", "one.txt": "one\n"}, "the first")
    second = commit_files(path, {"two.txt": "two\n"}, "the second")
    git(path, "branch", "work")
    return path, first, second


def test_commits_lists_both_newest_first_with_their_subjects_and_refs(repository):
    path, first, second = repository
    found = checkout.commits(path)
    assert [(c.hash, c.subject) for c in found] == [(second, "the second"), (first, "the first")]
    assert set(found[0].refs) == {"main", "work"} and found[1].refs == ()
    assert found[0].committed_at.startswith("20")
    assert [c.hash for c in checkout.commits(path, limit=1)] == [second]


def test_branches_lists_local_and_remote_branches_without_the_remote_head(repository, tmp_path):
    path, _, _ = repository
    clone = tmp_path / "clone"
    git(tmp_path, "clone", "-q", str(path), str(clone))
    git(clone, "branch", "local-only")
    assert set(checkout.branches(clone)) == {"main", "local-only", "origin/main", "origin/work"}


def test_commits_of_one_branch_leave_out_the_commits_of_other_branches(repository):
    path, first, second = repository
    git(path, "checkout", "-q", "-b", "side", first)
    third = commit_files(path, {"three.txt": "three\n"}, "the third")
    assert [c.hash for c in checkout.commits(path, branch="work")] == [second, first]
    assert [c.hash for c in checkout.commits(path, branch="side")] == [third, first]


def test_resolve_of_the_branch_name_is_the_second_hash(repository):
    path, first, second = repository
    assert checkout.resolve(path, "work") == second
    assert checkout.resolve(path, "HEAD") == second
    assert checkout.resolve(path, first[:10]) == first


def test_resolve_of_a_ref_the_checkout_does_not_hold_is_refused(repository):
    path, _, _ = repository
    with pytest.raises(checkout.CheckoutError, match="no commit 'nothing'"):
        checkout.resolve(path, "nothing")


def test_archive_of_the_first_commit_yields_its_files_and_not_the_second(repository, tmp_path):
    path, first, _ = repository
    (path / "untracked.txt").write_text("not in any commit\n")
    tree = checkout.archive(path, first, tmp_path / "tree")
    assert sorted(p.name for p in tree.iterdir()) == ["Dockerfile", "one.txt"]
    assert (tree / "one.txt").read_text() == "one\n"


def test_is_repository_is_false_for_a_plain_directory_and_a_subdirectory(repository, tmp_path):
    path, _, _ = repository
    plain = tmp_path / "plain"
    plain.mkdir()
    (path / "inside").mkdir()
    assert checkout.is_repository(path) is True
    assert checkout.is_repository(plain) is False
    assert checkout.is_repository(path / "inside") is False
    assert checkout.is_repository(tmp_path / "missing") is False
