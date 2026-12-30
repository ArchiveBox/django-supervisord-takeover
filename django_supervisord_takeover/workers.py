"""Read Supervisor state for a worker list or one worker's detail page."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from django.utils import timezone

from .supervisord_util import SupervisorInfo, get_worker


@dataclass(kw_only=True)
class WorkerInfo:
    name: str = ""
    process_type: str = ""
    state: str = ""
    pid: int | None = None
    process_id: str | None = None
    uptime: str = ""
    started: str = ""
    stopped: str = ""
    command: str = ""
    logfile: str = ""
    log_key: str = ""
    exit_status: str = ""
    config: str | dict[str, object] = ""
    recent_logs: str = ""


@dataclass(kw_only=True)
class SupervisordWorkers:
    """Pass the connection and queryset as callables so unauthorized requests never read process data."""

    supervisor: Callable[[], SupervisorInfo | None]
    config_file: Callable[[], Path]
    processes: Callable
    command: str
    logs: Path
    parse_date: Callable[[object], datetime | None]
    manager: str = "supervisord"
    manager_log: str = "logs/supervisord.log"
    startup_marker: str = "RPC interface 'supervisor' initialized"

    def format_parsed_datetime(self, value: object) -> str:
        parsed = self.parse_date(value)
        return parsed.strftime("%Y-%m-%d %H:%M:%S") if parsed else ""

    def workers(self) -> list[WorkerInfo] | None:
        supervisor = self.supervisor()
        if supervisor is None:
            return None

        all_config: dict[str, dict[str, object]] = {}
        config_items = supervisor.getAllConfigInfo()
        if not isinstance(config_items, list):
            config_items = []
        for config_data in config_items:
            if not isinstance(config_data, dict):
                continue
            config_name = config_data.get("name")
            if not isinstance(config_name, str):
                continue
            all_config[config_name] = config_data

        # Collect every PID we plan to show so we can resolve them to Process rows
        # in a single query. supervisord's per-worker description carries the pid
        # in the form ``pid 12345, uptime 0:01:23`` (or just the bare ``pid``
        # placeholder when stopped); we ignore non-numeric values.
        process_items = supervisor.getAllProcessInfo()
        if not isinstance(process_items, list):
            process_items = []

        def _parse_worker_pid_and_uptime(description: str) -> tuple[int | None, str]:
            body = description.replace("pid ", "", 1)
            pid_part, _, uptime_part = body.partition(", uptime ")
            try:
                return int(pid_part.strip()), uptime_part.strip()
            except ValueError:
                return None, ""

        pids: set[int] = set()
        supervisor_pid = supervisor.getPID()
        if isinstance(supervisor_pid, int):
            pids.add(supervisor_pid)
        for proc_data in process_items:
            if not isinstance(proc_data, dict):
                continue
            pid_int, _ = _parse_worker_pid_and_uptime(str(proc_data.get("description") or ""))
            if pid_int is not None:
                pids.add(pid_int)

        pid_to_process_id: dict[int, str] = {}
        pid_to_process_type: dict[int, str] = {}
        if pids:
            try:
                for row in (
                    self.processes().filter(pid__in=pids).order_by("pid", "-started_at", "-created_at").only("id", "pid", "process_type")
                ):
                    if row.pid in pid_to_process_id:
                        continue  # keep the most recent row per PID
                    pid_to_process_id[row.pid] = str(row.id)
                    pid_to_process_type[row.pid] = row.process_type

            except (ImportError, RuntimeError, TypeError, ValueError):
                pass

        # Add top row for supervisord process manager. supervisord exposes its
        # state + pid over XML-RPC but not its own start time / exit status / uptime,
        # so we read those from the OS process (or fall back to the Process row
        # recorded in _record_supervisord_process). Exit status stays blank while
        # it's RUNNING — supervisord wouldn't be answering RPC if it had exited.
        supervisor_state = supervisor.getState()
        state_name = str(supervisor_state.get("statename") if isinstance(supervisor_state, dict) else "")
        supervisor_started = ""
        supervisor_uptime = ""
        try:
            import time as _time

            import psutil

            ps_proc = psutil.Process(supervisor_pid)
            create_time = ps_proc.create_time()
            supervisor_started = self.format_parsed_datetime(create_time)
            seconds = max(int(_time.time() - create_time), 0)
            hours, remainder = divmod(seconds, 3600)
            minutes, secs = divmod(remainder, 60)
            supervisor_uptime = f"{hours}:{minutes:02d}:{secs:02d}"
        except (ImportError, RuntimeError, TypeError, ValueError):
            try:
                row = (
                    self.processes()
                    .filter(
                        process_type=self.manager,
                        pid=supervisor_pid,
                    )
                    .order_by("-started_at")
                    .first()
                )
                if row and row.started_at:
                    supervisor_started = row.started_at.strftime("%Y-%m-%d %H:%M:%S")
                    seconds = max(int((timezone.now() - row.started_at).total_seconds()), 0)
                    hours, remainder = divmod(seconds, 3600)
                    minutes, secs = divmod(remainder, 60)
                    supervisor_uptime = f"{hours}:{minutes:02d}:{secs:02d}"
            except (RuntimeError, TypeError, ValueError):
                pass

        workers = [
            WorkerInfo(
                name=self.manager,
                process_type=self.manager,
                state=state_name,
                pid=supervisor_pid if isinstance(supervisor_pid, int) else None,
                process_id=pid_to_process_id.get(supervisor_pid),
                uptime=supervisor_uptime,
                started=supervisor_started or "-",
                command=self.command,
                logfile=self.manager_log,
                log_key=self.manager,
                exit_status="" if state_name == "RUNNING" else "-",
            )
        ]
        # Add a row for each worker process managed by supervisord
        for proc_data in process_items:
            if not isinstance(proc_data, dict):
                continue
            proc_name = str(proc_data.get("name") or "")
            proc_description = str(proc_data.get("description") or "")
            proc_start = proc_data.get("start")
            proc_logfile = str(proc_data.get("stdout_logfile") or "")
            proc_config = all_config.get(proc_name, {})
            pid_int, uptime_str = _parse_worker_pid_and_uptime(proc_description)

            workers.append(
                WorkerInfo(
                    name=proc_name,
                    process_type=pid_to_process_type.get(pid_int, "worker") if pid_int else "worker",
                    state=str(proc_data.get("statename") or ""),
                    pid=pid_int,
                    process_id=pid_to_process_id.get(pid_int) if pid_int is not None else None,
                    uptime=uptime_str,
                    started=self.format_parsed_datetime(proc_start),
                    command=str(proc_config.get("command") or ""),
                    logfile=proc_logfile,
                    log_key=proc_logfile.split("/")[-1].split(".")[0],
                    exit_status=str(proc_data.get("exitstatus") or ""),
                )
            )
        return workers

    def worker(self, key: str, *, max_bytes: int) -> WorkerInfo | None:
        supervisor = self.supervisor()
        if supervisor is None:
            return None

        all_config: list[dict[str, object]] = []
        config_items = supervisor.getAllConfigInfo()
        if not isinstance(config_items, list):
            config_items = []
        for config_data in config_items:
            if isinstance(config_data, dict):
                all_config.append(config_data)

        if key == self.manager:
            relevant_config = self.config_file().read_text()
            supervisor_log = self.logs / Path(self.manager_log).name
            # Rotation can remove the startup entry while supervisord is still running.
            try:
                with supervisor_log.open("rb") as log_file:
                    startup_logs = log_file.read(max_bytes).decode("utf-8", errors="replace")
                    log_file.seek(max(supervisor_log.stat().st_size - max_bytes, 0))
                    relevant_logs = log_file.read(max_bytes).decode("utf-8", errors="replace")
            except (FileNotFoundError, NotADirectoryError):
                startup_logs = relevant_logs = ""
            startup_lines = [line for line in startup_logs.split("\n") if self.startup_marker in line]
            start_ts = startup_lines[-1].split(",", 1)[0] if startup_lines else None
            start_dt = self.parse_date(start_ts)
            uptime = str(timezone.now() - start_dt).split(".")[0] if start_dt else ""
            supervisor_state = supervisor.getState()

            return WorkerInfo(
                name=self.manager,
                pid=supervisor.getPID(),
                state=str(supervisor_state.get("statename") if isinstance(supervisor_state, dict) else ""),
                started=self.format_parsed_datetime(start_ts),
                logfile=self.manager_log,
                uptime=uptime,
                config=relevant_config,
                recent_logs=relevant_logs,
            )

        worker_data = get_worker(supervisor, key)
        proc = worker_data if isinstance(worker_data, dict) else {}
        config = next((config for config in all_config if config.get("name") == key), {})
        log_result = supervisor.tailProcessStdoutLog(key, -max_bytes, max_bytes)
        return WorkerInfo(
            name=str(proc.get("name") or ""),
            pid=proc.get("pid"),
            state=str(proc.get("statename") or ""),
            started=self.format_parsed_datetime(proc.get("start")),
            stopped=self.format_parsed_datetime(proc.get("stop")),
            exit_status=str(proc.get("exitstatus") or ""),
            logfile=str(proc.get("stdout_logfile") or ""),
            uptime=str(proc.get("description") or "").split("uptime ", 1)[-1],
            config=config,
            recent_logs=str(log_result[0] if isinstance(log_result, tuple) else log_result),
        )
