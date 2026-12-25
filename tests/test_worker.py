import os
import signal
import subprocess
import sys
import time

import pytest

from app.config import settings


@pytest.fixture
def process(database):
    env = os.environ | {
        "DATABASE_URL": settings.database_url,
        "DATA_DIR": str(settings.data_dir),
        "GEMINI_API_KEY": "",
        "WORKERS": "2",
    }
    process = subprocess.Popen(
        [sys.executable, "-m", "app.worker"], env=env, stdout=subprocess.PIPE, text=True, start_new_session=True
    )
    assert "2 workers running" in process.stdout.readline()
    time.sleep(3)  # until both are idle and wait for the stop flag, which is what made it hang
    yield process
    process.kill()


def test_workers_stop_after_several_signals(process):
    """Ctrl+C and the script that started the workers both send one, almost together."""
    for s in (signal.SIGINT, signal.SIGTERM) * 100:
        process.send_signal(s)
        time.sleep(0.0005)  # signals sent at once would be merged into one
    assert process.wait(timeout=20) == 0


def test_workers_do_not_outlive_their_parent(process):
    process.kill()
    process.wait()
    deadline = time.time() + 15
    while time.time() < deadline:
        if subprocess.run(["pgrep", "-g", str(process.pid)], capture_output=True).returncode:
            return
        time.sleep(0.2)
    raise AssertionError("workers are still running")
