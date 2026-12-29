import io
import json
from pathlib import Path
import tarfile
import tempfile
import unittest
import zipfile

from scripts.verify_bundle import validate


class BundleTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dist = Path(temp.name)
        self.archive("cortexstate-1.2.3.tar.gz", {
            "cortexstate-1.2.3/PKG-INFO": "Name: cortexstate\nVersion: 1.2.3\n"})
        self.archive("cortexstate-client-1.2.3.tgz", {
            "package/package.json": json.dumps(dict(name="cortexstate-client", version="1.2.3")),
            "package/index.mjs": "fixture", "package/index.d.ts": "fixture"})
        self.core = self.wheel("cortexstate", "py3-none-any")
        for cp in ("cp310", "cp312"):
            for target in ("macosx_11_0_arm64", "manylinux_2_34_x86_64", "win_amd64"):
                self.native = self.wheel("cortexstate_rank", f"{cp}-{cp}-{target}")

    def archive(self, name, files):
        with tarfile.open(self.dist / name, "w:gz") as archive:
            for key, value in files.items():
                entry = tarfile.TarInfo(key)
                entry.size = len(value.encode())
                archive.addfile(entry, io.BytesIO(value.encode()))

    def wheel(self, name, tag, version="1.2.3", internal_tag=None):
        path = self.dist / f"{name}-1.2.3-{tag}.whl"
        prefix = f"{name}-1.2.3.dist-info/"
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr(prefix + "METADATA", f"Name: {name}\nVersion: {version}\n")
            archive.writestr(prefix + "WHEEL", f"Tag: {internal_tag or tag}\n")
            archive.writestr("cortexstate/__init__.py" if name == "cortexstate" else
                             "_rust_rank.pyd" if "win_" in tag else "_rust_rank.so", "fixture")
        return path

    def test_complete(self):
        validate(self.dist, "1.2.3")

    def test_missing_target(self):
        self.native.unlink()
        with self.assertRaisesRegex(ValueError, "windows"):
            validate(self.dist, "1.2.3")

    def test_extra(self):
        (self.dist / "stale.whl").touch()
        with self.assertRaisesRegex(ValueError, "Unexpected artifacts"):
            validate(self.dist, "1.2.3")

    def test_renamed_version(self):
        self.wheel("cortexstate", "py3-none-any", version="1.2.2")
        with self.assertRaisesRegex(ValueError, "metadata"):
            validate(self.dist, "1.2.3")

    def test_mislabeled_target(self):
        self.wheel("cortexstate_rank", "cp312-cp312-win_amd64", internal_tag="py3-none-any")
        with self.assertRaisesRegex(ValueError, "platform tag"):
            validate(self.dist, "1.2.3")

    def test_broken_archive(self):
        self.core.write_bytes(b"invalid")
        with self.assertRaises(zipfile.BadZipFile):
            validate(self.dist, "1.2.3")
