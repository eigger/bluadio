"""Select Bluadio checks. Adapted from eigger/hass-repo-standards v1.4.0.

Copyright (c) 2026 eigger. MIT license, see LICENSE.
"""

import functools
import json
import os
import re
import subprocess
import tomllib
import urllib.request
from pathlib import Path

DOCS = (".md", ".markdown", ".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp")
HISTORY = 10


def git(*args):
    return subprocess.check_output(["git", *args])


def base_commit():
    event = os.environ["EVENT_NAME"]
    if event == "pull_request":
        if len(git("rev-list", "--parents", "-n", "1", "HEAD").split()) != 3:
            raise ValueError("checkout is not a pull request merge commit")
        return "HEAD^1"
    if event == "push":
        before = os.environ["BEFORE"]
        if (
            os.environ["FORCED"] == "true"
            or not re.fullmatch(r"[0-9a-f]{40}", before)
            or not before.strip("0")
        ):
            raise ValueError("push has no usable previous commit")
        git(
            "fetch",
            "--quiet",
            "--no-tags",
            "--depth=" + str(HISTORY + 1),
            "origin",
            before,
        )
        return before
    raise ValueError(event + " always runs the tests")


def versionless(ref, path):
    raw = git("show", ref + ":" + path).decode()
    if path.endswith(".json"):
        data = json.loads(raw)
        version = data.pop("version")
    else:
        data = tomllib.loads(raw)
        if path == "pyproject.toml":
            project = data["project"]
        else:
            (project,) = [pkg for pkg in data["package"] if pkg["name"] == "bluadio"]
            if project["source"] != {"editable": "."}:
                raise ValueError("unexpected package source")
        version = project.pop("version")
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:b[0-9]+)?", version):
        raise ValueError("unexpected version")
    return version, json.dumps(data, sort_keys=True)


def classify(base, ref):
    output = git("diff", "--name-only", "--no-renames", "-z", base, ref, "--")
    paths = {os.fsdecode(p) for p in output.split(b"\0") if p}
    docs = {
        p
        for p in paths
        if (
            ("/" not in p and p.lower().endswith(".md"))
            or (p.startswith("docs/") and p.lower().endswith(DOCS))
            or p in {".github/release-notes.md", ".github/release-notes-beta.md"}
        )
    }
    if not paths:
        return True, False, "empty comparison"
    remaining = paths - docs
    service = os.environ["GITHUB_REPOSITORY"] == "eigger/bluadio"
    allowed = (
        {"pyproject.toml", "uv.lock"}
        if service
        else {"custom_components/bluadio/manifest.json"}
    )
    if remaining:
        if remaining != allowed:
            return True, False, "code, tests or configuration changed"
        versions = set()
        for path in remaining:
            old, original = versionless(base, path)
            new, updated = versionless(ref, path)
            if original != updated or old == new:
                return True, False, "configuration changed"
            versions.add((old, new))
        if len(versions) != 1:
            return True, False, "inconsistent versions"
    return False, bool(docs), "documentation or project version only"


