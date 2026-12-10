"""Bounded synthetic workspace primitives for the in-cluster spike.

This is not yet wired to an authenticated HTTP endpoint.
"""
import base64
import hashlib
import json
import os
import re
import signal
import stat
import subprocess
import sys
import threading
from pathlib import Path
from uuid import uuid4


class WorkspaceError(ValueError):
    pass


class Workspace:
    def __init__(self, root, *, directory=None):
        self.root = Path(root)
        self.directory = Path(directory) if directory is not None else self.root / "workspace"
        self.jobs = self.root / "jobs"
        self.directory.mkdir(parents=True, exist_ok=True)
        self.jobs.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()
        self.running = {}
        self.pending = set()
        self.cancelled = set()
        self.finished = {}
        self.uploads = {}

    def _job(self, ident):
        if not isinstance(ident, str) or not re.fullmatch(r"[0-9a-f]{32}", ident):
            raise WorkspaceError("invalid operation")
        return self.jobs / ident

    def start(self, ident, argv, env, timeout):
        if (not isinstance(argv, list) or not argv or len(argv) > 128
                or any(not isinstance(x, str) or len(x.encode()) > 100000 or "\0" in x for x in argv)
                or not isinstance(env, dict) or len(env) > 64 or not 0 < timeout <= 300):
            raise WorkspaceError("invalid command")
        if any(not isinstance(k, str) or not isinstance(v, str) or "=" in k or "\0" in k + v for k, v in env.items()):
            raise WorkspaceError("invalid environment")
        job = self._job(ident)
        request = json.dumps([argv, env, timeout], sort_keys=True, separators=(",", ":")).encode()
        digest = hashlib.sha256(request).hexdigest()
        with self.lock:
            try:
                job.mkdir(mode=0o700)
            except FileExistsError:
                try:
                    existing = (job / "request").read_text()
                except OSError:
                    raise WorkspaceError("command status uncertain") from None
                if existing != digest:
                    raise WorkspaceError("operation id conflict")
                return
            (job / "request").write_text(digest)
            (job / "state").write_text(json.dumps({"state": "running"}))
            self.pending.add(ident)
            self.finished[ident] = threading.Event()
            thread = threading.Thread(target=self._run, args=(job, argv, env, timeout), daemon=True)
            thread.start()

    def _run(self, job, argv, env, timeout):
        try:
            with (job / "out").open("wb") as out, (job / "err").open("wb") as err:
                with self.lock:
                    self.pending.discard(job.name)
                    if job.name in self.cancelled:
                        self.cancelled.discard(job.name)
                        raise InterruptedError("cancelled before start")
                    limiter = ("import os,resource,sys\n"
                               "resource.setrlimit(resource.RLIMIT_FSIZE,(16777216,16777216))\n"
                               "try:\n os.execvpe(sys.argv[1],sys.argv[1:],os.environ)\n"
                               "except FileNotFoundError:\n sys.stderr.write('command not found\\n'); sys.exit(127)\n"
                               "except PermissionError:\n sys.stderr.write('permission denied\\n'); sys.exit(126)\n")
                    proc = subprocess.Popen([sys.executable, "-c", limiter, *argv], cwd=self.directory,
                                            env={"PATH": "/usr/local/bin:/usr/bin:/bin", **env},
                                            stdin=subprocess.DEVNULL, stdout=out, stderr=err, start_new_session=True)
                    self.running[job.name] = proc
                try:
                    proc.wait(timeout=timeout)
                    timed_out = False
                except subprocess.TimeoutExpired:
                    os.killpg(proc.pid, signal.SIGKILL)
                    proc.wait()
                    timed_out = True
                state = {"state": "done", "exit_code": proc.returncode, "timed_out": timed_out}
        except InterruptedError:
            state = {"state": "done", "exit_code": -9, "timed_out": False}
        except OSError:
            state = {"state": "done", "exit_code": 127, "timed_out": False}
        finally:
            with self.lock:
                self.running.pop(job.name, None)
        tmp = job / "state.tmp"
        tmp.write_text(json.dumps(state))
        tmp.replace(job / "state")
        self.finished[job.name].set()

    def read_command(self, ident):
        job = self._job(ident)
        try:
            state = json.loads((job / "state").read_text())
            if state["state"] == "done":
                for name in ("out", "err"):
                    path = job / name
                    if path.exists() and path.stat().st_size > 1024 * 1024:
                        raise WorkspaceError("command output exceeds limit")
                    state[name] = base64.b64encode(path.read_bytes() if path.exists() else b"").decode()
            return state
        except (OSError, json.JSONDecodeError):
            raise WorkspaceError("command status unavailable") from None

    def stop(self, ident):
        self._job(ident)
        with self.lock:
            proc = self.running.get(ident)
            if proc is None:
                if ident in self.pending:
                    self.cancelled.add(ident)
                else:
                    raise WorkspaceError("command is not running or state is uncertain")
            else:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            finished = self.finished[ident]
        if not finished.wait(timeout=10):
            raise WorkspaceError("command stop could not be confirmed")

    def _parent(self, path, create):
        if not isinstance(path, str) or not path or path.startswith("/") or "\0" in path:
            raise WorkspaceError("invalid path")
        parts = path.split("/")
        if any(p in ("", ".", "..") for p in parts):
            raise WorkspaceError("invalid path")
        fd = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            for part in parts[:-1]:
                if create:
                    try:
                        os.mkdir(part, dir_fd=fd)
                    except FileExistsError:
                        pass
                child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                os.close(fd)
                fd = child
            return fd, parts[-1]
        except OSError:
            os.close(fd)
            raise WorkspaceError("invalid path") from None

    def write_file(self, path, encoded):
        try:
            data = base64.b64decode(encoded, validate=True)
        except ValueError:
            raise WorkspaceError("invalid data") from None
        if len(data) > 2 * 1024 * 1024:
            raise WorkspaceError("file too large")
        fd, name = self._parent(path, True)
        temp = ".moyai-write-" + uuid4().hex
        try:
            target = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
            with os.fdopen(target, "wb") as stream:
                stream.write(data)
            os.replace(temp, name, src_dir_fd=fd, dst_dir_fd=fd)
        except OSError:
            raise WorkspaceError("file write failed") from None
        finally:
            try:
                os.unlink(temp, dir_fd=fd)
            except FileNotFoundError:
                pass
            os.close(fd)

    def begin_upload(self, ident, path, size):
        self._job(ident)  # validate the externally supplied operation identifier
        if type(size) is not int or not 0 <= size <= 16 * 1024 * 1024:
            raise WorkspaceError("invalid upload size")
        with self.lock:
            if ident in self.uploads or len(self.uploads) >= 8:
                raise WorkspaceError("upload already exists or capacity reached")
            parent, name = self._parent(path, True)
            temp = ".moyai-upload-" + ident
            try:
                target = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=parent)
            except OSError:
                os.close(parent)
                raise WorkspaceError("upload could not start") from None
            self.uploads[ident] = {"parent": parent, "target": target, "temp": temp, "name": name,
                                   "size": size, "offset": 0}

    def upload_chunk(self, ident, offset, encoded):
        try:
            data = base64.b64decode(encoded, validate=True)
        except (ValueError, TypeError):
            raise WorkspaceError("invalid data") from None
        with self.lock:
            upload = self.uploads.get(ident)
            if (upload is None or type(offset) is not int or offset != upload["offset"] or not data
                    or len(data) > 65536 or offset + len(data) > upload["size"]):
                raise WorkspaceError("invalid upload offset or chunk")
            try:
                view = memoryview(data)
                while view:
                    count = os.write(upload["target"], view)
                    if count <= 0:
                        raise OSError("short write")
                    view = view[count:]
            except OSError:
                self._abort_upload(ident)
                raise WorkspaceError("upload write failed") from None
            upload["offset"] += len(data)

    def _abort_upload(self, ident):
        upload = self.uploads.pop(ident)
        try:
            os.close(upload["target"])
            os.unlink(upload["temp"], dir_fd=upload["parent"])
        finally:
            os.close(upload["parent"])

    def abort_upload(self, ident):
        with self.lock:
            if ident not in self.uploads:
                raise WorkspaceError("unknown upload")
            self._abort_upload(ident)

    def finish_upload(self, ident):
        with self.lock:
            upload = self.uploads.get(ident)
            if upload is None or upload["offset"] != upload["size"]:
                raise WorkspaceError("upload is incomplete")
            try:
                os.fsync(upload["target"])
                os.replace(upload["temp"], upload["name"], src_dir_fd=upload["parent"], dst_dir_fd=upload["parent"])
            except OSError:
                self._abort_upload(ident)
                raise WorkspaceError("upload publication failed") from None
            del self.uploads[ident]
            os.close(upload["target"])
            os.close(upload["parent"])

    def read_chunk(self, path, offset, limit):
        if type(offset) is not int or type(limit) is not int or offset < 0 or not 1 <= limit <= 65536:
            raise WorkspaceError("invalid read range")
        parent, name = self._parent(path, False)
        try:
            target = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
            try:
                if not stat.S_ISREG(os.fstat(target).st_mode):
                    raise WorkspaceError("not a regular file")
                return base64.b64encode(os.pread(target, limit, offset)).decode()
            finally:
                os.close(target)
        except OSError:
            raise WorkspaceError("file read failed") from None
        finally:
            os.close(parent)

    def read_file(self, path):
        fd, name = self._parent(path, False)
        try:
            target = os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=fd)
            with os.fdopen(target, "rb") as stream:
                data = stream.read(2 * 1024 * 1024 + 1)
            if len(data) > 2 * 1024 * 1024:
                raise WorkspaceError("file too large")
            return base64.b64encode(data).decode()
        except OSError:
            raise WorkspaceError("file read failed") from None
        finally:
            os.close(fd)
