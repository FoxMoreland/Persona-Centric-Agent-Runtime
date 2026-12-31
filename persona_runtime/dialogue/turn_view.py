"""Read-only projection of a turn. Exclude provider secrets and internal snapshots."""

import json

from persona_runtime.foundation.models import RuntimeErrorBase
from persona_runtime.operations.progress import progress


def turn_view(conn, turn_id):
    row = conn.execute("SELECT * FROM turns WHERE id=?", (turn_id,)).fetchone()
    if not row:
        raise RuntimeErrorBase("Request not found")
    value = dict(row)
    value.pop("selector_model_snapshot", None)
    value.pop("observation_model_snapshot", None)
    value.pop("model_snapshot")
    value.pop("profile_snapshot", None)
    value.pop("character_snapshot", None)
    value["origin"] = json.loads(value.pop("origin_json"))
    value["usage"] = json.loads(value.pop("usage_json")) if row["usage_json"] else None
    from persona_runtime.persistence.chat_record_store import ready

    ready(conn)
    for field, output in (("user_event_id", "text"), ("reply_event_id", "reply")):
        event = conn.execute(
            "SELECT text FROM temp.chat_history_events WHERE id=?", (value[field],)
        ).fetchone()
        value[output] = event[0] if event else None
    from persona_runtime.dialogue.turn_input import input_text, load_turn_input

    if value.get("input_batch_id"):
        value["text"] = input_text(conn, value)
        value["input_members"] = load_turn_input(conn, value)
        value["raw_message_count"] = len(value["input_members"])
    delivery = conn.execute(
        "SELECT state FROM deliveries WHERE turn_id=?", (turn_id,)
    ).fetchone()
    value["delivery"] = delivery[0] if delivery else None
    value["selection_attempts"] = [
        {k: v for k, v in dict(r).items() if k != "model_snapshot"}
        for r in conn.execute(
            "SELECT * FROM character_selection_attempts WHERE turn_id=? ORDER BY rowid",
            (turn_id,),
        )
    ]
    value["attempt_count"] = conn.execute(
        "SELECT count(*) FROM attempts WHERE turn_id=?", (turn_id,)
    ).fetchone()[0]
    from persona_runtime.dialogue.dialogue_generation import enabled as direct_enabled
    from persona_runtime.learning.expression_runtime import (
        enabled as expression_enabled,
    )

    if direct_enabled(conn, turn_id):
        value["dialogue_generation"] = {"enabled": True}
        from persona_runtime.dialogue.dialogue_outlet import DirectReplies

        value["expression"] = DirectReplies.main_info(conn, turn_id)
    elif expression_enabled(conn, turn_id):
        mode = conn.execute(
            "SELECT policy_json FROM expression_runtime_turns WHERE turn_id=?",
            (turn_id,),
        ).fetchone()
        draft = conn.execute(
            "SELECT id,valid,body_hash FROM expression_main_receipts WHERE turn_id=?",
            (turn_id,),
        ).fetchone()
        run = conn.execute(
            "SELECT id,state,attempt_id,usage_json,error_code FROM expression_runs WHERE turn_id=?",
            (turn_id,),
        ).fetchone()
        publication = conn.execute(
            "SELECT id,revision,state,producer_kind,reason FROM expression_publications WHERE turn_id=?",
            (turn_id,),
        ).fetchone()
        value["expression"] = {
            "draft": dict(draft) if draft else None,
            "run": dict(run) if run else None,
            "publication": dict(publication) if publication else None,
        }
    reply_batch = conn.execute(
        "SELECT * FROM reply_batches WHERE turn_id=? ORDER BY created_at DESC LIMIT 1",
        (turn_id,),
    ).fetchone()
    if reply_batch:
        batch = dict(reply_batch)
        batch["segments"] = [
            dict(r)
            for r in conn.execute(
                "SELECT segment_index,text,format,content_kind,cancel_if_new_input,wait_ms FROM reply_segments WHERE batch_id=? ORDER BY segment_index",
                (batch["id"],),
            )
        ]
        for key in ("persona_id", "user_id", "attempt_id", "raw_fingerprint"):
            batch.pop(key, None)
        value["reply_batch"] = batch
    else:
        value["reply_batch"] = None
    from persona_runtime.dialogue.replies.presentation import batch_view
    from persona_runtime.foundation.models import ROLEPLAY, persona_chat_mode

    roleplay = persona_chat_mode(conn, row["persona_id"]) == ROLEPLAY
    value["display_reply"], value["presentation"] = batch_view(
        value["reply"],
        value["reply_batch"]["segments"] if value["reply_batch"] else None,
        historical=True,
        preserve=roleplay,
    )
    from persona_runtime.dialogue.chat_display import read as read_display

    value["display_messages"] = (
        read_display(conn, reply_batch["id"]) if reply_batch else []
    )
    if value["display_messages"]:
        value["display_reply"] = "\n\n".join(
            m["text"] for m in value["display_messages"]
        )
        value["presentation"]["display_version"] = value["display_messages"][0][
            "transform_version"
        ]
        value["presentation"]["planned_wait_ms"] = sum(
            m["wait_ms"] for m in value["display_messages"]
        )
    delivery_stream = conn.execute(
        'SELECT s.id,s.state,s.revision,s.blocked_reason,s.blocked_part_id,count(p.id) AS part_count,sum(CASE WHEN p.state="sent" THEN 1 ELSE 0 END) AS sent_count FROM reply_delivery_streams s JOIN reply_delivery_parts p ON p.stream_id=s.id WHERE p.turn_id=? GROUP BY s.id',
        (turn_id,),
    ).fetchone()
    value["delivery_stream"] = dict(delivery_stream) if delivery_stream else None
    from persona_runtime.retrieval.web.knowledge_search_notice import (
        read as read_search_notice,
    )

    value["search_notice"] = read_search_notice(conn, value)
    context = conn.execute(
        "SELECT details_json FROM context_uses WHERE turn_id=? ORDER BY rowid DESC LIMIT 1",
        (turn_id,),
    ).fetchone()
    value["context"] = json.loads(context[0]) if context else None
    if reply_batch:
        from persona_runtime.retrieval.knowledge_service import turn_usable

        if not turn_usable(conn, turn_id):
            value.update(
                status="failed",
                error_code="knowledge_evidence_changed",
                reply=None,
                display_reply=None,
                reply_batch=None,
                display_messages=[],
            )
    if value["channel"] == "desktop" and value["display_reply"] is not None:
        from persona_runtime.dialogue.replies.bubble_limits import display_bubbles

        try:
            bubbles = display_bubbles(
                value["display_reply"],
                (value["context"] or {}).get("presentation") or {},
            )
        except RuntimeErrorBase as error:
            value.update(
                status="failed",
                error_code=str(error),
                reply=None,
                display_reply=None,
                display_messages=[],
            )
        else:
            if bubbles is not None:
                value["display_bubbles"] = bubbles
    from persona_runtime.dialogue.replies.scene_publication import ScenePublication

    speech = ScenePublication.view(conn, turn_id)
    if speech is not None:
        value["scene_speech"] = speech
    if value["channel"] == "desktop":
        plans = ScenePublication.desktop_plans(conn, value)
        if plans:
            value["desktop_publications"] = plans
    value.update(progress(conn, value))
    value["queue_position"] = (
        conn.execute(
            "SELECT count(*) FROM turns t WHERE t.persona_id IS ? AND (t.status='running' OR "
            "(t.status='queued' AND (SELECT max(a.seq) FROM request_activity a WHERE a.turn_id=t.id "
            "AND a.event IN ('queued','retry_queued')) <= (SELECT max(a.seq) FROM request_activity a "
            "WHERE a.turn_id=? AND a.event IN ('queued','retry_queued'))))",
            (value["persona_id"], turn_id),
        ).fetchone()[0]
        if value["status"] == "queued"
        else 0
    )
    return value
