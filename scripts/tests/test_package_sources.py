import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from package_sources import package_sources


class PackageSources(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    @patch.dict(os.environ, clear=True)
    def test_defaults_local_file_and_environment(self):
        self.assertEqual(package_sources(self.root), {})
        index = "http://packages.lan/python/simple"
        (self.root / "build.env").write_text(f"# Internal registry\nPIP_INDEX_URL={index}\n", encoding="utf-8-sig")
        self.assertEqual(package_sources(self.root, {"PIP_INDEX_URL": "https://default.lan/simple"}),
                         {"PIP_INDEX_URL": index})
        os.environ["PIP_INDEX_URL"] = "https://ci.lan/simple"
        self.assertEqual(package_sources(self.root)["PIP_INDEX_URL"], os.environ["PIP_INDEX_URL"])

    @patch.dict(os.environ, clear=True)
    def test_reject_invalid_source_before_running_installer(self):
        for entry in ("REGISTRY=http://typo.lan", "PIP_INDEX_URL=", "NPM_CONFIG_REGISTRY=https://user:key@npm.lan"):
            with self.subTest(entry=entry), self.assertRaises(ValueError):
                (self.root / "build.env").write_text(entry, encoding="utf-8")
                package_sources(self.root)
