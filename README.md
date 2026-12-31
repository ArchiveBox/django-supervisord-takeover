**django-supervisord-takeover** lets Django commands start and stop workers through [Supervisor](https://supervisord.org/). When several commands share a directory, their priorities determine which one manages the workers.

![Start Supervisor and a local HTTP worker from Django](https://raw.githubusercontent.com/ArchiveBox/django-supervisord-takeover/main/docs/images/supervisord.png)

## API Reference

[`foreground_shutdown_signals`](#foreground_shutdown_signals) · [`foreground_parent_watchdog`](#foreground_parent_watchdog) · [`tail_multiple_worker_logs`](#tail_multiple_worker_logs) · [`Supervisord`](#supervisord) · [`Takeover`](#takeover) · [`foreground_update`](#foreground_update) · [`RunnerGate`](#runnergate)

### `foreground_shutdown_signals`

[`from django_supervisord_takeover.shutdown_util import foreground_shutdown_signals`](https://github.com/ArchiveBox/django-supervisord-takeover/blob/main/django_supervisord_takeover/shutdown_util.py#L173)

Use this context manager around a foreground command to handle shutdown signals and restore the previous
handlers on exit.

```python
foreground_shutdown_signals(
    handled_signals=(signal.SIGHUP, signal.SIGINT, signal.SIGTERM), *,
    first_signal_message='\n[🛑] Got {signal_name}, stopping gracefully...\n',
    on_signal=None, interrupt_handlers=None, raise_on_first_signal=True,
)
```

### `foreground_parent_watchdog`

[`from django_supervisord_takeover.shutdown_util import foreground_parent_watchdog`](https://github.com/ArchiveBox/django-supervisord-takeover/blob/main/django_supervisord_takeover/shutdown_util.py#L237)

Watch the process that launched a foreground command and request shutdown if that parent exits.

```python
foreground_parent_watchdog(
    *, enabled=True, check_interval=2.0, shutdown_signal=signal.SIGTERM,
)
```

### `tail_multiple_worker_logs`

[`from django_supervisord_takeover.supervisord_util import tail_multiple_worker_logs`](https://github.com/ArchiveBox/django-supervisord-takeover/blob/main/django_supervisord_takeover/supervisord_util.py#L276)

Read several worker logs together. Set `follow=False` to stop at the current end of the files.

```python
tail_multiple_worker_logs(
    log_files, follow=True, proc=None, keep_running=None, *, data_dir,
)
```

### `Supervisord`

[`from django_supervisord_takeover.supervisord_util import Supervisord`](https://github.com/ArchiveBox/django-supervisord-takeover/blob/main/django_supervisord_takeover/supervisord_util.py#L396)

Create one manager per data directory when your command starts. It tracks the Supervisor child it launches and
the worker definitions last supplied to [`sync_supervisord_workers()`](#supervisordsync_supervisord_workers). Shutdown uses those definitions to decide
how long workers have to exit.

```python
Supervisord(
    *, data_dir, runtime_dir, logs_dir, machine_model, process_model,
    process_timeout, supervisor_type='supervisord', user=0,
    daemon_child=False, environment=dict(), stop_stale_service_processes=None,
)
```

#### `Supervisord.sync_supervisord_workers`

Pass pairs of worker settings and a flag for delayed startup. Supervisor reloads changed definitions and starts
workers that should run immediately. By default, workers missing from the new list are removed.

`sync_supervisord_workers(supervisor, workers, *, prune=True)`

#### `Supervisord.stop_own_supervisord_process`

Stop only the supervisord child started by this Python process.

![Check the HTTP response and worker status, then stop the worker and Supervisor](https://raw.githubusercontent.com/ArchiveBox/django-supervisord-takeover/main/docs/images/workers.png)

`stop_own_supervisord_process(*, record_exit: bool = True)`

#### `Supervisord.get_or_create_supervisord_process`

Connect to the Supervisor process for this directory, starting it if necessary.

`get_or_create_supervisord_process(daemonize=False)`

### `Takeover`

[`from django_supervisord_takeover.takeover_util import Takeover`](https://github.com/ArchiveBox/django-supervisord-takeover/blob/main/django_supervisord_takeover/takeover_util.py#L26)

Create this when a foreground command starts. Call [`current_command()`](#takeovercurrent_command) to record the process. Other commands
read these records to choose an owner. The newest live process matching the first applicable priority wins.

`Takeover(*, supervisord, priorities, interval=2.0)`

#### `Takeover.current_command`

Record the current process under the given command type so other commands can identify it.

`current_command(process_type, *, url=None, worker_type=None)`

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

Call `enter_single_runner_gate()` before starting work. It records the waiting runner, then tries to mark it
active. A database constraint on your process model prevents two active runners on the same machine and
directory.

```python
RunnerGate(
    *, supervisord, process_type, active_worker_type='worker_runner',
    waiting_worker_type='runner_waiting', graceful_timeout=5.0,
    foreign_machine_exists=None,
)
```
