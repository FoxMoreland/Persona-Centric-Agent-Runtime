"""Tray ownership, wake signals and explicit shutdown of the desktop host."""

import threading

from persona_runtime.channels.desktop.workbench_instance import next_wakeup


class ShutdownUI:
    def close_window(self):
        if self.shutdown_started:
            return
        if not self.character_can_leave():
            return
        if self.managed_lifecycle:
            self.shutdown_started = True
            self.closed = True
            watchdog = getattr(self, "_process_exit_watchdog", None)
            if watchdog:
                watchdog()
            self.notice.set("正在退出，核对已受理的工作并释放所属组件。")
            for button, _ in self.buttons:
                if button.winfo_exists():
                    button.configure(state="disabled")
            for operation in self.hub.active.values():
                operation.cancel.set()
            for timer in self.tk.splitlist(self.tk.call("after", "info")):
                self.tk.call("after", "cancel", timer)
            self.shutdown_result = None

            def stop():
                try:
                    if getattr(self, "runtime", None):
                        self.runtime.stop()
                    report = self.controller.shutdown()
                    self.shutdown_result = (bool(report["processes_released"]), report)
                except Exception as exc:
                    self.shutdown_result = (
                        False,
                        {
                            "retry_after": 5,
                            "blocker": "component_ownership_or_release_unconfirmed",
                            "error_type": type(exc).__name__,
                        },
                    )

            threading.Thread(target=stop, name="console-shutdown", daemon=True).start()
            self._retry_shutdown = stop
            self.after(100, self.finish_console_shutdown)
            return
        self.destroy_console()

    def finish_console_shutdown(self):
        progress = getattr(self.controller, "shutdown_progress", None)
        if isinstance(progress, dict):
            phase = progress["phase"]
            labels = {
                "stop_admission": "停止接收新消息",
                "draining": "结算已知执行",
                "checkpoint": "核对已受理消息和回执",
                "logout": "关闭QQ连接",
                "releasing": "释放所属组件",
            }
            if phase != getattr(self, "_exit_phase_ui", None):
                self._exit_phase_ui = phase
                self.notice.set("正在退出：" + labels.get(phase, phase))
                if self.tray:
                    self.tray.set_tip("PCAR · 正在退出：" + labels.get(phase, phase))
        if self.shutdown_result is None:
            self.after(100, self.finish_console_shutdown)
            return
        success, result = self.shutdown_result
        if success:
            self.destroy_console()
        elif isinstance(result, dict) and result.get("retry_after"):
            self.shutdown_result = None
            self.notice.set(
                "组件归属或退出状态尚未确认，将自动复查。"
                if result.get("blocker")
                else "仍在等待所属组件退出，将自动核对。"
            )
            self.after(
                int(1000 * result["retry_after"]),
                lambda: threading.Thread(
                    target=self._retry_shutdown, name="console-shutdown", daemon=True
                ).start(),
            )
            self.after(100, self.finish_console_shutdown)
        else:
            self.shutdown_started = False
            self.closed = False
            self.after(100, self.tick)
            self.notice.set(
                "已自动核对并重试释放，仍有组件的归属或退出状态无法确认。"
                + (
                    str(result.get("report_file", ""))
                    if isinstance(result, dict)
                    else str(result)
                )
            )

    def destroy_console(self):
        self.closed = True
        if getattr(self, "tray", None):
            self.tray.close()
        self.hub.close()
        for timer in self.tk.splitlist(self.tk.call("after", "info")):
            self.tk.call("after", "cancel", timer)
        self.quit()
        self.destroy()
        closed = getattr(self, "_process_exit_after_close", None)
        if closed:
            closed()

    def hide_to_tray(self):
        if self.shutdown_started:
            return
        if not self.tray or not self.tray.active:
            self.notice.set("托盘不可用，窗口保持可见。")
            return
        if not self.character_can_leave():
            return
        self.tray_hidden = True
        self.withdraw()
        if self.controller.console_lease:
            self.controller.update_console(display_state="tray")

    def show_from_tray(self, *, activate=True):
        if self.closed:
            return
        self.tray_hidden = False
        self.deiconify()
        if activate:
            self.lift()
            self.focus_force()
        if self.controller.console_lease:
            self.controller.update_console(display_state="visible")

    def check_wakeup(self):
        if self.closed:
            return
        lease = self.controller.console_lease
        wake = (
            next_wakeup(self.paths, lease["token"], getattr(self, "wake_id", None))
            if lease
            else None
        )
        if wake:
            self.wake_id, action = wake
            if action == "exit":
                self.close_window()
            else:
                self.show_from_tray()
        self.after(1000, self.check_wakeup)
