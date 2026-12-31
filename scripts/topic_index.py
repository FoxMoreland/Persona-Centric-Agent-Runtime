"""Look up historical topics and regenerate the two published views. No runtime imports."""

import argparse
import json
import posixpath
import re
from collections import defaultdict
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "docs/development/topics.json"
ARCHIVE = ROOT / "docs/archive"


def link(name, path, folder):
    target = posixpath.relpath(path, folder.relative_to(ROOT).as_posix())
    target = target.replace(" ", "%20").replace("(", "%28").replace(")", "%29")
    return f"[{name}]({target})"


def validate(data):
    ids, old, seen = set(), set(), set()
    for topic in data["topics"]:
        key = topic["id"]
        if not re.fullmatch(r"[A-Z]+-[0-9]{3,}", key) or key in ids:
            raise ValueError(f"Invalid or duplicate topic {key}")
        if key.split("-")[0] not in data["domains"] or not topic["name"].strip():
            raise ValueError(key)
        ids.add(key)
        for row in topic["records"]:
            if not row["type"] or (key, row["old"]) in old:
                raise ValueError(row["old"])
            old.add((key, row["old"]))
            seen.add(row["path"])
        for path in topic.get("current", []) + [r["path"] for r in topic["records"]]:
            full = (ROOT / path).resolve()
            if not full.is_relative_to(ROOT) or not full.is_file():
                raise ValueError(f"Missing {key} target {path}")
    for path in ARCHIVE.rglob("*.md"):
        p = path.relative_to(ROOT).as_posix()
        if p not in seen and path.name not in {"README.md", "aliases.md"}:
            raise ValueError(f"Unregistered archive record {p}")


def matches(topic, query):
    values = [topic["id"], topic["name"]]
    for r in topic["records"]:
        values.extend(r.get(k, "") for k in ("alias", "group", "old", "path"))
    return any(query.casefold() in v.casefold() for v in values)


def views(data):
    by_domain, aliases = defaultdict(list), defaultdict(set)
    for topic in data["topics"]:
        key = topic["id"]
        by_domain[key.split("-")[0]].append(topic)
        for row in topic["records"]:
            for alias in (row.get("alias"), row.get("group")):
                if alias:
                    aliases[alias].add(key)
    index = [
        "# 历史专题与实验记录",
        "",
        "[现行开发手册](../development/README.md) · [按旧编号反查](aliases.md) · [使用指南](../user/getting-started.md)",
        "",
        "先按功能找到专题，再看原始方案、修订与验证记录。旧材料里的命令、权限和完成状态只适用于当时的版本。"
        "主线定位指向当前代码或说明，对应代码的存在不代表其在正式版默认启用。查找旧文件名可在仓库根目录运行 `python scripts/topic_index.py 关键词`。",
        "",
        "| 领域 | 专题数 | 历史资料 |",
        "| --- | ---: | ---: |",
    ]
    by_id = {}
    for domain, topics in sorted(by_domain.items()):
        label = data["domains"][domain]
        directory = "database" if domain == "DATA" else domain.lower()
        folder = ARCHIVE / directory
        count = sum(len(topic["records"]) for topic in topics)
        index.append(
            f"| [{domain} · {label}]({directory}/README.md) | {len(topics)} | {count} |"
        )
        lines = [
            f"# {label}",
            "",
            "[全部领域](../README.md) · [旧编号对照](../aliases.md) · [开发手册](../../development/README.md)",
            "",
        ]
        lines += [f"- [{t['id']} · {t['name']}](#{t['id'].lower()})" for t in topics]
        for t in topics:
            key = t["id"]
            by_id[key] = (
                f"[{key} · {t['name']}]({directory}/README.md#{key.lower()})"
            )
            lines += ["", f"## {key}", "", "**" + t["name"] + "**", ""]
            for f in t.get("current", []):
                lines.append("主线定位 · " + link(f, f, folder))
                lines.append("")
            if not t["records"]:
                continue
            lines += [
                "| 文档 | 记录类型 | 旧号 | 文中日期 |",
                "| --- | --- | --- | --- |",
            ]
            for r in sorted(
                t["records"], key=lambda item: (item.get("date", "9999"), item["path"])
            ):
                label = PurePosixPath(r["path"]).stem
                if label in ("README", "pcar_project_plan_zh"):
                    label = PurePosixPath(r["path"]).parent.name + " / " + label
                lines.append(
                    "| {} | {} | {} | {} |".format(
                        link(label, r["path"], folder),
                        r["type"],
                        r.get("alias", "—"),
                        r.get("date", "—"),
                    )
                )
        yield folder / "README.md", lines
    index += [
        "",
        "## 如何理解历史证据",
        "",
        "[公开修订说明](../development/history-policy.md)记录旧版本来源、隐私修订和证据适用范围。"
        "清单校验通过只说明文件与指定版本相符。产品是否支持某项能力，请先查[项目状态](../STATUS.md)。",
    ]
    yield ARCHIVE / "README.md", index
    lines = [
        "# 旧编号对照",
        "",
        "[按领域浏览](README.md) · [专题登记表](../development/topics.json)",
        "",
        "同一个旧编号可以对应几个专题。原路径和各轮结论分别保留。",
        "",
        "| 旧号 | 现行专题 |",
        "| --- | --- |",
    ]
    for old, keys in sorted(aliases.items()):
        lines.append(f"| {old} | " + " · ".join(by_id[k] for k in sorted(keys)) + " |")
    yield ARCHIVE / "aliases.md", lines


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("query", nargs="?")
    p.add_argument("--write", action="store_true")
    args = p.parse_args()
    data = json.loads(SOURCE.read_bytes())
    validate(data)
    if args.query:
        found = [t for t in data["topics"] if matches(t, args.query)]
        for topic in found:
            print(topic["id"], topic["name"])
            for f in topic.get("current", []):
                print(" ", f)
            for row in topic["records"]:
                print(" ", row["type"], row["old"], "->", row["path"])
        return 0 if found else 1
    for path, lines in views(data):
        text = "\n".join(lines).rstrip() + "\n"
        if args.write:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8", newline="\n")
        elif not path.is_file() or path.read_text(encoding="utf-8") != text:
            raise SystemExit(f"Stale topic view: {path.relative_to(ROOT)}")
    print(
        len(data["topics"]),
        "topics,",
        sum(len(i["records"]) for i in data["topics"]),
        "historical records",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
