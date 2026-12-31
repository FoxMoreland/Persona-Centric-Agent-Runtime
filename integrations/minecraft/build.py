"""Build the client add-on using a locally installed, already launched NeoForge profile."""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import tomllib
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

HERE = Path(__file__).resolve().parent
SRC = HERE / "src/main"
LICENSE = HERE.parents[1] / "LICENSE"
METADATA = tomllib.loads((SRC / "resources/META-INF/neoforge.mods.toml").read_text("utf8"))
MOD = METADATA["mods"][0]


def digest(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def libraries(version, game):
    lib = game / "libraries"
    neo = lib / "net/neoforged/neoforge/21.1.268"
    maids = list((version / "mods").glob("*touhoulittlemaid-1.5.4-neoforge-mc1.21.1.jar"))
    if len(maids) != 1:
        raise SystemExit("Expected Touhou Little Maid 1.5.4 in the selected profile's mods directory.")
    files = [
        neo / "neoforge-21.1.268-client.jar",
        neo / "neoforge-21.1.268-universal.jar",
        lib / "net/minecraft/client/1.21.1-20240808.144430/client-1.21.1-20240808.144430-srg.jar",
        maids[0],
    ]
    meta = json.loads((version / (version.name + ".json")).read_bytes())
    for row in meta["libraries"]:
        rel = row.get("downloads", {}).get("artifact", {}).get("path")
        if rel:
            path = (lib / rel).resolve()
            if (
                path.is_relative_to(lib.resolve())
                and path.is_file()
                and path not in files
                and "natives-" not in path.name
            ):
                files.append(path)
    for path in files:
        if not path.is_file():
            raise SystemExit(f"Open the 1.21.1 / 21.1.268 profile once. Missing {path.name}.")
    return files


def build(version, game, jdk, out):
    deps = libraries(version, game)
    sources = sorted((SRC / "java").rglob("*.java"))
    resources = sorted(p for p in (SRC / "resources").rglob("*") if p.is_file())
    compiler = "javac.exe" if os.name == "nt" else "javac"
    tool = jdk / "bin" / compiler if jdk else shutil.which(compiler)
    if not tool or not Path(tool).is_file():
        raise SystemExit("Specify a JDK 21 or newer with --jdk.")
    out.mkdir(parents=True, exist_ok=True)
    jar = out / f"pcar-tlm-{MOD['version']}-mc1.21.1.jar"
    with tempfile.TemporaryDirectory(dir=out) as box:
        target = Path(box) / "classes"
        target.mkdir()
        args = [
            "--release",
            "21",
            "-proc:none",
            "-encoding",
            "UTF-8",
            "-d",
            str(target),
            "-classpath",
            os.pathsep.join(map(str, deps)),
            *map(str, sources),
        ]
        options = Path(box) / "javac.args"
        options.write_text("\n".join('"' + a.replace("\\", "/") + '"' for a in args), encoding="utf8")
        subprocess.run([str(tool), "-J-Dfile.encoding=UTF-8", "-J-Dstdout.encoding=UTF-8",
                        "-J-Dstderr.encoding=UTF-8", "@" + str(options)], check=True)
        files = {p.relative_to(SRC / "resources").as_posix(): p.read_bytes() for p in resources}
        files["META-INF/LICENSE"] = LICENSE.read_bytes().replace(b"\r\n", b"\n")
        for f in target.rglob("*.class"):
            raw = f.read_bytes()
            if int.from_bytes(raw[6:8], "big") != 65:
                raise ValueError("Invalid Java release")
            files[f.relative_to(target).as_posix()] = raw
        with ZipFile(jar, "w") as archive:
            for name, data in sorted(files.items()):
                if not name.startswith(
                    ("team/winefox/", "META-INF/", "assets/winefox_local/", "winefox_local.")
                ):
                    raise ValueError("Unexpected file in add-on")
                archive.writestr(ZipInfo(name), data, compress_type=ZIP_DEFLATED)
    with ZipFile(jar) as check:
        if check.testzip() or any(check.read(k) != v for k, v in files.items()):
            raise ValueError("Invalid add-on")
    info = {
        "version": MOD["version"],
        "license": METADATA["license"],
        "license_sha256": hashlib.sha256(files["META-INF/LICENSE"]).hexdigest(),
        "file": jar.name,
        "sha256": digest(jar),
        "java": 21,
        "libraries": {p.name: digest(p) for p in deps[:4]},
        "sources": {
            p.relative_to(HERE).as_posix(): digest(p)
            for p in sources + resources + [Path(__file__).resolve()]
        },
    }
    jar.with_suffix(".json").write_text(json.dumps(info, indent=2) + "\n", encoding="utf8")
    print(jar, info["sha256"], len(files), "entries")
    return jar


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--version-dir", type=Path, required=True)
    cli.add_argument("--game-dir", type=Path)
    cli.add_argument("--jdk", type=Path)
    cli.add_argument("--out", type=Path, default=HERE / "build")
    args = cli.parse_args()
    profile = args.version_dir.resolve()
    build(profile, (args.game_dir or profile.parents[1]).resolve(), args.jdk, args.out.resolve())
