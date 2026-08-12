"""story #2583 — session injection envelope renderer.

Ported by hand from connectors/sdk/sprintable_sse.py's format_envelope_text()
in moonklabs/sprintable (a different repo — this package has no dependency on
that SDK). Same conceptual patch as moonklabs/sprintable-agent-plugins'
sprintable-codex/sprintable-grok plugins' envelope.py (also hand-ports, also
a separate repo from the canonical SDK) — recon doc
2583-injection-envelope-recon-20260812 found the same "sender parsed
correctly, then dropped at the queue/render boundary" defect in all three.

⚠️ Repo boundary — must render byte-identically to the canonical
format_envelope_text() (value order, separators, the "unknown" fallback
string). No automated cross-repo guard for this; check
connectors/sdk/sprintable_sse.py in moonklabs/sprintable before touching this
file's output shape.
"""
from __future__ import annotations


def format_envelope_text(
    content: str, *, sender_name: str = "", sender_id: str = "", sender_type: str = "",
    event_kind: str = "", ts: str = "", conversation_id: str = "",
) -> str:
    name = sender_name or sender_id or "unknown"
    stype = sender_type or "unknown"
    kind = event_kind or "unknown"
    ts_out = ts or "unknown"
    conv = conversation_id or "unknown"
    header = f"[{kind}] {name} ({stype}) · conv={conv} · ts={ts_out}"
    return f"{header}\n{content}"
