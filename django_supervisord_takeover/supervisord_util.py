import csv
import errno
import json
import logging
import os
import shlex
import shutil
import signal
import site
import socket
import subprocess
import sys
import time
from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import dataclass, field
from pathlib import Path
from textwrap import dedent
from typing import Any, Protocol, cast
from xmlrpc.client import Error as XmlRpcError
from xmlrpc.client import Fault, ServerProxy

import psutil
from django.db import DatabaseError
from supervisor.xmlrpc import SupervisorTransport

from .shutdown_util import (
    configured_stopwaitsecs,
    kill_remaining_processes,
    raise_if_shutdown_requested,
    wait_popen_and_kill_children,
    wait_psutil_and_kill_children,
)

logger = logging.getLogger(__name__)

LOG_FILE_NAME = "supervisord.log"
CONFIG_FILE_NAME = "supervisord.conf"
PID_FILE_NAME = "supervisord.pid"
WORKERS_DIR_NAME = "workers"

_SUPERVISORD_ERRORS = (XmlRpcError, OSError, RuntimeError, TimeoutError)
_PROCESS_STATE_ERRORS = (DatabaseError, OSError, RuntimeError, ValueError, psutil.Error)


def _shell_join(args: list[str]) -> str:
    return shlex.join(args)


def _warn_background_cleanup(context: str, err: BaseException) -> None:
    logger.warning("%s: %s", context, err, exc_info=err)


def worker_environment(command: list[str], **extra: str) -> str:
    # Keep command lookup aligned with the selected executable.
    executable = Path(command[0])
    venv_dir = executable.parent.parent
    binary_dir = executable.parent
    inherited_venv = os.environ.get("VIRTUAL_ENV")
    stale_bin = str(Path(inherited_venv) / "bin") if inherited_venv else None
    paths = [str(binary_dir)]
    paths.extend(path for path in os.environ.get("PATH", "").split(os.pathsep) if path and path != str(binary_dir) and path != stale_bin)
    if command[0] == sys.executable:
        # These workers bypass the CLI launcher. Carry over dependencies it
        # added with site.addsitedir(), without exporting the working directory or
        # replacing the interpreter's own site-packages.
        standard = {*site.getsitepackages(), site.getusersitepackages()}
        inherited = os.environ.get("PYTHONPATH")
        packages = inherited.split(os.pathsep) if inherited else []
        for entry in sys.path:
            if (
                entry.endswith(("/site-packages", "/dist-packages"))
                and os.path.isabs(entry)
                and entry not in standard
                and entry not in packages
            ):
                packages.append(entry)
        if packages:
            extra["PYTHONPATH"] = os.pathsep.join(packages)
    values = {
        "PATH": os.pathsep.join(paths),
        "VIRTUAL_ENV": str(venv_dir) if (venv_dir / "pyvenv.cfg").is_file() else "",
        **extra,
    }
    return ",".join(f"{key}={json.dumps(value)}" for key, value in values.items())


def SUPERVISORD_PARENT_WATCHDOG_WORKER(
    *,
    owner_pid: int,
    owner_started_at: float,
    supervisord_pid: int,
    supervisord_started_at: float,
):
    watchdog_script = Path(__file__).with_name("supervisord_parent_watchdog.py")
    return {
        "name": "worker_supervisord_parent_watchdog",
        "environment": worker_environment([sys.executable]),
        "command": _shell_join(
            [
                sys.executable,
                str(watchdog_script),
                f"--owner-pid={owner_pid}",
                f"--owner-started-at={owner_started_at}",
                f"--supervisord-pid={supervisord_pid}",
                f"--supervisord-started-at={supervisord_started_at}",
            ],
        ),
        "autostart": "false",
        "autorestart": "false",
        "stopasgroup": "true",
        "killasgroup": "true",
        "stopwaitsecs": "1",
        "stdout_logfile": "logs/worker_supervisord_parent_watchdog.log",
        "redirect_stderr": "true",
    }


def is_port_in_use(host: str, port: int) -> bool:
    # Probe the actual address family; report only bind conflicts as busy.
    for family, socktype, proto, _, address in socket.getaddrinfo(host.strip("[]"), port, type=socket.SOCK_STREAM):
        try:
            with socket.socket(family, socktype, proto) as sock:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                if family == socket.AF_INET6 and address[0] == "::":
                    sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
                sock.bind(address)
        except OSError as error:
            if error.errno == errno.EADDRINUSE:
                return True
            raise
    return False


def writable_log_path(path: Path) -> Path:
    # Keep optional process output separate from required control files.
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a") as stream:
            # Opening an existing log can succeed with zero bytes available.
            # Supervisor configures these files before starting any workers.
            if os.fstatvfs(stream.fileno()).f_bavail == 0:
                raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
    except OSError as error:
        logger.warning("Cannot write %s: %s. Disabling this log.", path, error)
        return Path(os.devnull)
    return path


def _worker_environment_value(daemon: dict[str, str], key: str) -> str | None:
    environment = daemon.get("environment")
    if not environment:
        return None

    try:
        fields = next(csv.reader([environment], skipinitialspace=True))
    except csv.Error:
        fields = str(environment).split(",")

    for entry in fields:
        name, separator, value = entry.partition("=")
        if separator and name == key:
            try:
                return str(json.loads(value))
            except json.JSONDecodeError:
                return value.strip('"')
    return None


