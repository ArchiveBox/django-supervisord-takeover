import subprocess
import sys
from contextlib import contextmanager
from datetime import datetime

import psutil
import pytest
from django.db.models import Q
from django.utils import timezone
from jobs.models import Machine, Process

from django_supervisord_takeover.supervisord_util import Supervisord
from django_supervisord_takeover.takeover_util import RunnerGate, Takeover, foreground_update

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def manager(tmp_path):
    return Supervisord(
        data_dir=tmp_path,
        runtime_dir=tmp_path / "run",
        logs_dir=tmp_path / "logs",
        machine_model=Machine,
        process_model=Process,
        process_timeout=60,
    )


@contextmanager
def server(directory):
    # A command can take over only after its row matches a live process in this PID namespace.
    cmd = [sys.executable, "-u", "-m", "http.server", "--bind", "127.0.0.1", "0"]
    with subprocess.Popen(cmd, cwd=directory, stdout=subprocess.PIPE, text=True) as child:
        try:
            assert child.stdout.readline().startswith("Serving HTTP on 127.0.0.1")
            yield Process.objects.create(
                machine=Machine.current(),
                process_type=Process.TypeChoices.WORKER,
                worker_type="http",
                pwd=str(directory),
                cmd=cmd,
                pid=child.pid,
                env=Process.current_env(),
                started_at=datetime.fromtimestamp(psutil.Process(child.pid).create_time(), tz=timezone.get_current_timezone()),
                status=Process.StatusChoices.RUNNING,
            )
        finally:
            child.terminate()
            child.wait(timeout=5)


def test_foreground_runner_owner_prefers_newer_update_over_server(manager):
    http = Q(worker_type="http")
    update = Q(worker_type="update")
    runtime = Takeover(supervisord=manager, priorities=(http, update))
    foreground = Takeover(supervisord=manager, priorities=(http | update,))
    with server(manager.data_dir) as web:
        update_cmd = foreground.current_command(Process.TypeChoices.CLI, worker_type="update")
        assert runtime.owner() == web
        assert foreground.owner() == update_cmd
        assert foreground.owner(exclude_id=update_cmd.id) == web
        with foreground_update(update_cmd, "index"):
            assert foreground.owner() == web
        assert foreground.owns(update_cmd)
    assert runtime.owner() == update_cmd
    web.refresh_from_db()
    assert web.status == Process.StatusChoices.EXITED
    assert runtime.standby(update_cmd)["resumed"] is False


def test_runtime_stack_owner_ignores_supervised_orphan_runner(manager):
    runtime = Takeover(supervisord=manager, priorities=(Q(worker_type="http") & ~Q(parent__process_type=manager.supervisor_type),))
    with server(manager.data_dir) as web:
        assert runtime.owner() == web
        web.parent = runtime.current_command(manager.supervisor_type)
        web.save(update_fields=["parent"])
        assert runtime.owner() is None


def test_single_runner_gate(manager):
    policy = Takeover(supervisord=manager, priorities=(Q(process_type=Process.TypeChoices.WORKER),))
    command = policy.current_command(Process.TypeChoices.CLI)
    gate = RunnerGate(
        supervisord=manager, process_type=Process.TypeChoices.WORKER, active_worker_type="active", waiting_worker_type="waiting"
    )
    assert gate.enter_single_runner_gate(command)
    command.refresh_from_db()
    assert command.worker_type == gate.active_worker_type
    assert gate.live_runner_processes() == [command]
