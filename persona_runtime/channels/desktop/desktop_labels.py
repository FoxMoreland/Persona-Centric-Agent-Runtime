"""Stable workbench labels and display-only diagnostics."""

LABELS = {"service": "人格服务", "astrbot": "消息服务", "napcat": "QQ 连接"}
APP_EXIT_TIMEOUT = 60
DISPLAY_ERRORS = {
    "provider_connection_timeout": "连接模型接口超时（DNS/TCP/TLS阶段）；请在请求详情核对原生重试记录。",
    "chat_display_message_limit": "回复分条超过安全上限，整批未发送；原生成记录保留。",
    "chat_display_empty": "回复无法形成非空展示正文，整批未发送。",
    "expression_policy_invalid": "冻结的表达策略无效，请查看请求诊断。",
    "buffer_policy_invalid": "冻结的缓冲策略无效，未按其他策略替代。",
    "reply_display_capability_required": "消息服务版本不支持新的分条协议，请升级桥接。",
}
ERRORS = {
    "reply_schema_invalid": "模型回复结构不合规，未发送正文；请查看上下文校验诊断。",
    "reply_output_truncated": "模型输出被截断，未发送正文；请查看结束原因。",
    "provider_content_filtered": "供应商未返回可用正文，未发送回复。",
    "provider_timeout": "模型响应超时，可检查状态后手动重试。",
    "hourly_limit_reached": "已达到每小时调用上限。",
    "model_not_configured": "尚未配置模型地址和名称。",
    "provider_http_401": "模型密钥未通过验证。",
    "provider_http_429": "模型提供商限流，请稍后手动重试。",
    "queue_full": "等待队列已满，请稍后再试。",
    "provider_network_error": "模型网络连接失败。",
    "context_limit_exceeded": "人格、关系与消息超过输入长度限制。",
    "service_restarted": "请求因服务重启而中断，未自动重试。",
}
ERRORS.update(
    {
        "web_main_key_missing": "请先在模型页配置主模型密钥。",
        "web_requires_official_main_configuration": "官方搜索需要主模型使用DeepSeek官方地址。",
        "web_public_topic_required": "请先登记允许外发的公开查询主题。",
        "web_policy_changed": "联网授权已变化，请读取当前设置后继续。",
        "session_sealed": "此会话已封存。草稿保留，请在会话与主题页新建接续会话后明确发送。",
        "session_has_pending_work": "会话还有未决输入或投递，请先处置。",
        "session_version_conflict": "会话版本已变化，请重新读取后操作。",
        "organization_session_busy": "此会话已有整理任务，请等待或处置后继续。",
        "reference_not_found": "引用目标未找到，本批未调用模型；请更换或清除引用。",
        "reference_unavailable": "引用来源不可用，本批未调用模型。",
        "reference_ambiguous": "引用目标不唯一，本批未调用模型。",
        "reference_budget_exceeded": "完整引用超出预算，本批未调用模型。",
        "reference_source_changed": "引用来源已变化，本批未调用模型。",
        "buffer_full": "输入缓冲已满，本条未受理；请先处理已有批次。",
        "unresolved_input_batches": "仍有未处理输入，请到输入与缓冲页继续或取消后再停止。",
        "runtime_upgrade_required": "人格服务版本不兼容，请先升级服务。",
        "only_queued_can_cancel": "只能取消尚未开始生成的排队消息。",
        "cancelled_by_user": "排队消息已取消。",
        "queue_cancellation_disabled": "排队取消尚未开启，可在模型页的私聊交互设置中显式开启。",
        "submission_conflict": "此请求标识已用于其他内容；请先找回原消息，不能覆盖。",
        "provider_http_403": "提供商拒绝访问，请检查模型权限。",
        "provider_invalid_response": "提供商响应格式不正确。",
        "request_failed": "本机处理失败，请查看请求详情和诊断记录。",
    }
)
ERRORS.update(DISPLAY_ERRORS)
ERRORS.update(
    {
        "search_notice_superseded": "已收到新消息，本轮查找已停止。",
        "search_notice_not_fully_presented": "查前发言尚未确认呈现，公开查找已停止。",
    }
)
ERRORS.update(
    {
        "companion_restore_missing": "此旧实验缺少有效的最初恢复点，请先核查原设置，才能升级C2或自动恢复。",
        "companion_restore_invalid": "恢复点无效，当前设置未改变。",
        "companion_restore_conflict": "恢复期间不能同时改写其他设置，请重新读取入口政策。",
        "companion_policy_conflict": "伴侣候选使用本地选材且关闭辅助观察，请先恢复原方案后再修改。",
        "companion_format_conflict": "伴侣候选使用固定结构合同，请先恢复原方案后再修改回复模式。",
        "cancelled_by_user": "请求已取消；已发生的供应商调用仍保留记录。",
        "only_queued_can_cancel": "旧方案仅允许取消排队请求；在途取消只支持已受理的伴侣候选请求。",
    }
)
ERRORS.update(
    {
        "provider_http_402": "模型账户余额不足，请检查供应商账户。",
        "provider_http_422": "模型参数未被供应商接受，请核对模型名称及接口配置。",
        "provider_http_503": "模型供应商暂时过载，请稍后恢复测试。",
        "provider_endpoint_incompatible": "请填写Chat Completions基础地址，例如https://api.deepseek.com/v1。",
        "provider_json_instruction_missing": "结构化请求缺少JSON格式合同，已在调用前停止。",
        "provider_empty_response": "供应商未返回可显示的最终正文；思考内容不会作为回复展示。",
        "provider_output_truncated": "供应商报告输出截断，未发布不完整正文。",
        "provider_insufficient_system_resource": "供应商因资源不足终止了本次生成。",
        "provider_aborted": "供应商终止了本次生成，原调用记录保留。",
        "provider_tool_call_not_supported": "供应商返回了本入口不支持的工具调用，未执行或展示为回复。",
    }
)
ERRORS["migration_configuration_required"] = (
    "迁移资料已载入；请先在本机配置模型并确认使用范围，再开始对话。"
)
ERRORS["provider_effect_unknown"] = (
    "本次调用结果未确认，记录已保留，请先核对，不重复发送。"
)
ERRORS["generation_effect_unconfirmed"] = (
    "已有调用的结果尚未确认，已停止重复生成，请先核对原记录。"
)

