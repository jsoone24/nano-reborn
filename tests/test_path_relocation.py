"""File access and confinement checks for file names recorded under an earlier project folder."""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import labpaths


class PathRelocationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "new-project"
        (self.root / "artifacts").mkdir(parents=True)
        self.old = labpaths.LEGACY_ROOT
        self.mapping = patch.object(labpaths, "_PROJECT_ROOT", self.root)
        self.mapping.start()
        self.addCleanup(self.mapping.stop)

    def test_direct_historical_filename_reads_real_new_file(self):
        file = self.root / "artifacts" / "input.txt"
        file.write_text("owned fixture")
        actual = labpaths.ProjectPath(self.old + "/artifacts/input.txt")
        self.assertEqual(actual.resolve(strict=True), file)
        self.assertEqual(actual.read_text(), "owned fixture")
        self.assertIsInstance(actual, Path)

    def test_join_absolute_historical_path_and_descendants(self):
        base = labpaths.ProjectPath(self.root)
        joined = base / (self.old + "/artifacts") / "input.txt"
        self.assertEqual(str(joined), str(self.root / "artifacts/input.txt"))
        self.assertEqual(joined.parent, base / "artifacts")
        self.assertEqual(labpaths.ProjectPath(Path(self.old)) / "artifacts", base / "artifacts")

    def test_prefix_boundary_does_not_redirect_other_repository(self):
        for value in (self.old + "-other/file", "/etc/passwd", "artifacts/report.json",
                      "O=" + self.old + "/build", "https://example.test" + self.old):
            with self.subTest(value=value):
                self.assertEqual(labpaths.relocated(value), value)

    def test_raw_json_and_hash_are_preserved(self):
        original = json.dumps({"image": self.old + "/artifacts/Image",
                               "commands": [[self.old + "/tools/with-env", "make"]]}).encode()
        image = self.root / "artifacts/Image"; image.write_bytes(b"qualified bytes")
        report = self.root / "artifacts/report.json"; report.write_bytes(original)
        digest = hashlib.sha256(original).hexdigest()
        record = json.loads(report.read_text())
        self.assertEqual(labpaths.ProjectPath(record["image"]).read_bytes(), b"qualified bytes")
        self.assertEqual(report.read_bytes(), original)
        self.assertEqual(hashlib.sha256(report.read_bytes()).hexdigest(), digest)
        self.assertEqual(record["image"], self.old + "/artifacts/Image")

    def test_escape_is_not_given_repository_authority(self):
        outside = self.root.parent / "outside"; outside.write_text("outside")
        target = labpaths.ProjectPath(self.old + "/../outside").resolve(strict=True)
        self.assertFalse(target.is_relative_to(self.root))
        self.assertEqual(target, outside)

    def test_symlink_escape_remains_visible_to_confinement_check(self):
        outside = self.root.parent / "outside"; outside.write_text("outside")
        (self.root / "artifacts/link").symlink_to(outside)
        raw = labpaths.ProjectPath(self.old + "/artifacts/link")
        self.assertTrue(raw.is_symlink())
        self.assertFalse(raw.resolve(strict=True).is_relative_to(self.root))

    def test_missing_file_and_invalid_argument_are_not_hidden(self):
        with self.assertRaises(FileNotFoundError):
            labpaths.ProjectPath(self.old + "/artifacts/missing").resolve(strict=True)
        with self.assertRaises(TypeError):
            labpaths.ProjectPath(b"not a pathlib text argument")