class SupervisorInfo(Protocol):
    """Only read access is required to display process and log data."""

    def getPID(self) -> int: ...
    def getState(self) -> dict[str, int | str]: ...
    def getProcessInfo(self, name: str) -> dict[str, Any]: ...
    def getAllProcessInfo(self) -> list[dict[str, Any]]: ...
    def getAllConfigInfo(self) -> list[dict[str, Any]]: ...
    def tailProcessStdoutLog(self, name: str, offset: int, length: int) -> tuple[str, int, bool]: ...


class Supervisor(SupervisorInfo, Protocol):
    # The supervisor XML-RPC namespace. ServerProxy alone only describes the wire types.

    def reloadConfig(self) -> list[tuple[list[str], list[str], list[str]]]: ...
    def stopProcessGroup(self, name: str, wait: bool = True) -> list[dict[str, Any]]: ...
    def removeProcessGroup(self, name: str) -> bool: ...
    def addProcessGroup(self, name: str) -> bool: ...
    def startProcessGroup(self, name: str, wait: bool = True) -> list[dict[str, Any]]: ...
    def signalProcess(self, name: str, signal: str) -> bool: ...
    def stopProcess(self, name: str, wait: bool = True) -> bool: ...
    def stopAllProcesses(self, wait: bool = True) -> list[dict[str, Any]]: ...
    def shutdown(self) -> bool: ...


def _log_supervisord_startup_failure(proc: subprocess.Popen, sock_file: Path) -> None:
    # A missing socket and a listener that never answers have different causes.
    # Capture state before cleanup can erase the evidence.
    exit_code = proc.poll()
    state = "exited" if exit_code is not None else "unknown"
    if exit_code is None:
        try:
            state = psutil.Process(proc.pid).status()
        except psutil.Error:
            pass
    try:
        sock_file.lstat()
        socket_present = True
    except FileNotFoundError:
        socket_present = False
    except OSError:
        socket_present = None
    logger.warning(
        "Supervisord did not become ready (pid=%s, process_status=%s, exit_code=%s, socket_present=%s)",
        proc.pid,
        state,
        exit_code,
        socket_present,
    )


def _write_worker_log(line: str) -> None:
    # stderr may itself point to a full volume (including daemon server.log).
    # A failed copy must never reach the worker shutdown/interrupt path.
    try:
        sys.stderr.write(line)
        sys.stderr.flush()
    except OSError:
        pass


def get_worker(supervisor, daemon_name, *, takeover_in_progress: Callable[[], bool] | None = None):
    try:
        return supervisor.getProcessInfo(daemon_name)
    except Fault as err:
        # BAD_NAME is expected when checking a worker before it has been created.
        if err.faultCode != 10:
            _warn_background_cleanup(f"Could not query supervisord worker {daemon_name}", err)
    except _SUPERVISORD_ERRORS as err:
        # A reset is expected only if a different foreground command now owns the runner.
        if isinstance(err, BrokenPipeError) or (
            isinstance(err, ConnectionResetError) and takeover_in_progress is not None and takeover_in_progress()
        ):
            logger.warning("Could not query supervisord worker %s: %s", daemon_name, err)
        else:
            _warn_background_cleanup(f"Could not query supervisord worker {daemon_name}", err)
    return None


def stop_worker(supervisor, daemon_name):
    proc = get_worker(supervisor, daemon_name)

    for _ in range(10):
        if not proc:
            # worker does not exist (was never running or configured in the first place)
            return True

        # See process state diagram here: http://supervisord.org/subprocess.html
        if proc["statename"] == "STOPPED":
            # worker was configured but has already stopped for some reason
            supervisor.removeProcessGroup(daemon_name)
            return True
        else:
            # worker was configured and is running, stop it now
            supervisor.stopProcessGroup(daemon_name)

        # wait 500ms and then re-check to make sure it's really stopped
        time.sleep(0.5)
        proc = get_worker(supervisor, daemon_name)

    raise RuntimeError(f"Failed to stop worker {daemon_name}!")


