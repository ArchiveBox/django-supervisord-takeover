[![Tests](https://github.com/ArchiveBox/django-supervisord-takeover/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/ArchiveBox/django-supervisord-takeover/actions/workflows/tests.yml)
![Django 5.2+](https://img.shields.io/badge/Django-5.2%2B-0C4B33?logo=django&logoColor=white)
![Python 3.12+](https://img.shields.io/badge/Python-3.12%2B-306998?logo=python&logoColor=white)

**django-supervisord-takeover** runs background processes from Django management commands. [Supervisor](https://supervisord.org/) starts and stops the workers. Your Django app decides which command is in charge when several commands use the same data directory.

- **Share long-running services.** A web server and an update command can connect to the same Supervisor. Starting an existing worker returns its current process.
- **Hand over control.** Give the web server priority while it is running. Let the waiting command resume when the server exits or finish if another process already completed the work.
- **Run a single command.** Follow its output in the terminal, forward Ctrl+C to the worker and read its exit status.
- **Follow several logs together.** Keep reading when a log rotates. Show worker status, uptime and recent output in your own Django views.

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

3. **`uv run python manage.py shell`** · serve your `public/` directory at `http://127.0.0.1:8000/`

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

   When the session ends, `manager.stop_own_supervisord_process()` shuts down the Supervisor instance it started.

![Check the HTTP response and worker status, then stop the worker and Supervisor](https://raw.githubusercontent.com/ArchiveBox/django-supervisord-takeover/main/docs/images/workers.png)

[django-machine-process](https://github.com/ArchiveBox/django-machine-process) · [Worker logs and status](https://github.com/ArchiveBox/django-supervisord-takeover/blob/main/django_supervisord_takeover/workers.py) · [ArchiveBox worker views](https://github.com/ArchiveBox/ArchiveBox/blob/dev/archivebox/config/views.py) · [Supervisor configuration](https://supervisord.org/configuration.html)

## API Reference

[`foreground_shutdown_signals`](#foreground_shutdown_signals) · [`foreground_parent_watchdog`](#foreground_parent_watchdog) · [`tail_multiple_worker_logs`](#tail_multiple_worker_logs) · [`Supervisord`](#supervisord) · [`Takeover`](#takeover) · [`foreground_update`](#foreground_update) · [`RunnerGate`](#runnergate)

### `foreground_shutdown_signals`

[`from django_supervisord_takeover.shutdown_util import foreground_shutdown_signals`](https://github.com/ArchiveBox/django-supervisord-takeover/blob/main/django_supervisord_takeover/shutdown_util.py#L173)

- The first shutdown signal gives a foreground command time to finish its work. A second signal exits immediately.
- Use `raise_on_first_signal=False` for a loop that checks the shutdown state between batches.
- The context manager restores the previous signal handlers when the command exits.

### `foreground_parent_watchdog`

[`from django_supervisord_takeover.shutdown_util import foreground_parent_watchdog`](https://github.com/ArchiveBox/django-supervisord-takeover/blob/main/django_supervisord_takeover/shutdown_util.py#L237)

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

### `tail_multiple_worker_logs`

[`from django_supervisord_takeover.supervisord_util import tail_multiple_worker_logs`](https://github.com/ArchiveBox/django-supervisord-takeover/blob/main/django_supervisord_takeover/supervisord_util.py#L276)

Follow new lines from several logs in one terminal. If a worker rotates its log, the reader switches to the replacement file.

```python
from django_supervisord_takeover.supervisord_util import tail_multiple_worker_logs

tail_multiple_worker_logs(["logs/http.log", "logs/import.log"], data_dir=root)
```

For a status page, [`SupervisordWorkers`](https://github.com/ArchiveBox/django-supervisord-takeover/blob/main/tests/test_supervisord.py) combines Supervisor’s live data with Django process records. `workers()` lists processes and `worker(name, max_bytes=...)` includes the configuration and recent logs.

### `Supervisord`

[`from django_supervisord_takeover.supervisord_util import Supervisord`](https://github.com/ArchiveBox/django-supervisord-takeover/blob/main/django_supervisord_takeover/supervisord_util.py#L396)

Create one manager per data directory when your command starts. It tracks the Supervisor child it launches and
the worker definitions last supplied to [`sync_supervisord_workers()`](#supervisordsync_supervisord_workers). Shutdown uses those definitions to decide
how long workers have to exit.

- `start_worker(supervisor, worker, lazy=True)` registers a worker for later use.
- `run_worker(supervisor, worker)` runs a foreground command. Set `stdout_logfile` in its worker configuration to follow output from the current run.
- `start_workers(worker_plan)` starts a group of services and follows their logs until shutdown or takeover.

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

### `Takeover`

[`from django_supervisord_takeover.takeover_util import Takeover`](https://github.com/ArchiveBox/django-supervisord-takeover/blob/main/django_supervisord_takeover/takeover_util.py#L26)

Create this when a foreground command starts. Call [`current_command()`](#takeovercurrent_command) to record the process. Other commands
read these records to choose an owner. The newest live process matching the first applicable priority wins.

Use Django `Q` expressions in priority order. Here an active HTTP worker has priority over an update command on the same machine and in the same directory.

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

Use `on_standby` to report which command is active while yours waits.

#### `Takeover.current_command`

Record the current process under the given command type so other commands can identify it.

`current_command(process_type, *, worker_type=None, **fields)`

#### `Takeover.owner`

Return the local process with the highest priority, optionally excluding one process ID.

`owner(*, exclude_id=None)`

#### `Takeover.standby`

Wait for the command to regain priority and become ready, or return early if another process finished its work.

`standby(command, *, work_is_complete=None, ready=None)`

### `foreground_update`

[`from django_supervisord_takeover.takeover_util import foreground_update`](https://github.com/ArchiveBox/django-supervisord-takeover/blob/main/django_supervisord_takeover/takeover_util.py#L125)

Temporarily mark a command as updating services so a new owner can wait for the update to finish.

`foreground_update(command, worker_type: str)`

### `RunnerGate`

[`from django_supervisord_takeover.takeover_util import RunnerGate`](https://github.com/ArchiveBox/django-supervisord-takeover/blob/main/django_supervisord_takeover/takeover_util.py#L139)

Use one active runner per machine and data directory. The process model’s database constraint decides which waiting command can start. [Example with Django process records](https://github.com/ArchiveBox/django-supervisord-takeover/blob/main/tests/test_takeover_util.py#L81)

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
