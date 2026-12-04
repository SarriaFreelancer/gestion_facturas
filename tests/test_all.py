"""Ejecuta cada script de prueba en un proceso aparte (pytest tests/)."""
import os
import subprocess
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
UNIT = ["check_permissions.py", "check_auth.py"]
DB = ["check_queue.py", "check_worker.py", "check_users.py", "check_ops.py", "check_area_scope.py", "check_sync_schedule.py"]


@pytest.mark.parametrize("script", UNIT + (DB if os.getenv("TEST_DB_NAME") else []))
def test_script(script):
    res = subprocess.run([sys.executable, os.path.join(HERE, script)], capture_output=True, text=True, cwd=HERE)
    print(res.stdout)
    assert res.returncode == 0, res.stdout + res.stderr
