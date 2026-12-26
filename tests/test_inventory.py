import sys
from pathlib import Path
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'tools'))
import device_inventory


class InventoryTests(unittest.TestCase):
    def test_repository_credentials_never_retained(self):
        self.assertEqual(device_inventory.public_repo_url('https://name:secret@repo.download.nvidia.com/jetson/t210?token=secret#secret'),
                         'https://repo.download.nvidia.com/jetson/t210')
        self.assertEqual(device_inventory.public_repo_url('https://private.example/secret/token'), '<custom-repository-redacted>')
        self.assertEqual(device_inventory.public_repo_url('https://ports.ubuntu.com.evil.example/path'), '<custom-repository-redacted>')
    def test_collector_python36_syntax(self):
        import ast
        ast.parse(Path(device_inventory.__file__).read_text(), feature_version=(3, 6))
