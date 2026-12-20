"""Run under a fresh interpreter with only the built ASYSIA wheel installed."""
from datetime import date
from importlib.metadata import distribution
from importlib.util import find_spec
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest

from asysia_inventory import InventoryPeriod
from asysia_inventory.history_provider import authorized_snapshot_provider
from asysia_inventory.inventree_adapter import AuthorizedSnapshot, PartSnapshot


class InstalledPlugin(unittest.TestCase):
    def test_isolated_wheel(self):
        self.assertNotEqual(sys.prefix, sys.base_prefix)
        for package in ('integration_test', 'optional_plugin', 'asysia_inventory',
                        'asysia_inventree_plugin'):
            spec = find_spec(package)
            if package in ('integration_test', 'optional_plugin'):
                self.assertIsNone(spec)
            else:
                self.assertTrue(Path(spec.origin).resolve().is_relative_to(Path(sys.prefix).resolve()))
        dist = distribution('asysia-inventree-plugin')
        self.assertEqual(dist.version, '0.1.0b1')
        self.assertFalse(dist.requires)
        entry, = dist.entry_points.select(group='inventree_plugins')
        self.assertEqual(entry.name, 'asysia_inventory')
        self.assertTrue(callable(authorized_snapshot_provider))

        # Supply only host interfaces. The entry point and both ASYSIA packages
        # must resolve directly from the installed distribution.
        settings = SimpleNamespace()

        class View:
            @classmethod
            def as_view(cls, **options):
                def dispatch(request, **params):
                    view = cls()
                    for name, value in options.items():
                        setattr(view, name, value)
                    return view.get(request, **params)
                return dispatch

        sys.modules.update({
            'django.conf': SimpleNamespace(settings=settings),
            'django.urls': SimpleNamespace(path=lambda route, view, name: (name, view)),
            'plugin': SimpleNamespace(InvenTreePlugin=type('Plugin', (), {})),
            'plugin.mixins': SimpleNamespace(UrlsMixin=type('UrlsMixin', (), {})),
            'rest_framework.views': SimpleNamespace(APIView=View),
            'rest_framework.response': SimpleNamespace(Response=lambda data=None, status=200,
                headers=None: SimpleNamespace(data=data, status_code=status, headers=headers)),
        })
        plugin = entry.load()
        self.assertEqual(plugin.VERSION, dist.version)
        self.assertEqual(plugin.AUTHOR, dist.metadata['Author'])
        self.assertEqual(plugin.SLUG, 'asysia-inventory')
        routes = dict(plugin.URLS)
        self.assertEqual(set(routes), {'prediction', 'projection'})
        user = SimpleNamespace(is_active=True, is_authenticated=True)
        request = SimpleNamespace(user=user, method='GET')
        day = date(2026, 1, 1)
        snapshot = PartSnapshot(7, day, 120, (0,) * 28 + (15, 10),
                                (InventoryPeriod(day, 1),), 2)
        for name, view in routes.items():
            settings.ASYSIA_AUTHORIZED_SNAPSHOT = None
            self.assertEqual(view(request, part_id=7).status_code, 503)
            settings.ASYSIA_AUTHORIZED_SNAPSHOT = lambda caller, pk: AuthorizedSnapshot(
                caller, frozenset({9}), snapshot)
            self.assertEqual(view(request, part_id=8).status_code, 404)
            result = view(request, part_id=7)
            self.assertEqual(result.status_code, 200)
            self.assertEqual(result.headers['Cache-Control'], 'private, no-store')
            self.assertEqual(result.data['projected_balance'], ((day, 119),))
            if name == 'prediction':
                self.assertEqual(result.data['baseline_safety_stock'], 8)
                self.assertEqual(result.data['predictive_safety_stock'], 14)


if __name__ == '__main__':
    unittest.main()
