"""Validate and persist a reply. Only commit the original, its display parts and delivery together."""

import json

from persona_runtime.foundation.models import LOCAL_USER_ID, identifier, timestamp
from persona_runtime.operations.progress import record as record_progress
from persona_runtime.providers.contracts import ModelError


def finish_reply(store, turn, attempt_id, completion, *, source_check=None):
    from persona_runtime.dialogue.replies.reply_batch import (
        ReplySchemaError,
        validate_reply,
    )

    turn_id = turn["id"]
    raw_reply, usage = completion
    provider_diagnostics = getattr(
        completion, "diagnostics", {"finish_reason": "unreported"}
    )
    validation_error = None
    try:
        if (
            turn.get("reply_mode_snapshot")
            in ("natural_structured", "context_structured")
            and provider_diagnostics.get("finish_reason") == "length"
        ):
            raise ReplySchemaError("reply_output_truncated")
        if provider_diagnostics.get("finish_reason") == "content_filter":
            raise ReplySchemaError("provider_content_filtered")
        reply_batch = validate_reply(
            raw_reply,
            turn.get("reply_mode_snapshot") or "legacy_full",
            turn.get("expression_snapshot"),
        )
        output_validation = {
            "status": "accepted",
            "fallback_reason": reply_batch.fallback_reason,
            "schema_version": reply_batch.schema_version,
            "message_count": len(reply_batch.segments),
        }
    except ReplySchemaError as error:
        from persona_runtime.dialogue.replies.reply_protocol import validation_failure

        output_validation = validation_failure(
            raw_reply,
            turn.get("reply_mode_snapshot") or "legacy_full",
            turn.get("expression_snapshot"),
        )
        if str(error) == "reply_output_truncated":
            output_validation["reason"] = "provider_length_limit"
        if str(error) == "provider_content_filtered":
            output_validation["reason"] = "provider_content_filtered"
        validation_error = error
    # Keep only the output fingerprint for failed validation as well as
    # successful batches; never persist a malformed internal envelope.
    import hashlib

    with store.connection(write=True) as conn:
        active = conn.execute(
            "SELECT status,cancelled_at,execution_revision FROM turns WHERE id=?",
            (turn_id,),
        ).fetchone()
        if (
            active["status"] != "running"
            or active["cancelled_at"]
            or active["execution_revision"] != turn["execution_revision"]
        ):
            raise ModelError("generation_cancelled")
        details = dict(turn["_context_details"])
        from persona_runtime.retrieval.knowledge_handoff import (
            repeated_notice,
            reject_echo,
        )

        if validation_error is None and repeated_notice(
            conn, turn, reply_batch.text, details
        ):
            conn.execute(
                "UPDATE attempts SET status='completed',usage_json=? WHERE id=?",
                (json.dumps(usage), attempt_id),
            )
            reject_echo(conn, turn, attempt_id, usage)
            return
        details["reply_output_fingerprint"] = hashlib.sha256(
            raw_reply.encode("utf-8")
        ).hexdigest()
        details["reply_provider"] = provider_diagnostics
        details["reply_validation"] = output_validation
        conn.execute(
            "UPDATE context_uses SET details_json=? WHERE attempt_id=?",
            (json.dumps(details, ensure_ascii=False), attempt_id),
        )
    if validation_error:
        raise validation_error
    reply = reply_batch.text
    from dataclasses import asdict
    from persona_runtime.dialogue.replies.presentation import batch_view
    from persona_runtime.characters.disposition.roleplay import is_turn

    roleplay = is_turn(turn)
    visible_text, presentation = batch_view(
        reply, [asdict(s) for s in reply_batch.segments], preserve=roleplay
    )
    from persona_runtime.dialogue.chat_display import (
        enabled,
        plan as display_plan,
        persist as persist_display,
    )

    display_messages = (
        display_plan(
            [asdict(s) for s in reply_batch.segments], turn.get("expression_snapshot")
        )
        if enabled(turn.get("expression_snapshot"), reply_batch.mode)
        else []
    )
    if display_messages:
        presentation["display_version"] = display_messages[0]["transform_version"]
        presentation["display_count"] = len(display_messages)
        presentation["planned_wait_ms"] = sum(m["wait_ms"] for m in display_messages)
        visible_text = "\n\n".join(item["text"] for item in display_messages)
    if turn["channel"] == "desktop" and not roleplay:
        from persona_runtime.dialogue.replies.bubble_limits import (
            save_display_boundaries,
        )

        save_display_boundaries(visible_text, presentation)
    with store.connection(write=True) as conn:
        current = conn.execute("SELECT * FROM turns WHERE id=?", (turn_id,)).fetchone()
        if (
            current["status"] != "running"
            or current["cancelled_at"]
            or current["execution_revision"] != turn["execution_revision"]
        ):
            raise ModelError("generation_cancelled")
        from persona_runtime.memory.recall_runtime import validate as validate_recall

        validate_recall(conn, turn, details.get("recall_support"))
        if source_check:
            from persona_runtime.learning.expression_sources import validate

            validate(store, conn, turn, source_check)
        details["presentation"] = presentation
        from persona_runtime.dialogue.history_context import (
            validate as validate_history,
        )

        validate_history(conn, turn, details.get("import_history_sources"))
        from persona_runtime.retrieval.knowledge_service import validate_used

        validate_used(
            conn,
            store.paths,
            turn["persona_id"],
            turn["channel"],
            details.get("knowledge"),
        )
        conn.execute(
            "UPDATE context_uses SET details_json=? WHERE attempt_id=?",
            (json.dumps(details, ensure_ascii=False), attempt_id),
        )
        record_progress(conn, turn_id, "generated", attempt_id)
        event_id = identifier() if turn["channel"] != "test" else None
        if event_id:
            conn.execute(
                "INSERT INTO events (id,session_id,persona_id,user_id,role,text,created_at) "
                "VALUES (?,?,?,?, 'persona',?,?)",
                (
                    event_id,
                    turn["session_id"],
                    turn["persona_id"],
                    LOCAL_USER_ID,
                    reply,
                    timestamp(),
                ),
            )
            batch_id = identifier()
            conn.execute(
                "INSERT INTO reply_batches (id,turn_id,attempt_id,persona_id,user_id,schema_version,mode,raw_fingerprint,segment_count,total_chars,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (
                    batch_id,
                    turn_id,
                    attempt_id,
                    turn["persona_id"],
                    LOCAL_USER_ID,
                    reply_batch.schema_version,
                    reply_batch.mode,
                    reply_batch.raw_fingerprint,
                    len(reply_batch.segments),
                    sum(len(item.text) for item in reply_batch.segments),
                    timestamp(),
                ),
            )
            conn.execute(
                "UPDATE reply_batches SET behavior_intent=?,fallback_reason=? WHERE id=?",
                (reply_batch.behavior_intent, reply_batch.fallback_reason, batch_id),
            )
            conn.executemany(
                "INSERT INTO reply_segments (batch_id,persona_id,user_id,segment_index,text,format,content_kind,cancel_if_new_input,wait_ms) VALUES (?,?,?,?,?,?,?,?,?)",
                [
                    (
                        batch_id,
                        turn["persona_id"],
                        LOCAL_USER_ID,
                        index,
                        item.text,
                        item.format,
                        item.content_kind,
                        int(item.cancel_if_new_input),
                        item.wait_ms,
                    )
                    for index, item in enumerate(reply_batch.segments, 1)
                ],
            )
            if display_messages:
                persist_display(conn, batch_id, turn, display_messages)
            from persona_runtime.dialogue.replies.delivery import DeliveryService

            DeliveryService(store).create_for_batch(conn, batch_id, turn)
        encoded = json.dumps(usage) if usage is not None else None
        conn.execute(
            "UPDATE turns SET status='completed',reply_event_id=?,error_code=NULL,usage_json=?,updated_at=? WHERE id=?",
            (event_id, encoded, timestamp(), turn_id),
        )
        conn.execute(
            "UPDATE attempts SET status='completed',usage_json=? WHERE id=?",
            (encoded, attempt_id),
        )
        record_progress(conn, turn_id, "persisted", attempt_id)
        if turn["channel"] == "desktop":
            from persona_runtime.channels.desktop.desktop_recovery import finish

            finish(conn, turn_id)
        from persona_runtime.memory.recall_runtime import queue_feedback

        queue_feedback(conn, turn, attempt_id, "main", details.get("recall_support"))
