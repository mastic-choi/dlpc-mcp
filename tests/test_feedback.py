"""사용 피드백(nohup 중단, 환경 변수, 폴더 없는 업로드, 작업 상태)을 고정하는 테스트."""
import json
import os
import subprocess
import sys
import time

import httpx
import pytest

from dlpc_mcp.errors import ApiError, InvalidInput
from dlpc_mcp.jupyter import build_command_code, build_status_code
from jupyter_fakes import Proxy, Socket, make


def run(code, home, **env):
    full = {**os.environ, "HOME": str(home), **env}
    for k in [k for k, v in env.items() if v is None]:
        full.pop(k, None)
    return subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=full, timeout=30).stdout


# 1. foreground nohup
async def test_nohup_in_foreground_is_rejected_with_guidance():
    with pytest.raises(InvalidInput) as e:
        await make(Proxy()).run_command("nohup python train.py > log 2>&1 &")
    assert "background=true" in str(e.value) and "setsid" in str(e.value)


async def test_nohup_is_allowed_in_background():
    sock = Socket([("stream", {"text": "pid: 1\n"})])
    assert (await make(Proxy(), sock).run_command("nohup python t.py", background=True)).status == "ok"


async def test_word_containing_nohup_is_not_rejected():
    sock = Socket([("stream", {"text": "exit code: 0\n"})])
    assert (await make(Proxy(), sock).run_command("echo nohuprc")).status == "ok"


# 3, 4. 환경 변수
def test_inline_matplotlib_backend_is_dropped(tmp_path):
    out = run(build_command_code('echo "mpl=${MPLBACKEND-unset}"', False), tmp_path,
              MPLBACKEND="module://matplotlib_inline.backend_inline")
    assert "mpl=unset" in out


def test_background_also_drops_inline_backend(tmp_path):
    out = run(build_command_code('echo "mpl=${MPLBACKEND-unset}"', True), tmp_path,
              MPLBACKEND="module://matplotlib_inline.backend_inline")
    log = out.split("log: ")[1].strip()
    for _ in range(100):
        if "exit code" in open(log).read():
            break
        time.sleep(0.05)
    assert "mpl=unset" in open(log).read()


def test_user_chosen_backend_is_kept(tmp_path):
    out = run(build_command_code('echo "mpl=$MPLBACKEND"', False), tmp_path, MPLBACKEND="Agg")
    assert "mpl=Agg" in out


def test_distutils_env_is_not_touched(tmp_path):
    out = run(build_command_code('echo "d=${SETUPTOOLS_USE_DISTUTILS-unset}"', False), tmp_path,
              SETUPTOOLS_USE_DISTUTILS=None)
    assert "d=unset" in out


NOISE = ("Error processing line 1 of /usr/x/site-packages/distutils-precedence.pth:\n\n  Traceback (most recent call last):\n"
         "    File \"<frozen site>\", line 201, in addpackage\n"
         "ModuleNotFoundError: No module named '_distutils_hack'\n\nRemainder of file ignored\n")


async def test_distutils_noise_is_filtered_but_real_errors_stay():
    sock = Socket([("stream", {"text": NOISE + "1\n" + NOISE + "Traceback: real error\nexit code: 1\n"})])
    r = await make(Proxy(), sock).run_command("python a.py")
    assert "distutils" not in r.output and "_distutils_hack" not in r.output
    assert "1\nTraceback: real error" in r.output and r.status == "error"


# 2. 업로드 폴더
class Tree(Proxy):
    def __init__(self, fail_put=None):
        super().__init__()
        self.dirs, self.fail_put = {""}, fail_put

    def __call__(self, req):
        path = req.url.path.removeprefix("/notebook/J5/")
        if not path.startswith("api/contents"):
            return super().__call__(req)
        self.requests.append(req)
        name = path.removeprefix("api/contents").strip("/")
        parent = name.rsplit("/", 1)[0] if "/" in name else ""
        if req.method == "PUT":
            if self.fail_put:
                return httpx.Response(self.fail_put)
            body = json.loads(req.content)
            if parent not in self.dirs:
                return httpx.Response(500)
            if body["type"] == "directory":
                self.dirs.add(name)
            else:
                self.files[name] = body["content"]
            return httpx.Response(201, json={})
        if name in self.files or name in self.dirs:
            return httpx.Response(200, json={"type": "file", "size": 1})
        return httpx.Response(404)


