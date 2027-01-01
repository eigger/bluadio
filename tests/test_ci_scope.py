"""Exercise the workflow decision without network requests or a GitHub token."""

import importlib.util
from pathlib import Path

import pytest

SOURCE = Path(__file__).resolve().parents[1] / ".github/actions/test_scope/scope.py"


@pytest.fixture
def scope(monkeypatch):
    spec = importlib.util.spec_from_file_location("ci_scope", SOURCE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setenv("GITHUB_REPOSITORY", "eigger/bluadio")
    monkeypatch.setenv("GITHUB_REF", "refs/heads/main")
    monkeypatch.setenv("EVENT_NAME", "pull_request")
    return module


@pytest.mark.parametrize(
    "path,full,docs",
    [
        ("README.ko.md", False, True),
        (".github/release-notes.md", False, True),
        ("docs/file.png", False, True),
        ("docs/file.py", True, False),
        ("README.md\0tools/build-linux.sh", True, False),
        ("examples/demo.py", True, False),
        ("pyproject.toml", True, False),
        ("uv.lock", True, False),
        ("", True, False),
    ],
)
def test_paths(scope, monkeypatch, path, full, docs):
    monkeypatch.setattr(scope, "git", lambda *_: path.encode())
    assert scope.classify("base", "HEAD")[:2] == (full, docs)


@pytest.mark.parametrize(
    "service,extra,full",
    [
        (False, False, False),
        (False, True, True),
        (True, False, False),
        (True, True, True),
    ],
)
def test_version_only(scope, monkeypatch, service, extra, full):
    def git(op, *args):
        if op == "diff":
            return (
                b"pyproject.toml\0uv.lock"
                if service
                else b"custom_components/bluadio/manifest.json"
            )
        ref, path = args[0].split(":")
        version = "1.0.1" if ref == "HEAD" else "1.0.0"
        dep = "2" if extra and ref == "HEAD" else "1"
        if not service:
            return scope.json.dumps({"version": version, "deps": [dep]}).encode()
        if path == "pyproject.toml":
            return f'[project]\nname="bluadio"\nversion="{version}"'.encode()
        return (
            f'[[package]]\nname="bluadio"\nversion="{version}"\nsource={{editable="."}}'
            f'\n[[package]]\nname="other"\nversion="{dep}"'
        ).encode()

    if not service:
        monkeypatch.setenv("GITHUB_REPOSITORY", "eigger/hass-bluadio")
    monkeypatch.setattr(scope, "git", git)
    assert scope.classify("base", "HEAD")[:2] == (full, False)


@pytest.mark.parametrize(
    "step,result,proven",
    [
        ("Cross tests with a", "success", True),
        ("Cross tests with a", "skipped", False),
        ("Cross tests with b", "success", False),
    ],
)
def test_proof_requires_matching_peer_and_real_execution(
    scope, monkeypatch, step, result, proven
):
    monkeypatch.setenv("TEST_STEP", "Cross tests with a")
    monkeypatch.setattr(scope, "this_job", lambda: (1, "cross", 1))
    monkeypatch.setattr(
        scope,
        "jobs",
        lambda _: [
            {
                "name": "cross",
                "conclusion": "success",
                "steps": [{"name": step, "conclusion": result}],
            }
        ],
    )
    assert (
        scope.really_tested({"id": 1, "status": "completed", "conclusion": "success"})
        is proven
    )


@pytest.mark.parametrize("event", ["workflow_dispatch", "schedule", "push"])
def test_missing_evidence_always_runs(scope, monkeypatch, tmp_path, event):
    monkeypatch.setenv("EVENT_NAME", event)
    monkeypatch.setenv("BEFORE", "a" * 40)
    monkeypatch.setenv("FORCED", "false")
    monkeypatch.setenv("GITHUB_SHA", "b" * 40)
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "result"))
    monkeypatch.setattr(scope, "git", lambda *_: b"README.md")

    def unavailable(_):
        raise OSError

    monkeypatch.setattr(scope, "api", unavailable)
    scope.main()
    assert "full=true" in (tmp_path / "result").read_text()


def test_push_needs_verified_prior_code(scope, monkeypatch):
    monkeypatch.setenv("EVENT_NAME", "push")
    monkeypatch.setenv("GITHUB_SHA", "new")
    monkeypatch.setattr(scope, "base_commit", lambda: "before")
    monkeypatch.setattr(scope, "pull_request_proof", lambda _: None)
    monkeypatch.setattr(scope, "git", lambda *_: b"README.md")
    monkeypatch.setattr(scope, "tested", lambda _: None)
    assert scope.decide()[0]
    monkeypatch.setattr(scope, "tested", lambda _: "verified")
    assert scope.decide()[:2] == (False, True)
    monkeypatch.setattr(scope, "pull_request_proof", lambda _: "same tree")
    assert scope.decide()[:2] == (False, False)


@pytest.mark.parametrize(
    "marker,proven",
    [
        ("PR 58 on base", True),
        ("PR 58 on old", False),
        ("PR 57 on base", False),
        ("", False),
    ],
)
def test_merge_requires_tested_pull_and_base(scope, monkeypatch, marker, proven):
    monkeypatch.setenv("TEST_STEP", "Test")
    monkeypatch.setattr(scope, "this_job", lambda: (1, "test", 1))
    monkeypatch.setattr(
        scope,
        "jobs",
        lambda _: [
            {
                "name": "test",
                "conclusion": "success",
                "steps": [
                    {"name": "Test", "conclusion": "success"},
                    {"name": marker, "conclusion": "success"},
                ],
            }
        ],
    )
    monkeypatch.setattr(
        scope,
        "workflow_runs",
        lambda *_: [
            {
                "status": "completed",
                "conclusion": "success",
                "id": 7,
                "html_url": "test",
            }
        ],
    )
    responses = {
        "/commits/merged/pulls?per_page=100": [
            {
                "merged_at": "now",
                "merge_commit_sha": "merged",
                "head": {"sha": "head"},
                "base": {"ref": "main", "repo": {"full_name": "eigger/bluadio"}},
                "number": 58,
            }
        ],
        "/git/commits/merged": {"tree": {"sha": "same"}, "parents": [{"sha": "base"}]},
        "/git/commits/head": {"tree": {"sha": "same"}},
        "/compare/base...head": {"status": "ahead"},
    }
    monkeypatch.setattr(scope, "api", responses.__getitem__)
    assert bool(scope.pull_request_proof("merged")) is proven
