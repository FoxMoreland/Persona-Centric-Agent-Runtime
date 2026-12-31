"""Modal editing, validation and presentation helpers."""

import json
import tkinter as tk
from tkinter import messagebox, scrolledtext, ttk

from .desktop_labels import ERRORS


class DialogUI:
    def dialog_shell(self, title, size=(620, 330), minimum=(420, 240)):
        """Reserve a non-shrinking action row; only the content row expands."""
        dialog = tk.Toplevel(self)
        dialog.title(title)
        dialog.transient(self)
        width = min(size[0], max(minimum[0], self.winfo_screenwidth() - 80))
        height = min(size[1], max(minimum[1], self.winfo_screenheight() - 140))
        self.update_idletasks()
        left = max(
            12,
            min(
                self.winfo_rootx() + (self.winfo_width() - width) // 2,
                self.winfo_screenwidth() - width - 12,
            ),
        )
        top = max(
            12,
            min(
                self.winfo_rooty() + (self.winfo_height() - height) // 2,
                self.winfo_screenheight() - height - 48,
            ),
        )
        dialog.geometry(f"{width}x{height}+{left}+{top}")
        dialog.minsize(minimum[0], minimum[1])
        dialog.columnconfigure(0, weight=1)
        dialog.rowconfigure(0, weight=1)
        body = ttk.Frame(dialog, padding=(12, 12, 12, 0))
        body.grid(row=0, column=0, sticky="nsew")
        body.columnconfigure(0, weight=1)
        footer = ttk.Frame(dialog, padding=12)
        footer.grid(row=1, column=0, sticky="ew")
        footer.columnconfigure(0, weight=1)
        return dialog, body, footer

    def show_json(self, title, value):
        dialog, body, footer = self.dialog_shell(title, (760, 540))
        body.rowconfigure(0, weight=1)
        box = scrolledtext.ScrolledText(body, wrap="word", width=1, height=1)
        box.grid(row=0, column=0, sticky="nsew")
        box.insert("1.0", json.dumps(value, ensure_ascii=False, indent=2))
        box.configure(state="disabled")
        ttk.Button(footer, text="关闭", command=dialog.destroy).grid(row=0, column=1)

    def show_persona(self):
        row = self.selected_persona()
        if row:
            self.run_task(
                "读取设定",
                {"persona-read"},
                lambda _: self.client.manage("persona.show", persona_id=row["id"]),
                lambda value: self.show_json("人格设定", value),
            )

    def text_dialog(
        self,
        title,
        initial,
        action,
        *,
        resources=("management",),
        on_saved=None,
        save_label="保存",
        categories=None,
    ):
        """Keep edits until a confirmed backend success, including after a failed save."""
        dialog, body, footer = self.dialog_shell(title)
        category = None
        text_row = 0
        if categories:
            category = ttk.Combobox(body, values=categories, state="readonly", width=1)
            category.current(0)
            category.grid(row=0, column=0, sticky="ew", pady=(0, 8))
            text_row = 1
        body.rowconfigure(text_row, weight=1)
        box = scrolledtext.ScrolledText(body, wrap="word", width=1, height=1)
        box.grid(row=text_row, column=0, sticky="nsew")
        box.insert("1.0", initial)
        status = tk.StringVar(value="点击保存才会写入；Ctrl+Enter 也可保存。")
        status_label = ttk.Label(footer, textvariable=status, wraplength=380)
        status_label.grid(row=0, column=0, columnspan=3, sticky="ew", pady=(0, 8))
        footer.bind(
            "<Configure>",
            lambda event: status_label.configure(wraplength=max(180, event.width - 24)),
        )
        saving = False

        def close():
            if saving:
                status.set("正在保存，请等待结果后再关闭。")
                return
            if box.get("1.0", "end-1c") != initial and not messagebox.askyesno(
                "放弃未保存内容", "内容尚未保存。确定放弃并关闭？", parent=dialog
            ):
                return
            dialog.destroy()

        def set_busy(busy):
            nonlocal saving
            saving = busy
            box.configure(state="disabled" if busy else "normal")
            save_button.configure(state="disabled" if busy else "normal")
            cancel_button.configure(state="disabled" if busy else "normal")
            if category:
                category.configure(state="disabled" if busy else "readonly")

        def failed(error):
            if dialog.winfo_exists():
                set_busy(False)
                status.set(
                    "保存失败，内容已保留：" + ERRORS.get(str(error), str(error))
                )

        def completed(result):
            if dialog.winfo_exists():
                dialog.destroy()
            self.notice.set(title + "：已保存。")
            if on_saved:
                on_saved(result)

        def save(_=None):
            if saving:
                return "break"
            value = box.get("1.0", "end-1c")
            if not value.strip():
                status.set("内容不能为空，请填写后保存。")
                return "break"
            selected_category = category.get() if category else None
            set_busy(True)
            status.set("正在保存…")
            operation = self.run_task(
                "保存" + title,
                set(resources),
                lambda _: (
                    action(value, selected_category) if category else action(value)
                ),
                completed,
                failure=failed,
            )
            if operation is None:
                set_busy(False)
                status.set("相关操作仍在进行，内容已保留，请稍后再保存。")
            return "break"

        cancel_button = ttk.Button(footer, text="取消", command=close)
        cancel_button.grid(row=1, column=1, padx=(0, 8))
        save_button = ttk.Button(
            footer, text=save_label, command=save, style="Primary.TButton"
        )
        save_button.grid(row=1, column=2)
        dialog.protocol("WM_DELETE_WINDOW", close)
        dialog.bind("<Control-Return>", save)
        box.focus_set()
        return dialog
