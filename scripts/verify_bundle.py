"""Check the release matrix and archive metadata without extracting packages."""
from email.parser import BytesParser
import json
from pathlib import Path
import re
import tarfile
import zipfile

PLATFORMS = {
    "linux": r"manylinux_\d+_\d+_x86_64",
    "macos": r"macosx_\d+_\d+_arm64",
    "windows": r"win_amd64",
}
PYTHONS = ("cp310", "cp312")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def metadata(data, name, version):
    info = BytesParser().parsebytes(data)
    require(info["Name"].replace("_", "-") == name and info["Version"] == version,
            f"Wrong metadata for {name} {version}")


def wheel(path, name, version, tag):
    prefix = f"{name.replace('-', '_')}-{version}.dist-info/"
    with zipfile.ZipFile(path) as archive:
        files = archive.namelist()
        require(len(files) == len(set(files)) and archive.testzip() is None,
                f"Invalid wheel: {path.name}")
        metadata(archive.read(prefix + "METADATA"), name, version)
        tags = BytesParser().parsebytes(archive.read(prefix + "WHEEL")).get_all("Tag", [])
        require(tag in tags, f"Wrong platform tag: {path.name}")
        if name == "cortexstate":
            require("cortexstate/__init__.py" in files, "Missing Python package")
        else:
            require(any(f.split("/")[-1].startswith("_rust_rank.") and
                        f.endswith((".so", ".pyd")) for f in files), "Missing native module")


def validate(dist, version):
    paths = list(dist.iterdir())
    require(all(p.is_file() and not p.is_symlink() for p in paths), "Unexpected entry")
    remaining = {p.name: p for p in paths}

    def take(filename):
        require(filename in remaining, f"Missing {filename}")
        return remaining.pop(filename)

    wheel(take(f"cortexstate-{version}-py3-none-any.whl"), "cortexstate", version, "py3-none-any")
    with tarfile.open(take(f"cortexstate-{version}.tar.gz"), "r:gz") as source:
        metadata(source.extractfile(f"cortexstate-{version}/PKG-INFO").read(), "cortexstate", version)
    with tarfile.open(take(f"cortexstate-client-{version}.tgz"), "r:gz") as client:
        manifest = json.load(client.extractfile("package/package.json"))
        require(manifest["name"] == "cortexstate-client" and manifest["version"] == version,
                "Wrong JavaScript package")
        for entry in ("package/index.mjs", "package/index.d.ts"):
            require(client.getmember(entry).isfile(), f"Missing {entry}")

    for cp in PYTHONS:
        for platform, pattern in PLATFORMS.items():
            prefix = f"cortexstate_rank-{version}-{cp}-{cp}-"
            matches = [f for f in remaining if re.fullmatch(re.escape(prefix) + pattern + r"\.whl", f)]
            require(len(matches) == 1, f"Expected one {cp} wheel for {platform}")
            filename = matches[0]
            tag = filename.removesuffix(".whl").split("-", 2)[2]
            wheel(take(filename), "cortexstate-rank", version, tag)
    require(not remaining, f"Unexpected artifacts: {sorted(remaining)}")


if __name__ == "__main__":
    import tomllib

    version = tomllib.loads(Path("pyproject.toml").read_text())["project"]["version"]
    validate(Path("dist"), version)
    print(f"Verified all nine release files for {version}")
