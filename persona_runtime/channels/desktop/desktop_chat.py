"""Session selection, rendering, pending requests and local delivery acknowledgements."""

import tkinter as tk
from tkinter import messagebox, simpledialog, ttk

from persona_runtime.foundation.models import identifier

from .desktop_batches import BATCH_LABELS
from .desktop_labels import ERRORS, PHASES
from .desktop_widgets import cancelled_companion_generation, compact_usage


class ChatUI:
    def new_named_session(self):
        title = simpledialog.askstring(
            "新建会话",
            "会话名称（留空使用创建时间）",
            parent=self.chat_persona.winfo_toplevel(),
        )
        if title is not None:
            self.load_chat(fresh=True, title=title)

    def load_chat(self, fresh=False, session_id=None, title=None):
        if fresh or (session_id and session_id != self.session_id):
            self.view_epoch += 1
            self.pending_notice_view = None
        epoch = self.view_epoch

        def action(_):
            args = {"title": title} if title is not None else {}
            current = self.client.manage(
                "session.select",
                channel="desktop",
                fresh=fresh,
                session_id=session_id,
                **args,
            )
            return current, self.client.manage(
                "chat.history", session_id=current["session_id"]
            )

        def done(result):
            if epoch != self.view_epoch:
                return
            if self.persona_id != result[0]["persona_id"]:
                self.invalidate_sessions()
                self.invalidate_context()
                self.invalidate_search()
                self.clear_archive_reference()
            if self.session_id != result[0]["session_id"]:
                self.clear_archive_reference()
            self.session_id = result[0]["session_id"]
            self.persona_id = result[0]["persona_id"]
            self.chat_version = None
            self.turns = result[1]
            self.render_chat()
            self.notice.set("当前人格的窗口会话已读取。")

        self.run_task(
            "读取会话",
            {"chat"},
            action,
            done,
            error_current=lambda: not self.closed and epoch == self.view_epoch,
        )

    def choose_session(self):
        def done(rows):
            dialog, body, footer = self.dialog_shell("选择已有私聊会话", (780, 420))
            body.rowconfigure(0, weight=1)
            listing = tk.Listbox(body, width=1, height=1)
            listing.grid(row=0, column=0, sticky="nsew")
            for row in rows:
                listing.insert(
                    "end", row.get("title") or row["created_at"] + " · " + row["id"]
                )

            def select():
                if listing.curselection():
                    selected_id = rows[listing.curselection()[0]]["id"]
                    self.run_task(
                        "只读历史",
                        {"history-read"},
                        lambda _: self.client.manage(
                            "chat.history", session_id=selected_id
                        ),
                        lambda value: self.show_json("历史会话（只读）", value),
                    )
                    dialog.destroy()

            def rename():
                if not listing.curselection():
                    return
                index = listing.curselection()[0]
                row = rows[index]
                title = simpledialog.askstring(
                    "重命名会话",
                    "会话名称（留空使用创建时间）",
                    initialvalue=row.get("title") or "",
                    parent=dialog,
                )
                if title is None:
                    return

                def saved(result):
                    if not dialog.winfo_exists():
                        return
                    row["title"] = result["title"]
                    listing.delete(index)
                    listing.insert(
                        index, row["title"] or row["created_at"] + " · " + row["id"]
                    )
                    listing.selection_set(index)

                self.run_task(
                    "保存会话名称",
                    {"chat"},
                    lambda _: self.client.manage(
                        "desktop.browser.rename",
                        pid=row["persona_id"],
                        sid=row["id"],
                        value=title,
                    ),
                    saved,
                )

            ttk.Button(footer, text="重命名", command=rename).grid(
                row=0, column=0, padx=(0, 8)
            )
            ttk.Button(footer, text="关闭", command=dialog.destroy).grid(
                row=0, column=1, padx=(0, 8)
            )
            ttk.Button(footer, text="只读查看历史", command=select).grid(
                row=0, column=2
            )

        self.run_task(
            "读取会话列表",
            {"chat"},
            lambda _: self.client.manage("chat.sessions"),
            done,
        )

    def render_chat(self):
        capture = getattr(self, "en5_display", None)
        if capture:
            capture.marks.clear()
        at_bottom = self.transcript.yview()[1] >= 0.98
        self.transcript.configure(state="normal")
        self.transcript.delete("1.0", "end")
        for turn in self.turns:
            members = turn.get("input_members")
            if members:
                for member in members:
                    self.transcript.insert("end", "你：" + member["text"] + "\n")
            else:
                self.transcript.insert("end", "你：" + (turn["text"] or "") + "\n")
            spoken = turn.get("search_notice")
            notice_plan = next(
                (
                    p
                    for p in turn.get("desktop_publications", ())
                    if p["phase"] == "search_notice" and p.get("kind") == "speech"
                ),
                None,
            )
            pending = getattr(self, "pending_notice_view", None)
            if notice_plan:
                for part in notice_plan["visible"]:
                    self.transcript.insert("end", "人格：" + part["text"] + "\n\n")
            elif spoken:
                self.transcript.insert("end", "人格：" + spoken["text"] + "\n\n")
            elif (
                pending
                and (self.persona_id, self.session_id, turn["id"])
                == (pending["persona_id"], pending["session_id"], pending["turn_id"])
                and turn["status"] == "queued"
                and not turn.get("cancelled_at")
            ):
                self.transcript.insert(
                    "end", "人格：" + pending["text"] + "\n\n", "pending-notice"
                )
            scene_speech = turn.get("scene_speech")
            if scene_speech:
                self.scene_bubbles.insert(turn)
            if turn["status"] == "completed":
                displayed = turn.get("display_messages")
                if scene_speech:
                    pass
                elif turn.get("display_bubbles"):
                    for part in turn["display_bubbles"]:
                        self.transcript.insert("end", "人格：" + part + "\n\n")
                elif displayed:
                    for message in displayed:
                        self.transcript.insert(
                            "end", "人格：" + message["text"] + "\n\n"
                        )
                    findings = [
                        str(i)
                        for i, m in enumerate(displayed, 1)
                        if m.get("diagnostics", {}).get("quality_findings")
                    ]
                    if findings:
                        self.transcript.insert(
                            "end",
                            "表达检查：第"
                            + "、".join(findings)
                            + "条有长度或内部换行提示，正文已完整保留；请在详情中核对。\n\n",
                        )
                else:
                    body = turn.get("display_reply", turn["reply"]) or ""
                    if not capture or not capture.insert_main(turn, body):
                        self.transcript.insert("end", "人格：" + body + "\n\n")
                self.transcript.insert(
                    "end", "主回复用量：" + compact_usage(turn.get("usage")) + "\n"
                )
                retrieval_cost = (
                    (turn.get("context") or {})
                    .get("knowledge", {})
                    .get("retrieval", {})
                    .get("cost")
                )
                if retrieval_cost:
                    self.transcript.insert(
                        "end",
                        "本轮查找：已知 "
                        + str(retrieval_cost["tokens_known"])
                        + " tokens，已知工具估算 ¥"
                        + retrieval_cost["tool_estimated_cny_known"]
                        + (
                            "；模型用量未知 "
                            + str(retrieval_cost["usage_unknown"])
                            + " 笔，工具用量未知 "
                            + str(retrieval_cost["tool_usage_unknown"])
                            + " 笔"
                            if retrieval_cost["usage_unknown"]
                            or retrieval_cost["tool_usage_unknown"]
                            else ""
                        )
                        + "；实际总费用以账单为准。\n",
                    )
                self.transcript.insert("end", "\n")
            else:
                phase = turn.get("phase", turn["status"])
                label = PHASES.get(phase, phase)
                if turn.get("queue_position"):
                    label += " · 当前顺位 " + str(turn["queue_position"])
                self.transcript.insert(
                    "end",
                    "["
                    + label
                    + "] "
                    + ERRORS.get(turn["error_code"], turn["error_code"] or "")
                    + "\n",
                )
                if cancelled_companion_generation(turn):
                    self.transcript.insert(
                        "end",
                        "已取消；本地不再发布本次回复。已发生调用记录保留，用量以已收到回执为准。\n",
                    )
                elif turn.get("recovery"):
                    self.transcript.insert("end", turn["recovery"] + "\n")
                self.transcript.insert("end", "\n")
            timing = turn.get("timings", {})
            context = turn.get("context") or {}
            if context.get("coverage_gap_turns"):
                self.transcript.insert(
                    "end",
                    f"上下文提示：{context['coverage_gap_turns']}轮较早对话未被本次摘要或近期窗口覆盖。\n",
                )
            if context.get("summary_partial"):
                self.transcript.insert(
                    "end", "上下文提示：摘要因输入预算仅使用部分条目。\n"
                )
            measured = [
                (label, timing.get(key))
                for key, label in (
                    ("queue_seconds", "排队"),
                    ("provider_seconds", "模型"),
                    ("delivery_seconds", "投递"),
                )
            ]
            if any(value is not None for _, value in measured):
                self.transcript.insert(
                    "end",
                    "耗时："
                    + " / ".join(
                        f"{label} {value:.2f}s"
                        for label, value in measured
                        if value is not None
                    )
                    + "\n\n",
                )
        linked_batches = {t.get("input_batch_id") for t in self.turns}
        for batch in getattr(self, "chat_batches", []):
            if batch["id"] in linked_batches:
                continue
            if (
                batch["session_id"] != self.session_id
                or batch["persona_id"] != self.persona_id
            ):
                continue
            for member in batch["members"]:
                self.transcript.insert("end", "你：" + member["text"] + "\n")
            remaining = (
                f" · {batch['remaining_ms'] / 1000:.1f} 秒"
                if batch["state"] == "collecting"
                else ""
            )
            self.transcript.insert(
                "end",
                "["
                + BATCH_LABELS.get(batch["status"], batch["status"])
                + remaining
                + "]\n\n",
            )
        self.transcript.configure(state="disabled")
        if at_bottom:
            self.transcript.see("end")
        if capture:
            capture.schedule()

    def send_chat(self, *, request_id=None):
        text = self.chat_input.get("1.0", "end-1c")
        if not text.strip():
            return
        from persona_runtime.channels.desktop.tk_notice import CONTRACT

        payload = {
            "channel": "desktop",
            "text": text,
            "request_id": request_id if request_id is not None else identifier(),
            "desktop_presentation": CONTRACT,
        }
        persona_id = self.persona_id or next(
            (p["id"] for p in self.personas if p["selected"]), None
        )
        if not persona_id:
            self.notice.set("请先选中人格并恢复或新建会话。")
            return
        from persona_runtime.dialogue.replies.presentation import chat_target_matches

        if not chat_target_matches(
            persona_id, self.personas, self.chat_persona.current()
        ):
            self.notice.set(
                "人格选择与会话不同步，草稿已保留。请先点击恢复当前会话或重新选择人格。"
            )
            return
        selected_reference = getattr(self, "chat_reference", None)
        if selected_reference and selected_reference["persona_id"] != persona_id:
            self.notice.set("引用属于原人格，请清除或重新选择。")
            return
        if selected_reference:
            payload["reference"] = dict(selected_reference["target"])
        selected_public = getattr(self, "chat_public_task", None)
        if selected_public:
            if (selected_public["persona_id"], selected_public["session_id"]) != (
                persona_id,
                self.session_id,
            ):
                self.notice.set("公开问题属于原人物或会话，请重新设置或清除。")
                return
            payload["public_task"] = dict(selected_public["task"])
        payload["persona_id"] = persona_id
        if self.session_id:
            payload["session_id"] = self.session_id
        epoch = self.view_epoch

        def done(turn):
            if epoch != self.view_epoch:
                self.notice.set("消息已提交给原人格；切回该人格可查看结果。")
                return
            # A user may already be typing the next message while HTTP is in flight.
            if getattr(self, "chat_public_task", None) == selected_public:
                self.chat_public_task = None
            if (
                self.chat_input.get("1.0", "end-1c") == text
                and getattr(self, "chat_reference", None) == selected_reference
            ):
                self.chat_input.delete("1.0", "end")
                if selected_reference:
                    self.clear_archive_reference()
            self.session_id = turn["session_id"]
            self.selected_request = (
                turn.get("turn_id") if "receipt_id" in turn else turn["id"]
            )
            self.load_chat(session_id=self.session_id)
            if "receipt_id" in turn:
                self.refresh_batches()
            else:
                self.watch_turn(turn, epoch)

        shown = self.painted_notice()
        bubble = self.scene_bubbles.receipt()

        def send(_):
            self.confirm_scene_bubble(bubble)
            self.confirm_painted_notice(shown)
            return self.client.submit_input(payload)

        return self.run_task("提交消息", {"send"}, send, done)

    def painted_notice(self):
        pending = self.pending_notice_view
        if (
            pending
            and pending.get("painted")
            and pending["notice_id"] not in self.notice_confirmed
        ):
            return {
                k: pending[k]
                for k in ("persona_id", "session_id", "turn_id", "notice_id")
            }
        return None

    def confirm_painted_notice(self, shown):
        # Foreground actions settle a bubble already painted before changing its scope.
        if shown:
            self.client.manage("chat.notice.presented", **shown)

    def confirm_scene_bubble(self, bubble):
        if bubble:
            self.client.manage("expression.v2.ack", **bubble)

    def stop_current_reply(self):
        turn = next(
            (
                r
                for r in self.turns
                if r["status"] in ("running", "queued") and not r.get("cancelled_at")
            ),
            None,
        )
        if not turn:
            self.notice.set("当前没有等待中的回复。")
            return
        epoch = self.view_epoch
        shown = self.painted_notice()
        bubble = self.scene_bubbles.receipt()

        def stop(_):
            self.confirm_scene_bubble(bubble)
            self.confirm_painted_notice(shown)
            return self.client.cancel_request(turn)

        self.run_task(
            "停止当前回复",
            {"chat-cancel"},
            stop,
            lambda _: (
                self.load_chat(session_id=self.session_id)
                if self.view_epoch == epoch
                else None
            ),
        )

    def present_search_notice(self, pending, epoch, session_id):
        pid = self.persona_id

        def visible():
            return (
                not self.closed
                and self.current_page == "chat"
                and not self.tray_hidden
                and (self.view_epoch, self.persona_id, self.session_id)
                == (epoch, pid, session_id)
                and self.transcript.winfo_viewable()
                and self.state() not in ("withdrawn", "iconic")
                and not any(
                    op.resources & {"send", "chat", "persona", "chat-cancel"}
                    for op in self.hub.active.values()
                )
            )

        if not visible():
            return
        args = dict(pending, persona_id=pid, session_id=session_id)

        def paint(value):
            if value.get("published") or not visible():
                return
            turn = next((t for t in self.turns if t["id"] == pending["turn_id"]), None)
            if (
                not turn
                or turn["status"] != "queued"
                or turn.get("cancelled_at")
                or turn.get("search_notice")
            ):
                return
            self.pending_notice_view = args | {"text": value["text"]}
            self.render_chat()
            marks = self.transcript.tag_ranges("pending-notice")
            if not marks:
                return
            self.transcript.see(marks[0])
            self.transcript.update_idletasks()
            if not visible() or not self.transcript.bbox(marks[0]):
                return
            self.pending_notice_view["painted"] = True
            if self.en5_display:
                self.en5_display.notice(
                    turn, pending["notice_id"], value["text"], marks
                )
            self.run_task(
                "确认查前发言已呈现",
                {"notice-display"},
                lambda _: self.client.manage("chat.notice.presented", **args),
                lambda _: self.notice_confirmed.add(pending["notice_id"]),
                quiet=True,
            )

        if pending["notice_id"] not in self.notice_confirmed:
            self.run_task(
                "读取本次查前发言",
                {"notice-display"},
                lambda _: self.client.manage("chat.notice.preview", **args),
                paint,
                quiet=True,
            )

    def refresh_conversation(self):
        """Fast conversation refresh is independent of slow OS/service polling."""
        if self.closed:
            return
        session_id, epoch = self.session_id, self.view_epoch
        if session_id and self.current_page == "chat":
            version = self.chat_version

            def done(snapshot):
                if epoch == self.view_epoch and session_id == self.session_id:
                    self.chat_version = snapshot["version"]
                    if (
                        snapshot["turns"] is not None
                        and snapshot["turns"] != self.turns
                    ):
                        self.turns = snapshot["turns"]
                        self.render_chat()
                    pointers = snapshot.get("pending_notices", [])
                    if self.pending_notice_view and self.pending_notice_view[
                        "notice_id"
                    ] not in {r["notice_id"] for r in pointers}:
                        self.pending_notice_view = None
                        self.render_chat()
                    self.notice_confirmed.intersection_update(
                        r["notice_id"] for r in pointers
                    )
                    if pointers:
                        self.present_search_notice(pointers[0], epoch, session_id)
                    self.scene_bubbles.pump()
                    watched = next(
                        (
                            row
                            for row in self.turns
                            if row.get("id") == getattr(self, "chat_watched_id", None)
                        ),
                        None,
                    )
                    if watched and self.notice.get().startswith("消息已受理："):
                        phase = watched.get("phase", watched["status"])
                        self.notice.set("消息已受理：" + PHASES.get(phase, phase))

            self.run_task(
                "更新对话",
                {"conversation-refresh"},
                lambda _: self.client.manage(
                    "chat.snapshot", session_id=session_id, version=version
                ),
                done,
                quiet=True,
            )
        self.after(500, self.refresh_conversation)

    def recover_submissions(self):
        def done(rows):
            dialog, body, footer = self.dialog_shell("本机未确认消息", (800, 440))
            body.rowconfigure(0, weight=1)
            listing = tk.Listbox(body, width=1, height=1)
            listing.grid(row=0, column=0, sticky="nsew")
            for row in rows:
                turn = row["turn"]
                listing.insert(
                    "end",
                    (
                        "已受理：" + PHASES.get(turn.get("phase"), turn["status"])
                        if turn
                        else "未查到受理记录"
                    )
                    + " · "
                    + row["payload"]["text"][:70],
                )

            def select():
                return (
                    rows[listing.curselection()[0]] if listing.curselection() else None
                )

            def details():
                row = select()
                if row:
                    self.show_json("本机消息与受理结果", row)

            def resubmit():
                row = select()
                if row and row["turn"] is None:
                    self.run_task(
                        "按原标识重新提交",
                        {"send"},
                        lambda _: self.client.submit_input(row["payload"]),
                        lambda value: self.notice.set(
                            "原消息已受理，未创建新请求标识："
                            + value.get("receipt_id", value.get("id", ""))
                        ),
                    )
                    dialog.destroy()

            ttk.Button(footer, text="查看详情", command=details).grid(
                row=0, column=0, padx=5
            )
            ttk.Button(footer, text="提交选中未受理消息", command=resubmit).grid(
                row=0, column=1, padx=5
            )
            ttk.Button(footer, text="关闭", command=dialog.destroy).grid(
                row=0, column=2
            )
            self.notice.set(
                f"检查 {len(rows)} 条本机记录；已受理消息不会重复调用，未受理需显式提交。"
            )

        self.run_task(
            "找回未确认消息",
            {"submission-recovery"},
            lambda _: self.client.reconcile(),
            done,
        )

    def recover_qq_inbox(self):
        def done(rows):
            dialog, body, footer = self.dialog_shell(
                "QQ 未确认接收（不会自动重放）", (820, 450)
            )
            body.rowconfigure(0, weight=1)
            listing = tk.Listbox(body, width=1, height=1)
            listing.grid(row=0, column=0, sticky="nsew")
            for row in rows:
                listing.insert(
                    "end",
                    ("已找回受理" if row["turn"] else "未查到受理记录")
                    + " · "
                    + row["payload"]["text"][:70],
                )

            def selected():
                return (
                    rows[listing.curselection()[0]] if listing.curselection() else None
                )

            def details():
                row = selected()
                if row:
                    self.show_json("QQ 接收与受理状态", row)

            def submit():
                row = selected()
                if (
                    row
                    and row["turn"] is None
                    and messagebox.askyesno(
                        "重新提交原 QQ 消息",
                        "将按当前选中人格提交这条尚未受理的原消息；可能调用模型并计费。继续？",
                        parent=dialog,
                    )
                ):
                    request_id = row["payload"]["request_id"]
                    self.run_task(
                        "提交未受理 QQ 消息",
                        {"send"},
                        lambda _: self.client.manage(
                            "inbox.submit", request_id=request_id
                        ),
                        lambda _: self.notice.set(
                            "已按原消息标识提交；账号目标未改变。"
                        ),
                    )
                    dialog.destroy()

            ttk.Button(footer, text="查看详情", command=details).grid(
                row=0, column=0, padx=5
            )
            ttk.Button(footer, text="按当前人格提交未受理消息", command=submit).grid(
                row=0, column=1, padx=5
            )
            ttk.Button(footer, text="关闭", command=dialog.destroy).grid(
                row=0, column=2
            )

        self.run_task(
            "核对 QQ 未确认接收",
            {"inbox-read"},
            lambda _: self.client.manage("inbox.check"),
            done,
        )

    def request_queue(self):
        epoch = self.view_epoch
        pid = self.persona_id

        def done(rows):
            if epoch != self.view_epoch or pid != self.persona_id:
                return
            dialog, body, footer = self.dialog_shell("请求队列与详情", (820, 470))
            body.rowconfigure(0, weight=1)
            listing = tk.Listbox(body, width=1, height=1)
            listing.grid(row=0, column=0, sticky="nsew")

            def current():
                return (
                    dialog.winfo_exists()
                    and epoch == self.view_epoch
                    and pid == self.persona_id
                )

            def render(fresh):
                if not current():
                    return
                selected_id = (
                    rows[listing.curselection()[0]]["id"]
                    if listing.curselection()
                    else None
                )
                rows[:] = fresh
                listing.delete(0, "end")
                for index, row in enumerate(rows):
                    listing.insert(
                        "end",
                        PHASES.get(row.get("phase"), row["status"])
                        + " · "
                        + row["channel"]
                        + " · "
                        + row["id"][:8],
                    )
                    if row["id"] == selected_id:
                        listing.selection_set(index)
                if any(row["status"] in ("queued", "running") for row in rows):
                    dialog.after(750, refresh)

            def refresh():
                if current():
                    self.run_task(
                        "刷新请求队列",
                        {"request-list"},
                        lambda _: self.client.manage("chat.requests"),
                        render,
                        quiet=True,
                        error_current=current,
                    )

            render(list(rows))

            def selected():
                return (
                    rows[listing.curselection()[0]] if listing.curselection() else None
                )

            def details():
                row = selected()
                if row:
                    self.run_task(
                        "读取请求详情",
                        {"request-details"},
                        lambda _: self.client.call("GET", "/v1/requests/" + row["id"]),
                        lambda value: self.show_json("请求阶段、耗时与恢复建议", value),
                    )

            def cancel():
                row = selected()
                if epoch != self.view_epoch or pid != self.persona_id:
                    self.notice.set("人格已切换，请在当前人格重新打开请求队列。")
                    return
                if row:

                    def cancelled(value):
                        if epoch == self.view_epoch and pid == self.persona_id:
                            self.notice.set(
                                "已取消选中请求，原调用记录保留。"
                                if value.get("cancelled_at")
                                or value.get("error_code") == "cancelled_by_user"
                                else "请求状态已更新，请查看详情。"
                            )
                            self.chat_version = None
                        if dialog.winfo_exists():
                            dialog.destroy()

                    self.run_task(
                        "取消选中请求",
                        {"request-cancel"},
                        lambda _: self.client.cancel_request(row),
                        cancelled,
                        error_current=lambda: (
                            epoch == self.view_epoch and pid == self.persona_id
                        ),
                    )

            ttk.Button(footer, text="查看详情", command=details).grid(
                row=0, column=0, padx=5
            )
            ttk.Button(footer, text="取消选中请求", command=cancel).grid(
                row=0, column=1, padx=5
            )
            ttk.Button(footer, text="关闭", command=dialog.destroy).grid(
                row=0, column=2
            )

        self.run_task(
            "读取请求队列",
            {"request-list"},
            lambda _: self.client.manage("chat.requests"),
            done,
            error_current=lambda: epoch == self.view_epoch and pid == self.persona_id,
        )

    def watch_turn(self, turn, epoch):
        if self.closed or epoch != self.view_epoch:
            return
        # One session-level refresh loop covers all in-flight requests, without
        # repeatedly rewriting session selection or loading the whole transcript.
        self.chat_version = None
        self.chat_watched_id = turn["id"]
        self.notice.set("消息已受理：" + PHASES.get(turn.get("phase"), turn["status"]))

    def retry_chat(self):
        failed = next(
            (
                t
                for t in reversed(self.turns)
                if t["status"] in ("failed", "interrupted")
            ),
            None,
        )
        if failed:
            epoch = self.view_epoch
            self.notice.set(
                "正在按当前资料与模型重新提交；这与原请求内部自动重试不同。"
            )
            self.run_task(
                "按当前设定手动重试",
                {"send"},
                lambda _: self.client.call(
                    "POST", f"/v1/requests/{failed['id']}/retry", {}
                ),
                lambda value: self.watch_turn(value, epoch),
            )

    def pending_requests(self):
        def done(rows):
            dialog, body, footer = self.dialog_shell(
                "QQ 待处理请求", (860, 430), (560, 240)
            )
            body.rowconfigure(0, weight=1)
            listing = tk.Listbox(body, width=1, height=1)
            listing.grid(row=0, column=0, sticky="nsew")
            for row in rows:
                listing.insert(
                    "end",
                    row["turn_id"] + " · " + row["status"] + " · 投递 " + row["state"],
                )

            def selected():
                return (
                    rows[listing.curselection()[0]] if listing.curselection() else None
                )

            def details():
                row = selected()
                if row:
                    self.run_task(
                        "读取 QQ 请求",
                        {"delivery-read"},
                        lambda _: self.client.call(
                            "GET", "/v1/requests/" + row["turn_id"]
                        ),
                        lambda value: self.show_json("请求详情", value),
                    )

            def retry():
                row = selected()
                if row and row["status"] in ("failed", "interrupted"):
                    self.run_task(
                        "手动重试 QQ 请求",
                        {"send"},
                        lambda _: self.client.call(
                            "POST", f"/v1/requests/{row['turn_id']}/retry", {}
                        ),
                        lambda _: self.notice.set(
                            "已提交重试。插件会投递生成完成且尚未发送的回复；不确定投递不会自动补发。"
                        ),
                    )
                    dialog.destroy()

            ttk.Button(footer, text="查看详情", command=details).grid(
                row=0, column=1, padx=(0, 8)
            )
            ttk.Button(footer, text="重试失败生成（可能计费）", command=retry).grid(
                row=1, column=1, pady=(8, 0)
            )
            ttk.Button(footer, text="关闭", command=dialog.destroy).grid(
                row=0, column=2
            )

        self.run_task(
            "读取 QQ 待处理",
            {"delivery-read"},
            lambda _: self.client.manage("delivery.pending"),
            done,
        )
