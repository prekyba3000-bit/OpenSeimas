"""OPS-01: production jobs run pushed code, never the working tree.

Two layers are tested here. scripts/local-ops/lib/runner.sh re-executes a job
from a separate checkout detached at origin/main (driven for real against a
throwaway bare repo, no network). apply_migrations.py refuses to migrate a
remote database from files that are not committed and pushed.
"""
import hashlib
import importlib
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
OPS = REPO / "scripts" / "local-ops"

JOB = """#!/usr/bin/env bash
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
. "$HERE/lib/due.sh"
. "$HERE/lib/notify.sh"
. "$HERE/lib/runner.sh"
runner_exec testjob "${WAIT:-0}" "$@"
echo "VERSION=%s HERE=$HERE HEAD=$(git -C "$HERE" rev-parse HEAD) ARGS=$*"
cd "$OPS_RUNNER_DIR/Seimas.v2" && [ -x .venv/bin/python ] && echo VENV_OK
"""


def clean_env(**extra):
    """The environment without GIT_*. A pre-push hook, above all one run from
    a worktree, exports GIT_DIR, which overrides -C: these throwaway git calls
    then ran against the real repository and set core.bare=true in it."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "OPS_"))}
    env.update(extra)
    return env


def git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, env=clean_env(),
                          capture_output=True, text=True).stdout.strip()


def write_job(tree: Path, version: str):
    job = tree / "scripts/local-ops/job.sh"
    job.write_text(JOB % version)
    job.chmod(0o755)


@pytest.fixture
def ops(tmp_path):
    """A bare origin holding the real runner library and a stub job, a
    developer clone, and the environment a job runs with."""
    origin = tmp_path / "origin.git"
    seed = tmp_path / "seed"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    (seed / "scripts/local-ops/lib").mkdir(parents=True)
    for lib in ("runner.sh", "due.sh", "notify.sh"):
        shutil.copy(OPS / "lib" / lib, seed / "scripts/local-ops/lib" / lib)
    write_job(seed, "v1")
    (seed / "Seimas.v2/migrations").mkdir(parents=True)
    (seed / "Seimas.v2/migrations/001_base.sql").write_text("SELECT 1;\n")
    for req in ("requirements.txt", "requirements-pipeline.txt"):
        (seed / "Seimas.v2" / req).write_text("# none\n")
    # The real repo ignores `**/.venv/`, which does not match the symlink the
    # runner creates. Mirror that, so the test sees what production sees.
    (seed / ".gitignore").write_text("**/.venv/\n")
    git(tmp_path, "init", "-q", "-b", "main", str(seed))
    git(seed, "add", "-A")
    git(seed, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "v1")
    git(seed, "remote", "add", "origin", str(origin))
    git(seed, "push", "-q", "origin", "main")
    dev = tmp_path / "dev"
    git(tmp_path, "clone", "-q", str(origin), str(dev))

    # A virtualenv already built for these requirements, so the test needs no
    # network: runner_venv sees a matching stamp and only links it in.
    venv = tmp_path / "venv"
    (venv / "bin").mkdir(parents=True)
    (venv / "bin/python").symlink_to(sys.executable)
    reqs = b"".join((seed / "Seimas.v2" / r).read_bytes()
                    for r in ("requirements.txt", "requirements-pipeline.txt"))
    (venv / ".requirements.sha256").write_text(hashlib.sha256(reqs).hexdigest() + "\n")

    env = clean_env()
    env.update(OPS_RUNNER_DIR=str(tmp_path / "runner"), OPS_RUNNER_VENV=str(venv),
               OPS_RUNNER_REMOTE=str(origin), OPS_STATE_DIR=str(tmp_path / "state"),
               OPS_LOG_DIR=str(tmp_path / "logs"), OPS_NOTIFY="off")

    def run(*args, **extra):
        return subprocess.run([str(dev / "scripts/local-ops/job.sh"), *args],
                              env={**env, **extra}, capture_output=True, text=True)

    def push(version):
        write_job(seed, version)
        git(seed, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qam", version)
        git(seed, "push", "-q", "origin", "main")
        return git(seed, "rev-parse", "HEAD")

    return {"tmp": tmp_path, "dev": dev, "seed": seed, "runner": tmp_path / "runner",
            "run": run, "push": push, "head": git(seed, "rev-parse", "HEAD")}


def test_job_runs_the_pushed_revision_not_the_working_tree(ops):
    write_job(ops["dev"], "UNCOMMITTED")
    (ops["dev"] / "Seimas.v2/migrations/999_wip.sql").write_text("DROP TABLE politicians;")
    r = ops["run"]("--if-due")
    assert r.returncode == 0, r.stderr
    assert "VERSION=v1" in r.stdout and "UNCOMMITTED" not in r.stdout
    assert f"HERE={ops['runner']}/scripts/local-ops" in r.stdout
    assert f"HEAD={ops['head']}" in r.stdout
    assert "ARGS=--if-due" in r.stdout
    assert "VENV_OK" in r.stdout
    assert not (ops["runner"] / "Seimas.v2/migrations/999_wip.sql").exists()
    assert git(ops["runner"], "status", "--porcelain") == ""


def test_the_venv_link_does_not_dirty_the_runner(ops):
    """Regression: the second run refused over its own `.venv` symlink."""
    for _ in range(2):
        r = ops["run"]()
        assert r.returncode == 0 and "VERSION=v1" in r.stdout, r.stdout + r.stderr
    assert git(ops["runner"], "status", "--porcelain") == ""


def test_each_run_moves_to_the_latest_push(ops):
    assert "VERSION=v1" in ops["run"]().stdout
    head = ops["push"]("v2")
    r = ops["run"]()
    assert "VERSION=v2" in r.stdout and f"HEAD={head}" in r.stdout


def test_local_changes_in_the_runner_stop_the_job(ops):
    ops["run"]()
    (ops["runner"] / "scripts/local-ops/job.sh").write_text("#!/bin/sh\necho EDITED\n")
    r = ops["run"]()
    assert r.returncode != 0
    assert "VERSION" not in r.stdout and "EDITED" not in r.stdout
    failures = (ops["tmp"] / "logs/ops-failures.log").read_text()
    assert "local changes" in failures


def test_busy_runner_skips_without_waiting(ops):
    lock = f"{ops['runner']}.lock"
    holder = subprocess.Popen(["flock", lock, "sleep", "30"])
    try:
        for _ in range(50):
            if subprocess.run(["flock", "-n", lock, "true"]).returncode != 0:
                break
            subprocess.run(["sleep", "0.1"])
        r = ops["run"](WAIT="0")
    finally:
        holder.kill()
        holder.wait()
    assert r.returncode == 0
    assert "skipped" in r.stdout and "VERSION" not in r.stdout


def test_production_jobs_hand_over_before_touching_anything():
    """Pattern guard: every job that sources prod.env goes through the runner
    before it does, and never cds into the working tree."""
    for script in OPS.glob("*.sh"):
        text = script.read_text()
        if "prod.env" not in text or script.name.startswith(("db_", "offsite", "rotate", "uptime", "status")):
            continue
        assert "runner_exec" in text, f"{script.name} reads prod.env without the runner"
        assert text.index("runner_exec \"$JOB\"") < text.index("prod.env\""), script.name
        assert "Documents/OpenSeimas/Seimas.v2" not in text, script.name


# --- apply_migrations: no unreleased file reaches a remote database ---------

@pytest.fixture
def migrations(monkeypatch):
    monkeypatch.setenv("DB_DSN", os.environ.get("DB_DSN", "postgresql://localhost/x"))
    return importlib.reload(importlib.import_module("apply_migrations"))


@pytest.mark.parametrize("dsn,local", [
    ("postgresql://julio:jou@localhost:5432/seimas_prepush", True),
    ("postgresql://u:p@127.0.0.1/db", True),
    ("host=/var/run/postgresql dbname=x", True),
    ("dbname=x", True),
    ("postgresql://u:p@ep-cool-name.us-west-2.aws.neon.tech/neondb?sslmode=require", False),
    ("host=db.example.org dbname=x", False),
])
def test_is_local_dsn(migrations, dsn, local):
    assert migrations.is_local_dsn(dsn) is local


def test_unreleased_names_every_file_not_pushed(migrations, tmp_path):
    origin, repo = tmp_path / "o.git", tmp_path / "r"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    git(tmp_path, "init", "-q", "-b", "main", str(repo))
    git(repo, "remote", "add", "origin", str(origin))
    commit = ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "m"]
    m = repo / "migrations"
    m.mkdir()
    a, b = m / "001_a.sql", m / "002_b.sql"
    a.write_text("SELECT 1;")
    git(repo, "add", "-A")
    git(repo, *commit)
    b.write_text("SELECT 2;")
    head = git(repo, "rev-parse", "--short", "HEAD")
    assert migrations.unreleased([str(a), str(b)], str(repo)) == [
        "migrations/002_b.sql (not committed)",
        f"HEAD {head} (commit not pushed; no origin branch contains it)"]
    git(repo, "push", "-q", "origin", "main")
    git(repo, "fetch", "-q", "origin")
    assert migrations.unreleased([str(a)], str(repo)) == []
    a.write_text("DROP TABLE politicians;")
    assert migrations.unreleased([str(a)], str(repo)) == ["migrations/001_a.sql (modified since commit)"]


def test_remote_migration_from_unreleased_files_never_connects(migrations, monkeypatch, capsys):
    monkeypatch.setattr(migrations, "DB_DSN", "postgresql://u:p@ep-x.neon.tech/db")
    monkeypatch.setattr(migrations, "unreleased", lambda paths: ["migrations/999_wip.sql (not committed)"])
    monkeypatch.setattr(migrations.psycopg2, "connect",
                        lambda *a, **k: pytest.fail("connected to production"))
    with pytest.raises(SystemExit) as e:
        migrations.main()
    assert e.value.code == 3
    assert "999_wip.sql (not committed)" in capsys.readouterr().err


# --- an inherited GIT_DIR must not redirect any of this ----------------------

@pytest.fixture
def decoy(tmp_path_factory, monkeypatch):
    """A repository that GIT_DIR / GIT_WORK_TREE point at, as git does for a
    hook run from a worktree. Nothing under test may touch it."""
    d = tmp_path_factory.mktemp("decoy")
    git(d, "init", "-q", "-b", "main")
    before = (d / ".git/config").read_text()
    monkeypatch.setenv("GIT_DIR", str(d / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(d))
    yield d
    assert (d / ".git/config").read_text() == before, "decoy repo config changed"
    assert not (d / ".git/refs/heads/main").exists(), "decoy repo got a commit"


def test_runner_ignores_an_inherited_git_dir(decoy, ops):
    r = ops["run"](GIT_DIR=str(decoy / ".git"), GIT_WORK_TREE=str(decoy))
    assert r.returncode == 0, r.stdout + r.stderr
    assert "VERSION=v1" in r.stdout and f"HEAD={ops['head']}" in r.stdout


def test_unreleased_ignores_an_inherited_git_dir(decoy, migrations):
    # REPO_ROOT is this checkout, committed and pushed in CI and locally alike
    # only for files at HEAD; what matters is that the decoy is not consulted.
    res = migrations._git(migrations.REPO_ROOT, "rev-parse", "--show-toplevel")
    assert res.stdout.strip() == str(REPO)
