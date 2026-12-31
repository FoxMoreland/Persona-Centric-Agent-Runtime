"""Scrollable controls and pure formatting helpers for the Tk workbench."""

import json
import tkinter as tk
from tkinter import ttk


def compact_usage(usage):
    """Only totals belong beside the dialogue; the original audit stays intact."""
    if not isinstance(usage, dict):
        return "未知"
    valid = lambda n: type(n) is int and n >= 0
    total = usage.get("total_tokens")
    if not valid(total):
        inputs, outputs = usage.get("prompt_tokens"), usage.get("completion_tokens")
        total = inputs + outputs if valid(inputs) and valid(outputs) else None
    text = "已知 " + str(total) + " token" if total is not None else "未知"
    retry = usage.get("generation_retry")
    attempts = retry.get("attempts", []) if isinstance(retry, dict) else []
    attempts = (
        [row for row in attempts if isinstance(row, dict)]
        if isinstance(attempts, list)
        else []
    )
    if total is not None and any(row.get("usage_known") is False for row in attempts):
        text += "（部分调用用量未知）"
    indices = [row["index"] for row in attempts if valid(row.get("index"))]
    retries = max(indices, default=0)
    if retries:
        text += " · 自动重试 " + str(retries) + " 次"
    return text


def cancelled_companion_generation(turn):
    if turn.get("error_code") != "cancelled_by_user" or not (
        type(turn.get("attempt_count")) is int and turn["attempt_count"] > 0
    ):
        return False
    snapshot = turn.get("context_policy_snapshot") or {}
    try:
        if isinstance(snapshot, str):
            snapshot = json.loads(snapshot)
        from persona_runtime.dialogue.companion.companion import checked

        checked(snapshot.get("companion"))
        return True
    except (ValueError, TypeError, AttributeError):
        return False


class ScrollNavigation(ttk.Frame):
    """A bounded viewport: adding pages never pushes navigation off screen."""

    def __init__(self, parent):
        super().__init__(parent)
        self.canvas = tk.Canvas(
            self,
            width=150,
            highlightthickness=0,
            background="#f4f6f8",
            yscrollincrement=24,
        )
        self.scrollbar = ttk.Scrollbar(
            self, orient="vertical", command=self.canvas.yview
        )
        self.scrollbar.pack(side="right", fill="y")
        self.canvas.configure(yscrollcommand=self.scrollbar.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        self.body = ttk.Frame(self.canvas, padding=12)
        item = self.canvas.create_window((0, 0), window=self.body, anchor="nw")

        def resized(_):
            self.canvas.configure(
                scrollregion=self.canvas.bbox("all"),
                width=max(150, self.body.winfo_reqwidth()),
            )

        self.body.bind("<Configure>", resized)
        self.canvas.bind(
            "<Configure>", lambda e: self.canvas.itemconfigure(item, width=e.width)
        )

    def contains(self, widget):
        return widget is not None and (
            widget == self or str(widget).startswith(str(self) + ".")
        )


class ScrollPage(ttk.Frame):
    def __init__(self, parent):
        super().__init__(parent)
        self.canvas = tk.Canvas(self, highlightthickness=0, background="#f4f6f8")
        bar = ttk.Scrollbar(self, command=self.canvas.yview)
        bar.pack(side="right", fill="y")
        self.canvas.configure(yscrollcommand=bar.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        self.body = ttk.Frame(self.canvas, padding=18)
        window = self.canvas.create_window((0, 0), window=self.body, anchor="nw")

        def resized(event):
            self.canvas.configure(scrollregion=self.canvas.bbox("all"))

            def wrap(frame, width):
                for child in frame.winfo_children():
                    if isinstance(child, ttk.Label) and int(
                        child.cget("wraplength") or 0
                    ):
                        target = max(180, width - 10)
                        if int(child.cget("wraplength")) != target:
                            child.configure(wraplength=target)
                    elif isinstance(child, ttk.Frame):
                        wrap(child, max(180, width - 20))

            wrap(self.body, event.width)

        self.body.bind("<Configure>", resized)
        self.canvas.bind(
            "<Configure>",
            lambda event: self.canvas.itemconfigure(window, width=event.width),
        )
