# BackupForge

Self-hosted backup and recovery management, under development. [Roadmap](ROADMAP.md) · [Design requirements](SPEC.md)

## Architecture

Django and DRF will authorize access to tenant-scoped servers, destinations, policies and restore requests. PostgreSQL will store metadata, job transitions and append-only audit events. A transactional outbox will dispatch resource-scoped Celery jobs through Redis. Workers will resolve short-lived secret references, acquire a lease and invoke a provider. Restic owns encryption and snapshots. Database adapters must produce consistent dumps before ingestion.

Record the snapshot ID before verification. A failed check or restore leaves the job unverified. Retry with the original job key and reconcile snapshots before starting another upload. Restore into a fresh staging directory and compare against a trusted manifest before any separately authorized promotion. Keep recovery keys outside both the database and backup storage and rehearse retrieval.

Channels will publish authorized job updates to a React client. The API remains the source of truth after reconnects. No production deployment is supported.

## Disposable integration drill

Install Restic (tested locally with 0.20.0), uv and Python 3.12. Run:

```sh
uv sync --locked
uv run --locked python manage.py test -v 2
```

The test registers the current machine and a local repository in an in-memory SQLite database. It generates synthetic data and a temporary password, backs up a small nested tree, checks the snapshot and repository, restores into a fresh directory and compares its manifest. A separate test exercises a wrong key. The repository and password are discarded. This harness provides no remote enrollment, persistent storage, web interface or production recovery.

Python callers may pass a dictionary as `exercise(report=report)` to receive `verified`, `duration_seconds` (monotonic elapsed time) and `restored_files`. The report is populated even if the drill raises; `restored_files` is `None` when the restored tree could not be inventoried. It contains no paths or credentials. Without this option, the existing return value and exceptions remain unchanged.

The disposable drill's `restore_literal` helper rejects paths containing Restic
pattern characters (`*`, `?`, brackets, or backslash) before extraction. It
creates a fresh temporary destination for each use and removes it when its
context exits. It rejects an absent selection and links or special files in the
extracted tree, but does not verify file contents. It is not a production restore API; a future Restore Center must
validate authorization, destination isolation and restored contents separately.

`preview_literal_file` is a pure one-file count and byte estimate over a supplied
path-to-size manifest. It rejects patterns, missing files and invalid sizes; it
does not read a repository, authenticate metadata or authorize restoration.
