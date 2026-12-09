#!/usr/bin/env python3
"""
Idempotent migration runner.

Usage:
    DB_DSN=postgresql://... python3 apply_migrations.py

What it does:
  1. Creates schema_migrations(filename PK, applied_at) if absent.
  2. If the `politicians` table doesn't exist yet, applies schema.sql first
     (bootstrap path for a fresh Render DB).
  3. Walks migrations/*.sql in filename order, applying any not yet recorded.
     Each migration runs in its own transaction; on failure it rolls back
     and exits non-zero with the SQL state and the offending file.

Re-running is safe: already-applied files are skipped. Adding a new
migration file is the normal way to evolve the schema.

Against any database that is not on this machine, every file it would read
must be committed, unmodified, and contained in a commit that exists on
origin, i.e. pushed through the pre-push gate (evaluation OPS-01: an
uncommitted migration once reached production from a working tree). Local
databases (tests, the pre-push scratch DB) are not checked.
"""
import glob
import os
import subprocess
import sys
from urllib.parse import urlparse

import psycopg2

DB_DSN = os.getenv("DB_DSN")
if not DB_DSN:
    print("ERROR: DB_DSN not set", file=sys.stderr)
    sys.exit(2)

REPO_ROOT = os.path.dirname(os.path.abspath(__file__))
SCHEMA_FILE = os.path.join(REPO_ROOT, "schema.sql")
MIGRATIONS_DIR = os.path.join(REPO_ROOT, "migrations")


LOCAL_HOSTS = {"", "localhost", "127.0.0.1", "::1"}


def is_local_dsn(dsn: str) -> bool:
    """True for a database on this machine (URL or key=value DSN)."""
    if "://" in dsn:
        host = urlparse(dsn).hostname or ""
    else:
        parts = dict(p.split("=", 1) for p in dsn.split() if "=" in p)
        host = parts.get("host", "")
    return host in LOCAL_HOSTS or host.startswith("/")


def _git(repo: str, *args: str) -> subprocess.CompletedProcess:
    # Without inherited GIT_DIR / GIT_WORK_TREE, which would override -C.
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    return subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, env=env)


def unreleased(paths: list[str], repo: str = REPO_ROOT) -> list[str]:
    """The paths that are not committed, differ from HEAD, or whose HEAD is
    not on origin. Empty means every file is the pushed revision."""
    names = [os.path.relpath(p, repo) for p in paths]
    tracked = _git(repo, "ls-files", "--", *names)
    if tracked.returncode != 0:
        return [f"{n} (not in a git checkout)" for n in names]
    tracked_set = set(tracked.stdout.split())
    bad = [f"{n} (not committed)" for n in names if n not in tracked_set]
    changed = _git(repo, "diff", "--name-only", "--relative", "HEAD", "--", *names).stdout.split()
    bad += [f"{n} (modified since commit)" for n in changed]
    on_origin = _git(repo, "for-each-ref", "--contains", "HEAD", "refs/remotes/origin")
    if not on_origin.stdout.strip():
        head = _git(repo, "rev-parse", "--short", "HEAD").stdout.strip()
        bad.append(f"HEAD {head} (commit not pushed; no origin branch contains it)")
    return bad


def ensure_tracking_table(cur):
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
            filename   TEXT PRIMARY KEY,
            applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        """
    )


def politicians_exists(cur) -> bool:
    cur.execute("SELECT to_regclass('public.politicians') IS NOT NULL;")
    return cur.fetchone()[0]


def already_applied(cur, name: str) -> bool:
    cur.execute("SELECT 1 FROM schema_migrations WHERE filename = %s;", (name,))
    return cur.fetchone() is not None


def apply_file(conn, path: str, label: str):
    """Run a single .sql file in its own transaction, then record it."""
    name = os.path.basename(path)
    with open(path, "r", encoding="utf-8") as f:
        sql = f.read()
    print(f"  → applying {label}: {name} ({len(sql):,} bytes)")
    try:
        with conn:  # opens a transaction; commits on success, rolls back on exception
            with conn.cursor() as cur:
                cur.execute(sql)
                cur.execute(
                    "INSERT INTO schema_migrations (filename) VALUES (%s) "
                    "ON CONFLICT (filename) DO NOTHING;",
                    (name,),
                )
    except psycopg2.Error as e:
        print(f"\n!! FAILED on {name}", file=sys.stderr)
        print(f"   pgcode={e.pgcode} pgerror={e.pgerror}", file=sys.stderr)
        sys.exit(1)


def main():
    files = sorted(glob.glob(os.path.join(MIGRATIONS_DIR, "*.sql")))
    if not is_local_dsn(DB_DSN):
        bad = unreleased([SCHEMA_FILE, *files])
        if bad:
            print("ERROR: refusing to migrate a remote database from unreleased files:",
                  file=sys.stderr)
            for b in bad:
                print(f"   {b}", file=sys.stderr)
            print("Commit and push first; production runs only pushed code (OPS-01).",
                  file=sys.stderr)
            sys.exit(3)

    print(f"connecting to {DB_DSN.split('@')[-1]} ...")
    conn = psycopg2.connect(DB_DSN)
    # we want explicit transaction control via `with conn`
    conn.autocommit = False

    with conn.cursor() as cur:
        ensure_tracking_table(cur)
        conn.commit()

        bootstrap_needed = not politicians_exists(cur)

    if bootstrap_needed:
        if not os.path.exists(SCHEMA_FILE):
            print(f"ERROR: politicians table missing and {SCHEMA_FILE} not found",
                  file=sys.stderr)
            sys.exit(1)
        print("politicians table missing → bootstrapping from schema.sql")
        apply_file(conn, SCHEMA_FILE, "bootstrap")
    else:
        print("politicians table present → skipping schema.sql bootstrap")

    if not files:
        print(f"WARNING: no migration files in {MIGRATIONS_DIR}", file=sys.stderr)

    applied = skipped = 0
    for path in files:
        name = os.path.basename(path)
        with conn.cursor() as cur:
            done = already_applied(cur, name)
        if done:
            print(f"  ✓ {name} (already applied)")
            skipped += 1
            continue
        apply_file(conn, path, "migration")
        applied += 1

    conn.close()
    print(f"\ndone: {applied} applied, {skipped} already up-to-date")


if __name__ == "__main__":
    main()
