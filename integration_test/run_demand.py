"""Approval-only host runner. Never builds, starts, stops or copies into containers."""
import argparse
import json
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]
PROJECT = 'asysia-inventree-test'


def running(service):
    ids = subprocess.check_output([
        'docker', 'ps', '-q', '--no-trunc',
        '--filter', f'label=com.docker.compose.project={PROJECT}',
        '--filter', f'label=com.docker.compose.service={service}',
    ], text=True).split()
    if len(ids) != 1:
        raise RuntimeError(f'Expected exactly one running test {service}')
    return ids[0]


def payload(mode, address):
    # Load this checkout in a private module namespace in the shell process.
    code = ['import sys, types', "pkg = types.ModuleType('fixture336')",
            "pkg.__path__ = []", "sys.modules['fixture336'] = pkg"]
    for name in ('baseline', 'inventree_adapter', 'history'):
        source = (ROOT / 'asysia_inventory' / (name + '.py')).read_text()
        code.extend([f"mod = types.ModuleType('fixture336.{name}')",
                     "mod.__package__ = 'fixture336'", 'sys.modules[mod.__name__] = mod',
                     f'exec({source!r}, mod.__dict__)'])
    fixture = (ROOT / 'integration_test/demand_fixture.py').read_text()
    code.append(fixture.replace('from asysia_inventory.', 'from fixture336.'))
    code.append(f'run({PROJECT!r}, {mode!r}, {address!r})')
    return '\n'.join(code)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('mode', choices=['verify', 'apply-336'])
    mode = parser.parse_args().mode
    web, db = running('web'), running('db')
    image = subprocess.check_output(['docker', 'inspect', '-f', '{{.Config.Image}}', web],
                                    text=True).strip()
    if image != 'asysia-inventree-test-local:1.7.7':
        raise RuntimeError('Unexpected web image')
    networks = json.loads(subprocess.check_output(
        ['docker', 'inspect', '-f', '{{json .NetworkSettings.Networks}}', db]))
    address = networks[PROJECT + '_backend']['IPAddress']
    if not address:
        raise RuntimeError('Missing isolated PostgreSQL address')
    subprocess.run(['docker', 'exec', '-i', web, 'python', '-B',
                    'src/backend/InvenTree/manage.py', 'shell', '-c',
                    'import sys; exec(sys.stdin.read(), {})'],
                   input=payload(mode, address), text=True, check=True)


if __name__ == '__main__':
    main()
