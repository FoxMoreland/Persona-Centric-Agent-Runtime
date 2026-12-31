"""Build the Windows Community candidate from a locked Python environment."""

import argparse
import hashlib
import importlib.metadata
import json
import re
import shutil
import struct
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

from persona_runtime.characters.character_embedding import provider_for
from persona_runtime.community_launch import SOURCE, VERSION
from persona_runtime.foundation.paths import RuntimePaths

RUNTIME_DLLS = (
    "msvcp140.dll",
    "msvcp140_1.dll",
    "msvcp140_2.dll",
    "vcruntime140.dll",
    "vcruntime140_1.dll",
    "concrt140.dll",
)


def stage_python(destination, redist):
    base = Path(sys.base_prefix)
    site = Path(sys.prefix) / "Lib/site-packages"
    if sys.version_info[:2] != (3, 12) or struct.calcsize("P") != 8 or base == Path(sys.prefix):
        raise ValueError("Build with a locked Windows x64 CPython 3.12 virtual environment.")
    destination.mkdir()
    for name in ("python.exe", "pythonw.exe", "python312.dll", "python3.dll", "LICENSE.txt"):
        shutil.copy2(base / name, destination / name)
    for name in RUNTIME_DLLS:
        shutil.copy2(redist / name, destination / name)
    ignore = shutil.ignore_patterns("__pycache__", "*.pyc", "site-packages")
    for name in ("DLLs", "Lib", "tcl"):
        shutil.copytree(base / name, destination / name, ignore=ignore)
    packages = destination / "Lib/site-packages"
    shutil.copytree(site, packages, ignore=ignore)
    (destination / "python312._pth").write_text(
        ".\nLib\nDLLs\nLib/site-packages\n..\nimport site\n", encoding="ascii"
    )
    return sorted(
        (item.metadata["Name"], item.version)
        for item in importlib.metadata.distributions(path=[str(packages)])
    )


def signing_command(parser, args):
    if not any((args.signtool, args.sign_thumbprint, args.timestamp_url, args.sign_machine_store)):
        return []
    if (
        not args.signtool
        or not args.timestamp_url
        or not re.fullmatch(r"[0-9a-fA-F]{40}", args.sign_thumbprint or "")
    ):
        parser.error("Signing requires --signtool, a 40-digit --sign-thumbprint and --timestamp-url.")
    if not args.signtool.is_file():
        parser.error("--signtool must point to the Windows SDK SignTool executable.")
    try:
        endpoint = urlsplit(args.timestamp_url)
    except ValueError:
        parser.error("--timestamp-url must be an RFC 3161 HTTP(S) endpoint.")
    if (
        endpoint.scheme not in ("https", "http")
        or not endpoint.hostname
        or endpoint.username is not None
        or endpoint.fragment
        or any(ch.isspace() or ch == '"' for ch in args.timestamp_url)
    ):
        parser.error("--timestamp-url must be an RFC 3161 HTTP(S) endpoint.")
    store = ["/sm"] if args.sign_machine_store else []
    return [
        str(args.signtool.resolve()),
        "sign",
        *store,
        "/s",
        "My",
        "/sha1",
        args.sign_thumbprint,
        "/fd",
        "SHA256",
        "/tr",
        args.timestamp_url,
        "/td",
        "SHA256",
    ]


