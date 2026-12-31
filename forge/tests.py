import platform
import os
import signal
import select
import json
import logging
import shutil
import subprocess
import sys
import time
import traceback
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.test import TestCase

from .drill import exercise, restic, restore_literal, preview_literal_file, tree_manifest, snapshot_matches
from .models import Destination, Server


def wait_for_backup_status(stream, timeout, max_buffer=65536):
    deadline = time.monotonic() + timeout
    pending = b""
    os.set_blocking(stream.fileno(), False)
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Restic did not report backup progress")
        ready, _, _ = select.select([stream], [], [], remaining)
        if not ready:
            raise TimeoutError("Restic did not report backup progress")
        try:
            chunk = os.read(stream.fileno(), min(4096, max_buffer + 1 - len(pending)))
        except BlockingIOError:
            continue
        if not chunk:
            raise EOFError("Restic ended before reporting progress")
        pending += chunk
        if len(pending) > max_buffer:
            raise ValueError("Restic progress buffer exceeded limit")
        while b"\n" in pending:
            line, pending = pending.split(b"\n", 1)
            if json.loads(line).get("message_type") == "status":
                return


class RecoveryTests(TestCase):
    def test_manifest_failure_does_not_expose_path_in_traceback(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "synthetic-private-path"
            try:
                tree_manifest(path)
            except RuntimeError as error:
                self.assertEqual(str(error), "Restore mismatch")
                self.assertIsNone(error.__cause__)
                self.assertIsNone(error.__context__)
                self.assertNotIn(str(path), "".join(traceback.format_exception(error)))
            else:
                self.fail("missing tree should fail")

    def test_restic_failures_do_not_expose_sensitive_exception_data(self):
        secret = "synthetic-secret-boundary"
        failures = [
            subprocess.CalledProcessError(2, ["restic", secret], output=secret.encode(), stderr=secret.encode()),
            subprocess.TimeoutExpired(["restic", secret], 120, output=secret.encode(), stderr=secret.encode()),
        ]
        destination = Destination(directory=secret)
        for failure in failures:
            with self.subTest(error=type(failure).__name__):
                with patch("forge.drill.subprocess.run", side_effect=failure):
                    with self.assertRaises(type(failure)) as caught:
                        restic(destination, secret, Path("/tmp"), "backup", secret)
                error = caught.exception
                self.assertNotIn(secret, str(error))
                self.assertNotIn(secret, repr(error.args))
                self.assertIsNone(error.stdout)
                self.assertIsNone(error.stderr)
                self.assertIsNone(error.__cause__)
                self.assertIsNone(error.__context__)

    def test_failed_restic_output_is_absent_from_report_and_exception_log(self):
        secret = "synthetic-secret-only-for-test"
        report = {}
        failure = subprocess.CalledProcessError(
            1, ["restic", "init"], stderr=secret.encode()
        )
        logger = logging.getLogger("forge.tests.confidentiality")
        with patch("forge.drill.subprocess.run", side_effect=failure):
            with self.assertLogs(logger, level="ERROR") as captured:
                try:
                    exercise(report=report)
                except subprocess.CalledProcessError:
                    logger.exception("Recovery failed")
                else:
                    self.fail("Restic failure did not propagate")
        self.assertFalse(report["verified"])
        self.assertIsNone(report["restored_files"])
        self.assertNotIn(secret, repr(report))
        self.assertNotIn(secret, "\n".join(captured.output))

    def test_optional_recovery_report_contains_only_outcome(self):
        report = {"old": "value"}
        destination = exercise(report=report)
        self.assertTrue(destination.verified)
        self.assertEqual(set(report), {"verified", "restored_files", "duration_seconds"})
        self.assertTrue(report["verified"])
        self.assertEqual(report["restored_files"], 2)
        self.assertGreaterEqual(report["duration_seconds"], 0)
        self.assertNotIn(destination.directory, repr(report))

    def test_failed_recovery_report_records_unverified_outcome(self):
        report = {}
        real_restic = restic

        def corrupt_restore(destination, key, cwd, *args):
            result = real_restic(destination, key, cwd, *args)
            if args[0] == "restore":
                target = Path(args[args.index("--target") + 1])
                (target / "fixture").write_bytes(b"changed synthetic data")
            return result

        with patch("forge.drill.restic", side_effect=corrupt_restore):
            with self.assertRaisesMessage(RuntimeError, "Restore mismatch"):
                exercise(report=report)
        self.assertEqual(set(report), {"verified", "restored_files", "duration_seconds"})
        self.assertFalse(report["verified"])
        self.assertEqual(report["restored_files"], 2)
        self.assertGreaterEqual(report["duration_seconds"], 0)
        destination = Destination.objects.get()
        self.assertFalse(destination.verified)
        self.assertFalse(Path(destination.directory).exists())
        self.assertNotIn(destination.directory, repr(report))

    def test_report_marks_file_count_unknown_when_restore_never_runs(self):
        report = {}
        with patch("forge.drill.restic", side_effect=subprocess.TimeoutExpired(["restic"], 120)):
            with self.assertRaises(subprocess.TimeoutExpired):
                exercise(report=report)
        self.assertFalse(report["verified"])
        self.assertIsNone(report["restored_files"])
        self.assertGreaterEqual(report["duration_seconds"], 0)

    def test_report_counts_observed_files_when_restore_is_incomplete(self):
        report = {}
        real_restic = restic

        def incomplete_restore(destination, key, cwd, *args):
            result = real_restic(destination, key, cwd, *args)
            if args[0] == "restore":
                target = Path(args[args.index("--target") + 1])
                (target / "nested" / "fixture").unlink()
            return result

        with patch("forge.drill.restic", side_effect=incomplete_restore):
            with self.assertRaisesMessage(RuntimeError, "Restore mismatch"):
                exercise(report=report)
        self.assertFalse(report["verified"])
        self.assertEqual(report["restored_files"], 1)
        destination = Destination.objects.get()
        self.assertFalse(destination.verified)
        self.assertFalse(Path(destination.directory).exists())

    def test_report_does_not_count_partial_output_after_restore_failure(self):
        report = {}
        real_restic = restic

        def fail_restore(destination, key, cwd, *args):
            if args[0] == "restore":
                target = Path(args[args.index("--target") + 1])
                (target / "partial").write_bytes(b"synthetic partial output")
                raise subprocess.CalledProcessError(1, ["restic", "restore"])
            return real_restic(destination, key, cwd, *args)

        with patch("forge.drill.restic", side_effect=fail_restore):
            with self.assertRaises(subprocess.CalledProcessError):
                exercise(report=report)
        self.assertFalse(report["verified"])
        self.assertIsNone(report["restored_files"])
        destination = Destination.objects.get()
        self.assertFalse(destination.verified)
        self.assertFalse(Path(destination.directory).exists())

    def test_selective_nested_restore_excludes_same_named_file(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            for folder, contents in (("chosen", b"chosen synthetic data"),
                                     ("other", b"different synthetic data")):
                (source / folder).mkdir(parents=True)
                (source / folder / "report.txt").write_bytes(contents)
            host = Server.objects.create(hostname="nested-selective", system="Linux")
            dest = Destination.objects.create(server=host, directory=str(root / "repo"))
            key = "synthetic-nested-selective-key"
            restic(dest, key, source, "init")
            events = restic(dest, key, source, "backup", "chosen", "other")
            snapshot = next(e["snapshot_id"] for e in events if e.get("snapshot_id"))
            target = root / "restore"
            target.mkdir()
            inventory = restic(dest, key, source, "ls", snapshot)
            paths = {entry["path"] for entry in inventory if entry.get("struct_type") == "node"}
            self.assertIn("/chosen/report.txt", paths)
            self.assertIn("/other/report.txt", paths)
            self.assertEqual(list(target.iterdir()), [])
            restic(dest, key, source, "check", "--read-data")
            restic(dest, key, source, "restore", snapshot, "--target", str(target),
                   "--include", "/chosen/report.txt")
            expected = root / "expected"
            (expected / "chosen").mkdir(parents=True)
            (expected / "chosen" / "report.txt").write_bytes(b"chosen synthetic data")
            self.assertEqual(tree_manifest(target), tree_manifest(expected))
            self.assertEqual((source / "other" / "report.txt").read_bytes(), b"different synthetic data")

    def test_snapshot_response_requires_one_full_id_matching_requested_prefix(self):
        full_id = "a" * 64
        self.assertTrue(snapshot_matches([[{"id": full_id}]], full_id))
        self.assertTrue(snapshot_matches([[{"id": full_id}]], full_id[:8]))
        for response, requested in (
            ([], full_id), ([[]], full_id), ([[{"id": full_id}, {"id": full_id}]], full_id),
            ([[{"id": full_id}], [{"id": full_id}]], full_id),
            ([[{"id": full_id[:8]}]], full_id[:8]), ([[{"id": "b" * 64}]], full_id[:8]),
            ([[{}]], full_id), ([[{"id": None}]], full_id), ([{}], full_id),
            ([[{"id": full_id}]], ""), ([[{"id": full_id}]], "a" * 65),
            ([[{"id": full_id}]], "not-hex"),
        ):
            with self.subTest(response=response, requested=requested):
                self.assertFalse(snapshot_matches(response, requested))

    def test_ambiguous_snapshot_response_remains_unverified(self):
        real_restic = restic

        def duplicate_snapshot(destination, key, cwd, *args):
            result = real_restic(destination, key, cwd, *args)
            if args[0] == "snapshots":
                result[0].append(result[0][0].copy())
            return result

        with patch("forge.drill.restic", side_effect=duplicate_snapshot):
            with self.assertRaisesMessage(RuntimeError, "Snapshot mismatch"):
                exercise()
        destination = Destination.objects.get()
        self.assertFalse(destination.verified)
        self.assertFalse(Path(destination.directory).exists())

    def test_timeout_during_backup_or_restore_cleans_up_and_allows_new_drill(self):
        real_restic = restic
        for timed_out_command in ("backup", "restore"):
            with self.subTest(command=timed_out_command):
                targets = []

                def timeout_command(destination, key, cwd, *args):
                    if args[0] == timed_out_command:
                        if timed_out_command == "restore":
                            target = Path(args[args.index("--target") + 1])
                            targets.append(target)
                            (target / "partial").write_bytes(b"synthetic partial output")
                        raise subprocess.TimeoutExpired(["restic", timed_out_command], 120)
                    return real_restic(destination, key, cwd, *args)

                with patch("forge.drill.restic", side_effect=timeout_command):
                    with self.assertRaises(subprocess.TimeoutExpired):
                        exercise()
                destination = Destination.objects.latest("id")
                self.assertFalse(destination.verified)
                if timed_out_command == "backup":
                    self.assertEqual(destination.snapshot, "")
                else:
                    self.assertRegex(destination.snapshot, r"^[0-9a-f]{64}$")
                    self.assertEqual(len(targets), 1)
                    self.assertFalse(targets[0].exists())
                self.assertFalse(Path(destination.directory).exists())
                retried = exercise()
                self.assertTrue(retried.verified)
                self.assertRegex(retried.snapshot, r"^[0-9a-f]{64}$")
                self.assertFalse(Path(retried.directory).exists())

    def test_manifest_rejects_directory_replaced_by_symlink(self):
        with TemporaryDirectory() as directory:
            root = Path(directory) / "root"
            root.mkdir()
            child = root / "child"
            child.mkdir()
            outside = Path(directory) / "outside"
            outside.mkdir()
            (outside / "secret").write_bytes(b"synthetic external data")
            real_open = os.open

            def replace_before_open(path, flags, *args, **kwargs):
                if path == "child" and kwargs.get("dir_fd") is not None:
                    child.rmdir()
                    child.symlink_to(outside, target_is_directory=True)
                return real_open(path, flags, *args, **kwargs)

            with patch("forge.drill.os.open", side_effect=replace_before_open):
                with self.assertRaisesMessage(RuntimeError, "Restore mismatch"):
                    tree_manifest(root)

    def test_partial_progress_line_times_out_and_child_is_cleaned_up(self):
        process = subprocess.Popen(
            [sys.executable, "-c", "import os,time; os.write(1, b'{'); time.sleep(30)"],
            stdout=subprocess.PIPE,
        )
        try:
            with self.assertRaises(TimeoutError):
                wait_for_backup_status(process.stdout, 0.5)
        finally:
            process.kill()
            process.wait(timeout=5)
            process.stdout.close()
        self.assertIsNotNone(process.returncode)

    def test_interrupted_stdin_backup_can_be_retried_and_restored(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            host = Server.objects.create(hostname="interruption-fixture", system="Linux")
            dest = Destination.objects.create(server=host, directory=str(root / "repo"))
            key = "synthetic-interruption-key"
            restic(dest, key, root, "init")
            (root / "fixture").write_bytes(b"synthetic original data")
            initial_events = restic(dest, key, root, "backup", "fixture")
            initial = next(e["snapshot_id"] for e in initial_events if e.get("snapshot_id"))
            env = {"PATH": os.environ["PATH"], "HOME": str(root), "RESTIC_PASSWORD": key,
                   "RESTIC_PROGRESS_FPS": "2"}
            process = subprocess.Popen(
                ["restic", "--no-cache", "--json", "-r", dest.directory, "backup", "--stdin",
                 "--stdin-filename", "fixture"],
                cwd=root, env=env, stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0,
            )
            try:
                process.stdin.write(b"synthetic partial data")
                process.stdin.flush()
                locks = Path(dest.directory) / "locks"
                wait_for_backup_status(process.stdout, 30)
                lock_files = list(locks.iterdir())
                self.assertEqual(len(lock_files), 1)
                lock_info = subprocess.run(
                    ["restic", "--no-cache", "--no-lock", "-r", dest.directory,
                     "cat", "lock", lock_files[0].name],
                    env=env, capture_output=True, check=True, timeout=20,
                )
                lock_data = json.loads(lock_info.stdout)
                self.assertEqual(lock_data["pid"], process.pid)
                self.assertEqual(lock_data["hostname"], platform.node())
                process.send_signal(signal.SIGINT)
                process.stdin.close()
                process.stdin = None
                process.communicate(timeout=20)
                self.assertNotEqual(process.returncode, 0)
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait(timeout=20)
                if process.stdin:
                    process.stdin.close()
                process.stdout.close()
                process.stderr.close()

            remaining_locks = list(locks.iterdir())
            snapshots = restic(dest, key, root, "snapshots")[0]
            self.assertEqual(len(snapshots), 1)
            self.assertTrue(snapshots[0]["id"].startswith(initial))
            initial_target = root / "initial-restore"
            initial_target.mkdir()
            restic(dest, key, root, "restore", initial, "--target", str(initial_target))
            self.assertEqual((initial_target / "fixture").read_bytes(), b"synthetic original data")
            (root / "fixture").write_bytes(b"synthetic retry data")
            events = restic(dest, key, root, "backup", "fixture")
            snapshot = next(e["snapshot_id"] for e in events if e.get("snapshot_id"))
            try:
                restic(dest, key, root, "check", "--read-data")
            except subprocess.CalledProcessError as error:
                version = subprocess.run(["restic", "version"], capture_output=True,
                                         text=True, timeout=20, check=True).stdout.strip()
                stdout = (error.stdout or b"").decode(errors="replace").replace(key, "[redacted]")
                stderr = (error.stderr or b"").decode(errors="replace").replace(key, "[redacted]")
                self.fail(f"{version}; child pid: {process.pid}; lock pid: {lock_data['pid']}; "
                          f"locks after interruption: {len(remaining_locks)}; "
                          f"check stdout: {stdout}; stderr: {stderr}")
            target = root / "restore"
            target.mkdir()
            restic(dest, key, root, "restore", snapshot, "--target", str(target))
            self.assertEqual((target / "fixture").read_bytes(), b"synthetic retry data")

    def test_successive_snapshots_restore_their_original_contents(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            source.mkdir()
            host = Server.objects.create(hostname="incremental-fixture", system="Linux")
            dest = Destination.objects.create(server=host, directory=str(root / "repo"))
            key = "synthetic-incremental-key"
            restic(dest, key, source, "init")
            (source / "changed").write_bytes(b"first version")
            (source / "removed").write_bytes(b"only in first")
            (source / "unchanged").write_bytes(b"both versions")
            first_manifest = tree_manifest(source)
            first_events = restic(dest, key, source, "backup", ".")
            first = next(e["snapshot_id"] for e in first_events if e.get("snapshot_id"))
            (source / "changed").write_bytes(b"second version")
            (source / "removed").unlink()
            (source / "added").write_bytes(b"only in second")
            second_manifest = tree_manifest(source)
            second_events = restic(dest, key, source, "backup", ".")
            second = next(e["snapshot_id"] for e in second_events if e.get("snapshot_id"))
            self.assertNotEqual(first, second)
            snapshots = restic(dest, key, source, "snapshots")[0]
            second_metadata = next(item for item in snapshots if item["id"].startswith(second))
            self.assertTrue(second_metadata["parent"].startswith(first))
            restic(dest, key, source, "check", "--read-data")
            for snapshot, expected in ((first, first_manifest), (second, second_manifest)):
                target = root / snapshot
                target.mkdir()
                restic(dest, key, source, "restore", snapshot, "--target", str(target))
                self.assertEqual(tree_manifest(target), expected)

    def test_literal_restore_rejects_patterns_before_extraction(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            source.mkdir()
            names = ("file[1].txt", "file1.txt", "star*.txt", "starx.txt")
            for name in names:
                (source / name).write_text(name)
            host = Server.objects.create(hostname="literal-fixture", system="Linux")
            dest = Destination.objects.create(server=host, directory=str(root / "repo"))
            key = "synthetic-literal-key"
            restic(dest, key, source, "init")
            events = restic(dest, key, source, "backup", *names)
            snapshot = next(e["snapshot_id"] for e in events if e.get("snapshot_id"))
            with patch("forge.drill.restic") as command:
                for path in ("/file[1].txt", "/star*.txt", "/star?.txt", "/bad\\name"):
                    with self.subTest(path=path), self.assertRaises(ValueError):
                        with restore_literal(dest, key, source, snapshot, path):
                            pass
                command.assert_not_called()
            with restore_literal(dest, key, source, snapshot, "/file1.txt") as restored:
                self.assertEqual({p.name for p in restored.iterdir()}, {"file1.txt"})
                self.assertEqual((restored / "file1.txt").read_text(), "file1.txt")
            self.assertFalse(restored.exists())

    def test_literal_restore_rejects_missing_selection(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            source.mkdir()
            (source / "fixture").write_text("synthetic")
            host = Server.objects.create(hostname="missing-selection", system="Linux")
            dest = Destination.objects.create(server=host, directory=str(root / "repo"))
            key = "synthetic-key"
            restic(dest, key, source, "init")
            events = restic(dest, key, source, "backup", "fixture")
            snapshot = next(event["snapshot_id"] for event in events if event.get("snapshot_id"))
            with self.assertRaisesMessage(RuntimeError, "Restore selection missing"):
                with restore_literal(dest, key, source, snapshot, "/absent"):
                    pass

    def test_literal_preview_rejects_file_as_parent_of_another_file(self):
        for manifest in ({"/a": 1, "/a/b": 2}, {"/a/b": 2, "/a": 1}):
            with self.subTest(manifest=manifest):
                with self.assertRaisesMessage(ValueError, "invalid file manifest"):
                    preview_literal_file(manifest, "/a")
        self.assertEqual(preview_literal_file({"/a": 1, "/ab/c": 2}, "/a"),
                         {"files": 1, "bytes": 1})

    def test_literal_preview_matches_isolated_restore_without_writes(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            source.mkdir()
            (source / "chosen.txt").write_bytes(b"synthetic selected data")
            (source / "other.txt").write_bytes(b"synthetic neighbor")
            (source / "other[1].txt").write_bytes(b"pattern neighbor")
            host = Server.objects.create(hostname="preview-fixture", system="Linux")
            dest = Destination.objects.create(server=host, directory=str(root / "repo"))
            key = "synthetic-preview-key"
            restic(dest, key, source, "init")
            events = restic(dest, key, source, "backup", "chosen.txt", "other.txt", "other[1].txt")
            snapshot = next(e["snapshot_id"] for e in events if e.get("snapshot_id"))
            nodes = restic(dest, key, source, "ls", snapshot)
            files = [node for node in nodes if node.get("struct_type") == "node" and node.get("type") == "file"]
            manifest = {node["path"]: node["size"] for node in files}
            self.assertEqual(len(manifest), len(files))
            before = tree_manifest(root)
            preview = preview_literal_file(manifest, "/chosen.txt")
            self.assertEqual(tree_manifest(root), before)
            self.assertEqual(preview, {"files": 1, "bytes": len(b"synthetic selected data")})
            for invalid in ("/missing.txt", "/ch*.txt", "/chosen[.]txt"):
                with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                    preview_literal_file(manifest, invalid)
            for bad_size in (-1, True, "1"):
                with self.subTest(bad_size=bad_size), self.assertRaises(ValueError):
                    preview_literal_file({"/chosen.txt": bad_size}, "/chosen.txt")
            with restore_literal(dest, key, source, snapshot, "/chosen.txt") as restored:
                restored_files = [p for p in restored.rglob("*") if p.is_file()]
                self.assertEqual(len(restored_files), preview["files"])
                self.assertEqual(sum(p.stat().st_size for p in restored_files), preview["bytes"])
                self.assertEqual(restored_files[0].read_bytes(), b"synthetic selected data")

    def test_literal_restore_refuses_existing_or_symlink_destination(self):
        from contextlib import nullcontext
        with TemporaryDirectory() as directory:
            root = Path(directory)
            witness = root / "witness"
            witness.mkdir()
            (witness / "fixture").write_text("untouched")
            target = root / "restore"
            for symlink in (False, True):
                if symlink:
                    target.symlink_to(witness, target_is_directory=True)
                else:
                    target.mkdir()
                    (target / "fixture").write_text("untouched")
                with patch("forge.drill.TemporaryDirectory", return_value=nullcontext(str(root))):
                    with patch("forge.drill.restic") as command:
                        with self.assertRaisesMessage(ValueError, "restore destination already exists"):
                            with restore_literal(None, "synthetic", root, "snapshot", "/fixture"):
                                pass
                        command.assert_not_called()
                self.assertEqual((witness / "fixture").read_text(), "untouched")
                if symlink:
                    target.unlink()
                else:
                    self.assertEqual((target / "fixture").read_text(), "untouched")
                    (target / "fixture").unlink()
                    target.rmdir()

    def test_selective_restore_only_extracts_requested_file(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            source.mkdir()
            (source / "chosen.txt").write_bytes(b"chosen synthetic data")
            (source / "other.txt").write_bytes(b"other synthetic data")
            host = Server.objects.create(hostname="selective-fixture", system="Linux")
            dest = Destination.objects.create(server=host, directory=str(root / "repo"))
            key = "synthetic-selective-key"
            restic(dest, key, source, "init")
            events = restic(dest, key, source, "backup", "chosen.txt", "other.txt")
            snapshot = next(e["snapshot_id"] for e in events if e.get("snapshot_id"))
            restic(dest, key, source, "check", "--read-data")
            target = root / "restore"
            target.mkdir()
            restic(dest, key, source, "restore", snapshot, "--target", str(target),
                   "--include", "/chosen.txt")
            self.assertEqual((target / "chosen.txt").read_bytes(), b"chosen synthetic data")
            self.assertFalse((target / "other.txt").exists())
            self.assertEqual((source / "other.txt").read_bytes(), b"other synthetic data")

    def test_recovery_key_is_not_persisted_or_passed_on_command_line(self):
        key = "synthetic-secret-boundary-key"
        run = subprocess.run
        with patch("forge.drill.secrets.token_urlsafe", return_value=key):
            with patch("forge.drill.subprocess.run", wraps=run) as calls:
                destination = exercise()

        self.assertTrue(destination.verified)
        self.assertGreater(calls.call_count, 0)
        for call in calls.call_args_list:
            self.assertNotIn(key, " ".join(call.args[0]))
            self.assertEqual(call.kwargs["env"]["RESTIC_PASSWORD"], key)
        for model in (Server, Destination):
            for row in model.objects.values():
                self.assertNotIn(key, repr(row))

    def test_round_trip(self):
        dest = exercise()
        dest.refresh_from_db()
        self.assertTrue(dest.verified)
        self.assertEqual(dest.server.system, platform.system())
        self.assertRegex(dest.snapshot, r"^[0-9a-f]{64}$")
        self.assertFalse(Path(dest.directory).exists())

    def test_incomplete_backup_is_not_recorded_or_verified(self):
        real_restic = restic

        def remove_source_before_backup(destination, key, cwd, *args):
            if args[0] == "backup":
                (cwd / "fixture").unlink()
                shutil.rmtree(cwd / "nested")
            return real_restic(destination, key, cwd, *args)

        with patch("forge.drill.restic", side_effect=remove_source_before_backup):
            with self.assertRaises(subprocess.CalledProcessError):
                exercise()

        destination = Destination.objects.get()
        self.assertEqual(destination.snapshot, "")
        self.assertFalse(destination.verified)
        self.assertFalse(Path(destination.directory).exists())

    def test_partial_snapshot_inventory_is_not_recorded(self):
        real_restic = restic

        def omit_fixture(destination, key, cwd, *args):
            if args[0] == "backup":
                return real_restic(destination, key, cwd, "backup", "nested")
            return real_restic(destination, key, cwd, *args)

        with patch("forge.drill.restic", side_effect=omit_fixture):
            with self.assertRaisesMessage(RuntimeError, "Backup inventory mismatch"):
                exercise()
        destination = Destination.objects.get()
        self.assertEqual(destination.snapshot, "")
        self.assertFalse(destination.verified)
        self.assertFalse(Path(destination.directory).exists())

    def test_corrupted_repository_fails_integrity_check(self):
        real_restic = restic

        def corrupt_before_check(destination, key, cwd, *args):
            if args[0] == "check":
                packs = list((Path(destination.directory) / "data").glob("*/*"))
                self.assertTrue(packs)
                for pack in packs:
                    pack.chmod(0o600)
                    data = bytearray(pack.read_bytes())
                    data[0] ^= 1
                    pack.write_bytes(data)
            return real_restic(destination, key, cwd, *args)

        with patch("forge.drill.restic", side_effect=corrupt_before_check):
            with self.assertRaises(subprocess.CalledProcessError):
                exercise()

        destination = Destination.objects.get()
        self.assertRegex(destination.snapshot, r"^[0-9a-f]{64}$")
        self.assertFalse(destination.verified)
        self.assertFalse(Path(destination.directory).exists())

    def test_missing_snapshot_fails_explicitly_and_remains_unverified(self):
        real_restic = restic

        def no_snapshot(destination, key, cwd, *args):
            if args[0] == "snapshots":
                return [[]]
            return real_restic(destination, key, cwd, *args)

        with patch("forge.drill.restic", side_effect=no_snapshot):
            with self.assertRaisesMessage(RuntimeError, "Snapshot mismatch"):
                exercise()

        destination = Destination.objects.get()
        self.assertRegex(destination.snapshot, r"^[0-9a-f]{64}$")
        self.assertFalse(destination.verified)
        self.assertFalse(Path(destination.directory).exists())

    def test_backup_without_snapshot_id_fails_and_cleans_up(self):
        real_restic = restic

        def missing_summary(destination, key, cwd, *args):
            result = real_restic(destination, key, cwd, *args)
            if args[0] == "backup":
                return [event for event in result if not event.get("snapshot_id")]
            return result

        with patch("forge.drill.restic", side_effect=missing_summary):
            with self.assertRaisesMessage(RuntimeError, "Backup did not return a snapshot ID"):
                exercise()

        destination = Destination.objects.get()
        self.assertEqual(destination.snapshot, "")
        self.assertFalse(destination.verified)
        self.assertFalse(Path(destination.directory).exists())

    def test_failed_integrity_check_leaves_snapshot_unverified(self):
        real_restic = restic

        def fail_check(destination, key, cwd, *args):
            if args[0] == "check":
                raise subprocess.CalledProcessError(1, ["restic", "check"])
            return real_restic(destination, key, cwd, *args)

        with patch("forge.drill.restic", side_effect=fail_check):
            with self.assertRaises(subprocess.CalledProcessError):
                exercise()

        destination = Destination.objects.get()
        self.assertRegex(destination.snapshot, r"^[0-9a-f]{64}$")
        self.assertFalse(destination.verified)
        self.assertFalse(Path(destination.directory).exists())

    def test_failed_restore_cleans_partial_output_and_remains_unverified(self):
        real_restic = restic
        targets = []

        def fail_restore(destination, key, cwd, *args):
            if args[0] == "restore":
                target = Path(args[args.index("--target") + 1])
                targets.append(target)
                (target / "fixture").write_bytes(b"partial synthetic output")
                raise subprocess.CalledProcessError(1, ["restic", "restore"])
            return real_restic(destination, key, cwd, *args)

        with patch("forge.drill.restic", side_effect=fail_restore):
            with self.assertRaises(subprocess.CalledProcessError):
                exercise()

        self.assertEqual(len(targets), 1)
        self.assertFalse(targets[0].exists())
        destination = Destination.objects.get()
        self.assertRegex(destination.snapshot, r"^[0-9a-f]{64}$")
        self.assertFalse(destination.verified)
        self.assertFalse(Path(destination.directory).exists())

    def test_mismatched_restore_leaves_snapshot_unverified(self):
        real_restic = restic

        def corrupt_restore(destination, key, cwd, *args):
            result = real_restic(destination, key, cwd, *args)
            if args[0] == "restore":
                target = Path(args[args.index("--target") + 1])
                (target / "fixture").write_bytes(b"corrupted synthetic restore")
            return result

        with patch("forge.drill.restic", side_effect=corrupt_restore):
            with self.assertRaisesMessage(RuntimeError, "Restore mismatch"):
                exercise()

        destination = Destination.objects.get()
        self.assertRegex(destination.snapshot, r"^[0-9a-f]{64}$")
        self.assertFalse(destination.verified)
        self.assertFalse(Path(destination.directory).exists())

    def test_restore_manifest_mismatch_is_rejected_and_cleaned(self):
        real_restic = restic
        for mutation in ("missing", "extra_file", "extra_directory", "symlink",
                         "nested_missing", "nested_modified", "nested_extra", "nested_symlink"):
            with self.subTest(mutation=mutation):
                targets = []

                def mutate_restore(destination, key, cwd, *args):
                    result = real_restic(destination, key, cwd, *args)
                    if args[0] == "restore":
                        target = Path(args[args.index("--target") + 1])
                        targets.append(target)
                        fixture = target / "fixture"
                        if mutation == "missing":
                            fixture.unlink()
                        elif mutation == "extra_file":
                            (target / "unexpected").write_bytes(b"synthetic")
                        elif mutation == "extra_directory":
                            (target / "unexpected").mkdir()
                        elif mutation == "symlink":
                            fixture.unlink()
                            fixture.symlink_to(cwd / "fixture")
                        elif mutation == "nested_missing":
                            (target / "nested" / "fixture").unlink()
                        elif mutation == "nested_modified":
                            (target / "nested" / "fixture").write_bytes(b"changed")
                        elif mutation == "nested_extra":
                            (target / "nested" / "unexpected").write_bytes(b"synthetic")
                        else:
                            (target / "nested" / "fixture").unlink()
                            (target / "nested" / "fixture").symlink_to(cwd / "fixture")
                    return result

                with patch("forge.drill.restic", side_effect=mutate_restore):
                    with self.assertRaisesMessage(RuntimeError, "Restore mismatch"):
                        exercise()
                destination = Destination.objects.latest("id")
                self.assertFalse(destination.verified)
                self.assertFalse(Path(destination.directory).exists())
                self.assertEqual(len(targets), 1)
                self.assertFalse(targets[0].exists())

    def test_wrong_key_cannot_restore_and_correct_key_still_recovers(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            source.mkdir()
            (source / "fixture").write_bytes(b"synthetic recovery data")
            host = Server.objects.create(hostname="wrong-key-restore", system="Linux")
            dest = Destination.objects.create(server=host, directory=str(root / "repo"))
            key = "synthetic-correct-key"
            restic(dest, key, source, "init")
            events = restic(dest, key, source, "backup", "fixture")
            snapshot = next(e["snapshot_id"] for e in events if e.get("snapshot_id"))
            rejected = root / "rejected"
            rejected.mkdir()
            with self.assertRaises(subprocess.CalledProcessError):
                restic(dest, "synthetic-wrong-key", source, "restore", snapshot,
                       "--target", str(rejected))
            self.assertEqual(list(rejected.iterdir()), [])
            self.assertFalse(dest.verified)
            restored = root / "restored"
            restored.mkdir()
            restic(dest, key, source, "check", "--read-data")
            restic(dest, key, source, "restore", snapshot, "--target", str(restored))
            self.assertEqual((restored / "fixture").read_bytes(), b"synthetic recovery data")

    def test_wrong_key(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            host = Server.objects.create(hostname="fixture", system="Linux")
            dest = Destination.objects.create(server=host, directory=str(root / "repo"))
            restic(dest, "synthetic-test-only", root, "init")
            with self.assertRaises(subprocess.CalledProcessError) as error:
                restic(dest, "invalid-test-key", root, "snapshots")
            self.assertNotIn("invalid-test-key", str(error.exception))
            self.assertFalse(dest.verified)