def tail_multiple_worker_logs(log_files: list[str], follow=True, proc=None, keep_running=None, *, data_dir: Path):
    """Read several worker logs together. Set `follow=False` to stop at the current end of the files."""
    import re

    file_handles = []
    for log_file in log_files:
        log_path = data_dir / log_file
        try:
            if not log_path.exists():
                log_path.parent.mkdir(parents=True, exist_ok=True)
                log_path.touch()
            f = log_path.open()
            # Seek to end - only show NEW logs from now on, not old logs
            f.seek(0, 2)  # Go to end

            file_handles.append((log_path, f, os.fstat(f.fileno())))
            logger.info(f"    [tailing {log_path.name}]")
        except OSError as e:
            logger.warning("Could not open %s: %s", log_path, e)

    # The same loop owns foreground worker lifetime. Missing logs must
    # never look like a request to stop a healthy server.
    if not file_handles and proc is None and keep_running is None:
        return

    # Log display needs a short refresh interval, but each ownership check
    # queries the database and validates OS processes. Check leadership once
    # per second even when workers continuously produce log output.
    next_ownership_check = 0.0
    try:
        while follow:
            raise_if_shutdown_requested()
            now = time.monotonic()
            if keep_running is not None and now >= next_ownership_check:
                try:
                    if not keep_running():
                        logger.info("[a newer process took over]")
                        return "transferred"
                except DatabaseError as error:
                    from django.db import connection

                    # Losing a session during failover is not a takeover.
                    # Keep existing workers alive and let the next ownership
                    # poll connect to the new primary before deciding.
                    if not is_postgres_disconnect(error):
                        raise
                    connection.close()
                next_ownership_check = time.monotonic() + 1.0

            # Check if the monitored process has exited
            if proc is not None and proc.poll() is not None:
                logger.info(f"[server process exited with code {proc.returncode}]")
                return "exited"

            had_output = False
            # Read ALL available lines from all files (not just one per iteration)
            for index, (log_path, f, file_stat) in enumerate(file_handles):
                while True:
                    # A noisy worker may never reach EOF; shutdown must not
                    # depend on returning to the outer poll loop.
                    raise_if_shutdown_requested()
                    line = f.readline()
                    if not line:
                        try:
                            if os.path.samestat(file_stat, log_path.stat()):
                                break
                            replacement = log_path.open()
                        except OSError:
                            # The replacement may be missing or inaccessible
                            # during rotation. Keep following the existing file.
                            break

                        with ExitStack() as opening:
                            opening.callback(replacement.close)
                            replacement_stat = os.fstat(replacement.fileno())
                            if os.path.samestat(file_stat, replacement_stat):
                                break

                            # Keep lines written to the old inode after the first EOF.
                            line = f.readline()
                            if not line:
                                file_handles[index] = (log_path, replacement, replacement_stat)
                                opening.pop_all()
                                f.close()
                                f, file_stat = replacement, replacement_stat
                                continue
                    had_output = True
                    # Strip ANSI codes if present (supervisord does this but just in case)
                    line_clean = re.sub(r"\x1b\[[0-9;]*m", "", line.rstrip())
                    if line_clean:
                        _write_worker_log(line_clean + "\n")

            # Small sleep to avoid busy-waiting (only when no output)
            if not had_output:
                time.sleep(0.05)

    except (KeyboardInterrupt, SystemExit, OSError):
        return "interrupted"  # Let the caller handle the cleanup message
    finally:
        # Close all file handles
        for _, f, _ in file_handles:
            try:
                f.close()
            except OSError as err:
                _warn_background_cleanup("Could not close worker log file", err)
    return "stopped"


def is_postgres_disconnect(error: BaseException | None) -> bool:
    from django.db import OperationalError, connection

    # Broken sockets can lack a SQLSTATE. Server-side query failures such
    # as timeouts or deadlocks must still propagate to the caller.
    if not isinstance(error, OperationalError) or connection.vendor != "postgresql":
        return False
    code = getattr(error.__cause__, "sqlstate", None)
    return not code or code.startswith(("08", "57P0"))


