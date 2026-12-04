import os
import subprocess
import sys
import time
from pathlib import Path

from dlpc_mcp.jupyter import build_command_code
from jupyter_fakes import Proxy, Socket, make


def run(code, home):
    return subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                          env={**os.environ, "HOME": str(home)}, timeout=30).stdout


def test_command_code_runs_in_real_python(tmp_path):
    out = run(build_command_code("echo \"a'b\"; which python; exit 3", False), tmp_path)
    assert "a'b" in out and out.strip().endswith("exit code: 3")
    assert os.path.dirname(sys.executable) in out


def test_background_returns_pid_and_log(tmp_path):
    out = run(build_command_code("sleep 0.2; echo done-marker; exit 2", True), tmp_path)
    assert "pid: " in out
    log = Path(out.split("log: ")[1].strip())
    assert log.parent == tmp_path / ".dlpc-mcp" / "logs" and log.suffix == ".log"
    for _ in range(100):
        if "exit code: 2" in log.read_text():
            break
        time.sleep(0.05)
    assert "done-marker" in log.read_text() and "exit code: 2" in log.read_text()


async def test_nonzero_exit_is_reported_as_error():
    sock = Socket([("stream", {"text": "boom\nexit code: 3\n"})])
    assert (await make(Proxy(), sock).run_command("false")).status == "error"


async def test_zero_exit_is_ok_and_uses_framework_kernel():
    sock = Socket([("stream", {"text": "exit code: 0\n"})])
    r = await make(Proxy(), sock).run_command("true", framework="pytorch")
    assert r.status == "ok" and r.kernel.startswith("pytorch")
