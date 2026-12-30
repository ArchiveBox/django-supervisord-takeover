#!/usr/bin/env bash
# Run under xvfb-run with the installed wheel.
set -euo pipefail
out=$(realpath "$1")
jobs=$(realpath tests/jobs)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
cd "$work"
django-admin startproject services
cd services
cp -r "$jobs" .
echo 'INSTALLED_APPS.extend(["django_machine_process", "jobs"])' >> services/settings.py
uv run python manage.py migrate --run-syncdb --no-input -v 0

# X can map the window before the shell accepts keystrokes. Wait for Python
# itself, both at startup and after each database operation.
wait_for_prompt() {
    local deadline=$((SECONDS + 15))
    while true; do
        if (( SECONDS >= deadline )) || ! kill -0 "$term" 2>/dev/null || grep -aqs Traceback "$work/terminal.log"; then
            cat "$work/terminal.log" >&2
            exit 1
        fi
        if [[ -f "$work/terminal.log" && $(grep -aoF '>>> ' "$work/terminal.log" | wc -l) -ge $1 ]]; then
            return
        fi
        sleep 0.05
    done
}

send() {
    local prompts
    prompts=$(grep -aoF '>>> ' "$work/terminal.log" | wc -l)
    xdotool type --delay 1 -- "$1"
    xdotool key Return
    wait_for_prompt "$((prompts + 1))"
}

export PYTHON_BASIC_REPL=1 DJANGO_SETTINGS_MODULE=services.settings
xterm -u8 +lc -fa 'DejaVu Sans Mono' -fs 13 -geometry 100x20 -b 20 \
    -fg '#e2e8f0' -bg '#101923' -xrm 'XTerm*color10: #75d8a6' \
    -xrm 'XTerm*color14: #63d7ed' -xrm 'XTerm*color3: #f5cc72' \
    -e script -qefc 'exec uv run python -q' "$work/terminal.log" &
term=$!
wait_for_prompt 1
window=$(xdotool search --onlyvisible --pid "$term" | head -1)
xdotool windowfocus "$window"
send 'import django; django.setup()'
send 'from pathlib import Path'
send 'from jobs.models import Machine, Process'
send 'from django_supervisord_takeover.supervisord_util import Supervisord, stop_worker'
send 'paths = dict(data_dir=Path.cwd(), runtime_dir=Path.cwd()/"run", logs_dir=Path.cwd()/"logs")'
send 'manager = Supervisord(machine_model=Machine, process_model=Process, process_timeout=60, **paths)'
send 'supervisor = manager.get_or_create_supervisord_process()'
send 'supervisor.getState()'
send 'supervisor.getPID()'
send 'import shlex, sys'
send 'command = shlex.join([sys.executable, "-m", "http.server", "--bind", "127.0.0.1", "8000"])'
send 'http = dict(name="http", command=command, autostart="false", autorestart="false")'
send 'manager.start_worker(supervisor, http)["statename"]'
send 'assert manager.get_sock_file().is_socket()'
sleep 0.1
import -window "$window" "$out/supervisord.png"
xdotool key ctrl+l
sleep 0.1
send 'from urllib.request import urlopen'
send 'urlopen("http://127.0.0.1:8000/").status'
send 'Process.objects.get(process_type="supervisord").status'
send 'workers = supervisor.getAllProcessInfo()'
send 'from pprint import pprint'
send 'pprint([(w["name"], w["statename"], w["pid"]) for w in workers], width=70)'
send 'stop_worker(supervisor, "http")'
send 'manager.stop_own_supervisord_process()'
send 'Process.objects.get(process_type="supervisord").status'
send 'manager.get_sock_file().exists()'
sleep 0.1
import -window "$window" "$out/workers.png"
xdotool key ctrl+d
wait "$term"
