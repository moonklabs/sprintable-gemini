"""Sprintable gemini extension — shared queue/state helpers.

Ported from the codex plugin (snake_case hook payloads match — confirmed via
direct gemini-cli bundle inspection, not assumed from public docs). Key
difference: gemini has no CODEX_HOME/GROK_HOME-equivalent per-agent home dir
override — `~/.gemini` is hardcoded in the CLI itself (`GEMINI_DIR = ".gemini"`,
no env var). So SPRINTABLE_STATE_DIR is the *only* isolation lever available
for two Sprintable-connected gemini agents sharing one machine — document this
loudly in README, don't pretend it's automatic like the other two plugins.

The API key itself does not need a resolution chain here: gemini's own
extension `settings[]` mechanism (declared in gemini-extension.json, collected
at install time into OS keychain/.env, merged into every command hook's `env`
at session load — confirmed by reading loadExtension()'s hookEnv wiring
directly) already delivers SPRINTABLE_API_KEY into this process's os.environ.
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import time
import urllib.request
from pathlib import Path


def _state_dir() -> Path:
    override = os.environ.get("SPRINTABLE_STATE_DIR")
    d = Path(override) if override else Path.home() / ".gemini" / "sprintable"
    d.mkdir(parents=True, exist_ok=True)
    return d


def log_event(kind: str, **fields) -> None:
    events_file = _state_dir() / "events.jsonl"
    with open(events_file, "a") as f:
        f.write(json.dumps({"ts": time.time(), "kind": kind, **fields}, ensure_ascii=False) + "\n")


# story #2583 — 큐 항목이 conversation_id/content만 실어 after_agent.py까지 넘어가면
# 발신자/이벤트종류/ts가 조립 단계에서 버려진다(정찰 doc
# 2583-injection-envelope-recon-20260812). codex/grok(sprintable-agent-plugins repo)와
# 개념적으로 동일한 패치 — 이 repo는 별도라 손이식.
_ENVELOPE_QUEUE_COLUMNS = ("sender_name", "sender_id", "sender_type", "event_kind", "ts")


def _conn() -> sqlite3.Connection:
    conn = sqlite3.connect(str(_state_dir() / "queue.sqlite"), timeout=10)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS queue ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, content TEXT NOT NULL, "
        "conversation_id TEXT, created_at REAL NOT NULL, "
        "sender_name TEXT NOT NULL DEFAULT '', sender_id TEXT NOT NULL DEFAULT '', "
        "sender_type TEXT NOT NULL DEFAULT '', event_kind TEXT NOT NULL DEFAULT '', "
        "ts TEXT NOT NULL DEFAULT '')"
    )
    # 이 변경 前에 이미 만들어진 queue.sqlite는 위 CREATE TABLE IF NOT EXISTS가 손 안 댐 —
    # 기존 파일에 새 컬럼을 직접 추가(idempotent).
    existing = {row[1] for row in conn.execute("PRAGMA table_info(queue)").fetchall()}
    for col in _ENVELOPE_QUEUE_COLUMNS:
        if col not in existing:
            try:
                conn.execute(f"ALTER TABLE queue ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")
            except sqlite3.OperationalError:
                pass
    return conn


def enqueue(
    content: str, conversation_id: str, *,
    sender_name: str = "", sender_id: str = "", sender_type: str = "",
    event_kind: str = "", ts: str = "",
) -> int:
    conn = _conn()
    try:
        cur = conn.execute(
            "INSERT INTO queue (content, conversation_id, created_at, "
            "sender_name, sender_id, sender_type, event_kind, ts) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (content, conversation_id, time.time(), sender_name, sender_id, sender_type, event_kind, ts),
        )
        conn.commit()
        log_event("enqueued", row_id=cur.lastrowid, conversation_id=conversation_id)
        return cur.lastrowid
    finally:
        conn.close()


def pop_oldest() -> dict | None:
    conn = _conn()
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT id, content, conversation_id, created_at, "
            "sender_name, sender_id, sender_type, event_kind, ts "
            "FROM queue ORDER BY id ASC LIMIT 1"
        ).fetchone()
        if row is None:
            conn.execute("COMMIT")
            return None
        conn.execute("DELETE FROM queue WHERE id = ?", (row[0],))
        conn.commit()
        item = {
            "id": row[0], "content": row[1], "conversation_id": row[2], "created_at": row[3],
            "sender_name": row[4], "sender_id": row[5], "sender_type": row[6],
            "event_kind": row[7], "ts": row[8],
        }
        log_event("popped", row_id=row[0], enqueued_at=row[3])
        return item
    finally:
        conn.close()


def _requeue(item: dict) -> int:
    """실패/재시도 경로에서 pop한 item을 그대로 되돌려놓는다 — envelope 필드까지 보존."""
    return enqueue(
        item["content"], item["conversation_id"],
        sender_name=item.get("sender_name", ""), sender_id=item.get("sender_id", ""),
        sender_type=item.get("sender_type", ""), event_kind=item.get("event_kind", ""),
        ts=item.get("ts", ""),
    )


def get_seq_cursor() -> int:
    f = _state_dir() / "seq_cursor.json"
    if not f.exists():
        return 0
    try:
        return int(json.loads(f.read_text()).get("seq", 0))
    except (json.JSONDecodeError, OSError, ValueError):
        return 0


def advance_seq_cursor(seq: int) -> None:
    if seq <= 0:
        return
    if seq > get_seq_cursor():
        (_state_dir() / "seq_cursor.json").write_text(json.dumps({"seq": seq, "updated_at": time.time()}))


def set_active_conversation(conversation_id: str) -> None:
    (_state_dir() / "active_conversation.json").write_text(
        json.dumps({"conversation_id": conversation_id, "updated_at": time.time()})
    )


def get_active_conversation() -> str | None:
    f = _state_dir() / "active_conversation.json"
    if not f.exists():
        return None
    try:
        return json.loads(f.read_text()).get("conversation_id")
    except (json.JSONDecodeError, OSError):
        return None


def set_current_session(session_id: str, cwd: str | None) -> None:
    (_state_dir() / "current_session.json").write_text(
        json.dumps({"session_id": session_id, "cwd": cwd, "updated_at": time.time()})
    )


def get_current_session() -> dict | None:
    f = _state_dir() / "current_session.json"
    if not f.exists():
        return None
    try:
        return json.loads(f.read_text())
    except (json.JSONDecodeError, OSError):
        return None


def reply_health_summary(window_seconds: float = 86400) -> dict:
    events_file = _state_dir() / "events.jsonl"
    summary = {"window_seconds": window_seconds, "replied": 0, "failed": 0, "last_failure": None}
    if not events_file.exists():
        return summary
    cutoff = time.time() - window_seconds
    try:
        for line in events_file.read_text().splitlines():
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if rec.get("ts", 0) < cutoff:
                continue
            if rec.get("kind") == "replied":
                summary["replied"] += 1
            elif rec.get("kind") == "reply_failed":
                summary["failed"] += 1
                summary["last_failure"] = {
                    "ts": rec.get("ts"), "conversation_id": rec.get("conversation_id"),
                    "error": rec.get("error"),
                }
    except OSError:
        pass
    return summary


def _claim_reply_once(session_id: str | None, text: str) -> bool:
    """(session_id, text) 조합이 처음이면 True, 이미 처리됐으면 False — codex 플러그인
    PR#7 리뷰에서 나온 이중발화 내성 가드를 gemini 쪽엔 처음부터 내장."""
    conn = _conn()
    try:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS replied ("
            "session_id TEXT NOT NULL, content_hash TEXT NOT NULL, "
            "created_at REAL NOT NULL, UNIQUE(session_id, content_hash))"
        )
        content_hash = hashlib.sha256(text.encode()).hexdigest()
        try:
            conn.execute(
                "INSERT INTO replied (session_id, content_hash, created_at) VALUES (?, ?, ?)",
                (session_id or "", content_hash, time.time()),
            )
            conn.commit()
            return True
        except sqlite3.IntegrityError:
            return False
    finally:
        conn.close()


