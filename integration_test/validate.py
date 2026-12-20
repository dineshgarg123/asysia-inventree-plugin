"""Offline preflight. Compose config does not contact the Docker daemon."""
import ast
import json
import os
from pathlib import Path
import subprocess

root = Path(__file__).resolve().parent
env = dict(os.environ, TEST_ADMIN_PASSWORD='placeholder', TEST_DB_PASSWORD='placeholder')
config = json.loads(subprocess.check_output(
    ['docker', 'compose', '-f', 'compose.yaml', 'config', '--format', 'json'],
    cwd=root, env=env))
project = 'asysia-inventree-test'
assert config['name'] == project
services = config['services']
assert set(services) == {'web', 'worker', 'db', 'cache', 'proxy'}
assert services['web']['image'] == services['worker']['image']
assert config['networks']['backend']['internal']
for group in ('networks', 'volumes'):
    for item in config[group].values():
        assert not item.get('external') and item['name'].startswith(project + '_')
for name, service in services.items():
    assert not service.get('container_name') and not service.get('network_mode')
    if name != 'proxy':
        assert not service.get('ports') and set(service['networks']) == {'backend'}
    assert int(service['mem_limit']) > 0 and float(service['cpus']) > 0
port, = services['proxy']['ports']
assert (port['host_ip'], str(port['published']), port['target']) == ('127.0.0.1', '18419', 80)
for script in root.glob('*.py'):
    ast.parse(script.read_text(), filename=str(script))
print(project, 'validated:', len(services), 'services,',
      sum(int(s['mem_limit']) for s in services.values()) // 2**20, 'MiB,',
      sum(float(s['cpus']) for s in services.values()), 'CPUs')