def api(path):
    # Public repositories answer with the caller's read-only token. Any refusal runs the tests.
    request = urllib.request.Request(
        os.environ["GITHUB_API_URL"]
        + "/repos/"
        + os.environ["GITHUB_REPOSITORY"]
        + path,
        headers={
            "Authorization": "Bearer " + os.environ["GH_TOKEN"],
            "Accept": "application/vnd.github+json",
        },
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


def jobs(run_id):
    found, page = [], 1
    while True:
        data = api(
            "/actions/runs/"
            + str(run_id)
            + "/jobs?filter=latest&per_page=100&page="
            + str(page)
        )
        found += data["jobs"]
        if not data["jobs"] or len(found) >= data["total_count"]:
            return found
        page += 1


@functools.lru_cache(maxsize=None)
def this_job():
    current = jobs(os.environ["GITHUB_RUN_ID"])
    names = [j["name"] for j in current if str(j["id"]) == os.environ["CHECK_RUN_ID"]]
    if len(names) != 1:
        raise ValueError("cannot identify this job in the run")
    workflow = api("/actions/runs/" + os.environ["GITHUB_RUN_ID"])["workflow_id"]
    return workflow, names[0], sum(j["name"] == names[0] for j in current)


def workflow_runs(commit, query=""):
    path = (
        "/actions/workflows/"
        + str(this_job()[0])
        + "/runs?head_sha="
        + commit
        + "&per_page=100"
        + query
    )
    return [
        r
        for r in api(path)["workflow_runs"]
        if r["head_sha"] == commit and str(r["id"]) != os.environ["GITHUB_RUN_ID"]
    ]


def really_tested(run, marker=None):
    # A successful run proves nothing for a job that skipped its test step.
    if run["status"] != "completed" or run["conclusion"] != "success":
        return False
    _, name, count = this_job()
    same = [j for j in jobs(run["id"]) if j["name"] == name]
    return len(same) >= count and all(
        j["conclusion"] == "success"
        and (
            marker is None
            or any(
                step["name"] == marker and step["conclusion"] == "success"
                for step in j["steps"]
            )
        )
        and any(
            s["name"] == os.environ["TEST_STEP"] and s["conclusion"] == "success"
            for s in j["steps"]
        )
        for j in same
    )


def pull_request_proof(commit):
    # A merge commit with the same tree as a PR head that contained the base and passed.
    branch = os.environ["GITHUB_REF"][len("refs/heads/") :]
    pulls = [
        p
        for p in api("/commits/" + commit + "/pulls?per_page=100")
        if p["merged_at"]
        and p["merge_commit_sha"] == commit
        and p["base"]["ref"] == branch
        and p["base"]["repo"]["full_name"] == os.environ["GITHUB_REPOSITORY"]
    ]
    if len(pulls) != 1:
        return None
    head = pulls[0]["head"]["sha"]
    merged = api("/git/commits/" + commit)
    if api("/git/commits/" + head)["tree"]["sha"] != merged["tree"]["sha"]:
        return None
    if api("/compare/" + merged["parents"][0]["sha"] + "..." + head)["status"] not in (
        "ahead",
        "identical",
    ):
        return None
    runs = workflow_runs(head, "&event=pull_request")
    run = max(runs, key=lambda r: r["id"]) if runs else None
    # GitHub can clear run.pull_requests after deleting a merged branch.
    # The successful job must identify this PR and the exact tested base.
    marker = f"PR {pulls[0]['number']} on {merged['parents'][0]['sha']}"
    if run is None or not really_tested(run, marker):
        return None
    return (
        "tree "
        + merged["tree"]["sha"]
        + " passed the tests on PR #"
        + str(pulls[0]["number"])
        + " ("
        + run["html_url"]
        + ")"
    )


def tested(commit):
    # PR runs test a merge with their base, so only other events speak for a commit directly.
    runs = [
        r
        for r in workflow_runs(commit)
        if r["event"] in ("push", "workflow_dispatch", "schedule")
    ]
    if runs:
        run = max(runs, key=lambda r: r["id"])
        if run["conclusion"] in ("failure", "timed_out", "startup_failure"):
            raise ValueError(
                "the latest run of " + commit + " failed (" + run["html_url"] + ")"
            )
        if really_tested(run):
            return "commit " + commit + " passed the tests (" + run["html_url"] + ")"
    return pull_request_proof(commit)


def last_tested(commit):
    # Walk back over commits that changed no code until one has a real test result.
    for _ in range(HISTORY):
        proof = tested(commit)
        if proof:
            return commit, proof
        parent = git("rev-parse", commit + "^1").decode().strip()
        if (
            git("rev-parse", parent + "^{tree}") != git("rev-parse", commit + "^{tree}")
            and classify(parent, commit)[0]
        ):
            break
        commit = parent
    raise ValueError("no test result vouches for the code before this push")


def decide():
    base = base_commit()
    if os.environ["EVENT_NAME"] == "push" and os.environ["GITHUB_REF"].startswith(
        "refs/heads/"
    ):
        proof = pull_request_proof(os.environ["GITHUB_SHA"])
        if proof:
            return False, False, proof
    result = classify(base, "HEAD")
    if result[0] or os.environ["EVENT_NAME"] != "push":
        return result
    try:
        commit, proof = last_tested(git("rev-parse", base).decode().strip())
    except Exception as err:
        return True, False, "cannot skip: " + type(err).__name__
    # Documentation checks cover everything since the code was last tested.
    run_tests, doc_checks, reason = classify(commit, "HEAD")
    return run_tests, doc_checks, reason + "; " + proof


def main():
    try:
        run_tests, doc_checks, reason = decide()
    except Exception as err:
        run_tests, doc_checks, reason = (
            True,
            False,
            f"comparison unavailable ({type(err).__name__})",
        )
    print(("Running" if run_tests else "Skipping") + " full tests: " + reason)
    with Path(os.environ["GITHUB_OUTPUT"]).open("a") as output:
        print(f"full={str(run_tests).lower()}", file=output)
        print(f"docs={str(doc_checks).lower()}", file=output)
    if not run_tests:
        with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a") as summary:
            print("Full tests skipped. " + reason, file=summary)


if __name__ == "__main__":
    main()
