import base64
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from workspace import Workspace, WorkspaceError


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.ws = Workspace(Path(self.temp.name))

    def wait(self, ident):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            result = self.ws.read_command(ident)
            if result["state"] == "done":
                return result
            time.sleep(.02)
        self.fail("command did not finish")

    def test_duplicate_command_is_observed_not_reexecuted(self):
        ident = "a" * 32
        command = ["/bin/sh", "-c", "echo x >> counter"]
        self.ws.start(ident, command, {}, 2)
        self.wait(ident)
        self.ws.start(ident, command, {}, 2)
        self.wait(ident)
        self.assertEqual((Path(self.temp.name) / "workspace" / "counter").read_text(), "x\n")
        with self.assertRaises(WorkspaceError):
            self.ws.start(ident, ["true"], {}, 2)

    def test_binary_file_roundtrip_and_escape_denial(self):
        raw = bytes(range(256)) * 6000
        self.ws.write_file("dir/data", base64.b64encode(raw).decode())
        self.assertEqual(base64.b64decode(self.ws.read_file("dir/data")), raw)
        with self.assertRaises(WorkspaceError):
            self.ws.write_file("../escape", "")
        (Path(self.temp.name) / "workspace" / "link").symlink_to(self.temp.name)
        with self.assertRaises(WorkspaceError):
            self.ws.write_file("link/escape", "")

    def test_failed_publication_preserves_previous_file(self):
        target = Path(self.temp.name) / "workspace" / "data"
        target.write_bytes(b"old")
        with patch("workspace.os.replace", side_effect=OSError("publication failed")):
            with self.assertRaises(WorkspaceError):
                self.ws.write_file("data", base64.b64encode(b"new").decode())
        self.assertEqual(target.read_bytes(), b"old")
        self.assertEqual(sorted(p.name for p in target.parent.iterdir()), ["data"])

    def test_chunk_upload_uses_explicit_offsets_and_publishes_atomically(self):
        target = self.ws.directory / "file"
        target.write_bytes(b"old")
        upload = "5" * 32
        self.ws.begin_upload(upload, "file", 5)
        self.ws.upload_chunk(upload, 0, base64.b64encode(b"\x00a").decode())
        with self.assertRaises(WorkspaceError):
            self.ws.upload_chunk(upload, 1, base64.b64encode(b"bad").decode())
        self.assertEqual(target.read_bytes(), b"old")
        self.ws.upload_chunk(upload, 2, base64.b64encode(b"b\xffc").decode())
        self.ws.finish_upload(upload)
        self.assertEqual(target.read_bytes(), b"\x00ab\xffc")
        self.assertEqual(base64.b64decode(self.ws.read_chunk("file", 2, 2)), b"b\xff")
        self.assertEqual(base64.b64decode(self.ws.read_chunk("file", 5, 2)), b"")

    def test_chunk_upload_rejects_incomplete_publish_and_symlink_escape(self):
        upload = "6" * 32
        self.ws.begin_upload(upload, "file", 4)
        self.ws.upload_chunk(upload, 0, base64.b64encode(b"x").decode())
        with self.assertRaises(WorkspaceError):
            self.ws.finish_upload(upload)
        self.assertFalse((self.ws.directory / "file").exists())
        self.ws.abort_upload(upload)
        self.assertEqual(list(self.ws.directory.iterdir()), [])
        (self.ws.directory / "escape").symlink_to(self.temp.name)
        with self.assertRaises(WorkspaceError):
            self.ws.begin_upload("7" * 32, "escape/target", 0)

    def test_chunk_upload_supports_empty_files_and_enforces_limits(self):
        upload = "8" * 32
        self.ws.begin_upload(upload, "empty", 0)
        self.ws.finish_upload(upload)
        self.assertEqual((self.ws.directory / "empty").read_bytes(), b"")
        with self.assertRaises(WorkspaceError):
            self.ws.begin_upload("9" * 32, "large", 16 * 1024 * 1024 + 1)
        with self.assertRaises(WorkspaceError):
            self.ws.read_chunk("empty", 0, 65537)

    def test_timeout_terminates_process_before_return(self):
        ident = "b" * 32
        self.ws.start(ident, ["/bin/sh", "-c", "sleep 2; touch late"], {}, .1)
        result = self.wait(ident)
        self.assertTrue(result["timed_out"])
        time.sleep(.2)
        self.assertFalse((Path(self.temp.name) / "workspace" / "late").exists())

    def test_cancel_prevents_late_mutation(self):
        ident = "c" * 32
        self.ws.start(ident, ["/bin/sh", "-c", "sleep 2; touch cancelled"], {}, 4)
        deadline = time.monotonic() + 2
        while ident not in self.ws.running and time.monotonic() < deadline:
            time.sleep(.01)
        self.ws.stop(ident)
        result = self.wait(ident)
        self.assertNotEqual(result["exit_code"], 0)
        self.assertFalse((Path(self.temp.name) / "workspace" / "cancelled").exists())

    def test_cancel_immediately_after_start_does_not_allow_late_mutation(self):
        ident = "d" * 32
        self.ws.start(ident, ["/bin/sh", "-c", "sleep 1; touch raced"], {}, 4)
        self.ws.stop(ident)
        result = self.wait(ident)
        self.assertNotEqual(result["exit_code"], 0)
        time.sleep(.1)
        self.assertFalse((Path(self.temp.name) / "workspace" / "raced").exists())

    def test_stop_acknowledges_only_after_process_completion(self):
        ident = "4" * 32
        self.ws.start(ident, ["/bin/sh", "-c", "sleep 10; touch late-stop"], {}, 20)
        self.ws.stop(ident)
        result = self.ws.read_command(ident)
        self.assertEqual(result["state"], "done")
        self.assertNotEqual(result["exit_code"], 0)

    def test_explicit_workspace_directory_is_used_for_commands(self):
        target = Path(self.temp.name) / "separate"
        ws = Workspace(Path(self.temp.name) / "state", directory=target)
        ident = "e" * 32
        ws.start(ident, ["/bin/sh", "-c", "pwd -P"], {}, 2)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            result = ws.read_command(ident)
            if result["state"] == "done":
                break
            time.sleep(.02)
        self.assertEqual(base64.b64decode(result["out"]).decode().strip(), str(target.resolve()))

    def test_output_is_bounded_during_execution(self):
        ident = "f" * 32
        self.ws.start(ident, ["/bin/sh", "-c", "yes x | head -c 4000000"], {}, 3)
        with self.assertRaises(WorkspaceError):
            self.wait(ident)
        self.assertLessEqual((self.ws.jobs / ident / "out").stat().st_size, 16 * 1024 * 1024)

    def test_missing_executable_returns_shell_compatible_exit_code(self):
        ident = "2" * 32
        self.ws.start(ident, ["missing-poc-executable-17a3"], {}, 3)
        self.assertEqual(self.wait(ident)["exit_code"], 127)

    def test_workspace_files_can_exceed_command_output_limit(self):
        ident = "3" * 32
        self.ws.start(ident, ["python3", "-c", "open('large','wb').write(b'x'*(8*1024*1024))"], {}, 10)
        self.assertEqual(self.wait(ident)["exit_code"], 0)
        self.assertEqual((self.ws.directory / "large").stat().st_size, 8 * 1024 * 1024)

    def test_pydantic_shell_file_chunk_command_is_supported(self):
        ident = "1" * 32
        chunk = "x" * 65536
        self.ws.start(ident, ["/bin/sh", "-c", "printf %s " + chunk + " > chunk"], {}, 3)
        result = self.wait(ident)
        self.assertEqual(result["exit_code"], 0)
        self.assertEqual((Path(self.temp.name) / "workspace" / "chunk").read_text(), chunk)