PHASES = {
    "knowledge_routing": "正在判断知识路径",
    "knowledge_web_plan": "正在规划公开资料查询",
    "knowledge_search_web": "正在搜索公开资料",
    "knowledge_fetch_web": "正在读取公开网页",
    "knowledge_goal": "正在理解检索目标",
    "knowledge_selection": "正在选择相关资料",
    "knowledge_translation": "正在整理知识",
    "knowledge_review": "正在核对整理结果",
    "knowledge_waiting_quota": "知识复核等待额度恢复",
    "knowledge_search": "正在检索世界知识",
    "knowledge_refresh": "正在核对最新资料",
    "knowledge_ready": "知识已就绪，准备回复",
    "knowledge_no_matches": "未找到匹配资料",
    "knowledge_unavailable": "知识来源不可用",
    "character_local": "正在本地召回",
    "character_selection": "正在云端选择候选",
    "character_fallback": "已退回词法，准备回复",
    "queued": "排队中",
    "running": "正在生成",
    "completed": "已完成",
    "failed": "生成失败",
    "interrupted": "已中断",
    "cancelled": "已取消",
    "awaiting_delivery": "已生成，等待投递",
    "delivering": "正在发送",
    "delivery_uncertain": "送达结果不确定",
    "delivery_failed": "发送失败",
}


PHASES.update(knowledge_search_notice="正在回应", search_notice_published="准备查找")
ERRORS.update(
    legacy_request_requires_review="旧请求的结果需要先核对。原记录已保留，不会自动重复查找。",
    knowledge_prior_execution_requires_review="此前已有调用记录，请先核对原结果。不会重复发送。",
    provider_official_deepseek_required="当前生成连接不受支持。请配置DeepSeek官方地址和当前型号；已有记录仍保留。",
    native_backend_selection_retired="检索方式已统一；关闭联网请使用当前角色的联网开关。",
)
