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

- `shutdown_util` · [`foreground_shutdown_phase`](#foreground_shutdown_phase) · [`ShutdownSignalState`](#shutdownsignalstate) · [`raise_if_shutdown_requested`](#raise_if_shutdown_requested) · [`configured_stopwaitsecs`](#configured_stopwaitsecs) · [`wait_popen_and_kill_children`](#wait_popen_and_kill_children) · [`wait_psutil_and_kill_children`](#wait_psutil_and_kill_children) · [`kill_remaining_processes`](#kill_remaining_processes) · [`foreground_shutdown_signals`](#foreground_shutdown_signals) · [`foreground_parent_watchdog`](#foreground_parent_watchdog)
- `supervisord` · [`UnixHTTPServer`](#unixhttpserver) · [`UnixServerOptions`](#unixserveroptions)
- `supervisord_parent_watchdog` · [`matching_process`](#matching_process) · [`run_watchdog`](#run_watchdog) · [`main`](#main)
- `supervisord_util` · [`worker_environment`](#worker_environment) · [`SUPERVISORD_PARENT_WATCHDOG_WORKER`](#supervisord_parent_watchdog_worker) · [`is_port_in_use`](#is_port_in_use) · [`writable_log_path`](#writable_log_path) · [`worker_environment_value`](#worker_environment_value) · [`SupervisorInfo`](#supervisorinfo) · [`Supervisor`](#supervisor) · [`get_worker`](#get_worker) · [`stop_worker`](#stop_worker) · [`tail_multiple_worker_logs`](#tail_multiple_worker_logs) · [`is_postgres_disconnect`](#is_postgres_disconnect) · [`Supervisord`](#supervisord) · [`SupervisordConnectionCache`](#supervisordconnectioncache) · [`stop_stale_service_processes`](#stop_stale_service_processes)
- `takeover_util` · [`Takeover`](#takeover) · [`foreground_update`](#foreground_update) · [`RunnerGate`](#runnergate)
- `workers` · [`WorkerInfo`](#workerinfo) · [`SupervisordWorkers`](#supervisordworkers)

### `foreground_shutdown_phase`

[`from django_supervisord_takeover.shutdown_util import foreground_shutdown_phase`](https://github.com/ArchiveBox/django-supervisord-takeover/blob/main/django_supervisord_takeover/shutdown_util.py#L45)

```python
@contextmanager
def foreground_shutdown_phase(phase: str, *, enabled: bool = True) -> Generator[None]: ...
```

### `ShutdownSignalState`

[`from django_supervisord_takeover.shutdown_util import ShutdownSignalState`](https://github.com/ArchiveBox/django-supervisord-takeover/blob/main/django_supervisord_takeover/shutdown_util.py#L68)

```python
@dataclass
class ShutdownSignalState:
    signal_name: str | None = None
```

### `raise_if_shutdown_requested`

[`from django_supervisord_takeover.shutdown_util import raise_if_shutdown_requested`](https://github.com/ArchiveBox/django-supervisord-takeover/blob/main/django_supervisord_takeover/shutdown_util.py#L77)

```python
def raise_if_shutdown_requested() -> None: ...
```

### `configured_stopwaitsecs`

[`from django_supervisord_takeover.shutdown_util import configured_stopwaitsecs`](https://github.com/ArchiveBox/django-supervisord-takeover/blob/main/django_supervisord_takeover/shutdown_util.py#L84)

```python
def configured_stopwaitsecs(workers: list[dict[str, str]] | tuple[dict[str, str], ...], *, default: int = 5, buffer: int = 5) -> int: ...
```

### `wait_popen_and_kill_children`

[`from django_supervisord_takeover.shutdown_util import wait_popen_and_kill_children`](https://github.com/ArchiveBox/django-supervisord-takeover/blob/main/django_supervisord_takeover/shutdown_util.py#L96)

```python
def wait_popen_and_kill_children(
    proc: subprocess.Popen, children: list[psutil.Process], *, timeout: float, kill_timeout: float = 2.0
) -> None: ...
```

### `wait_psutil_and_kill_children`

[`from django_supervisord_takeover.shutdown_util import wait_psutil_and_kill_children`](https://github.com/ArchiveBox/django-supervisord-takeover/blob/main/django_supervisord_takeover/shutdown_util.py#L135)

```python
def wait_psutil_and_kill_children(
    proc: psutil.Process, children: list[psutil.Process], *, timeout: float, kill_timeout: float = 2.0
) -> None: ...
```

### `kill_remaining_processes`

[`from django_supervisord_takeover.shutdown_util import kill_remaining_processes`](https://github.com/ArchiveBox/django-supervisord-takeover/blob/main/django_supervisord_takeover/shutdown_util.py#L162)

```python
def kill_remaining_processes(processes: list[psutil.Process], *, timeout: float = 2.0) -> None: ...
```

### `foreground_shutdown_signals`

[`from django_supervisord_takeover.shutdown_util import foreground_shutdown_signals`](https://github.com/ArchiveBox/django-supervisord-takeover/blob/main/django_supervisord_takeover/shutdown_util.py#L173)

```python
@contextmanager
def foreground_shutdown_signals(
    handled_signals: tuple[signal.Signals, ...] = (signal.SIGHUP, signal.SIGINT, signal.SIGTERM),
    *,
    first_signal_message: str | None = "\n[🛑] Got {signal_name}, stopping gracefully...\n",
    on_signal: Callable[[signal.Signals], None] | None = None,
    interrupt_handlers: dict[signal.Signals, Callable[[], None]] | None = None,
    raise_on_first_signal: bool = True,
) -> Generator[ShutdownSignalState]: ...
```

- The first shutdown signal gives a foreground command time to finish its work. A second signal exits immediately.
- Use `raise_on_first_signal=False` for a loop that checks the shutdown state between batches.
- The context manager restores the previous signal handlers when the command exits.

### `foreground_parent_watchdog`

[`from django_supervisord_takeover.shutdown_util import foreground_parent_watchdog`](https://github.com/ArchiveBox/django-supervisord-takeover/blob/main/django_supervisord_takeover/shutdown_util.py#L238)

```python
@contextmanager
def foreground_parent_watchdog(
    *, enabled: bool = True, check_interval: float = 2.0, shutdown_signal: signal.Signals = signal.SIGTERM
) -> Generator[None]: ...
```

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

### `UnixHTTPServer`

[`from django_supervisord_takeover.supervisord import UnixHTTPServer`](https://github.com/ArchiveBox/django-supervisord-takeover/blob/main/django_supervisord_takeover/supervisord.py#L17)

```python
class UnixHTTPServer(supervisor_http_server):
    def __init__(self, path, logger): ...
```

### `UnixServerOptions`

[`from django_supervisord_takeover.supervisord import UnixServerOptions`](https://github.com/ArchiveBox/django-supervisord-takeover/blob/main/django_supervisord_takeover/supervisord.py#L40)

```python
class UnixServerOptions(ServerOptions):
    def make_http_servers(self, supervisord): ...
```

### `matching_process`

[`from django_supervisord_takeover.supervisord_parent_watchdog import matching_process`](https://github.com/ArchiveBox/django-supervisord-takeover/blob/main/django_supervisord_takeover/supervisord_parent_watchdog.py#L10)

```python
def matching_process(pid: int, started_at: float) -> psutil.Process | None: ...
```

### `run_watchdog`

[`from django_supervisord_takeover.supervisord_parent_watchdog import run_watchdog`](https://github.com/ArchiveBox/django-supervisord-takeover/blob/main/django_supervisord_takeover/supervisord_parent_watchdog.py#L22)

```python
def run_watchdog(
    *, owner_pid: int, owner_started_at: float, supervisord_pid: int, supervisord_started_at: float, interval: float = 1.0
) -> None: ...
```

### `main`

[`from django_supervisord_takeover.supervisord_parent_watchdog import main`](https://github.com/ArchiveBox/django-supervisord-takeover/blob/main/django_supervisord_takeover/supervisord_parent_watchdog.py#L56)

```python
def main() -> None: ...
```

### `worker_environment`

[`from django_supervisord_takeover.supervisord_util import worker_environment`](https://github.com/ArchiveBox/django-supervisord-takeover/blob/main/django_supervisord_takeover/supervisord_util.py#L57)

```python
def worker_environment(command: list[str], **extra: str) -> str: ...
```

### `SUPERVISORD_PARENT_WATCHDOG_WORKER`

[`from django_supervisord_takeover.supervisord_util import SUPERVISORD_PARENT_WATCHDOG_WORKER`](https://github.com/ArchiveBox/django-supervisord-takeover/blob/main/django_supervisord_takeover/supervisord_util.py#L91)

```python
def SUPERVISORD_PARENT_WATCHDOG_WORKER(*, owner_pid: int, owner_started_at: float, supervisord_pid: int, supervisord_started_at: float): ...
```

### `is_port_in_use`

[`from django_supervisord_takeover.supervisord_util import is_port_in_use`](https://github.com/ArchiveBox/django-supervisord-takeover/blob/main/django_supervisord_takeover/supervisord_util.py#L122)

```python
def is_port_in_use(host: str, port: int) -> bool: ...
```

### `writable_log_path`

[`from django_supervisord_takeover.supervisord_util import writable_log_path`](https://github.com/ArchiveBox/django-supervisord-takeover/blob/main/django_supervisord_takeover/supervisord_util.py#L138)

```python
def writable_log_path(path: Path) -> Path: ...
```

### `worker_environment_value`

[`from django_supervisord_takeover.supervisord_util import worker_environment_value`](https://github.com/ArchiveBox/django-supervisord-takeover/blob/main/django_supervisord_takeover/supervisord_util.py#L153)

```python
def worker_environment_value(daemon: dict[str, str], key: str) -> str | None: ...
```

### `SupervisorInfo`

[`from django_supervisord_takeover.supervisord_util import SupervisorInfo`](https://github.com/ArchiveBox/django-supervisord-takeover/blob/main/django_supervisord_takeover/supervisord_util.py#L173)

```python
class SupervisorInfo(Protocol):
    def getPID(self) -> int: ...

    def getState(self) -> dict[str, int | str]: ...

    def getProcessInfo(self, name: str) -> dict[str, Any]: ...

    def getAllProcessInfo(self) -> list[dict[str, Any]]: ...

    def getAllConfigInfo(self) -> list[dict[str, Any]]: ...

    def tailProcessStdoutLog(self, name: str, offset: int, length: int) -> tuple[str, int, bool]: ...
```

Only read access is required to display process and log data.

### `Supervisor`

[`from django_supervisord_takeover.supervisord_util import Supervisor`](https://github.com/ArchiveBox/django-supervisord-takeover/blob/main/django_supervisord_takeover/supervisord_util.py#L184)

```python
class Supervisor(SupervisorInfo, Protocol):
    def reloadConfig(self) -> list[tuple[list[str], list[str], list[str]]]: ...

    def stopProcessGroup(self, name: str, wait: bool = True) -> list[dict[str, Any]]: ...

    def removeProcessGroup(self, name: str) -> bool: ...

    def addProcessGroup(self, name: str) -> bool: ...

    def startProcessGroup(self, name: str, wait: bool = True) -> list[dict[str, Any]]: ...

    def signalProcess(self, name: str, signal: str) -> bool: ...

    def stopProcess(self, name: str, wait: bool = True) -> bool: ...

    def stopAllProcesses(self, wait: bool = True) -> list[dict[str, Any]]: ...

    def shutdown(self) -> bool: ...
```

### `get_worker`

[`from django_supervisord_takeover.supervisord_util import get_worker`](https://github.com/ArchiveBox/django-supervisord-takeover/blob/main/django_supervisord_takeover/supervisord_util.py#L234)

```python
def get_worker(supervisor, daemon_name, *, takeover_in_progress: Callable[[], bool] | None = None): ...
```

### `stop_worker`

[`from django_supervisord_takeover.supervisord_util import stop_worker`](https://github.com/ArchiveBox/django-supervisord-takeover/blob/main/django_supervisord_takeover/supervisord_util.py#L252)

```python
def stop_worker(supervisor, daemon_name): ...
```

### `tail_multiple_worker_logs`

[`from django_supervisord_takeover.supervisord_util import tail_multiple_worker_logs`](https://github.com/ArchiveBox/django-supervisord-takeover/blob/main/django_supervisord_takeover/supervisord_util.py#L276)

```python
def tail_multiple_worker_logs(log_files: list[str], follow=True, proc=None, keep_running=None, *, data_dir: Path): ...
```

Follow multiple worker logs in one terminal across log rotations.

```python
from django_supervisord_takeover.supervisord_util import tail_multiple_worker_logs

tail_multiple_worker_logs(["logs/http.log", "logs/import.log"], data_dir=root)
```

For a status page, [`SupervisordWorkers`](https://github.com/ArchiveBox/django-supervisord-takeover/blob/main/tests/test_supervisord.py) combines Supervisor’s live data with Django process records. `workers()` lists processes and `worker(name, max_bytes=...)` includes the configuration and recent logs.

### `is_postgres_disconnect`

[`from django_supervisord_takeover.supervisord_util import is_postgres_disconnect`](https://github.com/ArchiveBox/django-supervisord-takeover/blob/main/django_supervisord_takeover/supervisord_util.py#L393)

```python
def is_postgres_disconnect(error: BaseException | None) -> bool: ...
```

### `Supervisord`

[`from django_supervisord_takeover.supervisord_util import Supervisord`](https://github.com/ArchiveBox/django-supervisord-takeover/blob/main/django_supervisord_takeover/supervisord_util.py#L405)

```python
@dataclass(kw_only=True)
class Supervisord:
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
    worker_log_base_dir_env: str | None = None
    stop_stale_service_processes: Callable | None = None

    def get_sock_file(self): ...

    def create_supervisord_config(self, log_file: Path): ...

    def create_worker_config(self, daemon): ...

    def sync_supervisord_workers(self, supervisor, workers: list[tuple[dict[str, Any], bool]], *, prune: bool = True): ...

    def get_existing_supervisord_process(self, *, quiet: bool = False, waiting_for_startup: bool = False): ...

    def stop_existing_supervisord_process(self): ...

    def stop_own_supervisord_process(self, *, record_exit: bool = True): ...

    def reap_foreground_supervisord_process(self) -> None: ...

    def start_new_supervisord_process(self, daemonize=False): ...

    def wait_for_supervisord_ready(self, max_wait_sec: float = 5.0, interval_sec: float = 0.1, *, quiet: bool = False): ...

    def get_or_create_supervisord_process(self, daemonize=False): ...

    def start_worker(self, supervisor, daemon, lazy=False): ...

    def watch_owner(self, supervisord_process_id, *, interval: float = 1.0) -> None: ...

    def run_worker(
        self,
        supervisor: Supervisor,
        worker: dict[str, str],
        *,
        services: list[dict[str, Any]] | None = None,
        keep_running: Callable[[], bool] | None = None,
        takeover_in_progress: Callable[[], bool] | None = None,
        abort_marker: str = "",
        prompt_prefix: str = "",
        interrupt_prompt: Callable[[str, Callable[[], bool], Callable[[], None]], Literal["skip", "retry", "abort"] | None] | None = None,
        force_exit_message: bytes = b"\n[!] Forcing aborted worker to exit now.\n",
        interrupt_message: str = "Forwarding Ctrl+C to the active worker...",
    ) -> int: ...

    def start_workers(
        self,
        worker_plan: Callable[[Supervisor], tuple[list[tuple[dict[str, Any], bool]], list[str]]],
        *,
        daemonize: bool = False,
        keep_running: Callable[[], bool] | None = None,
        should_stop_supervisord: Callable[[], bool] | None = None,
        on_started: Callable[[], None] | None = None,
        before_start: Callable[[], None] | None = None,
        startup_operation: AbstractContextManager[None] = nullcontext(),
    ): ...
```

Create one manager per data directory when a command starts. It tracks the Supervisor child it launches and
the worker definitions last supplied to [`sync_supervisord_workers()`](#supervisordsync_supervisord_workers). Shutdown uses those definitions to decide
how long workers have to exit.

- `start_worker(supervisor, worker, lazy=True)` registers a worker for later use.
- `run_worker(supervisor, worker)` runs a foreground command. Set `stdout_logfile` in its worker
  configuration to follow output from the current run.
- `start_workers(worker_plan)` starts a group of services and follows their logs until shutdown or takeover.

#### `Supervisord.create_worker_config`

```python
def create_worker_config(self, daemon): ...
```

Write the Supervisor configuration for one worker process.

#### `Supervisord.sync_supervisord_workers`

```python
def sync_supervisord_workers(self, supervisor, workers: list[tuple[dict[str, Any], bool]], *, prune: bool = True): ...
```

Pass pairs of worker settings and a flag for delayed startup. Supervisor reloads changed definitions and starts
workers that should run immediately. By default, workers missing from the new list are removed.

#### `Supervisord.stop_own_supervisord_process`

```python
def stop_own_supervisord_process(self, *, record_exit: bool = True): ...
```

Stop only the supervisord child started by this Python process.

#### `Supervisord.get_or_create_supervisord_process`

```python
def get_or_create_supervisord_process(self, daemonize=False): ...
```

Connect to the Supervisor process for this directory, starting it if necessary.

#### `Supervisord.start_worker`

```python
def start_worker(self, supervisor, daemon, lazy=False): ...
```

Start a worker under Supervisor with the supplied process settings.

#### `Supervisord.run_worker`

```python
def run_worker(
    self,
    supervisor: Supervisor,
    worker: dict[str, str],
    *,
    services: list[dict[str, Any]] | None = None,
    keep_running: Callable[[], bool] | None = None,
    takeover_in_progress: Callable[[], bool] | None = None,
    abort_marker: str = "",
    prompt_prefix: str = "",
    interrupt_prompt: Callable[[str, Callable[[], bool], Callable[[], None]], Literal["skip", "retry", "abort"] | None] | None = None,
    force_exit_message: bytes = b"\n[!] Forcing aborted worker to exit now.\n",
    interrupt_message: str = "Forwarding Ctrl+C to the active worker...",
) -> int: ...
```

Start one worker, forward its logs and terminal signals, and return its exit status.

#### `Supervisord.start_workers`

```python
def start_workers(
    self,
    worker_plan: Callable[[Supervisor], tuple[list[tuple[dict[str, Any], bool]], list[str]]],
    *,
    daemonize: bool = False,
    keep_running: Callable[[], bool] | None = None,
    should_stop_supervisord: Callable[[], bool] | None = None,
    on_started: Callable[[], None] | None = None,
    before_start: Callable[[], None] | None = None,
    startup_operation: AbstractContextManager[None] = nullcontext(),
): ...
```

Synchronize the desired workers and follow their logs until shutdown or takeover.

### `SupervisordConnectionCache`

[`from django_supervisord_takeover.supervisord_util import SupervisordConnectionCache`](https://github.com/ArchiveBox/django-supervisord-takeover/blob/main/django_supervisord_takeover/supervisord_util.py#L1411)

```python
class SupervisordConnectionCache:
    def __init__(self, manager: Supervisord, *, quiet: bool = False): ...

    def clear(self) -> None: ...

    def get(self): ...
```

Reuse one XML-RPC proxy until it fails, avoiding hot-loop reconnects.

### `stop_stale_service_processes`

[`from django_supervisord_takeover.supervisord_util import stop_stale_service_processes`](https://github.com/ArchiveBox/django-supervisord-takeover/blob/main/django_supervisord_takeover/supervisord_util.py#L1522)

```python
def stop_stale_service_processes(worker, *, supervisor_pid: int | None, parent_command: str) -> None: ...
```

### `Takeover`

[`from django_supervisord_takeover.takeover_util import Takeover`](https://github.com/ArchiveBox/django-supervisord-takeover/blob/main/django_supervisord_takeover/takeover_util.py#L26)

```python
@dataclass(kw_only=True)
class Takeover:
    supervisord: Supervisord
    priorities: tuple[Q, ...]
    interval: float = 2.0
    on_standby: Callable[[object | None], None] | None = None

    def current_command(self, process_type: str, *, worker_type: str | None = None, **fields: object): ...

    def owner(self, *, exclude_id=None): ...

    def owns(self, command) -> bool: ...

    def standby(
        self, command, *, work_is_complete: Callable[[], bool] | None = None, ready: Callable[[], bool] | None = None
    ) -> dict[str, object]: ...

    def wait_for_foreground_update(self, *, process_type: str, worker_type: str, timeout: float) -> None: ...
```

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

#### `Takeover.current_command`

```python
def current_command(self, process_type: str, *, worker_type: str | None = None, **fields: object): ...
```

Record the current process under the given command type so other commands can identify it.

#### `Takeover.owner`

```python
def owner(self, *, exclude_id=None): ...
```

Return the local process with the highest priority, optionally excluding one process ID.

#### `Takeover.owns`

```python
def owns(self, command) -> bool: ...
```

Check whether this command currently has priority over other local commands.

#### `Takeover.standby`

```python
def standby(
    self, command, *, work_is_complete: Callable[[], bool] | None = None, ready: Callable[[], bool] | None = None
) -> dict[str, object]: ...
```

Wait for the command to regain priority and become ready, or return early if another process finished its work.

#### `Takeover.wait_for_foreground_update`

```python
def wait_for_foreground_update(self, *, process_type: str, worker_type: str, timeout: float) -> None: ...
```

Wait for a foreground update to release its services. Raise `RuntimeError` if it exceeds the timeout in seconds.

### `foreground_update`

[`from django_supervisord_takeover.takeover_util import foreground_update`](https://github.com/ArchiveBox/django-supervisord-takeover/blob/main/django_supervisord_takeover/takeover_util.py#L142)

```python
@contextmanager
def foreground_update(command, worker_type: str): ...
```

Temporarily mark a command as updating services so a new owner can wait for the update to finish.

### `RunnerGate`

[`from django_supervisord_takeover.takeover_util import RunnerGate`](https://github.com/ArchiveBox/django-supervisord-takeover/blob/main/django_supervisord_takeover/takeover_util.py#L156)

```python
@dataclass(kw_only=True)
class RunnerGate:
    supervisord: Supervisord
    process_type: str
    active_worker_type: str
    waiting_worker_type: str
    graceful_timeout: float = 5.0
    on_overlap: Callable[[], None] | None = None
    foreign_machine_exists: Callable[[], bool] | None = None

    def live_runner_processes(self): ...

    def enter_single_runner_gate(self, command) -> bool: ...
```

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

#### `RunnerGate.live_runner_processes`

```python
def live_runner_processes(self): ...
```

Return the runners that can be verified on this machine.

### `WorkerInfo`

[`from django_supervisord_takeover.workers import WorkerInfo`](https://github.com/ArchiveBox/django-supervisord-takeover/blob/main/django_supervisord_takeover/workers.py#L16)

```python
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
```

### `SupervisordWorkers`

[`from django_supervisord_takeover.workers import SupervisordWorkers`](https://github.com/ArchiveBox/django-supervisord-takeover/blob/main/django_supervisord_takeover/workers.py#L34)

```python
@dataclass(kw_only=True)
class SupervisordWorkers:
    supervisor: Callable[[], SupervisorInfo | None]
    config_file: Callable[[], Path]
    processes: Callable
    command: str
    logs: Path
    parse_date: Callable[[object], datetime | None]
    manager: str = "supervisord"
    manager_log: str = "logs/supervisord.log"
    startup_marker: str = "RPC interface 'supervisor' initialized"

    def format_parsed_datetime(self, value: object) -> str: ...

    def workers(self) -> list[WorkerInfo] | None: ...

    def worker(self, key: str, *, max_bytes: int) -> WorkerInfo | None: ...
```

Pass the connection and queryset as callables so unauthorized requests never read process data.
