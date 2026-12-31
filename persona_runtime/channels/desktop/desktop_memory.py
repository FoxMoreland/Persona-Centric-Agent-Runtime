"""Workbench actions for memory lookup, source review and corrections."""

from tkinter import messagebox, ttk


class MemoryUI:
    def search_memory(self):
        query = self.memory_query.get()

        def done(rows):
            self.memory_rows = rows
            self.memories.delete(*self.memories.get_children())
            for row in rows:
                self.memories.insert(
                    "", "end", iid=row["id"], values=(row["category"], row["text"])
                )

        self.run_task(
            "检索记忆",
            {"memory"},
            lambda _: self.client.manage("memory.search", query=query),
            done,
        )

    def memory_id(self):
        selected = self.memories.selection()
        return selected[0] if selected else None

    def show_memory(self):
        memory_id = self.memory_id()
        if memory_id:
            self.run_task(
                "读取记忆历史",
                {"memory"},
                lambda _: self.client.manage("memory.show", memory_id=memory_id),
                lambda value: self.show_json("记忆来源与历史", value),
            )

    def source_dialog(self, callback):
        def done(sessions):
            dialog, body, footer = self.dialog_shell(
                "选择来源事件", (780, 470), (480, 260)
            )
            body.rowconfigure(1, weight=1)
            choices = ttk.Combobox(
                body, state="readonly", width=1, values=[s["id"] for s in sessions]
            )
            choices.grid(row=0, column=0, sticky="ew", pady=(0, 8))
            tree_frame = ttk.Frame(body)
            tree_frame.grid(row=1, column=0, sticky="nsew")
            tree_frame.columnconfigure(0, weight=1)
            tree_frame.rowconfigure(0, weight=1)
            tree = ttk.Treeview(
                tree_frame, columns=("role", "text"), show="headings", height=1
            )
            tree.heading("role", text="发言者")
            tree.heading("text", text="原始文本")
            tree.column("role", width=80, stretch=False)
            tree.column("text", width=250, minwidth=80)
            tree.grid(row=0, column=0, sticky="nsew")
            scroll = ttk.Scrollbar(tree_frame, command=tree.yview)
            scroll.grid(row=0, column=1, sticky="ns")
            tree.configure(yscrollcommand=scroll.set)

            def loaded(value):
                if not dialog.winfo_exists():
                    return
                tree.delete(*tree.get_children())
                for row in value["events"]:
                    tree.insert(
                        "", "end", iid=row["id"], values=(row["role"], row["text"])
                    )

            def load(_=None):
                if not dialog.winfo_exists():
                    return
                session_id = choices.get()
                if session_id:
                    self.run_task(
                        "读取来源",
                        {"sources"},
                        lambda _: self.client.manage(
                            "session.show", session_id=session_id
                        ),
                        loaded,
                    )

            choices.bind("<<ComboboxSelected>>", load)

            def selected():
                if tree.selection():
                    callback(tree.selection()[0])
                    dialog.destroy()

            ttk.Button(footer, text="选择事件", command=selected).grid(
                row=0, column=1, padx=(0, 8)
            )
            ttk.Button(footer, text="关闭", command=dialog.destroy).grid(
                row=0, column=2
            )

            def note():
                session_id = choices.get()
                if session_id:
                    self.text_dialog(
                        "人工笔记（外部知识请注明出处与获知时间）",
                        "",
                        lambda text: self.client.manage(
                            "event.append",
                            session_id=session_id,
                            role="note",
                            text=text,
                        ),
                        resources=("sources",),
                        on_saved=loaded_note,
                    )

            def loaded_note(_):
                load()

            ttk.Button(footer, text="在此会话添加人工笔记", command=note).grid(
                row=1, column=0, columnspan=3, sticky="w", pady=(8, 0)
            )
            if sessions:
                choices.current(0)
                load()

        self.run_task(
            "选择来源", {"sources"}, lambda _: self.client.manage("session.list"), done
        )

    def add_memory(self):
        from persona_runtime.foundation.models import CATEGORIES

        def source_selected(event_id):
            self.text_dialog(
                "显式录入记忆",
                "",
                lambda text, category: self.client.manage(
                    "memory.add", category=category, text=text, source_event_id=event_id
                ),
                resources=("memory",),
                on_saved=lambda _: self.search_memory(),
                save_label="保存记忆",
                categories=CATEGORIES,
            )

        self.source_dialog(source_selected)

    def revise_memory(self):
        memory_id = self.memory_id()
        row = next((m for m in self.memory_rows if m["id"] == memory_id), None)
        if row:
            self.source_dialog(
                lambda event_id: self.text_dialog(
                    "修订记忆（产生新版本）",
                    row["text"],
                    lambda text: self.client.manage(
                        "memory.revise",
                        memory_id=memory_id,
                        text=text,
                        source_event_id=event_id,
                    ),
                    resources=("memory",),
                    on_saved=lambda _: self.search_memory(),
                )
            )

    def retract_memory(self):
        memory_id = self.memory_id()
        if memory_id and messagebox.askyesno(
            "撤回记忆", "停止召回这条记忆？原记录仍会保留。"
        ):
            self.api_action("memory.retract", memory_id=memory_id)