def _release_claim(session_id: str | None, text: str) -> None:
    """POST 실패가 확定되면 클레임을 즉시 해제 — codex 플러그인 카디르 QA(#2567 PR#7)에서
    나온 지적을 gemini 쪽엔 처음부터 반영: 선점을 POST 성공 전에 커밋하므로, 실패해도
    해제 안 하면 「클레임 성공→POST 실패→재시도가 영구 dedup에 막힘」 무음유실이 생긴다.
    선점 자체(POST 전 원자 INSERT)는 유지 — POST 후로 옮기면 listener wake와 AfterAgent가
    거의 동시에 같은 텍스트를 노리는 race가 다시 열린다(그게 애초 방지 대상)."""
    conn = _conn()
    try:
        content_hash = hashlib.sha256(text.encode()).hexdigest()
        conn.execute(
            "DELETE FROM replied WHERE session_id = ? AND content_hash = ?",
            (session_id or "", content_hash),
        )
        conn.commit()
    finally:
        conn.close()


def post_reply(conversation_id: str, text: str, session_id: str | None = None) -> str:
    """반환값 3종: "sent"(게시 성공) | "duplicate"(이미 게시됨·재시도 불필요) |
    "failed"(게시 실패·재시도 필요 — 클레임도 해제해둠). 실패해도 예외는 안 던진다."""
    if session_id is not None and not _claim_reply_once(session_id, text):
        log_event("reply_deduped", session_id=session_id)
        return "duplicate"
    api_key = os.environ.get("SPRINTABLE_API_KEY")
    if not api_key:
        if session_id is not None:
            _release_claim(session_id, text)
        return "failed"
    api_url = os.environ.get("SPRINTABLE_API_URL", "https://app.sprintable.ai")
    url = f"{api_url.rstrip('/')}/api/v2/conversations/{conversation_id}/messages"
    req = urllib.request.Request(
        url, data=json.dumps({"content": text}).encode(), method="POST",
        headers={"Authorization": f"Bearer {api_key}", "x-agent-api-key": api_key,
                 "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            resp.read()
        log_event("replied", conversation_id=conversation_id, text=text[:200])
        return "sent"
    except Exception as exc:
        log_event("reply_failed", conversation_id=conversation_id, error=str(exc))
        if session_id is not None:
            _release_claim(session_id, text)
        return "failed"
