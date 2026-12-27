# BackupForge

Self-hosted backup and recovery management, under development. [Roadmap](ROADMAP.md) · [Design requirements](SPEC.md)

## Architecture

Django and DRF will authorize access to tenant-scoped servers, destinations, policies and restore requests. PostgreSQL will store metadata, job transitions and append-only audit events. A transactional outbox will dispatch resource-scoped Celery jobs through Redis. Workers will resolve short-lived secret references, acquire a lease and invoke a provider. Restic owns encryption and snapshots. Database adapters must produce consistent dumps before ingestion.

Record the snapshot ID before verification. A failed check or restore leaves the job unverified. Retry with the original job key and reconcile snapshots before starting another upload. Restore into a fresh staging directory and compare against a trusted manifest before any separately authorized promotion. Keep recovery keys outside both the database and backup storage and rehearse retrieval.

Channels will publish authorized job updates to a React client. The API remains the source of truth after reconnects. No production deployment is supported.
