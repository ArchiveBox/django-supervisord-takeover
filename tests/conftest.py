from contextlib import chdir

import pytest
from jobs.models import Machine, NetworkInterface, Process


@pytest.fixture(autouse=True)
def process_directory(tmp_path):
    # Registration creates stdout.log and stderr.log in the process working directory.
    with chdir(tmp_path):
        yield
    Machine._current = NetworkInterface._current = Process._current = None
