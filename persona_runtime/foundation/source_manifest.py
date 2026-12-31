"""A path-qualified source inventory for isolated evaluation reports."""
from hashlib import sha256
from pathlib import Path


def code_hashes():
    package = Path(__file__).resolve().parents[1]
    return {
        path.relative_to(package).as_posix(): sha256(path.read_bytes()).hexdigest()
        for path in sorted(package.rglob("*.py"))
        if "__pycache__" not in path.parts
    }
