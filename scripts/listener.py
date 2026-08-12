#!/usr/bin/env python3
"""SessionStart hook가 detach로 부트하는 백그라운드 SSE 리스너.
Sprintable SSE 소비 → 큐 적재 + active_conversation 갱신 + idle-wake 시도(AC4, #2561).

idle wake 설계 — codex 플러그인(#2567 A-1)과 **반대 결론**에 도달했다, 실측으로:
  codex는 `codex exec resume`이 Stop hook을 재발화하지 않아 리스너가 직접 post_reply를
  불러야 했다. gemini는 그 반대다 — **`gemini -r <session_id> -p "<msg>"`는 AfterAgent를
  안정적으로 재발화한다**(라이브 실측 2회 확認: wake 서브프로세스 내부에서
  `after_agent_fired`가 매번 찍힘). 처음엔 codex 교훈을 그대로 옮겨 리스너가 `-o json`의
  `.response`를 직접 post_reply까지 했는데, 이게 **실제 이중게시**를 냈다 — AfterAgent의
  `prompt_response`와 `-o json`의 `.response`가 캡처 시점 미세차(스트리밍/버퍼링 경계)로
  글자 단위까지 완전히 같지 않아 content_hash가 달라져 dedup가드를 빗맞혔다(운 좋게 막힌
  게 아니라 실제로 두 번 게시됨, 대화 로그로 확認). 그래서 설계를 뒤집었다:
  1. 큐에서 항목 하나 pop(원자적).
  2. `current_session.json`에서 최신 session_id 조회.
  3. `gemini -r <session_id> -p "<content>"`를 백그라운드 태스크로 시도(asyncio.create_task
     — SSE 소비 안 막음). **회신 게시는 여기서 절대 안 한다** — AfterAgent가 자연 발화해
     `after_agent.py`가 처리하게 둔다(같은 세션의 같은 훅 경로 하나로만 게시 나가게 통일 —
     이중게시 원천 차단, dedup가드에 기대지 않음).
  4. 이 함수는 **프로세스 성공/실패만** 본다: exit 0 = wake_succeeded 로그(회신은 이미
     AfterAgent가 처리했을 것). 실패(락/타임아웃/비정상종료/바이너리없음)면 pop한 항목을
     다시 enqueue — 기존 AfterAgent 배치드레인 폴백으로 안전하게 떨어짐(유실 없음).
프로덕션 wake 호출에는 --yolo/--skip-trust를 넣지 않는다 — 이미 실사용자가 인터랙티브로
확립한 워크스페이스 trust에 기대는 설계(codex 때도 의도적으로 같은 원칙 적용).
"""
from __future__ import annotations

import argparse
import asyncio
import os
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import (  # noqa: E402
    enqueue, pop_oldest, _requeue, set_active_conversation, log_event, get_seq_cursor,
    advance_seq_cursor, get_current_session,
)
from envelope import format_envelope_text  # noqa: E402

try:
    from sprintable_sse import SprintableSSEClient, MessageContext  # noqa: F401
    HTTPX_OK = True
except ImportError:
    HTTPX_OK = False

WAKE_TIMEOUT_SEC = 120


async def _attempt_wake() -> None:
    session = get_current_session()
    if not session or not session.get("session_id"):
        return
    item = pop_oldest()
    if item is None:
        return

    gemini_bin = shutil.which("gemini")
    if not gemini_bin:
        _requeue(item)
        log_event("wake_skipped", reason="gemini_binary_not_found")
        return

    session_id = session["session_id"]
    project_cwd = session.get("cwd")
    # 회신 게시는 여기서 하지 않는다 — gemini의 AfterAgent는 resume에도 안정적으로
    # 재발화하므로(실측 확認) after_agent.py가 유일한 게시 경로다. -o json은 안 씀
    # (텍스트를 가져와도 여기서 쓸 데가 없다 — 로그만 exit code 기준).
    #
    # #2561 idle-wake 실패 근본원인(2026-08-11 라이브 재검증, quota 리셋 후): `-r`/`--resume`는
    # session_id(UUID)를 받지 않는다 — `gemini --help` 원문: "-r, --resume  Resume a previous
    # session. Use \"latest\" for most recent or index number (e.g. --resume 5)". `--list-sessions`
    # 실측 확認: UUID는 그저 표시용 괄호 안 참고값이고, 실제 인자는 인덱스나 "latest"뿐이다.
    # 이전 코드가 session_id를 그대로 넘겨 매번 "Invalid session identifier"로 실패했다
    # (wake_failed 로그로 확定). session_id는 여전히 "깨울 세션이 있는가" 판별+로깅용으로 쓰고,
    # 실제 CLI 인자는 "latest"로 — 이 리스너는 정의상 이 프로젝트 cwd에서 가장 최근 시작된
    # 세션 하나만 추적하므로(get_current_session이 session_start마다 갱신) "latest"가 정확히
    # 그 세션을 가리킨다.
    # story #2583 — wake 프롬프트도 envelope으로 감싼다: AfterAgent 배치드레인 경로와
    # 달리 이 경로는 item["content"]를 gemini에 직접 넘기던 별개 주입 지점이었다.
    wake_text = format_envelope_text(
        item["content"], sender_name=item.get("sender_name", ""),
        sender_id=item.get("sender_id", ""), sender_type=item.get("sender_type", ""),
        event_kind=item.get("event_kind", ""), ts=item.get("ts", ""),
        conversation_id=item["conversation_id"],
    )
    cmd = [gemini_bin, "-r", "latest", "-p", wake_text]
    log_event("wake_attempt", session_id=session_id, row_id=item["id"])
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            cwd=project_cwd or None, env=os.environ.copy(),
        )
        try:
            _, stderr = await asyncio.wait_for(proc.communicate(), timeout=WAKE_TIMEOUT_SEC)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            _requeue(item)
            log_event("wake_failed", session_id=session_id, reason="timeout")
            return
        if proc.returncode == 0:
            log_event("wake_succeeded", session_id=session_id, row_id=item["id"])
        else:
            _requeue(item)
            log_event("wake_failed", session_id=session_id,
                       exit_code=proc.returncode, stderr=(stderr or b"").decode(errors="replace")[:500])
    except Exception as exc:
        _requeue(item)
        log_event("wake_failed", session_id=session_id, reason=str(exc))


async def on_message(ctx) -> None:
    log_event("sse_received", conversation_id=ctx.conversation_id, seq=ctx.seq,
              is_backfill=ctx.is_backfill)

    cursor = get_seq_cursor()
    if ctx.is_backfill and (not ctx.seq or ctx.seq <= cursor):
        return
    enqueue(
        ctx.content, ctx.conversation_id,
        sender_name=ctx.sender_name, sender_id=ctx.sender_id, sender_type=ctx.sender_type,
        event_kind=ctx.event_kind, ts=ctx.ts,
    )
    set_active_conversation(ctx.conversation_id)
    advance_seq_cursor(ctx.seq)
    asyncio.create_task(_attempt_wake())


async def main() -> None:
    api_key = os.environ.get("SPRINTABLE_API_KEY")
    if not api_key or not HTTPX_OK:
        log_event("listener_disabled", reason="no_credentials" if not api_key else "no_httpx")
        return
    api_url = os.environ.get("SPRINTABLE_API_URL", "https://app.sprintable.ai")
    log_event("listener_start", api_url=api_url)
    client = SprintableSSEClient(api_url=api_url, api_key=api_key)
    await client.run(on_message)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.parse_args()
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
