"""Coordinate local foreground commands using the project's process records.

A PID is only meaningful in its own namespace. No database transaction or
filesystem lock is held while commands are running or waiting to take over.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass

from django.db import IntegrityError
from django.db.models import Q
from django.utils import timezone

from .shutdown_util import raise_if_shutdown_requested
from .supervisord_util import Supervisord

logger = logging.getLogger(__name__)


@dataclass(kw_only=True)
class Takeover:
    """Create this when a foreground command starts. Call `current_command()` to record the process. Other commands
    read these records to choose an owner. The newest live process matching the first applicable priority wins.

    Use Django `Q` expressions in priority order. Here an active HTTP worker has priority over an update command
    on the same machine and in the same directory.

    ```python
    from django.db.models import Q
    from django_supervisord_takeover.takeover_util import Takeover

    takeover = Takeover(
        supervisord=manager,
        priorities=(Q(worker_type="http"), Q(worker_type="update")),
    )
    command = takeover.current_command(Process.TypeChoices.CLI, worker_type="update")
    takeover.standby(command)
    ```

    Use `on_standby` to report which command is active while the other waits.
    """

    supervisord: Supervisord
    priorities: tuple[Q, ...]
    interval: float = 2.0
    on_standby: Callable[[object | None], None] | None = None

    def current_command(self, process_type: str, *, worker_type: str | None = None, **fields: object):
        """Record the current process under the given command type so other commands can identify it."""
        proc = self.supervisord.process_model.current()
        proc.mark_running(
            process_type=process_type,
            pwd=str(self.supervisord.data_dir),
            timeout=self.supervisord.process_timeout,
            **({"worker_type": worker_type} if worker_type is not None else {}),
            **fields,
        )
        return proc

    def owner(self, *, exclude_id=None):
        """Return the local process with the highest priority, optionally excluding one process ID."""
        Process = self.supervisord.process_model
        base_qs = Process.objects.filter(
            machine=self.supervisord.machine_model.current(),
            status=Process.StatusChoices.RUNNING,
            pwd=str(self.supervisord.data_dir),
        )
        if exclude_id is not None:
            base_qs = base_qs.exclude(id=exclude_id)

        # Polling only needs identity and liveness. Log bodies can be large.
        base_qs = base_qs.defer("stdout", "stderr")
        for priority in self.priorities:
            qs = base_qs.filter(priority).order_by("-created_at", "-modified_at")
            for proc in qs.paged_iterator(chunk_size=50):
                if proc.is_running:
                    return proc
                proc.mark_exited(exit_code=proc.exit_code if proc.exit_code is not None else 0)
        return None

    def owns(self, command) -> bool:
        """Check whether this command currently has priority over other local commands."""
        owner = self.owner()
        return bool(owner and owner.id == command.id)

    def standby(
        self,
        command,
        *,
        work_is_complete: Callable[[], bool] | None = None,
        ready: Callable[[], bool] | None = None,
    ) -> dict[str, object]:
        """Wait for the command to regain priority and become ready, or return early if another process finished its work."""
        announced = False
        previous_owner_pid = None
        while True:
            if work_is_complete is not None and work_is_complete():
                return {"resumed": announced, "previous_owner_pid": previous_owner_pid, "work_completed": True}
            if self.owns(command) and (ready is None or ready()):
                break
            self.supervisord.reap_foreground_supervisord_process()
            if not announced:
                owner = self.owner()
                previous_owner_pid = owner.pid if owner else "unknown"
                if self.on_standby:
                    self.on_standby(owner)
                else:
                    logger.info(
                        "A newer process took over (pid=%s). Work will resume here if that process exits and work still remains.",
                        previous_owner_pid,
                    )
                announced = True
            time.sleep(self.interval)
        command.modified_at = timezone.now()
        command.save(update_fields=["modified_at"])
        return {"resumed": announced, "previous_owner_pid": previous_owner_pid, "work_completed": False}

    def wait_for_foreground_update(self, *, process_type: str, worker_type: str, timeout: float) -> None:
        """Wait for a foreground update to release its services. Raise `RuntimeError` if it exceeds the timeout in seconds."""
        Process = self.supervisord.process_model
        active = Process.objects.filter(
            machine=self.supervisord.machine_model.current(),
            process_type=process_type,
            status=Process.StatusChoices.RUNNING,
            worker_type=worker_type,
            pwd=str(self.supervisord.data_dir),
        ).defer("stdout", "stderr")
        deadline = time.monotonic() + timeout
        while any(process.is_running for process in active.iterator()):
            raise_if_shutdown_requested()
            if time.monotonic() >= deadline:
                raise RuntimeError("Foreground update did not release services before takeover")
            time.sleep(0.05)


@contextmanager
def foreground_update(command, worker_type: str):
    # Publish before checking leadership so a new owner sees work already admitted.
    """Temporarily mark a command as updating services so a new owner can wait for the update to finish."""
    previous_worker_type = command.worker_type
    command.worker_type = worker_type
    command.save(update_fields=["worker_type"])
    try:
        yield
    finally:
        command.worker_type = previous_worker_type
        command.save(update_fields=["worker_type"])


@dataclass(kw_only=True)
class RunnerGate:
    """Use one active runner per machine and data directory. The process model’s database constraint decides which waiting command can start. [Example with Django process records](tests/test_takeover_util.py)

    ```python
    from django_supervisord_takeover.takeover_util import RunnerGate

    gate = RunnerGate(
        supervisord=manager,
        process_type=Process.TypeChoices.WORKER,
        active_worker_type="active",
        waiting_worker_type="waiting",
    )
    if gate.enter_single_runner_gate(command):
        manager.start_worker(supervisor, worker)
    ```
    """

    supervisord: Supervisord
    process_type: str
    active_worker_type: str
    waiting_worker_type: str
    graceful_timeout: float = 5.0
    on_overlap: Callable[[], None] | None = None
    foreign_machine_exists: Callable[[], bool] | None = None

    def live_runner_processes(self):
        """Return the runners that can be verified on this machine."""
        Process = self.supervisord.process_model
        machine = self.supervisord.machine_model.current()
        Process.cleanup_stale_running(machine=machine)
        qs = Process.objects.filter(
            status=Process.StatusChoices.RUNNING,
            process_type=self.process_type,
            worker_type__in=(self.active_worker_type, self.waiting_worker_type, ""),
            pwd=str(self.supervisord.data_dir),
        )
        foreign_machine_exists = self.foreign_machine_exists and self.foreign_machine_exists()
        qs = qs.filter(machine=machine)
        live = []
        foreign_namespace_ids = []
        for process in qs.order_by("started_at", "created_at").paged_iterator(chunk_size=20):
            if not process.shares_pid_namespace:
                foreign_namespace_ids.append(process.id)
                continue
            if process.is_running:
                live.append(process)
        if foreign_machine_exists or foreign_namespace_ids:
            if self.on_overlap:
                self.on_overlap()
            else:
                logger.warning("Multiple runners share a working directory across machines or PID namespaces.")
        if foreign_namespace_ids:
            now = timezone.now()
            Process.objects.filter(id__in=foreign_namespace_ids, status=Process.StatusChoices.RUNNING).update(
                status=Process.StatusChoices.EXITED,
                exit_code=0,
                ended_at=now,
                retry_at=None,
                modified_at=now,
            )
        return live

    def enter_single_runner_gate(self, command) -> bool:
        # Try to become the active runner. Check the returned boolean before starting any work.

        command.mark_running(
            process_type=self.process_type,
            worker_type=self.waiting_worker_type,
            pwd=str(self.supervisord.data_dir),
            timeout=self.supervisord.process_timeout,
        )
        while True:
            runners = self.live_runner_processes()
            if all(process.id != command.id for process in runners):
                command.refresh_from_db()
                command.mark_running(
                    process_type=self.process_type,
                    worker_type=self.waiting_worker_type,
                    pwd=str(self.supervisord.data_dir),
                    timeout=self.supervisord.process_timeout,
                )
                runners = self.live_runner_processes()

            newest = max(runners, key=lambda process: (process.started_at or process.created_at, process.created_at, str(process.id)))
            if newest.id != command.id:
                logger.info("Newer runner pid=%s is taking over, exiting this runner.", newest.pid)
                return False

            older_runners = [process for process in runners if process.id != command.id]
            if older_runners:
                for process in older_runners:
                    logger.info("Stopping older runner process (pid=%s)...", process.pid)
                    process.kill_tree(graceful_timeout=self.graceful_timeout)
                time.sleep(0.1)
                continue

            try:
                command.mark_running(
                    process_type=self.process_type,
                    worker_type=self.active_worker_type,
                    pwd=str(self.supervisord.data_dir),
                    timeout=self.supervisord.process_timeout,
                )
                return True
            except IntegrityError:
                # A hard-killed runner may leave the unique active-runner row behind.
                # The next loop starts by proving each RUNNING Process row still maps
                # to a live OS process, then marks dead rows EXITED before retrying.
                command.refresh_from_db()
                time.sleep(0.1)
