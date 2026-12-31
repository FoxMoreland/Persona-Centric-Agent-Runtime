"""Verify navigable documentation, section anchors, packaged files and preserved exceptions."""

import ast
import hashlib
import json
import posixpath as pp
import re
import subprocess
import unicodedata
import urllib.parse as url
from collections import Counter
from pathlib import Path

P = Path(__file__).resolve().parents[1]
linkpat = re.compile(
    r'(?<!!)\[[^\]\n]*\]\(([^)\n]+)\)|!\[[^\]\n]*\]\(([^)\n]+)\)|<img [^>\n]*src="([^"]+)"'
)


def slug(t):
    t = re.sub(r"<[^>]*>", "", re.sub(r"\[([^]]+)\]\([^)]+\)", r"\1", t))
    return "".join(
        c.lower()
        for c in t.strip()
        if c.isalnum() or c in "-_ " or unicodedata.category(c).startswith("M")
    ).replace(" ", "-")


def audit(p=P):
    parts = {}
    anchors = {}
    all_md = []
    # Scan only worktree source documents, including newly authored ones before staging.
    for f in [
        *p.glob("*.md"),
        *(
            f
            for n in (
                "docs",
                "assets",
                "scripts",
                "integrations",
                "plugins",
                "tests",
                "experiments",
                "persona_runtime",
                "templates",
            )
            for f in (p / n).rglob("*.md")
        ),
    ]:
        n = f.relative_to(p).as_posix()
        if n.startswith((".git/", ".venv/")):
            continue
        all_md.append(n)
        data = f.read_text("utf-8-sig")
        data = re.sub(
            r"(?ms)^(\x60{3,}|~{3,})[^\n]*\n.*?^\1[ \t]*$",
            lambda m: "\n" * m[0].count("\n"),
            data,
        )
        parts[n] = data
        counts = Counter()
        ids = set(re.findall(r'<a\s+(?:id|name)="([^"]+)"', data))
        for h in re.findall(r"(?m)^#{1,6}\s+(.+)", data):
            name = slug(h)
            ids.add(name + ("-" + str(counts[name]) if counts[name] else ""))
            counts[name] += 1
        anchors[n] = ids
    errs = []
    count = 0
    acount = 0
    for n, data in parts.items():
        for m in linkpat.finditer(data):
            x = next(a for a in m.groups() if a).strip().strip("<>")
            if re.match(r"^(?:https?:|file:|[a-zA-Z]:|mailto:|//|data:|/)", x):
                continue
            loc, sep, frag = x.partition("#")
            path = pp.normpath(pp.join(pp.dirname(n), url.unquote(loc))) if loc else n
            count += 1
            problem = ""
            full = (p / path).resolve()
            if not full.is_relative_to(p) or not full.exists():
                problem = "missing"
            elif sep and frag and path in anchors:
                acount += 1
                if url.unquote(frag) not in anchors[path]:
                    problem = "anchor"
            if problem:
                errs.append(
                    dict(
                        source=n,
                        line=data[: m.start()].count("\n") + 1,
                        destination=path,
                        link=x,
                        problem=problem,
                    )
                )
    return dict(documents=len(parts), links=count, anchors=acount, problems=errs)


def ignored_topic_files(data):
    """A local-only archive can pass path checks but disappear on clone."""
    if not (P / ".git").exists():
        return []
    names = {r["path"] for t in data["topics"] for r in t["records"]}
    names.update(f for t in data["topics"] for f in t.get("current", []))
    names.update(
        "docs/archive/" + path.relative_to(P / "docs/archive").as_posix()
        for path in (P / "docs/archive").rglob("*.md")
    )
    check = subprocess.run(
        ["git", "check-ignore", "--stdin", "-z"],
        cwd=P,
        input=b"".join(n.encode("utf-8") + b"\0" for n in sorted(names)),
        capture_output=True,
        check=False,
    )
    if check.returncode not in (0, 1):
        raise SystemExit("Could not check Git ignore rules")
    return [p.decode("utf-8") for p in check.stdout.split(b"\0") if p]


def main():
    import sys

    sys.path.insert(0, str(P))
    from scripts import topic_index

    data = json.loads(topic_index.SOURCE.read_bytes())
    topic_index.validate(data)
    for dest, lines in topic_index.views(data):
        if dest.read_text(encoding="utf-8") != "\n".join(lines).rstrip() + "\n":
            raise SystemExit(
                "Regenerate indexes with python scripts/topic_index.py --write"
            )
    frozen = json.loads(
        (P / "docs/development/historical-link-sources.json").read_bytes()
    )
    for name, spec in frozen.items():
        raw = (P / name).read_bytes()
        if hashlib.sha256(raw).hexdigest() != spec["sha256"]:
            raise SystemExit("Review changed snapshot: " + name)
        if not (name.startswith("docs/archive/") or name.startswith("docs/licenses/")):
            raise SystemExit("Unexpected exception outside historical material")
    ignored = ignored_topic_files(data)
    report = audit()
    unexpected = []
    allowed = Counter(
        (name, item) for name, spec in frozen.items() for item in spec["links"]
    )
    for row in report["problems"]:
        key = row["source"], row["link"]
        if allowed[key]:
            allowed[key] -= 1
        else:
            unexpected.append(row)
    source = ast.parse(
        (P / "scripts/build_desktop_bundle.py").read_text(encoding="utf-8")
    )
    docs = next(
        ast.literal_eval(n.value)
        for n in source.body
        if isinstance(n, ast.Assign)
        and getattr(n.targets[0], "id", None) == "SCENE_DOCS"
    )
    missing = [n for n in docs if not (P / n).is_file()]
    print(
        json.dumps(
            dict(
                markdown=report["documents"],
                links=report["links"],
                anchors=report["anchors"],
                indexed_legacy=len(report["problems"]) - len(unexpected),
                ignored_topics=ignored,
                broken=unexpected,
                packaged_docs=len(docs),
                missing_from_bundle=missing,
            ),
            ensure_ascii=False,
            indent=2,
        )
    )
    return int(bool(unexpected or missing or ignored))


if __name__ == "__main__":
    raise SystemExit(main())
