# Delivery plan

- M1 Repository and architecture — Define trust boundaries and prove a disposable Linux recovery path in CI.
- M2 Identity and servers — Add DRF enrollment, scoped roles and tenant isolation tests including denied requests.
- M3 Restic engine — Persist snapshot IDs, verify integrity and test incremental runs, interruptions and invalid keys.
- M4 Databases — Stream consistent PostgreSQL and MariaDB dumps, reject failed dumps and restore into throwaway databases.
- M5 Scheduling — Test timezone transitions, resource locks, concurrent delivery, retry idempotency and retention previews.
- M6 Storage — Add SFTP and S3 adapters with disconnection tests, quota reporting and object-lock capability detection.
- M7 Monitoring — Deliver accessible job history, live progress and failure alerts with reconnect tests.
- M8 Restore Center — Add selective dry runs, isolated extraction, manifest comparisons and recovery reports.
- M9 Hardening — Test secret redaction, audit immutability, key recovery and explicit deletion authorization.
- M10 Release — Exercise Compose deployment and rollback in CI, document recovery time and gate releases on restore drills.
