import os
import shlex
import socket
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import django
import psutil
import pytest
from jobs.models import Machine, Process

from django_supervisord_takeover.supervisord_util import CONFIG_FILE_NAME, Supervisord, get_worker, stop_worker
from django_supervisord_takeover.workers import SupervisordWorkers


@pytest.mark.django_db(transaction=True)
def test_supervisord_worker(tmp_path, capsys):
    # The macOS Unix socket path limit is shorter than pytest's temp paths.
    with tempfile.TemporaryDirectory(dir="/tmp") as runtime:
        manager = Supervisord(
            data_dir=tmp_path,
            runtime_dir=Path(runtime),
            logs_dir=tmp_path / "logs",
            machine_model=Machine,
            process_model=Process,
            process_timeout=60,
        )

        def parse_date(value):
            if value is None:
                return None
            if isinstance(value, str):
                return datetime.fromisoformat(value).replace(tzinfo=timezone.utc)
            return datetime.fromtimestamp(value, tz=timezone.utc)

        source = SupervisordWorkers(
            supervisor=manager.get_existing_supervisord_process,
            config_file=lambda: manager.get_sock_file().parent / CONFIG_FILE_NAME,
            processes=lambda: Process.objects.filter(machine=Machine.current()),
            command="supervisord",
            logs=manager.logs_dir,
            parse_date=parse_date,
            # The private Unix server bypasses Supervisor's HTTP interface initialization log.
            startup_marker="supervisord started with pid",
        )
        assert source.workers() is None
        assert source.worker("supervisord", max_bytes=100_000) is None
        try:
            supervisor = manager.get_or_create_supervisord_process()
            pid = supervisor.getPID()
            assert psutil.Process(pid).ppid() == os.getpid()
            assert manager.get_sock_file().stat().st_mode & 0o777 == 0o700
            row = Process.objects.get(pid=pid, status=Process.StatusChoices.RUNNING)
            assert row.parent.pid == os.getpid()
            assert manager.get_or_create_supervisord_process().getPID() == pid
            worker = dict(
                name="http",
                command=shlex.join([sys.executable, "-m", "http.server", "--bind", "127.0.0.1", "0"]),
                autostart="false",
                autorestart="false",
            )
            assert manager.start_worker(supervisor, worker, lazy=True)["statename"] == "STOPPED"
            stopped = next(item for item in source.workers() if item.name == "http")
            assert stopped.pid is None
            assert stopped.state == "STOPPED"
            info = manager.start_worker(supervisor, worker)
            assert info["statename"] == "RUNNING"
            child = psutil.Process(info["pid"])
            assert child.ppid() == pid
            assert manager.start_worker(supervisor, worker)["pid"] == child.pid
            workers = source.workers()
            assert workers[0].name == "supervisord"
            assert workers[0].pid == pid
            assert workers[0].process_id == str(row.id)
            http = next(item for item in workers if item.name == "http")
            assert http.pid == child.pid
            assert http.command == worker["command"]
            assert http.state == "RUNNING"
            detail = source.worker("http", max_bytes=100_000)
            assert detail.name == http.name
            assert detail.pid == child.pid
            assert detail.config["command"] == http.command
            status = source.worker("supervisord", max_bytes=100_000)
            assert status.pid == pid
            assert status.started and status.uptime
            assert status.config == source.config_file().read_text()
            assert status.recent_logs.endswith("\n")
            # Running a foreground command must not restart a long-lived
            # service or replay the previous command's terminal output.
            log = manager.logs_dir / "version.log"
            log.write_text("previous invocation\n")
            version = {
                "name": "version",
                "command": shlex.join([sys.executable, "-m", "django", "--version"]),
                "stdout_logfile": str(log.relative_to(tmp_path)),
                "autostart": "false",
                "autorestart": "false",
            }
            capsys.readouterr()
            assert manager.run_worker(supervisor, version) == 0
            assert capsys.readouterr().err == django.get_version() + "\n"
            assert log.read_text() == f"previous invocation\n{django.get_version()}\n"
            assert get_worker(supervisor, "http")["pid"] == child.pid
            assert stop_worker(supervisor, "http")
            assert get_worker(supervisor, "http") is None
            assert not child.is_running()
        finally:
            manager.stop_own_supervisord_process()
        row.refresh_from_db()
        assert row.status == Process.StatusChoices.EXITED
        assert not manager.get_sock_file().exists()
        assert not psutil.pid_exists(pid)


def test_worker_log_tail_follows_renamed_log_after_gap(tmp_path, capsys):
    from django_supervisord_takeover.supervisord_util import tail_multiple_worker_logs

    log_path = tmp_path / "worker_uvicorn.log"
    rotated = log_path.with_suffix(".log.1")
    log_path.write_text("history-not-tailed\n")
    poll = 0

    def keep_running():
        nonlocal poll
        poll += 1
        if poll == 1:
            # The follower has already opened the original file at EOF.
            with log_path.open("a") as writer:
                writer.write("old-before-rename\n")
                writer.flush()
                log_path.rename(rotated)
                writer.write("old-after-rename\n")
            return True
        if poll == 2:
            assert not log_path.exists()
            assert capsys.readouterr().err.splitlines() == ["old-before-rename", "old-after-rename"]
            log_path.write_text("replacement-first\nreplacement-second\n")
            return True
        return False

    assert tail_multiple_worker_logs([str(log_path)], keep_running=keep_running, data_dir=tmp_path) == "transferred"
    assert capsys.readouterr().err.splitlines() == ["replacement-first", "replacement-second"]


def test_worker_log_tail_survives_failed_stderr(tmp_path):
    from contextlib import redirect_stderr
    from io import FileIO, TextIOWrapper

    from django_supervisord_takeover.supervisord_util import tail_multiple_worker_logs

    log_path = tmp_path / "worker_uvicorn.log"
    log_path.touch()

    def keep_running():
        if log_path.stat().st_size:
            return False
        log_path.write_text("worker started\n")
        return True

    # Use a real failed write even on macOS, which has no /dev/full.
    read_fd, write_fd = os.pipe()
    os.close(read_fd)
    with TextIOWrapper(FileIO(write_fd, "w"), write_through=True) as output, redirect_stderr(output):
        assert tail_multiple_worker_logs([str(log_path)], keep_running=keep_running, data_dir=tmp_path) == "transferred"


@pytest.mark.parametrize("host,family", [("127.0.0.1", socket.AF_INET), ("::1", socket.AF_INET6)])
def test_server_port_probe_uses_address_family(host, family):
    from django_supervisord_takeover.supervisord_util import is_port_in_use

    with socket.socket(family, socket.SOCK_STREAM) as listener:
        listener.bind((host, 0))
        port = listener.getsockname()[1]
        listener.listen()
        assert is_port_in_use(host, port)
    assert not is_port_in_use(host, port)


def test_worker_environment_clears_stale_venv_for_global_executable():
    from django_supervisord_takeover.supervisord_util import worker_environment, worker_environment_value

    executable = Path("/usr/bin/env")
    worker = {"environment": worker_environment([str(executable)])}
    assert worker_environment_value(worker, "VIRTUAL_ENV") == ""
    assert worker_environment_value(worker, "PATH").split(os.pathsep)[0] == str(executable.parent)