async def test_upload_creates_missing_parent_folders(tmp_path):
    proxy = Tree()
    src = tmp_path / "s.txt"
    src.write_text("x")
    result = await make(proxy).upload(src, "a/b/c.txt")
    assert result["path"] == "a/b/c.txt" and {"a", "a/b"} <= proxy.dirs and "a/b/c.txt" in proxy.files


async def test_upload_to_existing_folder_creates_nothing(tmp_path):
    proxy = Tree()
    proxy.dirs.add("a")
    src = tmp_path / "s.txt"
    src.write_text("x")
    await make(proxy).upload(src, "a/c.txt")
    dir_puts = [r for r in proxy.of("PUT", "") if json.loads(r.content)["type"] == "directory"]
    assert dir_puts == []


async def test_upload_500_with_live_server_is_not_blamed_on_server_state(tmp_path):
    proxy = Tree(fail_put=500)
    src = tmp_path / "s.txt"
    src.write_text("x")
    with pytest.raises(ApiError) as e:
        await make(proxy).upload(src, "c.txt")
    assert "꺼져 있" not in str(e.value) and "응답 중" in str(e.value)


# 5, 7. 작업 상태
def test_status_code_reads_finished_log(tmp_path):
    log = tmp_path / "j.log"
    log.write_text("step 1\nstep 2\nexit code: 3\n")
    data = json.loads(run(build_status_code(str(log), None, 0, 5), tmp_path).strip().splitlines()[-1])
    assert data["state"] == "finished" and data["exit_code"] == 3 and "step 2" in data["tail"]


def test_status_code_running_then_dead(tmp_path):
    log = tmp_path / "j.log"
    log.write_text("working\n")
    p = subprocess.Popen(["sleep", "30"])
    try:
        data = json.loads(run(build_status_code(str(log), p.pid, 0, 5), tmp_path).strip().splitlines()[-1])
        assert data["state"] == "running" and data["exit_code"] is None
    finally:
        p.kill()
        p.wait()
    data = json.loads(run(build_status_code(str(log), p.pid, 0, 5), tmp_path).strip().splitlines()[-1])
    assert data["state"] == "dead"


def test_status_code_missing_log_and_wait(tmp_path):
    data = json.loads(run(build_status_code(str(tmp_path / "none.log"), None, 0, 5), tmp_path).strip().splitlines()[-1])
    assert data["state"] == "missing"
    log = tmp_path / "w.log"
    log.write_text("x\n")
    started = time.time()
    data = json.loads(run(build_status_code(str(log), None, 3, 5), tmp_path).strip().splitlines()[-1])
    assert data["state"] == "unknown" and time.time() - started >= 2


def test_status_code_wait_returns_when_finished(tmp_path):
    log = tmp_path / "w.log"
    log.write_text("x\n")
    code = build_status_code(str(log), None, 20, 5)
    p = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
    time.sleep(1)
    log.write_text("x\nexit code: 0\n")
    out, _ = p.communicate(timeout=15)
    assert json.loads(out.strip().splitlines()[-1])["state"] == "finished"


async def test_job_status_via_kernel():
    payload = json.dumps({"state": "finished", "exit_code": 0, "tail": "t", "log_bytes": 3})
    sock = Socket([("stream", {"text": payload + "\n"})])
    r = await make(Proxy(), sock).job_status("~/.dlpc-mcp/logs/a.log", pid=7, wait_seconds=0)
    assert r["state"] == "finished" and r["exit_code"] == 0
    assert "a.log" in sock.code


async def test_job_status_garbled_output_is_error():
    sock = Socket([("stream", {"text": "no json\n"})])
    with pytest.raises(ApiError):
        await make(Proxy(), sock).job_status("a.log")


async def test_hidden_remote_paths_are_rejected_with_explanation(tmp_path):
    src = tmp_path / "s.txt"
    src.write_text("x")
    with pytest.raises(InvalidInput) as e:
        await make(Tree()).upload(src, ".cache/a.txt")
    assert "숨김" in str(e.value) and "run_command" in str(e.value)
    with pytest.raises(InvalidInput):
        await make(Tree()).list_files("a/.hidden")


