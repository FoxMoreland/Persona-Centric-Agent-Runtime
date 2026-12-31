"""Action dispatch for the authenticated loopback management endpoint.

The server performs access and migration checks before dispatch. Handlers are
bound to the current request's services, never cached across workbenches.
"""

import asyncio

from aiohttp import web

from persona_runtime.foundation.models import RuntimeErrorBase


async def knowledge_action(action, args, engine, organization, store):
    knowledge = engine.knowledge
    handlers = {
        "knowledge.status": knowledge.status,
        "knowledge.search": knowledge.search,
        "knowledge.evidence.show": knowledge.show_evidence,
        "knowledge.package.prepare": knowledge.prepare_package,
        "knowledge.package.activate": knowledge.activate_package,
        "knowledge.policy.current": knowledge.current_policy,
        "knowledge.policy.update": knowledge.update_policy,
        "knowledge.source.list": knowledge.sources,
        "knowledge.source.update": knowledge.update_sources,
        "knowledge.invalidation.update": knowledge.invalidate,
    }
    from persona_runtime.retrieval.knowledge_admin import overview, rollback
    from persona_runtime.retrieval.knowledge_transfer import restore

    handlers.update(
        {
            "knowledge.manage.show": lambda persona_id: overview(knowledge, persona_id),
            "knowledge.package.rollback": lambda expected_revision, operation_id: (
                rollback(knowledge, expected_revision, operation_id)
            ),
            "knowledge.restore.submit": lambda name, expected_revision, operation_id: (
                restore(knowledge, name, expected_revision, operation_id)
            ),
            "knowledge.operation.show": knowledge.operation_show,
        }
    )
    handlers.update(
        {
            "knowledge.processing.policy.current": organization.processing.policy,
            "knowledge.processing.policy.update": organization.processing.update_policy,
            "knowledge.processing.show": organization.processing.show,
            "knowledge.general.update": organization.processing.enable_for_persona,
        }
    )
    from persona_runtime.retrieval.answer_knowledge import manage

    handlers.update(
        {
            "knowledge.filing.status": lambda: manage(store),
            "knowledge.filing.run_now": lambda: manage(store, manual=True),
            "knowledge.filing.update": lambda enabled, expected_revision: manage(
                store, enabled, expected_revision
            ),
        }
    )
    handlers.update(
        {
            "knowledge.native.policy.current": organization.processing.native.policy,
            "knowledge.native.policy.update": organization.processing.native.update,
            "knowledge.native.authorization": organization.processing.native.authorization,
            "knowledge.native.authorize": organization.processing.native.authorize,
            "knowledge.native.source.update": organization.processing.native.update_source,
        }
    )
    handlers.update(
        {
            "knowledge.routing.policy.current": organization.routing.policy,
            "knowledge.routing.policy.update": organization.routing.update_policy,
            "knowledge.routing.configuration.current": organization.routing.configuration,
            "knowledge.routing.authorization.current": organization.routing.authorization,
            "knowledge.routing.authorize": organization.routing.authorize,
        }
    )
    handlers.update(
        {
            "knowledge.web.policy.current": organization.web.policy,
            "knowledge.web.policy.update": organization.web.update_policy,
            "knowledge.web.withdraw": organization.web.invalidate,
        }
    )
    maintenance = organization.knowledge
    handlers.update(
        {
            "knowledge.maintenance.policy.current": maintenance.policy,
            "knowledge.maintenance.policy.update": maintenance.update_policy,
            "knowledge.source.policy.current": maintenance.current_source,
            "knowledge.source.policy.update": maintenance.update_source,
            "knowledge.refresh.submit": maintenance.submit,
            "knowledge.withdraw.submit": maintenance.withdraw,
        }
    )
    if action not in handlers:
        raise RuntimeErrorBase("unknown_knowledge_action")
    # Management polling never bounds the underlying retrieval task.
    if action == "knowledge.search":
        args.setdefault("timeout", 0)
    return web.json_response(await asyncio.to_thread(handlers[action], **args))


async def evaluation_action(action, args, paths):
    from persona_runtime.learning.evaluation.evaluation import EvaluationStore

    evaluation = EvaluationStore(paths)
    handlers = {
        "evaluation.status": evaluation.status,
        "evaluation.review.load": evaluation.load,
        "evaluation.review.save": evaluation.save,
        "evaluation.review.export": evaluation.export,
    }
    if action.startswith("evaluation.ai."):
        from persona_runtime.learning.evaluation.evaluation_assistant import (
            EvaluationAssistantStore,
        )

        assisted = EvaluationAssistantStore(paths)
        handlers.update(
            {
                "evaluation.ai.status": assisted.status,
                "evaluation.ai.load": assisted.load,
                "evaluation.ai.approve": assisted.approve,
                "evaluation.ai.save-modified": assisted.save_modified,
            }
        )
    if action not in handlers:
        raise RuntimeErrorBase("unknown_evaluation_action")
    return web.json_response(await asyncio.to_thread(handlers[action], **args))


