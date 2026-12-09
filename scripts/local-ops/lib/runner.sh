#!/usr/bin/env bash
# Run a production job from pushed code, never from the working tree
# (evaluation OPS-01).
#
# The jobs that write to production (daily sync, publish) used to run from
# ~/Documents/OpenSeimas — the same directory being edited. Whatever was in it
# at 06:00 ran against Neon: a feature branch, a half-written ingest, an
# uncommitted migration. That happened once (migration 048).
#
# Now each such job, as its first act, re-executes itself from a separate
# checkout that only this library writes to, detached at origin/main and
# verified clean. The script that runs, the Python it calls and the
# migrations it applies are all the pushed revision, which passed the
# pre-push gate. The dev copy of the script only decides to hand over.
#
#   . "$HERE/lib/runner.sh"
#   runner_exec "$JOB" 600 "$@"    # wait up to 600 s for the runner lock
#
# Never edit files in the runner checkout: a job refuses to run if it finds
# local changes there rather than discarding them.

OPS_RUNNER_DIR="${OPS_RUNNER_DIR:-$HOME/.local/share/openseimas/runner}"
OPS_RUNNER_VENV="${OPS_RUNNER_VENV:-$HOME/.local/share/openseimas/runner-venv}"
OPS_RUNNER_REMOTE="${OPS_RUNNER_REMOTE:-https://github.com/prekyba3000-bit/OpenSeimas.git}"
OPS_RUNNER_REF="${OPS_RUNNER_REF:-main}"

# runner_sync <job> — bring the runner checkout to origin/$OPS_RUNNER_REF.
runner_sync() {
  local job="$1" dirty want have
  if [ ! -d "$OPS_RUNNER_DIR/.git" ]; then
    mkdir -p "$(dirname "$OPS_RUNNER_DIR")"
    git clone -q "$OPS_RUNNER_REMOTE" "$OPS_RUNNER_DIR" \
      || { ops_fail "$job" "runner: clone of $OPS_RUNNER_REMOTE failed"; return 1; }
  fi
  # Before the dirty check: the venv link (runner_venv) is ours, not a change.
  grep -qxF '/Seimas.v2/.venv' "$OPS_RUNNER_DIR/.git/info/exclude" 2>/dev/null \
    || echo '/Seimas.v2/.venv' >> "$OPS_RUNNER_DIR/.git/info/exclude"
  git -C "$OPS_RUNNER_DIR" fetch -q origin "+refs/heads/$OPS_RUNNER_REF:refs/remotes/origin/$OPS_RUNNER_REF" \
    || { ops_fail "$job" "runner: fetch failed"; return 1; }
  dirty="$(git -C "$OPS_RUNNER_DIR" status --porcelain)"
  if [ -n "$dirty" ]; then
    ops_fail "$job" "runner: $OPS_RUNNER_DIR has local changes, refusing to run: $(echo "$dirty" | head -5 | tr '\n' ' ')"
    return 1
  fi
  git -C "$OPS_RUNNER_DIR" checkout -q --detach "origin/$OPS_RUNNER_REF" \
    || { ops_fail "$job" "runner: checkout of origin/$OPS_RUNNER_REF failed"; return 1; }
  want="$(git -C "$OPS_RUNNER_DIR" rev-parse "origin/$OPS_RUNNER_REF")"
  have="$(git -C "$OPS_RUNNER_DIR" rev-parse HEAD)"
  [ "$want" = "$have" ] || { ops_fail "$job" "runner: HEAD $have is not origin/$OPS_RUNNER_REF $want"; return 1; }
}

# runner_venv <job> — the runner's own virtualenv, built from the pinned
# requirements of the checked-out revision and rebuilt when they change.
# It lives outside the checkout and is linked in as Seimas.v2/.venv, so the
# job scripts' `.venv/bin/python` resolves to it. runner_sync excludes the link
# in the runner's own .git/info/exclude: the repo's `**/.venv/` matches
# directories only, and an unexcluded link would make the next run refuse.
runner_venv() {
  local job="$1" app="$OPS_RUNNER_DIR/Seimas.v2" sum
  sum="$(cat "$app/requirements.txt" "$app/requirements-pipeline.txt" | sha256sum | cut -d' ' -f1)"
  if [ "$(cat "$OPS_RUNNER_VENV/.requirements.sha256" 2>/dev/null)" != "$sum" ]; then
    echo "[$(date -Is)] runner: building virtualenv for requirements $sum"
    rm -rf "$OPS_RUNNER_VENV"
    python3 -m venv "$OPS_RUNNER_VENV" \
      && "$OPS_RUNNER_VENV/bin/pip" install -q -r "$app/requirements.txt" -r "$app/requirements-pipeline.txt" \
      && echo "$sum" > "$OPS_RUNNER_VENV/.requirements.sha256" \
      || { ops_fail "$job" "runner: virtualenv build failed"; return 1; }
  fi
  ln -sfn "$OPS_RUNNER_VENV" "$app/.venv"
}

# runner_exec <job> <lock_wait_s> [args...] — hand the calling script over to
# its copy in the runner checkout. Returns only in the runner copy itself.
#
# One lock covers update and run, so a job never has its files replaced under
# it: the 30-minute publish cannot check out a new revision mid-sync. With a
# wait of 0 a busy runner means "skip this slot" (exit 0, no success stamp).
runner_exec() {
  local job="$1" wait="$2" self v
  shift 2
  # Every git call here names its repository with -C. An inherited GIT_DIR or
  # GIT_WORK_TREE (set by git for hooks, notably in a worktree) would override
  # that and point fetch/checkout at whichever repository launched us.
  for v in $(compgen -e | grep '^GIT_'); do unset "$v"; done
  if [ "${OPS_IN_RUNNER:-0}" = "1" ]; then
    echo "[$(date -Is)] runner: $job at $(git -C "$OPS_RUNNER_DIR" rev-parse --short HEAD) (origin/$OPS_RUNNER_REF)"
    return 0
  fi
  mkdir -p "$(dirname "$OPS_RUNNER_DIR")"
  exec 9>"$OPS_RUNNER_DIR.lock"
  if ! flock -w "$wait" 9; then
    echo "[$(date -Is)] $job skipped — runner busy with another job"
    exit 0
  fi
  runner_sync "$job" || exit 1
  runner_venv "$job" || exit 1
  self="$OPS_RUNNER_DIR/scripts/local-ops/$(basename "$0")"
  [ -x "$self" ] || { ops_fail "$job" "runner: $self missing at origin/$OPS_RUNNER_REF"; exit 1; }
  export OPS_IN_RUNNER=1
  exec "$self" "$@"
}
