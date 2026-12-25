"""Run only in the Linux cloud terminal; installs a dedicated remote MongoDB container."""
import os
from pathlib import Path
import shutil
import socket
import subprocess
import time


def run(arguments, label, timeout=300):
    """Report bounded stage progress without printing credential-bearing arguments."""
    started = time.monotonic()
    print('[INFO] ' + label + ': started', flush=True)
    with subprocess.Popen(arguments) as process:
        next_report = started + 15
        while process.poll() is None:
            now = time.monotonic()
            if now - started > timeout:
                process.kill()
                process.wait()
                raise RuntimeError('stage timeout')
            if now >= next_report:
                print('[INFO] ' + label + ': waiting ' + str(int(now-started)) + 's', flush=True)
                next_report = now + 15
            time.sleep(1)
        if process.returncode:
            raise RuntimeError('stage failed')
    print('[INFO] ' + label + ': completed', flush=True)


def install_bundle(bundle):
    """Validate ownership, preserve credentials/data, start MongoDB and test authenticated CRUD."""
    target = Path('/home/ubuntu/zhanggui-mongodb')
    if os.name != 'posix' or not Path('/proc/cpuinfo').exists() or target.resolve() != target:
        raise RuntimeError('Run in the Linux server cloud terminal')
    allowed = {'compose.yaml', '.env', 'initialize.js'}
    if set(bundle['files']) != allowed:
        raise ValueError('Invalid deployment files')
    marker = target / '.deployment-id'
    existing = target.exists() and any(target.iterdir())
    if existing and (not marker.is_file() or marker.is_symlink()
                     or marker.read_text() != bundle['deployment_id']):
        raise RuntimeError('Existing deployment differs; nothing overwritten')
    for name in allowed:
        path = target / name
        if path.is_symlink() or path.resolve().parent != target:
            raise RuntimeError('Unexpected file path')
        if path.exists() and path.read_text(encoding='utf-8') != bundle['files'][name]:
            raise RuntimeError('Existing configuration differs; nothing overwritten')
    if 'avx' not in Path('/proc/cpuinfo').read_text():
        raise RuntimeError('MongoDB requires an AVX capable CPU')
    if shutil.disk_usage(target.parent).free < 3 * 1024**3:
        raise RuntimeError('Need at least 3 GiB free disk')
    if not existing:
        with socket.socket() as probe:
            probe.bind(('0.0.0.0', 27017))
        found = subprocess.run(['sudo', 'docker', 'container', 'inspect', 'zhanggui-mongodb'],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if found.returncode == 0:
            raise RuntimeError('Container name already exists; nothing overwritten')
    run(['sudo','systemctl','enable','--now','docker'], 'Docker service', 60)
    run(['sudo','docker','compose','version'], 'Compose check', 30)
    target.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(target, 0o700)
    marker.write_text(bundle['deployment_id'], encoding='utf-8')
    os.chmod(marker, 0o600)
    for name, content in bundle['files'].items():
        path = target / name
        path.write_text(content, encoding='utf-8')
        os.chmod(path, 0o600 if name == '.env' else 0o644)
    compose = ['sudo','docker','compose','--project-directory',str(target),
               '--env-file',str(target/'.env'),'-f',str(target/'compose.yaml')]
    run(compose + ['config','--quiet'], 'Compose configuration', 30)
    image = 'mongo:8.0'
    found = subprocess.run(['sudo','docker','image','inspect',image],
                           stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    if found.returncode:
        for source in ('mirror.ccs.tencentyun.com/library/mongo:8.0', image):
            try:
                run(['sudo','docker','pull',source], 'Download MongoDB image', 900)
            except RuntimeError:
                print('[WARNING] Registry unavailable; trying next source.', flush=True)
                continue
            if source != image:
                run(['sudo','docker','tag',source,image], 'Tag MongoDB image', 30)
            break
        else:
            raise RuntimeError('Image download failed; rerun the same installer to resume')
    run(compose + ['up','-d','--pull','never','--wait','--wait-timeout','240'],
        'Start MongoDB and wait for health', 300)
    # Credentials are read inside the container, not supplied in argv or echoed.
    verify = '''
const a = db.getSiblingDB(process.env.MONGO_APP_DATABASE);
if (!a.auth(process.env.MONGO_APP_USERNAME, process.env.MONGO_APP_PASSWORD).ok) quit(2);
const id = new ObjectId();
a.getCollection('_deployment_probe').insertOne({_id:id, purpose:'connection-check'});
if (!a.getCollection('_deployment_probe').findOne({_id:id})) quit(3);
if (a.getCollection('_deployment_probe').deleteOne({_id:id}).deletedCount !== 1) quit(4);
print('[INFO] Application authentication and isolated write/read/delete: PASS');
'''
    run(compose + ['exec','-T','mongodb','mongosh','--quiet','--eval',verify],
        'Verify application connection', 30)
    anonymous = '''
let denied = false;
try { db.getSiblingDB(process.env.MONGO_APP_DATABASE).getCollectionNames(); }
catch (e) { denied = e.code === 13; }
if (!denied) quit(5);
print('[INFO] Anonymous collection access rejected: PASS');
'''
    run(compose + ['exec','-T','mongodb','mongosh','--quiet','--eval',anonymous],
        'Verify authentication requirement', 30)
    run(compose + ['ps'], 'Container status', 30)
    print('[INFO] SERVER MONGODB INSTALLATION COMPLETE. Client connectivity still needs verification.', flush=True)
    print('[INFO] Server port: 27017; database: zhanggui; credentials are stored in the private .env file.', flush=True)
