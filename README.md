[![Tests](https://github.com/ArchiveBox/django-supervisord-takeover/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/ArchiveBox/django-supervisord-takeover/actions/workflows/tests.yml)
![Django 5.2+](https://img.shields.io/badge/Django-5.2%2B-0C4B33?logo=django&logoColor=white)
![Python 3.12+](https://img.shields.io/badge/Python-3.12%2B-306998?logo=python&logoColor=white)

**django-supervisord-takeover** lets Django commands share background workers managed by [Supervisor](https://supervisord.org/).

- Reuse running services across commands.
- Set priorities for commands that need the same workers.
- Start and stop workers from the terminal.
- Follow several logs together.
- View worker status, uptime and recent output in Django.

![Start Supervisor and a local HTTP worker from Django](https://raw.githubusercontent.com/ArchiveBox/django-supervisord-takeover/main/docs/images/supervisord.png)

1. **Install** · [Supervisor](https://pypi.org/project/supervisor/) and Django process records

   ```sh
   uv add git+https://github.com/ArchiveBox/django-supervisord-takeover.git \
          git+https://github.com/ArchiveBox/django-machine-process.git
   ```

2. **Process records** · [`jobs/models.py`](https://github.com/ArchiveBox/django-supervisord-takeover/blob/main/tests/jobs/models.py) and [settings](https://github.com/ArchiveBox/django-supervisord-takeover/blob/main/tests/settings.py)

   ```python
   INSTALLED_APPS += ["django_machine_process", "jobs"]
   ```

   ```sh
   uv run python manage.py makemigrations jobs
   uv run python manage.py migrate
   ```

3. **`uv run python manage.py shell`** · serve the `public/` directory at `http://127.0.0.1:8000/`

   ```python
   import shlex
   import sys
   from pathlib import Path

   from django_supervisord_takeover.supervisord_util import Supervisord
   from jobs.models import Machine, Process

   root = Path.cwd()
   manager = Supervisord(
       data_dir=root,
       runtime_dir=root / "run",
       logs_dir=root / "logs",
       machine_model=Machine,
       process_model=Process,
       process_timeout=60,
   )
   supervisor = manager.get_or_create_supervisord_process()
   command = [sys.executable, "-m", "http.server", "--bind", "127.0.0.1", "8000"]
   worker = {
       "name": "http",
       "command": shlex.join([*command, "--directory", str(root / "public")]),
       "startsecs": "1",
       "autostart": "false",
       "autorestart": "false",
   }
   manager.start_worker(supervisor, worker)["statename"]
   ```

4. **Stop the worker** · leave other services running

   ```python
   from django_supervisord_takeover.supervisord_util import stop_worker

   stop_worker(supervisor, "http")
   ```

   `manager.stop_own_supervisord_process()` stops the Supervisor instance started by this command.

![Check the HTTP response and worker status, then stop the worker and Supervisor](https://raw.githubusercontent.com/ArchiveBox/django-supervisord-takeover/main/docs/images/workers.png)

[django-machine-process](https://github.com/ArchiveBox/django-machine-process) · [Worker logs and status](https://github.com/ArchiveBox/django-supervisord-takeover/blob/main/django_supervisord_takeover/workers.py) · [ArchiveBox worker views](https://github.com/ArchiveBox/ArchiveBox/blob/dev/archivebox/config/views.py) · [Supervisor configuration](https://supervisord.org/configuration.html)

## API Reference

[`foreground_shutdown_signals`](#foreground_shutdown_signals) · [`foreground_parent_watchdog`](#foreground_parent_watchdog) · [`tail_multiple_worker_logs`](#tail_multiple_worker_logs) · [`Supervisord`](#supervisord) · [`Takeover`](#takeover) · [`foreground_update`](#foreground_update) · [`RunnerGate`](#runnergate) · [`SupervisordWorkers`](#supervisordworkers)

### `foreground_shutdown_signals`

[`from django_supervisord_takeover.shutdown_util import foreground_shutdown_signals`](https://github.com/ArchiveBox/django-supervisord-takeover/blob/main/django_supervisord_takeover/shutdown_util.py#L173)

- The first shutdown signal gives a foreground command time to finish its work. A second signal exits immediately.
- Use `raise_on_first_signal=False` for a loop that checks the shutdown state between batches.
- The context manager restores the previous signal handlers when the command exits.

```python
foreground_shutdown_signals(
    handled_signals=(signal.SIGHUP, signal.SIGINT, signal.SIGTERM), *,
    first_signal_message='\n[🛑] Got {signal_name}, stopping gracefully...\n',
    on_signal=None, interrupt_handlers=None, raise_on_first_signal=True,
)
```

### `foreground_parent_watchdog`

[`from django_supervisord_takeover.shutdown_util import foreground_parent_watchdog`](https://github.com/ArchiveBox/django-supervisord-takeover/blob/main/django_supervisord_takeover/shutdown_util.py#L238)

Watch the process that launched a foreground command and request shutdown if that parent exits.

```python
from django_supervisord_takeover.shutdown_util import foreground_parent_watchdog, foreground_shutdown_signals

check = {
    "name": "check",
    "command": shlex.join([sys.executable, "manage.py", "check"]),
    "stdout_logfile": "logs/check.log",
    "autostart": "false",
    "autorestart": "false",
}
with foreground_shutdown_signals(), foreground_parent_watchdog():
    exit_code = manager.run_worker(supervisor, check)
```

```python
foreground_parent_watchdog(
    *, enabled=True, check_interval=2.0, shutdown_signal=signal.SIGTERM,
)
```

### `tail_multiple_worker_logs`

[`from django_supervisord_takeover.supervisord_util import tail_multiple_worker_logs`](https://github.com/ArchiveBox/django-supervisord-takeover/blob/main/django_supervisord_takeover/supervisord_util.py#L277)

Follow multiple worker logs in one terminal across log rotations.

```python
from django_supervisord_takeover.supervisord_util import tail_multiple_worker_logs

tail_multiple_worker_logs(["logs/http.log", "logs/import.log"], data_dir=root)
```

For a status page, [`SupervisordWorkers`](https://github.com/ArchiveBox/django-supervisord-takeover/blob/main/tests/test_supervisord.py) combines Supervisor’s live data with Django process records. `workers()` lists processes and `worker(name, max_bytes=...)` includes the configuration and recent logs.

```python
tail_multiple_worker_logs(
    log_files, follow=True, proc=None, keep_running=None, *, data_dir,
)
```

### `Supervisord`

[`from django_supervisord_takeover.supervisord_util import Supervisord`](https://github.com/ArchiveBox/django-supervisord-takeover/blob/main/django_supervisord_takeover/supervisord_util.py#L406)

Create one manager per data directory when a command starts. It tracks the Supervisor child it launches and
the worker definitions last supplied to [`sync_supervisord_workers()`](#supervisordsync_supervisord_workers). Shutdown uses those definitions to decide
how long workers have to exit.

- `start_worker(supervisor, worker, lazy=True)` registers a worker for later use.
- `run_worker(supervisor, worker)` runs a foreground command. Set `stdout_logfile` in its worker
  configuration to follow output from the current run.
- `start_workers(worker_plan)` starts a group of services and follows their logs until shutdown or takeover.

```python
Supervisord(
    *, data_dir, runtime_dir, logs_dir, machine_model, process_model,
    process_timeout, supervisor_type='supervisord', user=0,
    daemon_child=False, environment=dict(), worker_log_base_dir_env=None,
    stop_stale_service_processes=None,
)
```

#### `Supervisord.create_worker_config`

Write the Supervisor configuration for one worker process.

`create_worker_config(daemon)`

#### `Supervisord.sync_supervisord_workers`

Pass pairs of worker settings and a flag for delayed startup. Supervisor reloads changed definitions and starts
workers that should run immediately. By default, workers missing from the new list are removed.

`sync_supervisord_workers(supervisor, workers, *, prune=True)`

#### `Supervisord.stop_own_supervisord_process`

Stop only the supervisord child started by this Python process.

`stop_own_supervisord_process(*, record_exit: bool = True)`

#### `Supervisord.get_or_create_supervisord_process`

Connect to the Supervisor process for this directory, starting it if necessary.

`get_or_create_supervisord_process(daemonize=False)`

#### `Supervisord.start_worker`

Start a worker under Supervisor with the supplied process settings.

`start_worker(supervisor, daemon, lazy=False)`

#### `Supervisord.run_worker`

Start one worker, forward its logs and terminal signals, and return its exit status.

```python
run_worker(
    supervisor, worker, *, services=None, keep_running=None,
    takeover_in_progress=None, abort_marker='', prompt_prefix='',
    interrupt_prompt=None,
    force_exit_message=b'\n[!] Forcing aborted worker to exit now.\n',
    interrupt_message='Forwarding Ctrl+C to the active worker...',
)
```

#### `Supervisord.start_workers`

Synchronize the desired workers and follow their logs until shutdown or takeover.

```python
start_workers(
    worker_plan, *, daemonize=False, keep_running=None,
    should_stop_supervisord=None, on_started=None, before_start=None,
    startup_operation=nullcontext(),
)
```

### `Takeover`

[`from django_supervisord_takeover.takeover_util import Takeover`](https://github.com/ArchiveBox/django-supervisord-takeover/blob/main/django_supervisord_takeover/takeover_util.py#L26)

Create this when a foreground command starts. Call [`current_command()`](#takeovercurrent_command) to record the process. Other commands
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

`Takeover(*, supervisord, priorities, interval=2.0, on_standby=None)`

#### `Takeover.current_command`

Record the current process under the given command type so other commands can identify it.

`current_command(process_type, *, worker_type=None, **fields)`

#### `Takeover.owner`

Return the local process with the highest priority, optionally excluding one process ID.

`owner(*, exclude_id=None)`

#### `Takeover.owns`

Check whether this command currently has priority over other local commands.

`owns(command) -> bool`

#### `Takeover.standby`

Wait for the command to regain priority and become ready, or return early if another process finished its work.

`standby(command, *, work_is_complete=None, ready=None)`

#### `Takeover.wait_for_foreground_update`

Wait for a foreground update to release its services. Raise `RuntimeError` if it exceeds the timeout in seconds.

`wait_for_foreground_update(*, process_type, worker_type, timeout)`

### `foreground_update`

[`from django_supervisord_takeover.takeover_util import foreground_update`](https://github.com/ArchiveBox/django-supervisord-takeover/blob/main/django_supervisord_takeover/takeover_util.py#L142)

Temporarily mark a command as updating services so a new owner can wait for the update to finish.

`foreground_update(command, worker_type: str)`

### `RunnerGate`

[`from django_supervisord_takeover.takeover_util import RunnerGate`](https://github.com/ArchiveBox/django-supervisord-takeover/blob/main/django_supervisord_takeover/takeover_util.py#L156)

Use one active runner per machine and data directory. The process model’s database constraint decides which waiting command can start. [Example with Django process records](https://github.com/ArchiveBox/django-supervisord-takeover/blob/main/tests/test_takeover_util.py)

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

```python
RunnerGate(
    *, supervisord, process_type, active_worker_type, waiting_worker_type,
    graceful_timeout=5.0, on_overlap=None, foreign_machine_exists=None,
)
```

#### `RunnerGate.live_runner_processes`

Return the runners that can be verified on this machine.

`live_runner_processes()`

### `SupervisordWorkers`

[`from django_supervisord_takeover.workers import SupervisordWorkers`](https://github.com/ArchiveBox/django-supervisord-takeover/blob/main/django_supervisord_takeover/workers.py#L34)

Pass the connection and queryset as callables so unauthorized requests never read process data.

```python
SupervisordWorkers(
    *, supervisor, config_file, processes, command, logs, parse_date,
    manager='supervisord', manager_log='logs/supervisord.log',
    startup_marker="RPC interface 'supervisor' initialized",
)
```
