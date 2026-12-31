"""Building the shell, navigation, and top-level workbench pages."""

import tkinter as tk
from tkinter import scrolledtext, ttk

from .desktop_labels import LABELS
from .desktop_widgets import ScrollNavigation, ScrollPage


class LayoutUI:
    def button(self, parent, label, callback, resources=(), primary=False):
        button = ttk.Button(
            parent,
            text=label,
            command=callback,
            style="Primary.TButton" if primary else "TButton",
        )
        self.buttons.append((button, set(resources)))
        if getattr(parent, "flow_buttons", False):
            button.grid(
                row=0,
                column=len(parent.winfo_children()) - 1,
                sticky="w",
                padx=(0, 7),
                pady=4,
            )
        else:
            button.pack(side="left", padx=(0, 7), pady=4)
        return button

    def bar(self, parent):
        frame = ttk.Frame(parent)
        frame.flow_buttons = True

        def layout(event):
            row = col = used = 0
            for child in frame.winfo_children():
                width = child.winfo_reqwidth() + 7
                if used and used + width > event.width:
                    row += 1
                    col = used = 0
                child.grid(row=row, column=col, sticky="w", padx=(0, 7), pady=4)
                col += 1
                used += width

        frame.bind("<Configure>", layout)
        return frame

    def heading(self, parent, title, description):
        ttk.Label(parent, text=title, style="Title.TLabel").pack(
            anchor="w", pady=(0, 8)
        )
        ttk.Label(parent, text=description, wraplength=700, foreground="#526174").pack(
            anchor="w", pady=(0, 12)
        )

    def build_shell(self):
        style = ttk.Style(self)
        style.theme_use("clam")
        style.configure(".", font=("Microsoft YaHei UI", 10), background="#f4f6f8")
        style.configure("TButton", padding=(10, 7))
        style.configure("Title.TLabel", font=("Microsoft YaHei UI", 19, "bold"))
        style.configure("Primary.TButton", background="#2859b8", foreground="white")
        header = ttk.Frame(self, padding=(18, 12))
        header.pack(fill="x")
        ttk.Label(
            header,
            text="Persona-Centric Agent Runtime (PCAR)",
            font=("Microsoft YaHei UI", 14, "bold"),
        ).pack(side="left")
        if self.managed_lifecycle:
            ttk.Button(header, text="收起到托盘", command=self.hide_to_tray).pack(
                side="right"
            )
        shell = ttk.Frame(self)
        shell.pack(fill="both", expand=True)
        self.navigation = ScrollNavigation(shell)
        self.navigation.pack(side="left", fill="y")
        self.navigation_buttons = {}
        host = ttk.Frame(shell)
        host.pack(side="left", fill="both", expand=True)
        self.pages = {}
        for key, label, builder in self.PAGE_REGISTRY:
            button = ttk.Button(
                self.navigation.body,
                text=label,
                command=lambda page=key: self.show_page(page),
            )
            button.pack(fill="x", pady=5)
            self.navigation_buttons[key] = button
            self.pages[key] = ScrollPage(host)
            getattr(self, builder)(self.pages[key].body)
        self.pages["home"].pack(fill="both", expand=True)
        ttk.Label(
            self, textvariable=self.notice, wraplength=1000, padding=(15, 10)
        ).pack(fill="x")
        self.bind_all("<MouseWheel>", self.scroll_page, add=True)

    def scroll_page(self, event):
        widget = self.winfo_containing(event.x_root, event.y_root)
        if self.navigation.contains(widget):
            if event.delta:
                units = max(1, int(abs(event.delta) / 120))
                self.navigation.canvas.yview_scroll(
                    -units if event.delta > 0 else units, "units"
                )
            return "break"
        if widget and not isinstance(widget, (tk.Text, ttk.Treeview, ttk.Combobox)):
            self.pages[self.current_page].canvas.yview_scroll(
                int(-event.delta / 120), "units"
            )

    def show_page(self, key):
        if key != self.current_page and not self.character_can_leave():
            return
        for page in self.pages.values():
            page.pack_forget()
        self.pages[key].pack(fill="both", expand=True)
        self.current_page = key
        if key == "character":
            self.refresh_character()
        if key in ("chat", "persona"):
            self.refresh_personas()
        if key == "diagnostics":
            self.read_logs()
        if key == "organization":
            self.refresh_organization()
        if key == "runtime":
            self.refresh_runtime()
        if key == "profile":
            self.refresh_profile()
        if key == "delivery":
            self.refresh_deliveries()
        if key == "context":
            self.refresh_context_policy()
        if key == "knowledge":
            self.refresh_knowledge()

    def build_home(self, parent):
        ttk.Label(parent, text="运行状态", style="Title.TLabel").pack(
            anchor="w", pady=(0, 8)
        )
        ttk.Label(parent, textvariable=self.status_text, wraplength=720).pack(
            anchor="w", pady=12
        )
        bar = self.bar(parent)
        bar.pack(fill="x")
        self.button(
            bar,
            "启动服务",
            lambda: self.run_task(
                "启动服务", {"lifecycle", "config"}, self.controller.start_all
            ),
            {"lifecycle", "config"},
            True,
        )
        self.button(
            bar,
            "停止服务",
            lambda: self.run_task(
                "停止服务",
                {"lifecycle", "config"},
                lambda _: self.controller.stop_all(),
            ),
            {"lifecycle", "config"},
        )
        self.button(
            bar, "强制停止全部相关程序", self.force_stop_everything, {"emergency"}
        )
        self.button(bar, "强制停止 QQ", self.force_stop_qq, {"emergency"})
        bar = self.bar(parent)
        bar.pack(fill="x")
        self.button(
            bar, "只启动人格服务", lambda: self.start_one("service"), {"lifecycle"}
        )
        self.button(
            bar, "准备独立组件", self.prepare_components, {"lifecycle", "config"}
        )
        ttk.Label(parent, textvariable=self.operation_text, wraplength=700).pack(
            anchor="w", pady=8
        )
        self.progress = ttk.Progressbar(parent, mode="indeterminate")
        self.progress.pack(fill="x", pady=8)
        ttk.Button(parent, text="取消后续启动步骤", command=self.cancel_tasks).pack(
            anchor="w", pady=5
        )
        self.login_text = tk.StringVar(value="QQ：正在核对 · OneBot：正在核对")
        ttk.Label(parent, textvariable=self.login_text, wraplength=700).pack(
            anchor="w", pady=12
        )
        ttk.Button(
            parent, text="打开 QQ 登录页", command=lambda: self.open_panel("napcat")
        ).pack(anchor="w")
        self.build_quotas(parent)

    def build_chat(self, parent):
        self.heading(
            parent,
            "聊天",
            "可重试的生成失败最多自动重试3次；手动重试按当前资料与模型重新构建，可能再次计费。",
        )
        ttk.Label(parent, textvariable=self.chat_mode_text, wraplength=760).pack(
            anchor="w", pady=(0, 5)
        )
        self.chat_persona = ttk.Combobox(
            parent, textvariable=self.persona_choice, state="readonly"
        )
        self.chat_persona.pack(fill="x")
        self.chat_persona.bind("<<ComboboxSelected>>", lambda _: self.select_persona())
        bar = self.bar(parent)
        bar.pack(fill="x", pady=5)
        self.button(bar, "恢复当前会话", self.load_chat, {"chat"})
        self.button(bar, "新建会话", self.new_named_session, {"chat"})
        self.button(bar, "选择已有会话", self.choose_session, {"chat"})
        self.button(bar, "公开检索", self.edit_public_search, {"chat"})
        self.button(bar, "本轮资料", self.show_current_materials, {"knowledge-read"})
        self.transcript = scrolledtext.ScrolledText(
            parent,
            height=17,
            wrap="word",
            state="disabled",
            font=("Microsoft YaHei UI", 10),
        )
        self.transcript.pack(fill="both", expand=True, pady=8)
        reference_bar = ttk.Frame(parent)
        reference_bar.pack(fill="x")
        ttk.Label(reference_bar, textvariable=self.reference_text).pack(side="left")
        self.button(reference_bar, "清除引用", self.clear_archive_reference)
        self.chat_input = scrolledtext.ScrolledText(parent, height=4, wrap="word")
        self.chat_input.pack(fill="x")
        bar = self.bar(parent)
        bar.pack(fill="x")
        self.button(bar, "发送", self.send_chat, {"send"}, True)
        self.button(bar, "按当前设定重试失败请求", self.retry_chat, {"send"})
        self.button(bar, "停止当前回复", self.stop_current_reply, {"chat-cancel"})
        self.button(
            bar, "找回未确认消息", self.recover_submissions, {"submission-recovery"}
        )
        self.button(bar, "请求队列与详情", self.request_queue, {"request-list"})
        self.button(bar, "查看本轮记忆使用", self.explain_chat_context, {"org-details"})

    def build_persona(self, parent):
        self.heading(
            parent,
            "人格与记忆",
            "正式设定作为全新人格导入，不继承模板期数据。记忆需要明确来源。",
        )
        self.persona_list = tk.Listbox(parent, height=5, exportselection=False)
        self.persona_list.pack(fill="x")
        bar = self.bar(parent)
        bar.pack(fill="x")
        for label, action in (
            ("创建通用模板", self.create_template),
            ("导入人格 JSON", self.import_persona),
            ("复制选中人格", lambda: self.manage_selected_persona("clone")),
            ("删除到回收站", lambda: self.manage_selected_persona("trash")),
            ("恢复选中人格", lambda: self.manage_selected_persona("restore")),
            ("切换选中人格", self.use_selected_persona),
            ("查看设定", self.show_persona),
            ("关系说明", self.edit_relationship),
            ("私有兼容检查", self.check_private_compatibility),
        ):
            self.button(bar, label, action, {"persona"})
        ttk.Checkbutton(
            parent,
            text="显示回收站中的人格",
            variable=self.show_deleted_personas,
            command=self.refresh_personas,
        ).pack(anchor="w")
        ttk.Separator(parent).pack(fill="x", pady=14)
        row = ttk.Frame(parent)
        row.pack(fill="x")
        ttk.Entry(row, textvariable=self.memory_query).pack(
            side="left", fill="x", expand=True, padx=(0, 8)
        )
        self.button(row, "检索记忆", self.search_memory, {"memory"})
        self.memories = ttk.Treeview(
            parent, columns=("category", "text"), show="headings", height=7
        )
        self.memories.heading("category", text="类别")
        self.memories.heading("text", text="记忆内容")
        self.memories.column("category", width=120, stretch=False)
        self.memories.column("text", width=500)
        self.memories.pack(fill="x", pady=7)
        bar = self.bar(parent)
        bar.pack(fill="x")
        for label, action in (
            ("显式录入", self.add_memory),
            ("查看来源与历史", self.show_memory),
            ("修订", self.revise_memory),
            ("撤回", self.retract_memory),
        ):
            self.button(bar, label, action, {"memory"})

    def fields(self, parent, variables, labels, secret=None):
        form = ttk.Frame(parent)
        form.pack(fill="x")
        form.columnconfigure(1, weight=1)
        for index, (key, label) in enumerate(labels):
            ttk.Label(form, text=label).grid(
                row=index, column=0, sticky="w", pady=6, padx=(0, 12)
            )
            ttk.Entry(
                form, textvariable=variables[key], show="*" if key == secret else ""
            ).grid(row=index, column=1, sticky="ew", pady=6)

    def build_connection(self, parent):
        self.heading(
            parent,
            "QQ 连接",
            "只允许你本人的好友私聊。新项目独立运行，不接管旧 TRPG 的 QQ 实例。",
        )
        choice = ttk.Frame(parent)
        choice.pack(fill="x", pady=6)
        ttk.Label(choice, text="QQ 接入方式").pack(side="left", padx=(0, 12))
        ttk.Combobox(
            choice,
            textvariable=self.qq_vars["qq_backend"],
            values=("napcat", "snowluma"),
            state="readonly",
            width=18,
        ).pack(side="left")
        ttk.Label(
            parent,
            text="napcat 由PCAR托管。snowluma 独立运行，通过反向WebSocket接入消息服务。",
            wraplength=700,
        ).pack(anchor="w", pady=6)
        self.fields(
            parent,
            self.qq_vars,
            (
                ("bot_qq", "Bot QQ"),
                ("owner_qq", "本人 QQ"),
                ("service_port", "人格服务端口"),
                ("napcat_port", "NapCat 页面端口"),
                ("snowluma_port", "SnowLuma 页面端口"),
                ("astrbot_port", "AstrBot 页面端口"),
                ("onebot_port", "OneBot 端口"),
            ),
        )
        bar = self.bar(parent)
        bar.pack(fill="x", pady=10)
        self.button(
            bar, "保存连接设置", self.save_connection, {"config", "lifecycle"}, True
        )
        self.button(bar, "检查连接", lambda: self.poll(force=True), {"poll"})
        self.button(
            bar, "查看SL连接参数", self.show_snowluma_settings, {"config", "lifecycle"}
        )
        self.button(bar, "打开 QQ 登录页", lambda: self.open_panel("napcat"))
        ttk.Label(
            parent,
            text="更改账号或端口前，请在故障排查中停止本项目全部服务，包括 QQ。所有地址绑定本机。",
            wraplength=700,
        ).pack(anchor="w", pady=10)

    def build_model(self, parent):
        self.heading(
            parent,
            "模型",
            "人物发言基线使用 deepseek-v4-pro。Jev 判断是否联网，公开资料检索使用官方 Flash。",
        )
        self.fields(
            parent,
            self.model_vars,
            (
                ("base_url", "接口基础地址"),
                ("name", "模型名称"),
                ("api_key", "新密钥（留空保留）"),
                ("timeout", "总超时（秒）"),
                ("max_tokens", "输出 token 上限"),
                ("hourly_limit", "自动调用总额／小时（0不限）"),
                ("max_input_chars", "输入字符上限"),
            ),
            secret="api_key",
        )
        self.key_status = tk.StringVar(value="")
        ttk.Label(parent, textvariable=self.key_status).pack(anchor="w", pady=5)
        ttk.Checkbutton(
            parent, text="明确清除已保存密钥", variable=self.clear_key
        ).pack(anchor="w")
        bar = self.bar(parent)
        bar.pack(fill="x", pady=10)
        self.button(bar, "保存配置", self.save_model, {"config"}, True)
        self.button(bar, "测试已保存配置", self.test_model, {"model-test"})
        ttk.Label(
            parent,
            text="手动聊天和模型测试不受调用次数额度限制，仍可能产生真实费用并记录用量。自动调用另受额度管理。用量缺失时显示未知，不估算费用。",
            wraplength=700,
        ).pack(anchor="w", pady=10)
        group = ttk.LabelFrame(parent, text="私聊交互（默认保持原有行为）", padding=12)
        group.pack(fill="x", pady=12)
        ttk.Checkbutton(
            group,
            text="允许取消尚未开始生成的排队消息",
            variable=self.allow_queue_cancel,
        ).pack(anchor="w", pady=4)
        ttk.Checkbutton(
            group,
            text="QQ 等待时发送一次服务提示（不调用模型）",
            variable=self.qq_wait_notice,
        ).pack(anchor="w", pady=4)
        row = ttk.Frame(group)
        row.pack(fill="x", pady=5)
        ttk.Label(row, text="等待阈值（5–120 秒）：").pack(side="left")
        ttk.Entry(row, textvariable=self.qq_wait_seconds, width=8).pack(side="left")
        bar = self.bar(group)
        bar.pack(fill="x")
        self.button(bar, "保存私聊设置", self.save_interaction, {"config"})
        ttk.Label(
            group,
            text="默认逐条有序；可到“输入与缓冲”按入口显式开启五秒缓冲。窗口显示完整回复。取消只作用于未开始的请求，不中断远端模型。",
            wraplength=650,
        ).pack(anchor="w", pady=6)
        self.build_organization_model(parent)
        self.build_selector(parent)

    def build_diagnostics(self, parent):
        self.heading(
            parent,
            "故障排查",
            "正常退出与强制停止均只处理当前实例所属组件。日志仅含元数据。",
        )
        for role, label in LABELS.items():
            row = ttk.Frame(parent)
            row.pack(fill="x")
            ttk.Label(row, text=label, width=12).pack(side="left")
            self.button(
                row, "启动", lambda r=role: self.start_one(r), {"lifecycle", "config"}
            )
            self.button(
                row,
                "正常停止",
                lambda r=role: self.run_task(
                    "停止" + LABELS[r],
                    {"lifecycle", "config"},
                    lambda _: self.controller.stop(r),
                ),
                {"lifecycle", "config"},
            )
            if role != "service":
                self.button(row, "打开管理页", lambda r=role: self.open_panel(r))
        bar = self.bar(parent)
        bar.pack(fill="x", pady=8)
        self.button(
            bar, "全部停止（含 QQ）", self.stop_everything, {"lifecycle", "config"}
        )
        self.button(
            bar, "强制停止全部相关程序", self.force_stop_everything, {"emergency"}
        )
        self.button(bar, "强制停止 QQ", self.force_stop_qq, {"emergency"})
        self.button(
            bar, "备份数据库", lambda: self.api_action("data.backup"), {"backup"}
        )
        self.button(
            bar, "导出当前人格", lambda: self.api_action("data.export"), {"backup"}
        )
        self.button(bar, "备份加密配置", self.backup_config, {"config"})
        self.button(bar, "查看 QQ 待处理请求", self.pending_requests, {"delivery-read"})
        self.button(bar, "QQ 未确认接收", self.recover_qq_inbox, {"inbox-read"})
        row = ttk.Frame(parent)
        row.pack(fill="x")
        ttk.Combobox(
            row,
            textvariable=self.log_source,
            values=list(LABELS),
            state="readonly",
            width=12,
        ).pack(side="left")
        ttk.Entry(row, textvariable=self.log_search).pack(
            side="left", fill="x", expand=True, padx=8
        )
        self.button(row, "刷新／查找日志", self.read_logs, {"logs"})
        self.log_text = scrolledtext.ScrolledText(
            parent, height=14, wrap="word", state="disabled"
        )
        self.log_text.pack(fill="both", expand=True, pady=8)
        self.delivery_note = tk.StringVar(
            value="待处理 QQ 投递可在启动服务后的连接检查中查看；不自动补发不确定消息。"
        )
        ttk.Label(parent, textvariable=self.delivery_note, wraplength=700).pack(
            anchor="w"
        )
