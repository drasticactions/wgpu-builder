#!/usr/bin/env python3
import argparse
import json
import os
import pathlib
import platform
import shutil
import subprocess
import sys
import tarfile
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
SRC = ROOT / "wgpu-native"
RELEASE = ROOT / "release"
STAGE = ROOT / "stage"
TOOLCHAINS = ROOT / "toolchains"

TARGETS = {
    ("linux", "x64"): "x86_64-unknown-linux-gnu",
    ("linux", "arm64"): "aarch64-unknown-linux-gnu",
    ("macos", "arm64"): "aarch64-apple-darwin",
    ("windows", "x64"): "x86_64-pc-windows-msvc",
    ("windows", "arm64"): "aarch64-pc-windows-msvc",
}
RIDS = {"linux": "linux", "macos": "osx", "windows": "win"}
LIBRARIES = {
    "linux": ["libwgpu_native.so", "libwgpu_native.a"],
    "macos": ["libwgpu_native.dylib", "libwgpu_native.a"],
    "windows": ["wgpu_native.dll", "wgpu_native.dll.lib", "wgpu_native.lib", "wgpu_native.pdb"],
}
MACOS_DEPLOYMENT_TARGET = "13.0"
# Pinned so that every build has the same std: naga evaluates WGSL constants with std's float functions.
RUST_TOOLCHAIN = "1.100.1"


def run(args, cwd=None, env=None, capture=False):
    result = subprocess.run([str(a) for a in args], cwd=cwd, env=env, check=True, text=True,
                            encoding="utf-8", stdout=subprocess.PIPE if capture else None)
    return result.stdout if capture else None


def windows_libclang(arch):
    if os.environ.get("LIBCLANG_PATH"):
        return os.environ["LIBCLANG_PATH"]
    for candidate in (pathlib.Path(r"C:\Program Files\LLVM\bin"), TOOLCHAINS / "llvm" / "bin"):
        if (candidate / "libclang.dll").exists():
            return str(candidate)
    suffix = "woa64.exe" if arch == "arm64" else "win64.exe"
    with urllib.request.urlopen("https://api.github.com/repos/llvm/llvm-project/releases/latest", timeout=60) as r:
        assets = json.load(r)["assets"]
    asset = next(a for a in assets if a["name"].endswith(suffix))
    installer = TOOLCHAINS / asset["name"]
    TOOLCHAINS.mkdir(exist_ok=True)
    urllib.request.urlretrieve(asset["browser_download_url"], installer)
    target = TOOLCHAINS / "llvm"
    run([installer, "/S", f"/D={target}"])
    return str(target / "bin")


def build(os_name, arch):
    target = TARGETS[(os_name, arch)]
    env = dict(os.environ)
    env["RUSTUP_TOOLCHAIN"] = RUST_TOOLCHAIN
    if os_name == "macos":
        env["MACOSX_DEPLOYMENT_TARGET"] = MACOS_DEPLOYMENT_TARGET
    if os_name == "windows":
        env["LIBCLANG_PATH"] = windows_libclang(arch)
    run(["rustup", "target", "add", target], env=env)
    run(["cargo", "build", "--release", "--locked", "--target", target, "--manifest-path", SRC / "Cargo.toml",
         "--target-dir", SRC / "target"], env=env)
    return target, SRC / "target" / target / "release"


def copy_licenses(target, dest):
    dest.mkdir(parents=True)
    for license in sorted(SRC.glob("LICENSE*")):
        shutil.copy2(license, dest / f"wgpu-native-{license.name}")
    metadata = json.loads(run(["cargo", "metadata", "--format-version", "1", "--locked", "--filter-platform", target,
                               "--manifest-path", SRC / "Cargo.toml"], capture=True))
    resolve = {node["id"]: node for node in metadata["resolve"]["nodes"]}
    packages = {p["id"]: p for p in metadata["packages"]}
    pending = [metadata["resolve"]["root"]]
    seen = set()
    while pending:
        node = resolve[pending.pop()]
        for dep in node["deps"]:
            if dep["pkg"] in seen or not any(k["kind"] in (None, "build") for k in dep["dep_kinds"]):
                continue
            seen.add(dep["pkg"])
            pending.append(dep["pkg"])
    for package_id in sorted(seen, key=lambda i: packages[i]["name"]):
        package = packages[package_id]
        directory = pathlib.Path(package["manifest_path"]).parent
        found = sorted(directory.glob("LICENSE*")) + sorted(directory.glob("LICENCE*")) + sorted(directory.glob("COPYING*"))
        for license in found:
            if license.is_file():
                shutil.copy2(license, dest / f"{package['name']}-{package['version']}-{license.name}")
    (dest / "packages.txt").write_text(encoding="utf-8", data="".join(
        f"{packages[i]['name']} {packages[i]['version']} {packages[i].get('license') or ''}\n"
        for i in sorted(seen, key=lambda i: packages[i]["name"])))


def package(os_name, arch, tag, sha, version, target, out):
    rid = f"{RIDS[os_name]}-{arch}"
    name = f"wgpu-{tag}-{rid}"
    stage = STAGE / name
    shutil.rmtree(stage, ignore_errors=True)
    (stage / "lib").mkdir(parents=True)
    libraries = []
    for library in LIBRARIES[os_name]:
        if (out / library).exists():
            shutil.copy2(out / library, stage / "lib" / library)
            libraries.append(library)
    if LIBRARIES[os_name][0] not in libraries:
        sys.exit(f"{LIBRARIES[os_name][0]} was not built")
    include = stage / "include" / "webgpu"
    include.mkdir(parents=True)
    shutil.copy2(SRC / "ffi" / "webgpu-headers" / "webgpu.h", include / "webgpu.h")
    shutil.copy2(SRC / "ffi" / "wgpu.h", include / "wgpu.h")
    copy_licenses(target, stage / "licenses")
    patches = sorted(p.name for p in (ROOT / "patches").glob("*.patch"))
    patches += sorted(p.relative_to(ROOT / "patches").as_posix() for p in (ROOT / "patches").glob("crates/*/*.patch"))
    info = {"version": version, "sha": sha, "tag": tag, "rid": rid, "os": os_name, "arch": arch, "target": target,
            "libraries": libraries, "patches": patches, "host": platform.machine()}
    if os_name == "macos":
        info["macos_deployment_target"] = MACOS_DEPLOYMENT_TARGET
    (stage / "build-info.json").write_text(json.dumps(info, indent=2) + "\n", encoding="utf-8")
    RELEASE.mkdir(exist_ok=True)
    archive = RELEASE / f"{name}.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        tar.add(stage, arcname=name)
    print(f"{archive} {archive.stat().st_size / 1e6:.1f} MB")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("os", choices=sorted(RIDS))
    parser.add_argument("arch", choices=["x64", "arm64"])
    parser.add_argument("--tag", required=True)
    parser.add_argument("--sha", required=True)
    parser.add_argument("--version", required=True)
    args = parser.parse_args()
    if (args.os, args.arch) not in TARGETS:
        sys.exit(f"No build for {args.os} {args.arch}")
    target, out = build(args.os, args.arch)
    package(args.os, args.arch, args.tag, args.sha, args.version, target, out)


if __name__ == "__main__":
    main()
