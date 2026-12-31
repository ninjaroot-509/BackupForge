# Unreleased

- Avoid retaining filesystem paths in errors raised by restore tree inventory.

- Remove command arguments and captured output from propagated Restic failures and timeouts.

- Reject missing selections and unsupported entries in disposable literal restores.

- Reject file manifests that list a file as another file’s parent in literal restore previews.

- Preview a literal file from a supplied manifest without extraction.

- Reserve a fresh temporary destination for literal restore drills.

- Reject Restic pattern characters in disposable literal restore paths.

- Verify incremental parent metadata and complete manifests across file changes.

- Verify interrupted backups preserve an earlier restorable snapshot.

- Reject invalid timezone offset components in Restic snapshot inventory previews.
- Preview supplied Restic snapshot JSON by hostname without repository mutation.
- Add a pure latest-N-per-group retention preview for supplied timezone-aware snapshots.
- Bound Recovery package installation retries and reserve time for the full test suite.
- Clarify observed recovery file counts and cover incomplete and failed extractions.
- Test that captured Restic stderr is absent from the recovery report and standard exception log.
- Provide an optional path-free outcome report for the disposable recovery drill.
- Test exact nested selective restoration when filenames are shared across directories.
- Reject ambiguous or malformed snapshot lookup responses before recovery verification.
- Cover backup and restore timeouts, cleanup and a subsequent isolated recovery drill.
- Compare relative paths, directories and streamed file hashes for the isolated drill tree.
- Reject missing, unexpected or symlinked entries in the disposable restore drill.
- Test interruption of a real stdin backup and recovery after a retry.
- Report a missing backup snapshot ID as an explicit recovery drill failure.
- Report a missing snapshot as a verification failure instead of an indexing error.
- Test cleanup and unverified status when restoration fails after partial output.
- Update Recovery workflow actions to Node 24 compatible versions.
- Verify the drill does not persist its recovery key or expose it in process arguments.
- Test selective isolated recovery of one file from a verified snapshot.
- Test that real repository corruption fails the integrity check and cannot be verified.
- Test that a failed backup of a missing source is never recorded as verified.
- Test wrong-key restore rejection and subsequent isolated recovery with the correct key.
- Verify failed integrity checks and mismatched isolated restores never mark snapshots verified.
- Test isolated restoration of successive Restic snapshots after a file changes.
- Documented the provider architecture and delivery plan.
- Added a disposable Django and Restic recovery drill.
