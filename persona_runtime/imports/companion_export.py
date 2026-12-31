"""An in-memory selection over a user-supplied official export, without extracting files."""

import io
import zipfile
from contextlib import contextmanager
from dataclasses import dataclass

from persona_runtime.imports import deepseek_export as ds
from persona_runtime.persistence.archive import fingerprint
from persona_runtime.learning.corpus_moect import MAX_RECORDS
from persona_runtime.channels.local.local_relay import require
from persona_runtime.dialogue.message_origin import source_time
from persona_runtime.foundation.models import RuntimeErrorBase

MAX_UPLOAD = 256 * 1024 * 1024
MAX_WINDOWS = 500
MAX_SELECTION = 128 * 1024 * 1024
MIN_TIME = "0001-01-01T00:00:00+08:00"


@contextmanager
def opened(data):
    require(type(data) is bytes and 0 < len(data) <= MAX_UPLOAD, "export_size")
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            ds._entries(z)
            yield z
    except (
        KeyError,
        ValueError,
        OSError,
        OverflowError,
        RecursionError,
        TypeError,
        zipfile.BadZipFile,
        NotImplementedError,
    ) as ex:
        raise RuntimeErrorBase("invalid_deepseek_export") from ex


def _saved_chain(z, ident):
    _, data = ds._read(z, f"chat_sessions/{ident}.json")
    nodes = ds._messages(data, ident)
    require(all(i < 2**63 for i in nodes), "invalid_deepseek_export")
    current = data.get("current_message_id")
    leaves = ds._valid_leaves(nodes)
    require(leaves, "invalid_deepseek_branch")
    if type(current) is not int or current not in nodes:
        current = leaves[0] if len(leaves) == 1 else None
    elif current not in leaves:
        ds._branch(nodes, current)
        leaves.insert(0, current)
    return nodes, leaves, current


def _preview(node):
    parts = ds._text_rows([node])
    return {
        "id": str(node["id"]),
        "date": ds._date(node.get("inserted_at")),
        "end": parts[0][2][:80] if parts else "",
    }


@dataclass(frozen=True)
class Entry:
    node: int
    parent: int | None
    depth: int
    role: str
    text: str
    raw_time: str | None
    effective: str
    tie: str
    digest: str


@dataclass(frozen=True)
class Window:
    ident: str
    title: str
    branch: int
    path: tuple
    items: tuple
    skipped: int
    omitted: int
    excluded: int


def transcribe(ident, title, lines, *, previous=None, order=0):
    """Build a checked local selection from verbatim lines. No official IDs or dates are inferred."""
    require(
        type(ident) is str and ds.SESSION_ID.fullmatch(ident)
        and type(title) is str and 0 < len(title.strip()) <= 240
        and isinstance(lines, (list, tuple)) and 0 < len(lines) <= MAX_RECORDS
        and type(order) is int and 0 <= order < MAX_WINDOWS,
        "invalid_transcription",
    )
    path = []
    effective = MIN_TIME
    if previous is not None:
        require(
            previous.ident == ident and previous.items
            and previous.items[-1].depth == len(previous.path)
            and previous.items[-1].node == previous.branch,
            "invalid_transcription_anchor",
        )
        path.extend(previous.path)
        effective = previous.items[-1].effective
    require(len(path) + len(lines) <= MAX_RECORDS, "selection_too_large")
    tie = f"local.{order:04}.{ident}" if effective == MIN_TIME else ident
    items, size = [], 0
    for role, text in lines:
        require(role in ("user", "persona") and type(text) is str and text.strip()
                and "\x00" not in text, "invalid_transcription")
        size += len(text.encode("utf-8"))
        require(size <= MAX_SELECTION, "selection_too_large")
        depth = len(path) + 1
        parent = path[-1] if path else None
        # Export v3 accepts nonnegative identifiers only. Negative values stay local.
        path.append(-depth)
        items.append(Entry(
            -depth, parent, depth, role, text, None, effective, f"{tie}.{depth:010}",
            fingerprint([role, text, parent, None]),
        ))
    return Window(ident, title, path[-1], tuple(path), tuple(items), 0, 0, 0)


