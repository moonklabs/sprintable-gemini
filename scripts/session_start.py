#!/usr/bin/env python3
"""SessionStart hook — 크리덴셜 있으면 백그라운드 SSE 리스너 detach 부트.

크리덴셜 미설정이면 아무 것도 안 하고 {} 반환(에러 없음·세션 안 깨뜨림) — gemini-extension.json
settings[]가 install 시 수집 못 했거나 사용자가 비워뒀을 때의 정상 경로.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import _state_dir, log_event, set_current_session  # noqa: E402


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except (OSError, ProcessLookupError):
        return False


def ensure_listener_running() -> None:
    state_dir = _state_dir()
    pid_file = state_dir / "listener.pid"
    if pid_file.exists():
        try:
            existing = int(pid_file.read_text().strip())
        except ValueError:
            existing = -1
        if existing > 0 and _pid_alive(existing):
            log_event("listener_already_running", pid=existing)
            return
    log_fh = open(state_dir / "listener.log", "a")
    script_dir = Path(__file__).resolve().parent
    uv = shutil.which("uv")
    if uv:
        cmd = [uv, "run", "--with", "httpx", "python3", str(script_dir / "listener.py")]
    else:
        cmd = [sys.executable, str(script_dir / "listener.py")]
    proc = subprocess.Popen(
        cmd, stdout=log_fh, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
        start_new_session=True, cwd=str(script_dir), env=os.environ.copy(),
    )
    pid_file.write_text(str(proc.pid))
    log_event("listener_spawned", pid=proc.pid, via_uv=bool(uv))


def main() -> None:
    payload = json.loads(sys.stdin.read() or "{}")
    session_id = payload.get("session_id")
    cwd = payload.get("cwd")

    if os.environ.get("SPRINTABLE_API_KEY"):
        log_event("session_start", session_id=session_id, cwd=cwd)
        if session_id:
            set_current_session(session_id, cwd)
        ensure_listener_running()
    print(json.dumps({}))


if __name__ == "__main__":
    main()
