"""Offline packaging checks using an isolated source copy."""
import ast
from email.parser import Parser
import importlib.util
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile


BUILD_SCRIPT = (
    "import sys; from setuptools import build_meta; "
    "print(getattr(build_meta, 'build_' + sys.argv[1])(sys.argv[2]))"
)
SENSITIVE_NAME = re.compile(
    r'(^|/)(?:\.env(?:\..*)?|[^/]*(?:credentials?|secret)[^/]*|'
    r'[^/]*\.(?:pem|key|p12|pfx|db|sqlite|sqlite3))(?=/|$)',
    re.IGNORECASE,
)


class PackagingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if any(importlib.util.find_spec(name) is None
               for name in ('setuptools', 'wheel')):
            raise unittest.SkipTest('setuptools and wheel are required to build')
        root = Path(__file__).resolve().parents[1]
        cls.root = root
        cls.temporary = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temporary.cleanup)
        base = Path(cls.temporary.name)
        cls.source = base / 'source'
        cls.dist = base / 'dist'
        cls.dist.mkdir()
        shutil.copytree(
            root, cls.source,
            ignore=shutil.ignore_patterns(
                '.git', '__pycache__', '*.pyc', '*.egg-info',
                'build', 'dist', '.venv', 'venv', '.opencode', '.codex',
            ),
        )
        cls.wheel = cls.build('wheel')
        cls.sdist = cls.build('sdist')
        with ZipFile(cls.wheel) as archive:
            cls.wheel_names = set(archive.namelist())
            entry_points = archive.read(
                next(name for name in cls.wheel_names
                     if name.endswith('.dist-info/entry_points.txt'))
            ).decode()
            metadata = archive.read(
                next(name for name in cls.wheel_names
                     if name.endswith('.dist-info/METADATA'))
            ).decode()
        cls.entry_points = entry_points
        cls.metadata = Parser().parsestr(metadata)
        with tarfile.open(cls.sdist) as archive:
            cls.sdist_names = {
                name.split('/', 1)[1] for name in archive.getnames()
                if '/' in name
            }

    @classmethod
    def build(cls, kind):
        result = subprocess.run(
            [sys.executable, '-c', BUILD_SCRIPT, kind, str(cls.dist)],
            cwd=cls.source, capture_output=True, text=True, check=False,
        )
        if result.returncode:
            raise AssertionError(
                f'{kind} build failed: {result.stdout}\n{result.stderr}'
            )
        return cls.dist / result.stdout.strip().splitlines()[-1]

    def test_pyproject_layout(self):
        config = (self.root / 'pyproject.toml').read_text()
        self.assertIn('[project.entry-points.inventree_plugins]', config)
        self.assertRegex(
            config,
            r'asysia_inventory\s*=\s*"asysia_inventree_plugin\.asysia:AsysiaPlugin"',
        )
        self.assertIn('asysia_inventree_plugin = "optional_plugin"', config)
        self.assertIn('readme = "README.md"', config)
        self.assertIn('prune integration_test',
                      (self.root / 'MANIFEST.in').read_text())
        module = ast.parse((self.root / 'optional_plugin/asysia.py').read_text())
        classes = {node.name for node in module.body if isinstance(node, ast.ClassDef)}
        self.assertIn('AsysiaPlugin', classes)

    def test_wheel_metadata_and_modules(self):
        expected = {
            f'asysia_inventory/{name}.py'
            for name in ('__init__', 'baseline', 'history', 'inventree_adapter',
                         'predictive', 'backtest', 'optimizer', 'simulation')
        }
        expected.update({
            'asysia_inventree_plugin/__init__.py',
            'asysia_inventree_plugin/asysia.py',
        })
        self.assertTrue(expected.issubset(self.wheel_names))
        self.assertFalse(any(name.startswith(('tests/', 'integration_test/'))
                              for name in self.wheel_names))
        self.assertEqual(
            self.entry_points,
            '[inventree_plugins]\n'
            'asysia_inventory = asysia_inventree_plugin.asysia:AsysiaPlugin\n',
        )
        self.assertEqual(self.metadata['Name'], 'asysia-inventree-plugin')
        self.assertEqual(self.metadata['Version'], '0.1.0.dev0')
        self.assertEqual(self.metadata['Requires-Python'], '>=3.10')
        self.assertIn('Beta installation', self.metadata.get_payload())

    def test_source_archive(self):
        self.assertIn('README.md', self.sdist_names)
        self.assertIn('pyproject.toml', self.sdist_names)
        self.assertIn('constraints-build.txt', self.sdist_names)
        self.assertIn('MANIFEST.in', self.sdist_names)
        self.assertIn('optional_plugin/asysia.py', self.sdist_names)
        self.assertIn('asysia_inventory/baseline.py', self.sdist_names)
        self.assertIn('tests/test_packaging.py', self.sdist_names)
        self.assertFalse(any(name.startswith('integration_test/')
                              for name in self.sdist_names))

    def test_distributions_exclude_sensitive_files(self):
        for name in sorted(self.wheel_names | self.sdist_names):
            with self.subTest(name=name):
                self.assertIsNone(SENSITIVE_NAME.search(name))

    def test_all_packaged_python_sources_parse(self):
        sources = [
            self.root / 'optional_plugin' / 'asysia.py',
            self.root / 'optional_plugin' / '__init__.py',
        ]
        sources.extend(sorted((self.root / 'asysia_inventory').glob('*.py')))
        for path in sources:
            with self.subTest(path=path.name):
                ast.parse(path.read_text())

    def test_readme_documents_beta_workflow(self):
        readme = (self.root / 'README.md').read_text()
        for heading in ('## Compatibility and package layout',
                        '## Configuration',
                        '## Beta installation',
                        '## Rollback',
                        '## Feature scope and limitations',
                        '## Verify with read-only API requests'):
            with self.subTest(heading=heading):
                self.assertIn(heading, readme)
        self.assertIn('InvenTree 1.7.7', readme)


if __name__ == '__main__':
    unittest.main()