# --- 코드리뷰 반영 ---
async def test_upload_gateway_error_is_reported_as_uncertain(tmp_path):
    src = tmp_path / "s.txt"
    src.write_text("x")
    for status in (502, 504):
        with pytest.raises(ApiError) as e:
            await make(Tree(fail_put=status)).upload(src, "c.txt")
        assert str(status) in str(e.value) and "알 수 없" in str(e.value) and "list_files" in str(e.value)
        assert "거부" not in str(e.value)


async def test_upload_gateway_error_with_server_down_is_not_running(tmp_path):
    from dlpc_mcp.errors import NotRunning
    src = tmp_path / "s.txt"
    src.write_text("x")
    with pytest.raises(NotRunning):
        await make(Proxy(status=504)).upload(src, "c.txt", overwrite=True)


async def test_job_status_wait_polls_without_holding_the_kernel(monkeypatch):
    client = make(Proxy())
    replies = [{"state": "running", "exit_code": None, "tail": "", "log_bytes": 0}] * 2 + [
        {"state": "finished", "exit_code": 0, "tail": "ok", "log_bytes": 2}]
    codes = []

    async def fake_execute(code, **kw):
        codes.append((code, kw))
        from dlpc_mcp.jupyter import ExecResult
        return ExecResult("ok", json.dumps(replies[len(codes) - 1]) + "\n", False, "k")

    monkeypatch.setattr(client, "execute", fake_execute)
    r = await client.job_status("a.log", pid=1, wait_seconds=60, poll_interval=0)
    assert r["state"] == "finished" and len(codes) == 3
    assert all("0.0, 30)" in c for c, _ in codes) and all(kw["timeout"] < 120 for _, kw in codes)


async def test_job_status_wait_gives_up_at_deadline(monkeypatch):
    client = make(Proxy())

    async def fake_execute(code, **kw):
        from dlpc_mcp.jupyter import ExecResult
        return ExecResult("ok", json.dumps({"state": "running", "exit_code": None, "tail": "", "log_bytes": 0}), False, "k")

    monkeypatch.setattr(client, "execute", fake_execute)
    r = await client.job_status("a.log", pid=1, wait_seconds=0.2, poll_interval=0.05)
    assert r["state"] == "running"


@pytest.mark.parametrize("command,rejected", [
    ("nohup python t.py &", True),
    ("cd x && nohup python t.py > l 2>&1 &", True),
    ("FOO=1 nohup python t.py", True),
    ("echo a; nohup python t.py", True),
    ("echo nohup", False),
    ("grep nohup log.txt", False),
    ("cat nohup.out", False),
    ("setsid nohup python t.py > l 2>&1 < /dev/null &", False),
])
async def test_nohup_guard_matches_only_command_position(command, rejected):
    sock = Socket([("stream", {"text": "exit code: 0\n"})])
    if rejected:
        with pytest.raises(InvalidInput):
            await make(Proxy(), sock).run_command(command)
    else:
        assert (await make(Proxy(), sock).run_command(command)).status == "ok"


def test_old_ipykernel_inline_backend_is_dropped_too(tmp_path):
    out = run(build_command_code('echo "mpl=${MPLBACKEND-unset}"', False), tmp_path,
              MPLBACKEND="module://ipykernel.pylab.backend_inline")
    assert "mpl=unset" in out


async def test_incomplete_noise_header_does_not_swallow_later_output():
    text = ("Error processing line 1 of /x/distutils-precedence.pth:\n\n  Traceback\n"
            + "real log line\n" * 5 + NOISE)
    sock = Socket([("stream", {"text": text})])
    r = await make(Proxy(), sock).execute("x")
    assert r.output.count("real log line") == 5


def test_runtime_handles_naive_timestamp():
    from dlpc_mcp.server import _runtime
    info = _runtime({"runningTime": "2020-01-01T00:00:00"}, "running")
    assert info["running_for_seconds"] > 86400 * 365
    assert _runtime({"runningTime": "garbage"}, "running")["running_for_seconds"] is None
