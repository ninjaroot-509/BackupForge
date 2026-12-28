# Unreleased
- Verify the drill does not persist its recovery key or expose it in process arguments.
- Test selective isolated recovery of one file from a verified snapshot.
- Test that real repository corruption fails the integrity check and cannot be verified.
- Test that a failed backup of a missing source is never recorded as verified.
- Test wrong-key restore rejection and subsequent isolated recovery with the correct key.
- Verify failed integrity checks and mismatched isolated restores never mark snapshots verified.
- Test isolated restoration of successive Restic snapshots after a file changes.
- Documented the provider architecture and delivery plan.
- Added a disposable Django and Restic recovery drill.