def organization_actions(organization, paths, service, store):
    organization_handlers = {
        "runtime.current": lambda: __import__(
            "persona_runtime.operations.runtime_control", fromlist=["current"]
        ).current(paths),
        "runtime.update": lambda **kwargs: __import__(
            "persona_runtime.operations.runtime_control", fromlist=["update"]
        ).update(paths, **kwargs),
        "runtime.exit": lambda **kwargs: __import__(
            "persona_runtime.operations.runtime_control", fromlist=["exit_application"]
        ).exit_application(paths, **kwargs),
        "proactive.policy.current": organization.proactive.current,
        "proactive.authorize": organization.proactive.authorize,
        "proactive.policy.update": organization.proactive.update,
        "proactive.rule.list": organization.proactive.rules,
        "proactive.rule.update": organization.proactive.update_rule,
        "proactive.occurrence.list": organization.proactive.occurrences,
        "organization.preview": organization.preview,
        "organization.submit": lambda preview, request_id: organization.submit(
            preview, request_id
        ),
        "organization.list": organization.list,
        "organization.show": organization.show,
        "organization.sessions": organization.sessions,
        "organization.policy.current": organization.managed.current_policy,
        "organization.policy.update": organization.managed.update_policy,
        "organization.coverage": organization.automatic.coverage,
        "organization.decision.list": organization.automatic.decisions,
        "organization.decision.show": organization.automatic.decision,
        "organization.decision.override": organization.automatic.override,
        "memory.history": service.memory_history,
        "organization.rebuild.preview": organization.automatic.rebuild_preview,
        "organization.rebuild.submit": organization.automatic.rebuild_submit,
        "persona.import-export": lambda package, expected_selected, operation_id: (
            __import__(
                "persona_runtime.memory.portable_memory", fromlist=["import_export"]
            ).import_export(store, package, expected_selected, operation_id)
        ),
        "organization.retry": organization.retry,
        "organization.cancel": organization.cancel,
        "organization.skip": organization.skip,
        "organization.status": organization.schedule.status,
        "organization.automatic": organization.schedule.set_automatic,
        "organization.daily-resume": organization.schedule.resume_daily,
        "organization.daily-run-now": organization.schedule.run_daily_now,
        "organization.model-test": organization.test_model,
        "summary.list": organization.summaries.list,
        "summary.show": organization.summaries.show,
        "summary.disable": organization.summaries.disable,
        "candidate.list": organization.candidates.list,
        "candidate.show": organization.candidates.show,
        "candidate.accept": organization.candidates.accept,
        "candidate.reject": organization.candidates.reject,
        "recall.explain": organization.explain,
        "recall.support.policy.current": lambda persona_id: (
            __import__(
                "persona_runtime.memory.recall_runtime", fromlist=["RecallRuntime"]
            )
            .RecallRuntime(store)
            .policy(persona_id)
        ),
        "recall.support.policy.update": __import__(
            "persona_runtime.memory.recall_runtime", fromlist=["RecallRuntime"]
        )
        .RecallRuntime(store)
        .update,
        "recall.support.status": __import__(
            "persona_runtime.memory.recall_runtime", fromlist=["RecallRuntime"]
        )
        .RecallRuntime(store)
        .status,
    }
    return organization_handlers


def expression_actions(engine):
    from persona_runtime.learning.expression_publication import ExpressionPublication

    expression_publication = ExpressionPublication(engine.expression)
    from persona_runtime.learning.expression_utterance_publication import (
        SpeechPublication,
    )

    speech_publication = SpeechPublication(engine.expression.outlet)
    expression_handlers = {
        "dialogue.generation.policy.current": engine.direct.generation.policy,
        "dialogue.generation.policy.update": engine.direct.generation.configure,
        "dialogue.generation.authorize": engine.direct.generation.authorize,
        "dialogue.generation.status": engine.direct.generation.status,
        "expression.policy.current": engine.expression.policy,
        "expression.policy.update": engine.expression.configure,
        "expression.status": engine.expression.inspect,
        "expression.presentation.plan": expression_publication.plan,
        "expression.presentation.offer": expression_publication.offer,
        "expression.presentation.ack": expression_publication.acknowledge,
        "expression.presentation.visible": expression_publication.visible,
        "expression.presentation.pending_receipts": expression_publication.pending_receipts,
        "expression.fallback": expression_publication.fallback,
        "expression.cancel": expression_publication.cancel,
        "expression.v2.list": speech_publication.list,
        "expression.v2.status": speech_publication.status,
        "expression.v2.plan": speech_publication.plan,
        "expression.v2.inline_main": speech_publication.confirm_inline_main,
        "expression.v2.offer": speech_publication.offer,
        "expression.v2.ack": speech_publication.acknowledge,
        "expression.v2.visible": speech_publication.visible,
        "expression.v2.pending_receipts": speech_publication.pending_receipts,
        "expression.v2.cancel": speech_publication.cancel,
    }
    return expression_handlers