def _index(value, low, high):
    require(type(value) is int and low <= value <= high, "invalid_export_range")
    return value


def select(z, index, choice):
    ident = choice["id"]
    nodes, leaves, current = _saved_chain(z, ident)
    leaf = choice.get("branch")
    if leaf is not None:
        require(
            isinstance(leaf, str) and len(leaf) <= 19 and leaf.isascii() and leaf.isdecimal(),
            "invalid_deepseek_branch",
        )
        leaf = int(leaf)
    else:
        leaf = current
    require(leaf in leaves, "select_export_branch")
    chain = ds._branch(nodes, leaf)
    start = _index(choice.get("start", 1), 1, len(chain))
    end = _index(choice.get("end", len(chain)), start, len(chain))
    exclude = choice.get("exclude", [])
    require(isinstance(exclude, list), "invalid_export_range")
    omitted = {_index(num, start, end) for num in exclude}
    rows = []
    times = [source_time(ds._date(node.get("inserted_at"))) for node in chain]
    # The official export sometimes timestamps the reply a few milliseconds before its parent.
    # The raw clock stays on the original. Only the display key respects the parent chain.
    effective = next((t for t in times if t), MIN_TIME)
    skipped = fragments = 0
    for depth, (node, clock) in enumerate(zip(chain, times, strict=True), 1):
        effective = max(effective, clock or effective)
        if depth < start or depth > end or depth in omitted:
            continue
        body = ds._text_rows([node])
        if not body:
            skipped += 1
            continue
        role = "user" if node["role"] == "USER" else "persona"
        text = body[0][2]
        require("\x00" not in text, "invalid_deepseek_export")
        fragments += sum(1 for f in node["fragments"] if f.get("type") != ds.ROLES[node["role"]][1])
        raw = node.get("inserted_at")
        raw = raw if isinstance(raw, str) and len(raw) < 128 else None
        rows.append(
            Entry(
                node["id"],
                node["parent_id"],
                depth,
                role,
                text,
                raw,
                effective,
                f"{ident}.{depth:010}",
                fingerprint([role, text, node["parent_id"], clock]),
            )
        )
    return Window(
        ident,
        index[ident]["title"],
        leaf,
        tuple(n["id"] for n in chain),
        tuple(rows),
        skipped,
        fragments,
        len(chain) - (end - start + 1) + len(omitted),
    )


class Export:
    def __init__(self, data):
        with opened(data) as z:
            self.index = ds._index(z)
        self.raw = data

    def listing(self):
        return sorted(self.index.values(), key=lambda w: w["updated"] or "", reverse=True)

    def branches(self, ident):
        require(isinstance(ident, str) and ident in self.index, "window_not_found")
        with opened(self.raw) as z:
            nodes, leaves, current = _saved_chain(z, ident)
            return {
                "current": str(current) if current is not None else None,
                "branches": [_preview(nodes[i]) for i in leaves],
            }

    def selection(self, choices):
        require(type(choices) is list and 0 < len(choices) <= MAX_WINDOWS, "select_export_windows")
        seen = set()
        total = rows = 0
        windows = []
        with opened(self.raw) as z:
            for item in choices:
                require(
                    type(item) is dict
                    and type(item.get("id")) is str
                    and item["id"] in self.index
                    and item["id"] not in seen,
                    "window_not_found",
                )
                ident = item["id"]
                seen.add(ident)
                total += z.getinfo(f"chat_sessions/{ident}.json").file_size
                require(total <= MAX_SELECTION, "selection_too_large")
                win = select(z, self.index, item)
                rows += len(win.items)
                require(rows <= MAX_RECORDS, "selection_too_large")
                windows.append(win)
        require(rows > 0, "no_importable_messages")
        return tuple(windows)