def inno_signing_options(command, cache):
    # ISCC expands $q as a quote and $f as the quoted input filename.
    quoted = " ".join("$q" + arg.replace("$", "$$") + "$q" for arg in command)
    return [
        "/DAuthenticode=1",
        f"/DSignedUninstallerCache={cache}",
        f"--signtool=pcar_authenticode={quoted} $f",
    ]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", required=True, type=Path)
    parser.add_argument("--field-test", action="store_true", help="Use a separate installation and test data directory.")
    parser.add_argument("--public-model", required=True, type=Path)
    parser.add_argument("--vc-runtime", required=True, type=Path)
    parser.add_argument("--iscc", required=True, type=Path)
    parser.add_argument("--signtool", type=Path, help="Path to the Windows SDK SignTool executable.")
    parser.add_argument("--sign-thumbprint", help="Code signing certificate thumbprint in the My store.")
    parser.add_argument(
        "--sign-machine-store", action="store_true", help="Choose LocalMachine instead of CurrentUser."
    )
    parser.add_argument("--timestamp-url", help="RFC 3161 timestamp endpoint.")
    args = parser.parse_args()
    signer = signing_command(parser, args)
    work = args.work.resolve()
    if work.is_relative_to(SOURCE):
        raise ValueError("The build directory must be outside the checkout.")
    work.mkdir(parents=True, exist_ok=False)
    payload = work / "payload"
    payload.mkdir()
    launcher = payload / "PCAR.exe"
    subprocess.run(
        [
            "cl.exe",
            "/nologo",
            "/std:c++17",
            "/MT",
            "/EHsc",
            "/utf-8",
            "/W4",
            "/WX",
            str(SOURCE / "scripts/community_launcher.cpp"),
            "/link",
            "user32.lib",
            "shell32.lib",
            "/subsystem:windows",
            f"/out:{launcher}",
        ],
        cwd=work,
        check=True,
    )
    signing_options = []
    if signer:
        verify = [signer[0], "verify", "/pa", "/all", "/tw"]
        subprocess.run([*signer, str(launcher)], check=True)
        subprocess.run([*verify, str(launcher)], check=True)
        uninstaller_cache = work / "signed-uninstaller"
        uninstaller_cache.mkdir()
        signing_options = inno_signing_options(signer, uninstaller_cache)
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=SOURCE, text=True).strip()
    if subprocess.check_output(["git", "status", "--porcelain"], cwd=SOURCE):
        raise ValueError("Build from a clean source commit")
    tracked = (
        subprocess.check_output(
            ["git", "ls-files", "-z", "persona_runtime", "docs/licenses"], cwd=SOURCE
        )
        .decode()
        .strip(chr(0))
        .split(chr(0))
    )
    for name in [
        *tracked,
        "LICENSE",
        "pyproject.toml",
        "uv.lock",
        "model-assets.json",
        "docs/public/announcements.json",
    ]:
        src = SOURCE / name
        if not src.is_file() or src.is_symlink() or not src.resolve().is_relative_to(SOURCE):
            raise ValueError(name)
        dest = payload / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dest)
    shutil.copy2(SOURCE / "docs/user/社区版.md", payload / "社区版.md")
    model = provider_for(RuntimePaths(args.public_model.resolve()))
    identity = model.identity()
    dest = payload / model.directory.relative_to(model.paths.home)
    dest.mkdir(parents=True)
    for name in [*identity["files"], "manifest.json"]:
        shutil.copy2(model.directory / name, dest / name)
    provider_for(RuntimePaths(payload)).identity()
    (payload / "release.json").write_text(
        json.dumps(
            {
                "version": VERSION,
                "commit": revision,
                "model": identity["fingerprint"],
                "runtime_schema": 42,
                "transcript_schema": 7,
                "announcement": f"release-{VERSION}-windows",
                "companion_schema": 1,
                "field_test": args.field_test,
            },
            indent=2,
        ),
        encoding="utf8",
    )
    if args.field_test:
        (payload / "persona_runtime/community-field-test").write_text(VERSION, encoding="ascii")
    packages = stage_python(payload / "python", args.vc_runtime.resolve())
    version = VERSION
    setup_name = f"PCAR-{version}-Windows-x64-Setup" + ("-Test" if args.field_test else "")
    subprocess.run(
        [
            str(args.iscc.resolve()),
            *signing_options,
            *(["/DFieldTest=1"] if args.field_test else []),
            f"/DFormalVersion={version}",
            f"/DFormalFileVersion={version}.0",
            f"/DCandidateName={setup_name}",
            f"/DPayload={payload}",
            f"/O{work}",
            str(SOURCE / "scripts/community_setup.iss"),
        ],
        check=True,
    )
    name = setup_name + ".exe"
    installer = work / name
    signature = {"state": "unsigned"}
    if signer:
        # Inno Setup caches the x64 uninstall executable with an .e64 extension.
        uninstallers = list(uninstaller_cache.glob("uninst-*.e64"))
        if len(uninstallers) != 1:
            raise RuntimeError("Inno Setup did not produce exactly one signed uninstaller.")
        subprocess.run([*verify, str(installer), str(uninstallers[0])], check=True)
        signature = {"state": "verified", "certificate_thumbprint": args.sign_thumbprint.upper()}
    with installer.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    report = {
        "commit": revision,
        "candidate": installer.name,
        "sha256": digest,
        "bytes": installer.stat().st_size,
        "python": sys.version.split()[0],
        "packages": dict(packages),
        "authenticode": signature,
    }
    (work / "build.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(installer)
    print(digest)


if __name__ == "__main__":
    main()
