#!/usr/bin/env python3
import argparse
import json
import os
import pathlib
import re
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
SRC = ROOT / "wgpu-native"
PATCHES = ROOT / "patches"
URL = "https://github.com/gfx-rs/wgpu-native.git"


def run(args, cwd=None, capture=False):
    result = subprocess.run(args, cwd=cwd, check=True, text=True, stdout=subprocess.PIPE if capture else None)
    return result.stdout if capture else None


def resolve(ref):
    if re.fullmatch(r"[0-9a-f]{40}", ref):
        return ref, ref
    out = run(["git", "ls-remote", URL, f"refs/tags/{ref}", f"refs/tags/{ref}^{{}}"], capture=True)
    refs = dict(reversed(line.split("\t")) for line in out.splitlines() if line)
    sha = refs.get(f"refs/tags/{ref}^{{}}") or refs.get(f"refs/tags/{ref}")
    if not sha:
        sys.exit(f"{ref} is not a wgpu-native tag or full commit SHA")
    return ref, sha


def checkout(sha):
    if not (SRC / ".git").exists():
        run(["git", "init", "-q", str(SRC)])
        run(["git", "remote", "add", "origin", URL], cwd=SRC)
    run(["git", "fetch", "-q", "--depth", "1", "origin", sha], cwd=SRC)
    run(["git", "checkout", "-q", "--force", sha], cwd=SRC)
    run(["git", "clean", "-q", "-fdx", "-e", "target"], cwd=SRC)
    run(["git", "submodule", "update", "-q", "--init", "--depth", "1"], cwd=SRC)
    for patch in sorted(PATCHES.glob("*.patch")):
        run(["git", "apply", str(patch)], cwd=SRC)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--ref", required=True)
    parser.add_argument("--revision", type=int, default=1)
    parser.add_argument("--resolve-only", action="store_true")
    parser.add_argument("--github-output", action="store_true")
    args = parser.parse_args()

    version, sha = resolve(args.ref)
    if args.revision < 1:
        sys.exit("--revision must be 1 or more")
    tag = version if args.revision == 1 else f"{version}-{args.revision}"
    result = {"version": version, "sha": sha, "tag": tag}
    print(json.dumps(result))
    if args.github_output:
        with open(os.environ["GITHUB_OUTPUT"], "a") as out:
            for key, value in result.items():
                out.write(f"{key}={value}\n")
    if not args.resolve_only:
        checkout(sha)


if __name__ == "__main__":
    main()
