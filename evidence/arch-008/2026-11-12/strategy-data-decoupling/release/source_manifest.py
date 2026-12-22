"""List exact changed candidate source; --apply writes manifest only, never installs.

Use --path once per implementation/reviewer-approved repository-relative file.
The candidate root can be the core or UI isolated tree.
"""

from __future__ import annotations
import argparse
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[5]


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--candidate", type=Path, required=True)
    p.add_argument("--path", action="append", required=True)
    p.add_argument("--output", type=Path)
    p.add_argument("--apply", action="store_true")
    a = p.parse_args()
    entries = []
    for relative in a.path:
        path = Path(relative)
        assert not path.is_absolute() and ".." not in path.parts
        source = (a.candidate / path).resolve()
        assert a.candidate.resolve() in source.parents and source.is_file()
        entries.append(
            {
                "path": relative,
                "candidate": str(source),
                "candidate_sha256": sha(source),
                "installed_sha256": sha(ROOT / path),
            }
        )
    result = {
        "state": "INSTALLATION_MANIFEST_ONLY_NO_SOURCE_INSTALLED",
        "review_acceptance": "ROOT_MUST_ATTACH_INDEPENDENT_ACCEPT_AND_EXACT_MANIFEST_HASH",
        "files": entries,
    }
    print(json.dumps(result, indent=2))
    if a.apply:
        assert a.output
        with a.output.open("x") as stream:
            stream.write(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    main()
