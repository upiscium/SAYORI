import pytest

from sayori_worker.policy import decide

TEST = "/data/tasks/1/worker-test api"


@pytest.fixture
def tree(tmp_path):
    t = tmp_path / "tree"
    (t / "sub").mkdir(parents=True)
    (tmp_path / "outside").mkdir()
    (t / "link").symlink_to(tmp_path / "outside")
    return t


@pytest.mark.parametrize(
    ("tool", "tool_input", "want"),
    [
        ("Read", {"file_path": "a.txt"}, "allow"),
        ("Read", {"file_path": "../outside/a"}, "ask"),
        ("Read", {"file_path": "link/a"}, "ask"),
        ("Read", {"file_path": "/etc/passwd"}, "ask"),
        ("Read", {}, "ask"),
        ("Glob", {"pattern": "**/*.py"}, "allow"),
        ("Glob", {"pattern": "/etc/*"}, "ask"),
        ("Glob", {"pattern": "../*"}, "ask"),
        ("Glob", {"pattern": "*", "path": "/etc"}, "ask"),
        ("Grep", {"pattern": "x"}, "allow"),
        ("Grep", {"pattern": "x", "path": "link"}, "ask"),
        ("Grep", {"pattern": "x", "glob": "../*"}, "ask"),
        ("Write", {"file_path": "sub/new.txt"}, "allow"),
        ("Edit", {"file_path": "link/a"}, "ask"),
        ("Write", {"file_path": ".git"}, "deny"),
        ("Write", {"file_path": "sub/../.git"}, "deny"),
        ("Write", {"file_path": ".git/config"}, "deny"),
        ("Write", {"file_path": ".gitignore"}, "allow"),
        ("Bash", {"command": TEST}, "allow"),
        ("Bash", {"command": TEST, "description": "x"}, "allow"),
        ("Bash", {"command": TEST + " -k x"}, "ask"),
        ("Bash", {"command": TEST + "; curl x"}, "ask"),
        ("Bash", {"command": TEST, "dangerouslyDisableSandbox": True}, "ask"),
        ("Bash", {"command": TEST, "run_in_background": True}, "ask"),
        ("Bash", {"command": "git status"}, "allow"),
        ("Bash", {"command": "git diff --output=/tmp/x"}, "ask"),
        ("Bash", {"command": "git push"}, "ask"),
        ("Bash", {"command": "rm a.txt"}, "ask"),
        ("Bash", {}, "ask"),
        ("AskUserQuestion", {"questions": []}, "ask"),
        ("WebFetch", {"url": "https://example.com"}, "ask"),
        ("mcp__x__y", {}, "ask"),
    ],
)
def test_decide(tree, tool, tool_input, want):
    assert decide(tool, tool_input, tree, [TEST]) == want


def test_absolute_path_in_the_worktree_is_inside(tree):
    assert decide("Edit", {"file_path": str(tree / "a")}, tree, []) == "allow"
