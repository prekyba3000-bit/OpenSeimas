# Local ops layer

Scheduled maintenance for a laptop that is switched off most nights.

```bash
./status.sh          # what ran, what is overdue, where the backups are
```

## Why systemd timers and not cron

cron has no memory. If the machine is asleep at 03:30 the backup does not
happen, and nothing anywhere records that it did not happen.

Worse, the original crontab redirected every job's output into `logs/`, which
did not exist. `/bin/sh` cannot create the redirect target, so it exits **before
running the command** — every job died silently from the day it was installed.
The machine was powered on continuously 7–12 Aug 2026, so the 03:30 backup had
four opportunities with the lid open and produced nothing.

systemd user timers fix the scheduling half:

| Timer | When | `Persistent` | Catch-up |
|---|---|---|---|
| `openseimas-uptime` | every 15 min | false | no — point-in-time probe |
| `openseimas-refresh` | every 30 min | false | no — next tick repairs it |
| `openseimas-backup` | 03:30 daily | **true** | yes |
| `openseimas-sync` | 06:00 daily | **true** | yes |
| `openseimas-offsite` | Mon 04:00 | **true** | yes |
| `openseimas-catchup` | boot + hourly | — | the reporting sweep |

`Persistent=true` means systemd remembers the last trigger and fires the job
**once** after the next boot or resume, however many occurrences were missed.

## Why the scripts are due-aware too

`lib/due.sh` gives every job a last-**success** stamp in
`~/.local/state/openseimas/`. Each script accepts `--if-due` and returns
immediately when it is not. That makes the same script safe to run from the
timer, from the boot sweep, or by hand, without double-running — and a job that
*failed* keeps its old stamp, so it stays due and gets retried.

Run something regardless: `OPS_FORCE=1 ./db_backup.sh` or just omit `--if-due`.

## Production runs pushed code only (OPS-01)

`daily_sync.sh` and `refresh_stats.sh` write to production. Their first act is
`runner_exec` (`lib/runner.sh`): take a lock, bring
`~/.local/share/openseimas/runner` to `origin/main` (fetch, refuse if it has
local changes, check out detached), make sure its own virtualenv
(`~/.local/share/openseimas/runner-venv`, built from the pinned requirements,
rebuilt when they change) is linked in, then re-execute the job **from that
checkout**. Nothing in `~/Documents/OpenSeimas` beyond the hand-over itself
runs against production, so an edit, a branch switch or an uncommitted
migration here waits until it is pushed through the pre-push gate and merged.

- Never edit files in the runner checkout; a job refuses to run over them.
- One lock for both jobs: the sync waits up to 10 min for a publish; a publish
  slot that finds the sync running is skipped (the next one is 30 min later).
- `apply_migrations.py` adds a second fence wherever it runs: against a
  database not on this machine it refuses unless every migration file is
  committed, unmodified, and in a commit that exists on origin. To apply a
  migration ahead of a merge, push the branch first, then run it from that
  checkout.

## Files

| | |
|---|---|
| `status.sh` | one-glance state; run this first |
| `catchup.sh` | boot/resume sweep, runs only what was missed, notifies once |
| `db_backup.sh` | pg_dump of production Neon → `~/backups/openseimas` (keeps 30) |
| `daily_sync.sh` | migrations + ingest + stats export (idempotent) |
| `uptime_check.sh` | production `/health` ping |
| `refresh_stats.sh` | materialised view refresh |
| `offsite_backup.sh` | encrypted off-machine bundle (below) |
| `offsite_setup.sh` | one-time: passphrase + rclone OAuth instructions |
| `install_timers.sh` | install/enable the units, retire the cron lines |
| `test_catchup.sh` | 8 assertions proving one-run-per-missed-job |
| `rotate_check.sh` | after a credential rotation: proves the new DB password and admin token work and (optionally) the old ones do not; prints no secret — see `docs/ops/credential-rotation.md` |
| `lib/due.sh`, `lib/notify.sh` | shared due-tracking and notification |
| `lib/runner.sh` | hand a production job over to the pushed-code checkout (above) |

## Off-machine backup

Until this existed, the only copy of the database dump sat on the disk it was
protecting, and the two files that **cannot be regenerated** — the Android
release keystore and the production credentials — had no backup at all.

Weekly: newest dump + all of `~/.config/openseimas/` → `tar | gpg` (AES-256,
streamed so the plaintext never hits disk) → verified by decrypt-and-list →
`rclone` to Google Drive. Remote keeps 4, local keeps 4.

### ⚠️ Two irreplaceable secrets, not one

The keystore is irreplaceable — lose it and the installed app can never be
updated. The **passphrase that encrypts its backup is now equally
irreplaceable**, and it lives on the same laptop the backup exists to survive.

> `OFFSITE_PASSPHRASE` in `~/.config/openseimas/offsite.env` **must also be in
> your password manager.** If the disk dies and the passphrase dies with it, the
> archive is undecryptable and the keystore is gone anyway.

### Restore

```bash
rclone copy gdrive:OpenSeimas/backups/<file>.tar.gz.gpg .
gpg --decrypt --output bundle.tar.gz <file>.tar.gz.gpg
tar -xzf bundle.tar.gz
```

Verified 2026-08-12: keystore restores bit-identical (sha256 match) and the dump
is a valid `pg_restore` archive.

To load the dump into a database that is not Neon, drop Neon's per-column
option on the way in — stock Postgres rejects it and skips the whole table:

```bash
pg_restore -f - --no-owner --no-privileges seimas-<date>.dump \
  | sed '/ SET (pg_attver=/d' \
  | psql -v ON_ERROR_STOP=1 "<target DSN>"
```

`pg_restore` must be version 18 or newer (the system client here is 14; use
the `postgres:18-alpine` image as `db_backup.sh` does).

"A valid archive" was not enough: on 2026-11-14 the first real restore lost
`ministries`, `governments`, `offices_held` and `presidential_decrees` for
that reason. `db_restore_test.sh` now restores the newest dump into a
throwaway container after every nightly backup and fails the job if any
listed table or materialized view is missing.

## Notifications

Failures — not skips — raise a desktop notification and append to
`logs/ops-failures.log`, which `status.sh` surfaces. `libnotify-bin` is not
installed here, so `notify-send` was a missing binary swallowed by `|| true`;
the working path is `gdbus`, and if you ever `apt install libnotify-bin` it
upgrades to `notify-send` automatically.
