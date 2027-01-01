"""Check PCAR's package boundaries. --imports adds cold imports using the current interpreter."""

import argparse
import ast
import importlib.util
import json
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / "persona_runtime"
MAP = ROOT / "docs/development/module-map.json"
MODULES = (
    "persona_runtime",
    "scripts",
    "tests",
    "experiments",
    "plugins",
    "integrations",
)


def module_file(name):
    path = ROOT.joinpath(*name.split("."))
    return (
        path.with_suffix(".py")
        if path.with_suffix(".py").is_file()
        else path / "__init__.py"
    )


def scan_imports(path, aliases):
    code = path.read_text(encoding="utf-8-sig")
    if "persona_runtime" not in code and not path.is_relative_to(RUNTIME):
        return
    tree = ast.parse(code, filename=str(path))
    package = ".".join(path.relative_to(ROOT).parent.parts)
    for node in ast.walk(tree):
        names = []
        if isinstance(node, ast.Import):
            names = [x.name for x in node.names]
        elif isinstance(node, ast.ImportFrom):
            name = node.module or ""
            if node.level:
                if not path.is_relative_to(RUNTIME):
                    continue
                name = importlib.util.resolve_name("." * node.level + name, package)
            names = [name]
            if name == "persona_runtime":
                names.extend(
                    name + "." + x.name for x in node.names if x.name != "__version__"
                )
        elif (
            isinstance(node, ast.Call)
            and node.args
            and isinstance(node.args[0], ast.Constant)
        ):
            if (
                isinstance(node.func, ast.Name)
                and node.func.id in {"__import__", "import_module"}
            ) or (
                isinstance(node.func, ast.Attribute)
                and node.func.attr == "import_module"
            ):
                value = node.args[0].value
                if isinstance(value, str):
                    names = [value]
        for name in names:
            if not name.startswith("persona_runtime."):
                continue
            if name in aliases or not module_file(name).is_file():
                yield f"{path.relative_to(ROOT)}:{node.lineno} unresolved or legacy module {name}"
    for m in re.finditer(r"""['"]persona_runtime\.([A-Za-z_]\w*)\.""", code):
        if "persona_runtime." + m[1] in aliases:
            yield f"{path.relative_to(ROOT)}:{code[: m.start()].count(chr(10)) + 1} legacy patch or dynamic target"


def layout(application_only=False):
    records = json.loads(MAP.read_bytes())
    failures = []
    destinations = set()
    entry = set()
    aliases = set()
    for key, item in records.items():
        destination = item["module"]
        mode = item["compatibility"]
        if mode not in {"entry", "bridge", "transition", "cli", "moved"}:
            failures.append(f"{key}: unknown migration policy")
        if not module_file(destination).is_file() or destination in destinations:
            failures.append(f"{key}: invalid or duplicate destination {destination}")
        destinations.add(destination)
        if mode == "entry":
            entry.add(key)
        elif mode != "moved":
            aliases.add("persona_runtime." + key)
    actual = {p.stem for p in RUNTIME.glob("*.py")}
    if entry != actual:
        failures.append(
            f"Review flat modules against the entry list: {sorted(entry ^ actual)}"
        )
    wrappers = {"persona_runtime." + p.stem for p in (RUNTIME / "_compat").glob("*.py")}
    if wrappers != aliases:
        failures.append(f"Compatibility list differs: {sorted(wrappers ^ aliases)}")
    manifest = json.loads((ROOT / "source-delivery.json").read_bytes())
    for path in manifest["excluded_modules"]:
        if not (ROOT / path).is_file():
            failures.append(f"Stale packaging exclusion: {path}")
    for name in (
        "workbench_web/conversation.html",
        "workbench_web/model_manager.html",
        "workbench_web/model_manager.js",
        "workbench_web/world_panel.js",
        "character_retrieval_config.json",
        "community_card.json",
        "search_v2_function_tools.json",
        "disposition_core/rules.json",
    ):
        if not (RUNTIME / name).is_file():
            failures.append(f"Missing package data: {name}")
    for folder in MODULES:
        if application_only and folder == "tests":
            continue
        for path in (ROOT / folder).rglob("*.py"):
            if "_compat" not in path.parts:
                failures.extend(scan_imports(path, aliases))
    print(
        json.dumps(
            {
                "scanned": [
                    f for f in MODULES if not (application_only and f == "tests")
                ],
                "registered": len(records),
                "paths": dict(Counter(v["compatibility"] for v in records.values())),
                "runtime_root_files": len(actual),
                "problems": failures,
            },
            indent=2,
            ensure_ascii=False,
        )
    )
    return failures


def cold(order):
    from importlib import import_module

    sys.path.insert(0, str(ROOT))
    import_module(order)
    aliases = 0
    for name, row in json.loads(MAP.read_bytes()).items():
        if name in ("__main__", "__init__"):
            continue
        canonical = import_module(row["module"])
        if not Path(canonical.__file__).resolve().is_relative_to(RUNTIME):
            raise RuntimeError(f"{name} resolved outside this checkout")
        if row["compatibility"] in ("bridge", "transition", "cli"):
            if import_module("persona_runtime." + name) is not canonical:
                raise RuntimeError(f"Different module state at {name}")
            aliases += 1
    print("cold start", order, "shared modules", aliases)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--imports",
        action="store_true",
        help="Requires the Windows developer dependencies",
    )
    parser.add_argument("--cold", help=argparse.SUPPRESS)
    parser.add_argument(
        "--application-only",
        action="store_true",
        help="Omit the test tree from the import audit. The default includes historical tests.",
    )
    args = parser.parse_args()
    start_orders = (
        "persona_runtime.community_launch",
        "persona_runtime.providers.client",
        "persona_runtime.chat",
    )
    if args.cold:
        if args.cold not in start_orders:
            parser.error("Unknown cold start entry")
        cold(args.cold)
        return 0
    if layout(args.application_only):
        return 1
    if args.imports:
        for entry in start_orders:
            subprocess.run(
                [sys.executable, "-I", "-B", "-X", "utf8", __file__, "--cold", entry],
                cwd=ROOT,
                check=True,
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
