#!/usr/bin/env python3
import argparse
import hashlib
import io
import json
import os
import pathlib
import re
import subprocess
import sys
import tarfile
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
SRC = ROOT / "wgpu-native"
PATCHES = ROOT / "patches"
# patches/crates/<crate>/*.patch change a crates.io dependency at the version in Cargo.lock.
CRATE_PATCHES = PATCHES / "crates"
REGISTRY = 'source = "registry+https://github.com/rust-lang/crates.io-index"'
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


def locked_crate(lock, name):
    blocks = [b for b in lock.split("\n[[package]]\n") if re.search(rf'^name = "{re.escape(name)}"$', b, re.M)]
    if len(blocks) != 1 or REGISTRY not in blocks[0]:
        sys.exit(f"Cargo.lock has no single crates.io package {name}")
    version = re.search(r'^version = "(.+)"$', blocks[0], re.M).group(1)
    checksum = re.search(r'^checksum = "([0-9a-f]{64})"$', blocks[0], re.M).group(1)
    return version, checksum


def patch_crates():
    crates = sorted(d for d in CRATE_PATCHES.iterdir() if d.is_dir()) if CRATE_PATCHES.exists() else []
    if not crates:
        return
    lock = (SRC / "Cargo.lock").read_text(encoding="utf-8")
    manifest = (SRC / "Cargo.toml").read_text(encoding="utf-8")
    if "[patch.crates-io]" in manifest:
        sys.exit("Cargo.toml already has a [patch.crates-io] section")
    manifest += "\n[patch.crates-io]\n"
    for crate in crates:
        name = crate.name
        version, checksum = locked_crate(lock, name)
        data = urllib.request.urlopen(f"https://static.crates.io/crates/{name}/{name}-{version}.crate", timeout=120).read()
        if hashlib.sha256(data).hexdigest() != checksum:
            sys.exit(f"{name} {version} does not match the checksum in Cargo.lock")
        dest = SRC / "crates" / name
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
            tar.extractall(dest.parent, filter="data")
        (dest.parent / f"{name}-{version}").rename(dest)
        for patch in sorted(crate.glob("*.patch")):
            run(["git", "apply", f"--directory=crates/{name}", str(patch)], cwd=SRC)
        manifest += f'{name} = {{ path = "crates/{name}" }}\n'
        entry = f'name = "{name}"\nversion = "{version}"\n'
        if lock.count(f'{entry}{REGISTRY}\nchecksum = "{checksum}"\n') != 1:
            sys.exit(f"Cargo.lock lists {name} {version} in an unexpected form")
        lock = lock.replace(f'{entry}{REGISTRY}\nchecksum = "{checksum}"\n', entry)
    (SRC / "Cargo.toml").write_text(manifest, encoding="utf-8")
    (SRC / "Cargo.lock").write_text(lock, encoding="utf-8")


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
    patch_crates()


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
