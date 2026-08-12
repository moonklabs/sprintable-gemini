#!/usr/bin/env python3
"""AfterAgent hook — turn-end 채널 심장. codex의 Stop hook과 동형(둘 다 snake_case
페이로드 — gemini-cli 번들 직접 확認, "camelCase일 것"이라는 스토리 최초 전제는 틀렸음).

응답 회수(prompt_response→reply) + 큐 확認→decision:block+reason 주입(gemini의
continueRequest 메커니즘 — 새 user turn과 동형, MAX_TURNS=100 상한 확認됨).
크리덴셜 없으면 전부 조용히 {} — 예외로 세션 안 깨뜨림.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import pop_oldest, post_reply, set_active_conversation, get_active_conversation, log_event  # noqa: E402
from envelope import format_envelope_text  # noqa: E402


def _render(item: dict) -> str:
    return format_envelope_text(
        item["content"], sender_name=item.get("sender_name", ""), sender_id=item.get("sender_id", ""),
        sender_type=item.get("sender_type", ""), event_kind=item.get("event_kind", ""),
        ts=item.get("ts", ""), conversation_id=item["conversation_id"],
    )


def main() -> None:
    payload = json.loads(sys.stdin.read() or "{}")
    session_id = payload.get("session_id")
    last_msg = payload.get("prompt_response")
    stop_hook_active = bool(payload.get("stop_hook_active"))

    if not os.environ.get("SPRINTABLE_API_KEY"):
        print(json.dumps({}))
        return

    log_event("after_agent_fired", session_id=session_id, stop_hook_active=stop_hook_active,
              has_last_message=bool(last_msg))

    if last_msg:
        target = get_active_conversation()
        if target:
            post_reply(target, last_msg, session_id=session_id)

    items = []
    while True:
        item = pop_oldest()
        if item is None:
            break
        items.append(item)

    if not items:
        log_event("after_agent_no_queue", session_id=session_id)
        print(json.dumps({}))
        return

    set_active_conversation(items[-1]["conversation_id"])
    # story #2583 — 배치 안 각 항목이 자기 발신자를 그대로 유지해 렌더된다.
    if len(items) == 1:
        reason = _render(items[0])
    else:
        joined = "\n\n".join(_render(it) for it in items)
        reason = f"(밀린 메시지 {len(items)}건)\n{joined}"
    log_event("after_agent_inject", session_id=session_id, batch_size=len(items))
    print(json.dumps({"decision": "block", "reason": reason}))


if __name__ == "__main__":
    main()