@dataclass(kw_only=True)
class Supervisord:
    """Create one manager per data directory when your command starts. It tracks the Supervisor child it launches and
    the worker definitions last supplied to `sync_supervisord_workers()`. Shutdown uses those definitions to decide
    how long workers have to exit.
    """

    data_dir: Path
    runtime_dir: Path
    logs_dir: Path
    machine_model: type
    process_model: type
    process_timeout: int
    supervisor_type: str = "supervisord"
    user: str | int = 0
    daemon_child: bool = False
    environment: dict[str, str] = field(default_factory=dict)
    stop_stale_service_processes: Callable | None = None
    _supervisord_proc: subprocess.Popen | None = field(default=None, init=False)
    _desired_supervisord_workers: dict[str, dict[str, Any]] = field(default_factory=dict, init=False)

    def _record_supervisord_process(self, proc: subprocess.Popen) -> None:
        try:
            from datetime import datetime

            from django.utils import timezone

            Machine, Process = self.machine_model, self.process_model

            try:
                started_at = datetime.fromtimestamp(psutil.Process(proc.pid).create_time(), tz=timezone.get_current_timezone())
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                started_at = timezone.now()

            Process.objects.create(
                machine=Machine.current(),
                parent=Process.current(),
                process_type=self.supervisor_type,
                worker_type="supervisord",
                pwd=str(self.data_dir),
                cmd=proc.args,
                # A replacement container reuses the collection and can assign
                # this same PID to an unrelated process seconds after startup.
                env={Process.pid_namespace_key: Process.current_env()[Process.pid_namespace_key]},
                pid=proc.pid,
                started_at=started_at,
                status=Process.StatusChoices.RUNNING,
                timeout=self.process_timeout,
            )
        except _PROCESS_STATE_ERRORS as err:
            _warn_background_cleanup("Could not record supervisord process", err)

    def _fallback_supervisord_process_from_db(self):
        try:
            Machine, Process = self.machine_model, self.process_model

            for process in Process.objects.filter(
                machine=Machine.current(),
                process_type=self.supervisor_type,
                status=Process.StatusChoices.RUNNING,
                pwd=str(self.data_dir),
            ).order_by("-started_at", "-created_at"):
                proc = process.proc
                if proc is not None:
                    return proc
                process.mark_exited(exit_code=0)
        except _PROCESS_STATE_ERRORS:
            return None
        return None

    def _live_supervisord_processes_from_db(self):
        # Return live supervisord parents recorded for this DATA_DIR.
        #
        # The socket/config files are generated runtime projection and can move when
        # TMP_DIR changes or falls back. Process rows are the durable coordination
        # state, so takeover/shutdown must stop every live supervisord recorded for
        # this directory, not only the one reachable at the current socket path.

        try:
            Machine, Process = self.machine_model, self.process_model

            Process.cleanup_stale_running(machine=Machine.current())
            rows = Process.objects.filter(
                machine=Machine.current(),
                process_type=self.supervisor_type,
                status=Process.StatusChoices.RUNNING,
                pwd=str(self.data_dir),
            )
            live = []
            # Release each read before OS inspection or exit-state writes; supervisor
            # cleanup must not hold a cursor while other processes enqueue work.
            for process in rows.order_by("pk").paged_iterator(chunk_size=20):
                proc = process.proc
                if proc is not None:
                    live.append((process, proc))
                else:
                    process.mark_exited(exit_code=0)
            return live
        except _PROCESS_STATE_ERRORS:
            return []

    def _stop_older_supervisord_processes(self, *, current_pid: int, current_started_at: float, timeout: float) -> None:
        # Stop older supervisord parents for this DATA_DIR after a start race.
        #
        # Lazy daemon users may race to start a service. The durable Process table is the arbiter: after this parent is
        # recorded, kill only live supervisord rows that started before this one.
        # If another parent started later, leave it alone so newest healthy owner wins.

        for process, proc in self._live_supervisord_processes_from_db():
            if proc.pid == current_pid:
                continue
            try:
                if proc.create_time() >= current_started_at:
                    continue
                logger.info(f"[*] Stopping older supervisord process (pid={proc.pid})...")
                children = proc.children(recursive=True)
                proc.terminate()
                for child in children:
                    try:
                        child.terminate()
                    except psutil.NoSuchProcess:
                        pass
                wait_psutil_and_kill_children(proc, children, timeout=timeout)
                process.mark_exited(exit_code=0)
            except psutil.NoSuchProcess:
                process.mark_exited(exit_code=0)
            except (BrokenPipeError, OSError, psutil.TimeoutExpired):
                pass

    def get_sock_file(self):
        # Return the local socket path used to talk to Supervisor.
        server_url = os.environ.get("SUPERVISOR_SERVER_URL", "")
        if server_url.startswith("unix://"):
            return Path(server_url.removeprefix("unix://"))

        return self.runtime_dir / "supervisord.sock"

    def create_supervisord_config(self, log_file: Path):
        SOCK_FILE = self.get_sock_file()
        WORKERS_DIR = SOCK_FILE.parent / WORKERS_DIR_NAME
        CONFIG_FILE = SOCK_FILE.parent / CONFIG_FILE_NAME
        PID_FILE = SOCK_FILE.parent / PID_FILE_NAME
        user_config = f"user = {self.user}" if os.geteuid() == 0 and self.user != 0 else ""
        environment = ",".join(f"{key}={json.dumps(str(value))}" for key, value in self.environment.items())

        config_content = dedent(f"""
    [supervisord]
    nodaemon = true
    silent = true
    environment = {environment}
    pidfile = {PID_FILE}
    logfile = {log_file}
    {"logfile_maxbytes = 0" if log_file == Path(os.devnull) else ""}
    childlogdir = {SOCK_FILE.parent if log_file == Path(os.devnull) else self.logs_dir}
    directory = {self.data_dir}
    strip_ansi = true
    nocleanup = true
    {user_config}

    [unix_http_server]
    file = {SOCK_FILE}
    chmod = 0700

    [supervisorctl]
    serverurl = unix://{SOCK_FILE}

    [rpcinterface:supervisor]
    supervisor.rpcinterface_factory = supervisor.rpcinterface:make_main_rpcinterface

    [include]
    files = {WORKERS_DIR}/*.conf

    """)
        CONFIG_FILE.write_text(config_content)
        Path.mkdir(WORKERS_DIR, exist_ok=True, parents=True)
        for worker_conf in WORKERS_DIR.glob("*.conf"):
            worker_conf.unlink(missing_ok=True)

        (WORKERS_DIR / "initial_startup.conf").write_text("")  # hides error about "no files found to include" when supervisord starts

    def _worker_log_base_dir(self, daemon: dict[str, str]) -> Path:
        data_dir = _worker_environment_value(daemon, "DATA_DIR")
        return Path(data_dir) if data_dir else self.data_dir

    def create_worker_config(self, daemon):
        # Write the Supervisor configuration for one worker process.
        SOCK_FILE = self.get_sock_file()
        WORKERS_DIR = SOCK_FILE.parent / WORKERS_DIR_NAME
        log_base_dir = self._worker_log_base_dir(daemon)

        Path.mkdir(WORKERS_DIR, exist_ok=True, parents=True)
        name = daemon["name"]
        worker_conf = WORKERS_DIR / f"{name}.conf"

        worker_str = f"[program:{name}]\n"
        if "startsecs" not in daemon:
            worker_str += "startsecs=0\n"
        for key, value in daemon.items():
            if key in {"name", "service"}:
                continue
            if key in ("stdout_logfile", "stderr_logfile"):
                logfile_path = Path(value)
                if not logfile_path.is_absolute():
                    logfile_path = log_base_dir / logfile_path
                value = "NONE" if writable_log_path(logfile_path) == Path(os.devnull) else str(logfile_path)
            # Worker values are literals, not Supervisor interpolation templates.
            # In particular IPv6 interface scopes contain a literal percent sign.
            worker_str += f"{key}={str(value).replace('%', '%%')}\n"
        worker_str += "\n"

        worker_conf.write_text(worker_str)

    def _current_foreground_supervisord_watchdog_args(self):
        if not self._supervisord_proc or self._supervisord_proc.poll() is not None:
            return None

        try:
            Machine, Process = self.machine_model, self.process_model

            current = Process.current()
            rows = Process.objects.filter(
                machine=Machine.current(),
                process_type=self.supervisor_type,
                status=Process.StatusChoices.RUNNING,
                pwd=str(self.data_dir),
                pid=self._supervisord_proc.pid,
                parent=current,
            ).order_by("pk")
            for process in rows.paged_iterator(chunk_size=10):
                if process.is_running:
                    owner = psutil.Process(current.pid)
                    supervisord = psutil.Process(process.pid)
                    return {
                        "owner_pid": owner.pid,
                        "owner_started_at": owner.create_time(),
                        "supervisord_pid": supervisord.pid,
                        "supervisord_started_at": supervisord.create_time(),
                    }
        except _PROCESS_STATE_ERRORS:
            return None
        return None

    def sync_supervisord_workers(self, supervisor, workers: list[tuple[dict[str, Any], bool]], *, prune: bool = True):
        """Pass pairs of worker settings and a flag for delayed startup. Supervisor reloads changed definitions and starts
        workers that should run immediately. By default, workers missing from the new list are removed.
        """
        assert supervisor.getPID()

        SOCK_FILE = self.get_sock_file()
        WORKERS_DIR = SOCK_FILE.parent / WORKERS_DIR_NAME
        Path.mkdir(WORKERS_DIR, exist_ok=True, parents=True)

        watchdog_args = self._current_foreground_supervisord_watchdog_args()
        if watchdog_args is not None:
            watchdog = SUPERVISORD_PARENT_WATCHDOG_WORKER(**watchdog_args)
            if all(worker["name"] != watchdog["name"] for worker, _lazy in workers):
                workers = [*workers, (watchdog, False)]

        desired = {worker["name"]: (worker, lazy) for worker, lazy in workers}
        if prune:
            self._desired_supervisord_workers = {name: worker for name, (worker, _lazy) in desired.items()}
        else:
            self._desired_supervisord_workers.update({name: worker for name, (worker, _lazy) in desired.items()})
        if prune:
            for worker_conf in WORKERS_DIR.glob("*.conf"):
                worker_conf.unlink(missing_ok=True)

        for worker, _lazy in desired.values():
            self.create_worker_config(worker)

        added, changed, removed = supervisor.reloadConfig()[0]
        for group in removed:
            try:
                supervisor.stopProcessGroup(group)
            except _SUPERVISORD_ERRORS as err:
                _warn_background_cleanup(f"Could not stop removed supervisord group {group}", err)
            supervisor.removeProcessGroup(group)
        for group in changed:
            try:
                supervisor.stopProcessGroup(group)
            except _SUPERVISORD_ERRORS as err:
                _warn_background_cleanup(f"Could not stop changed supervisord group {group}", err)
            supervisor.removeProcessGroup(group)
            supervisor.addProcessGroup(group)
        for group in added:
            supervisor.addProcessGroup(group)

        procs_by_name = {}
        for worker_name, (_worker, lazy) in desired.items():
            logger.info(f"[*] Supervisord syncing subprocess worker: {worker_name}...")
            for _ in range(25):
                proc = get_worker(supervisor, worker_name)
                if proc is None:
                    time.sleep(0.2)
                    continue
                if proc["statename"] == "RUNNING":
                    logger.info(f"     - Worker {worker_name}: already {proc['statename']} ({proc['description']})")
                    procs_by_name[worker_name] = proc
                    break
                if not lazy:
                    service = _worker.get("service", {})
                    target = service.get("bind")
                    if target is not None:
                        bind_host, bind_port = target
                        if self.stop_stale_service_processes is not None:
                            self.stop_stale_service_processes(_worker, supervisor_pid=supervisor.getPID())
                        if is_port_in_use(bind_host, bind_port):
                            logger.warning(
                                f"[*] Cannot bind {bind_host}:{bind_port}; "
                                f"skipping {worker_name}. Do you have another service already running on that port?",
                            )
                            procs_by_name[worker_name] = proc
                            break
                    supervisor.startProcessGroup(worker_name, True)
                    proc = supervisor.getProcessInfo(worker_name)
                    logger.info(f"     - Worker {worker_name}: started {proc['statename']} ({proc['description']})")
                else:
                    logger.info(f"     - Worker {worker_name}: configured {proc['statename']} ({proc['description']})")
                procs_by_name[worker_name] = proc
                break
            else:
                raise RuntimeError(f"Failed to sync worker {worker_name}! Only found: {supervisor.getAllProcessInfo()}")

        return procs_by_name

    def get_existing_supervisord_process(self, *, quiet: bool = False, waiting_for_startup: bool = False):
        SOCK_FILE = self.get_sock_file()
        try:
            transport = SupervisorTransport(None, None, f"unix://{SOCK_FILE}")
            server = ServerProxy(
                "http://localhost",
                transport=transport,
            )  # user:pass@localhost doesn't work for some reason with unix://.sock, cant seem to silence CRIT no-auth warning
            supervisor = cast(Supervisor, server.supervisor)
            current_state = supervisor.getState()
            if current_state["statename"] == "RUNNING":
                pid = supervisor.getPID()
                if not quiet:
                    logger.info(f"[*] Supervisord connected (pid={pid}) via unix://{str(SOCK_FILE)}.")
                return supervisor
        except FileNotFoundError:
            return None
        except Fault as err:
            if err.faultCode == 6 and "SHUTDOWN_STATE" in str(err):
                if not quiet:
                    logger.info(f"[*] Supervisord is already shutting down via unix://{str(SOCK_FILE)}.")
                return None
            if not quiet:
                logger.exception(f"Error connecting to existing supervisord: {err!s}")
            return None
        except _SUPERVISORD_ERRORS as e:
            # Supervisor publishes its Unix socket before it starts listening.
            if not quiet and not (waiting_for_startup and isinstance(e, ConnectionRefusedError)):
                logger.exception(f"Error connecting to existing supervisord: {e!s}")
            return None

    def stop_existing_supervisord_process(self):

        SOCK_FILE = self.get_sock_file()
        PID_FILE = SOCK_FILE.parent / PID_FILE_NAME
        stop_grace_seconds = configured_stopwaitsecs(tuple(self._desired_supervisord_workers.values()))
        live_supervisord = self._live_supervisord_processes_from_db()

        # Workers use separate process groups and can be reparented as soon as their
        # runner exits. Retain their process identities before requesting shutdown.
        old_children: set[psutil.Process] = set()
        old_supervisors = [proc for _process, proc in live_supervisord]
        fallback = self._fallback_supervisord_process_from_db()
        if fallback is not None:
            old_supervisors.append(fallback)
        if self._supervisord_proc is not None and self._supervisord_proc.poll() is None:
            try:
                old_supervisors.append(psutil.Process(self._supervisord_proc.pid))
            except psutil.NoSuchProcess:
                pass
        for proc in old_supervisors:
            try:
                old_children.update(proc.children(recursive=True))
            except psutil.NoSuchProcess:
                pass

        for process, _proc in live_supervisord:
            if process is None or process.parent_id is None:
                continue
            owner = process.parent
            if owner.pid == os.getpid() or not owner.is_running:
                continue
            owner_proc = owner.proc
            if owner_proc is None:
                owner.mark_exited(exit_code=0)
                continue
            if owner_proc.ppid() > 1:
                continue
            try:
                logger.info(f"[*] Stopping older runtime owner (pid={owner_proc.pid})...")
                owner_proc.terminate()
                try:
                    owner_proc.wait(timeout=min(stop_grace_seconds, 5))
                except psutil.TimeoutExpired:
                    owner_proc.kill()
                    owner_proc.wait(timeout=2)
                owner.mark_exited(exit_code=0)
            except psutil.NoSuchProcess:
                owner.mark_exited(exit_code=0)
            except (BrokenPipeError, OSError, psutil.TimeoutExpired):
                pass

        supervisor = self.get_existing_supervisord_process(quiet=True)
        supervisor_pid = None
        supervisor_shutdown_requested = False
        if supervisor is not None:
            try:
                supervisor_pid = supervisor.getPID()
            except _SUPERVISORD_ERRORS:
                supervisor_pid = None
            # Ask supervisord to stop each worker first so child shutdown follows
            # each worker's own stopasgroup/killasgroup/stopwaitsecs settings. The
            # direct psutil kill path below is only the final cleanup bound.
            try:
                final_states = {"STOPPED", "EXITED", "FATAL", "UNKNOWN"}
                if any(proc["statename"] not in final_states for proc in supervisor.getAllProcessInfo()):
                    supervisor.stopAllProcesses(False)
                    deadline = time.monotonic() + stop_grace_seconds
                    while time.monotonic() < deadline:
                        if all(proc["statename"] in final_states for proc in supervisor.getAllProcessInfo()):
                            break
                        time.sleep(0.2)
            except Fault as err:
                if err.faultCode != 6 or "SHUTDOWN_STATE" not in str(err):
                    logger.exception(f"Error stopping supervisord workers: {err!s}")
            except _SUPERVISORD_ERRORS as err:
                logger.exception(f"Error stopping supervisord workers: {err!s}")

            try:
                supervisor.shutdown()
                supervisor_shutdown_requested = True
            except Fault as err:
                if err.faultCode == 6 and "SHUTDOWN_STATE" in str(err):
                    supervisor_shutdown_requested = True
                else:
                    logger.exception(f"Error shutting down supervisord: {err!s}")
            except _SUPERVISORD_ERRORS:
                supervisor_shutdown_requested = True

        try:
            # First try to stop via the global proc reference
            if self._supervisord_proc and self._supervisord_proc.poll() is None:
                try:
                    logger.info(f"[*] Stopping supervisord process (pid={self._supervisord_proc.pid})...")
                    try:
                        psutil_proc = psutil.Process(self._supervisord_proc.pid)
                        children = psutil_proc.children(recursive=True)
                    except psutil.NoSuchProcess:
                        children = []
                    if not supervisor_shutdown_requested:
                        self._supervisord_proc.terminate()
                    wait_popen_and_kill_children(self._supervisord_proc, children, timeout=stop_grace_seconds)
                except (BrokenPipeError, OSError):
                    pass
                finally:
                    stopped_pid = self._supervisord_proc.pid
                    self._supervisord_proc = None
            else:
                stopped_pid = None

            live_supervisord = self._live_supervisord_processes_from_db()
            if stopped_pid is not None:
                live_supervisord = [(process, proc) for process, proc in live_supervisord if proc.pid != stopped_pid]
            if not live_supervisord:
                proc = self._fallback_supervisord_process_from_db()
                live_supervisord = [] if proc is None else [(None, proc)]
            if not live_supervisord:
                return

            for process, proc in live_supervisord:
                try:
                    logger.info(f"[*] Stopping older supervisord process (pid={proc.pid})...")
                    children = proc.children(recursive=True)
                    if not supervisor_shutdown_requested or supervisor is None or proc.pid != supervisor_pid:
                        proc.terminate()
                        for child in children:
                            try:
                                child.terminate()
                            except psutil.NoSuchProcess:
                                pass
                    wait_psutil_and_kill_children(proc, children, timeout=stop_grace_seconds)
                    if process is not None:
                        process.mark_exited(exit_code=0)
                except psutil.NoSuchProcess:
                    if process is not None:
                        process.mark_exited(exit_code=0)
                except (BrokenPipeError, OSError, psutil.TimeoutExpired, Fault):
                    pass
        finally:
            kill_remaining_processes(list(old_children))
            try:
                # clear PID file and socket file
                PID_FILE.unlink(missing_ok=True)
                self.get_sock_file().unlink(missing_ok=True)
            except OSError as err:
                _warn_background_cleanup("Could not clear supervisord pid/socket files", err)

    def stop_own_supervisord_process(self, *, record_exit: bool = True):
        """Stop only the supervisord child started by this Python process."""

        if not self._supervisord_proc or self._supervisord_proc.poll() is not None:
            self.reap_foreground_supervisord_process()
            return False

        stopped_pid = self._supervisord_proc.pid
        try:
            logger.info(f"[*] Stopping supervisord process (pid={stopped_pid})...")
            try:
                psutil_proc = psutil.Process(stopped_pid)
                children = psutil_proc.children(recursive=True)
            except psutil.NoSuchProcess:
                children = []

            # Foreground server shutdown should be fast and power-loss tolerant.
            # The caller explicitly requested immediate foreground shutdown.
            # Do not let supervisord spend worker stopwaitsecs draining the runner.
            try:
                os.killpg(stopped_pid, signal.SIGTERM)
            except (ProcessLookupError, PermissionError):
                self._supervisord_proc.terminate()
            for child in children:
                try:
                    child.terminate()
                except psutil.NoSuchProcess:
                    pass
            wait_popen_and_kill_children(self._supervisord_proc, children, timeout=2.0, kill_timeout=1.0)
            if record_exit:
                try:
                    Machine, Process = self.machine_model, self.process_model

                    rows = Process.objects.filter(
                        machine=Machine.current(),
                        process_type=self.supervisor_type,
                        status=Process.StatusChoices.RUNNING,
                        pwd=str(self.data_dir),
                        pid=stopped_pid,
                    ).order_by("pk")
                    for process in rows.paged_iterator(chunk_size=10):
                        process.mark_exited(exit_code=0)
                except _PROCESS_STATE_ERRORS as err:
                    _warn_background_cleanup("Could not mark supervisord process exited", err)
        except (BrokenPipeError, OSError, psutil.TimeoutExpired):
            pass
        finally:
            try:
                SOCK_FILE = self.get_sock_file()
                PID_FILE = SOCK_FILE.parent / PID_FILE_NAME
                if PID_FILE.exists() and PID_FILE.read_text().strip() == str(stopped_pid):
                    PID_FILE.unlink(missing_ok=True)
                    SOCK_FILE.unlink(missing_ok=True)
            except (OSError, RuntimeError, ValueError) as err:
                _warn_background_cleanup("Could not clear owned supervisord pid/socket files", err)
            self._supervisord_proc = None
        return True

    def reap_foreground_supervisord_process(self) -> None:
        # Reap the supervisord child owned by this foreground parent if it exited.

        if self._supervisord_proc and self._supervisord_proc.poll() is not None:
            self._supervisord_proc = None

    def start_new_supervisord_process(self, daemonize=False):
        if os.environ.get("SUPERVISOR_SERVER_URL"):
            raise RuntimeError("Refusing to start a nested supervisord from inside a supervisord-managed worker")

        SOCK_FILE = self.get_sock_file()
        WORKERS_DIR = SOCK_FILE.parent / WORKERS_DIR_NAME
        LOG_FILE = writable_log_path(self.logs_dir / LOG_FILE_NAME)
        CONFIG_FILE = SOCK_FILE.parent / CONFIG_FILE_NAME
        PID_FILE = SOCK_FILE.parent / PID_FILE_NAME
        stop_grace_seconds = configured_stopwaitsecs(tuple(self._desired_supervisord_workers.values()))

        logger.info(f"[*] Supervisord starting{' in background' if daemonize else ''}...")
        pretty_log_path = str(LOG_FILE)
        logger.info(f"    > Writing supervisord logs to: {pretty_log_path}")
        logger.info(f"    > Writing task worker logs to: {pretty_log_path.replace('supervisord.log', 'worker_*.log')}")
        logger.info(f"    > Using supervisord config file: {str(CONFIG_FILE)}")
        logger.info(f"    > Using supervisord UNIX socket: {str(SOCK_FILE)}")

        self.runtime_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        # clear out existing stale state files
        shutil.rmtree(WORKERS_DIR, ignore_errors=True)
        PID_FILE.unlink(missing_ok=True)
        self.get_sock_file().unlink(missing_ok=True)
        CONFIG_FILE.unlink(missing_ok=True)

        # create the supervisord config file
        self.create_supervisord_config(LOG_FILE)

        # Open log file for supervisord output
        command = [sys.executable, str(Path(__file__).with_name("supervisord.py")), f"--configuration={CONFIG_FILE}"]

        # Supervisor reports file-handler errors on stderr. Pointing stderr
        # back at that file makes ENOSPC in a single worker log kill Supervisor
        # and orphan all workers. Its own rotating activity log stays enabled.
        error_output = subprocess.DEVNULL if daemonize or self.daemon_child else None
        with open(LOG_FILE, "a") as log_handle:
            if daemonize:
                # Start supervisord in background (daemon mode)
                proc = subprocess.Popen(
                    command,
                    stdin=None,
                    stdout=log_handle,
                    stderr=error_output,
                    start_new_session=True,
                )
                current_started_at = psutil.Process(proc.pid).create_time()
                self._record_supervisord_process(proc)
                supervisor = self.wait_for_supervisord_ready()
                if supervisor is None:
                    _log_supervisord_startup_failure(proc, SOCK_FILE)
                self._stop_older_supervisord_processes(
                    current_pid=proc.pid, current_started_at=current_started_at, timeout=stop_grace_seconds
                )
                return supervisor

            # Keep supervisord foreground-owned by this process, but isolate it
            # from terminal Ctrl+C. The foreground parent owns user-facing server
            # signals and stops supervisord explicitly, so Ctrl+C does not also
            # interrupt worker shutdown.
            proc = subprocess.Popen(
                command,
                stdin=None,
                stdout=log_handle,
                stderr=error_output,
                start_new_session=True,
            )

            # Store the process so we can wait on it later

            self._supervisord_proc = proc
            current_started_at = psutil.Process(proc.pid).create_time()
            self._record_supervisord_process(proc)

            supervisor = self.wait_for_supervisord_ready()
            if supervisor is None:
                _log_supervisord_startup_failure(proc, SOCK_FILE)
            self._stop_older_supervisord_processes(current_pid=proc.pid, current_started_at=current_started_at, timeout=stop_grace_seconds)
            return supervisor

    def wait_for_supervisord_ready(self, max_wait_sec: float = 5.0, interval_sec: float = 0.1, *, quiet: bool = False):
        # Wait until Supervisor accepts requests on its local socket.
        deadline = time.monotonic() + max_wait_sec
        supervisor = None
        while time.monotonic() < deadline:
            supervisor = self.get_existing_supervisord_process(quiet=quiet, waiting_for_startup=True)
            if supervisor is not None:
                return supervisor
            time.sleep(interval_sec)
        return supervisor

    def get_or_create_supervisord_process(self, daemonize=False):
        """Connect to the Supervisor process for this directory, starting it if necessary."""
        SOCK_FILE = self.get_sock_file()
        WORKERS_DIR = SOCK_FILE.parent / WORKERS_DIR_NAME

        supervisor = self.get_existing_supervisord_process()
        if supervisor is None:
            if os.environ.get("SUPERVISOR_SERVER_URL"):
                raise RuntimeError(f"Refusing to start a nested supervisord; inherited supervisor is unavailable at unix://{SOCK_FILE}")
            self.stop_existing_supervisord_process()
            supervisor = self.start_new_supervisord_process(daemonize=daemonize)

        if supervisor is None:
            raise RuntimeError("Failed to start supervisord or connect to it")
        supervisor.getPID()  # make sure it doesn't throw an exception

        (WORKERS_DIR / "initial_startup.conf").unlink(missing_ok=True)

        return supervisor

    def start_worker(self, supervisor, daemon, lazy=False):
        # Start a worker under Supervisor with the supplied process settings.
        existing = get_worker(supervisor, daemon["name"])
        if isinstance(existing, dict) and existing.get("statename") in ("STARTING", "RUNNING"):
            return existing
        return self.sync_supervisord_workers(supervisor, [(daemon, lazy)], prune=False).get(daemon["name"])
