"""Offline packaging checks using an isolated source copy."""
import ast
from email.parser import Parser
import importlib.util
import os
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
                '.git', '.aws', '.env', '.env.*', '__pycache__', '*.pyc', '*.egg-info',
                'build', 'dist', '.venv', 'venv', '.opencode', '.codex',
            ),
        )
        # Ensure incidental test files do not leak through sdist defaults.
        (cls.source / 'tests' / 'test_release_canary.py').write_text('RELEASE_CANARY = True')
        (cls.source / 'integration_test' / '.env').write_text('RELEASE_CANARY=True')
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
            env=dict(os.environ, PIP_NO_INDEX='1', SOURCE_DATE_EPOCH='1704067200'),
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
                         'predictive', 'history_provider', 'backtest', 'optimizer', 'simulation')
        }
        expected.update({
            'asysia_inventree_plugin/__init__.py',
            'asysia_inventree_plugin/asysia.py',
        })
        self.assertEqual({name for name in self.wheel_names if '.dist-info/' not in name},
                         expected)
        self.assertFalse(any(name.startswith(('tests/', 'integration_test/'))
                              for name in self.wheel_names))
        self.assertEqual(
            self.entry_points,
            '[inventree_plugins]\n'
            'asysia_inventory = asysia_inventree_plugin.asysia:AsysiaPlugin\n',
        )
        self.assertEqual(self.metadata['Name'], 'asysia-inventree-plugin')
        self.assertEqual(self.metadata['Version'], '0.1.0b1')
        self.assertEqual(self.metadata['Author'], 'Dinesh Kumar Garg')
        self.assertIsNone(self.metadata['Requires-Dist'])
        self.assertIn('MIT License', self.metadata['License'])
        with ZipFile(self.wheel) as archive:
            license_file, = [name for name in self.wheel_names if name.endswith('/LICENSE')]
            self.assertEqual(archive.read(license_file), (self.root / 'LICENSE').read_bytes())
        self.assertEqual(self.metadata['Requires-Python'], '>=3.10')
        self.assertIn('Beta installation', self.metadata.get_payload())

    def test_source_archive(self):
        self.assertIn('README.md', self.sdist_names)
        self.assertIn('pyproject.toml', self.sdist_names)
        self.assertIn('CHANGELOG.md', self.sdist_names)
        self.assertIn('LICENSE', self.sdist_names)
        self.assertIn('docs/methods.md', self.sdist_names)
        self.assertIn('MANIFEST.in', self.sdist_names)
        self.assertIn('optional_plugin/asysia.py', self.sdist_names)
        self.assertIn('asysia_inventory/baseline.py', self.sdist_names)
        self.assertFalse(any(name.startswith(('tests/', 'integration_test/'))
                             for name in self.sdist_names))
        self.assertEqual({name for name in self.sdist_names if name.endswith('.py')},
                         {name.replace('asysia_inventree_plugin/', 'optional_plugin/')
                          for name in self.wheel_names if name.endswith('.py')})

    def test_distributions_exclude_sensitive_files(self):
        for name in sorted(self.wheel_names | self.sdist_names):
            with self.subTest(name=name):
                self.assertIsNone(SENSITIVE_NAME.search(name))

    def test_release_content_excludes_private_configuration(self):
        forbidden = (b'ASYSIA_336_', b'ASYSIA_FIXTURE_PROJECT', b'ASY-336-C', b'ASY-315-C',
                     b'force_authenticate', b'is_superuser', b'asysia_admin', b'asysia_denied',
                     b'asysia_test', b'TEST_DB_PASSWORD', b'TEST_ADMIN_PASSWORD',
                     b'integration_test/', b'fixture_wsgi', b'RELEASE_CANARY',
                     b'StaticSnapshotSource', b'synthetic_lead_time', b'BEGIN PRIVATE KEY')
        with ZipFile(self.wheel) as wheel, tarfile.open(self.sdist) as archive:
            data = [wheel.read(name) for name in wheel.namelist()]
            data.extend(archive.extractfile(item).read() for item in archive if item.isfile())
        for marker in forbidden:
            with self.subTest(marker=marker):
                self.assertFalse(any(marker in content for content in data))

    def test_clean_install_and_rebuild_from_sdist(self):
        base = self.dist.parent
        env = dict(os.environ, PIP_NO_INDEX='1', PIP_DISABLE_PIP_VERSION_CHECK='1',
                   PIP_CONFIG_FILE=os.devnull, SOURCE_DATE_EPOCH='1704067200')
        env.pop('PYTHONPATH', None)

        def run(*args):
            result = subprocess.run(args, cwd=base, env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

        rebuilt = base / 'rebuilt'
        run(sys.executable, '-I', '-m', 'pip', 'wheel', '--no-index', '--no-cache-dir',
            '--no-build-isolation', '--no-deps', '-w', rebuilt, self.sdist)
        wheel, = rebuilt.glob('*.whl')
        with ZipFile(self.wheel) as direct, ZipFile(wheel) as indirect:
            self.assertEqual(set(direct.namelist()), set(indirect.namelist()))
            for name in direct.namelist():
                self.assertEqual(direct.read(name), indirect.read(name), name)

        smoke = base / 'smoke.py'
        shutil.copyfile(self.root / 'tests' / 'installed_smoke.py', smoke)
        for index, artifact in enumerate((self.wheel, wheel)):
            target = base / f'clean-{index}'
            run(sys.executable, '-I', '-m', 'venv', target)
            python = target / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')
            run(python, '-I', '-m', 'pip', 'install', '--no-index', '--no-deps',
                '--no-cache-dir', artifact)
            run(python, '-I', '-m', 'pip', 'check')
            run(python, '-I', smoke)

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
