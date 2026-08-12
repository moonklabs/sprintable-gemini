"""story #2583 — gemini extension: envelope render pin + queue-schema migration
+ roundtrip preservation. See sprintable-codex/sprintable-grok's identical-in-
spirit test in moonklabs/sprintable-agent-plugins for the shared design.
"""
from __future__ import annotations

import os
import sqlite3
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from envelope import format_envelope_text  # noqa: E402
from after_agent import _render  # noqa: E402
import _common  # noqa: E402


def test_pinned_full_envelope():
    out = format_envelope_text(
        "안녕하세요", sender_name="송윤재", sender_id="u1", sender_type="human",
        event_kind="conversation.message_created", ts="2026-08-12T10:00:00Z",
        conversation_id="conv-abc-123",
    )
    assert out == (
        "[conversation.message_created] 송윤재 (human) · conv=conv-abc-123 · "
        "ts=2026-08-12T10:00:00Z\n안녕하세요"
    )


def test_missing_fields_render_as_unknown():
    out = format_envelope_text("x", sender_name="누군가", conversation_id="conv-known")
    assert out.count("unknown") == 3
    assert "conv=conv-known" in out


def test_fully_empty_sender_falls_back_through_id_to_unknown():
    out = format_envelope_text("x", conversation_id="conv-known")
    assert out.count("unknown") == 4


def test_misaddressing_scenario_blocked():
    first = format_envelope_text(
        "통신점검", sender_name="페드루 올리베이라", sender_type="agent",
        event_kind="conversation.message_created", ts="2026-08-12T09:00:00Z",
        conversation_id="conv-1",
    )
    second = format_envelope_text(
        "이거 다시 봐줘", sender_name="송윤재", sender_type="human",
        event_kind="conversation.message_created", ts="2026-08-12T09:05:00Z",
        conversation_id="conv-1",
    )
    assert "페드루 올리베이라" not in second
    header, body = second.split("\n", 1)
    assert "송윤재" in header
    assert body == "이거 다시 봐줘"


def _tmp_state_dir() -> str:
    return tempfile.mkdtemp(prefix="gemini-envelope-test-")


def test_enqueue_pop_roundtrip_preserves_envelope_fields():
    d = _tmp_state_dir()
    os.environ["SPRINTABLE_STATE_DIR"] = d
    try:
        _common.enqueue(
            "hello", "conv-1", sender_name="tester", sender_id="s1",
            sender_type="human", event_kind="dispatched", ts="2026-08-12T00:00:00Z",
        )
        item = _common.pop_oldest()
        assert item is not None
        assert item["content"] == "hello"
        assert item["sender_name"] == "tester"
        assert item["sender_id"] == "s1"
        assert item["sender_type"] == "human"
        assert item["event_kind"] == "dispatched"
        assert item["ts"] == "2026-08-12T00:00:00Z"
    finally:
        del os.environ["SPRINTABLE_STATE_DIR"]


def test_queue_schema_migrates_existing_pre_2583_database():
    d = _tmp_state_dir()
    os.environ["SPRINTABLE_STATE_DIR"] = d
    try:
        db_path = os.path.join(d, "queue.sqlite")
        conn = sqlite3.connect(db_path)
        conn.execute(
            "CREATE TABLE queue (id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "content TEXT NOT NULL, conversation_id TEXT, created_at REAL NOT NULL)"
        )
        conn.execute(
            "INSERT INTO queue (content, conversation_id, created_at) VALUES (?, ?, ?)",
            ("legacy row", "conv-legacy", 0.0),
        )
        conn.commit()
        conn.close()

        _common.enqueue("new row", "conv-new", sender_name="A")
        first = _common.pop_oldest()
        assert first["content"] == "legacy row"
        assert first["sender_name"] == ""
        second = _common.pop_oldest()
        assert second["content"] == "new row"
        assert second["sender_name"] == "A"
    finally:
        del os.environ["SPRINTABLE_STATE_DIR"]


def test_after_agent_render_uses_envelope_not_bare_content():
    item = {
        "content": "hi", "conversation_id": "c1", "sender_name": "tester",
        "sender_id": "s1", "sender_type": "human", "event_kind": "dispatched", "ts": "",
    }
    out = _render(item)
    assert out != "hi"
    assert "tester" in out
    assert out.endswith("\nhi")
