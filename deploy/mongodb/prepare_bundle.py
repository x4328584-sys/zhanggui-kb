"""Prepare a private copy/paste bundle; does not install or start a database locally."""
import argparse
import base64
import gzip
import hashlib
import ipaddress
import json
from pathlib import Path
import secrets
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
DEPLOY = Path(__file__).resolve().parent


def prepare(server_ip: str) -> Path:
    """Keep credentials stable across retries, produce a checksum-verified cloud-terminal installer."""
    ipaddress.IPv4Address(server_ip)
    private = ROOT / '.local' / 'mongodb-deploy'
    private.mkdir(parents=True, exist_ok=True)
    saved = private / 'credentials.json'
    if saved.exists():
        credentials = json.loads(saved.read_text(encoding='utf-8'))
    else:
        credentials = {'deployment_id': str(uuid4()), 'root_password': secrets.token_hex(32),
                       'app_password': secrets.token_hex(32)}
        saved.write_text(json.dumps(credentials), encoding='utf-8')
    env = ('MONGO_INITDB_ROOT_USERNAME=mongo_admin\n'
           f'MONGO_INITDB_ROOT_PASSWORD={credentials["root_password"]}\n'
           'MONGO_APP_DATABASE=zhanggui\nMONGO_APP_USERNAME=zhanggui_app\n'
           f'MONGO_APP_PASSWORD={credentials["app_password"]}\n')
    bundle = {'deployment_id': credentials['deployment_id'], 'files': {
        name: (DEPLOY/name).read_text(encoding='utf-8') for name in ('compose.yaml','initialize.js')},
        'installer': (DEPLOY/'server_install.py').read_text(encoding='utf-8')}
    bundle['files']['.env'] = env
    raw = json.dumps(bundle,ensure_ascii=True).encode()
    encoded = base64.b64encode(gzip.compress(raw)).decode()
    digest = hashlib.sha256(raw).hexdigest()
    command = f'''python3 - <<'ZHANGGUI_MONGODB_INSTALL'
import base64, gzip, hashlib, json, traceback
raw = gzip.decompress(base64.b64decode('{encoded}'))
if hashlib.sha256(raw).hexdigest() != '{digest}':
    raise SystemExit('Copied command is incomplete or changed')
bundle = json.loads(raw)
namespace = {{'__name__':'mongodb_server_installer'}}
exec(compile(bundle['installer'], 'mongodb_server_install.py', 'exec'), namespace)
try:
    namespace['install_bundle'](bundle)
except Exception as error:
    locations = ' -> '.join(f'{{f.name}}:{{f.lineno}}' for f in traceback.extract_tb(error.__traceback__))
    print('[ERROR] Installation failed:', type(error).__name__, locations)
    raise SystemExit(1)
ZHANGGUI_MONGODB_INSTALL
'''
    target = private / '服务器安装MongoDB.txt'
    target.write_text(command, encoding='utf-8', newline='\n')
    # Pending settings are not enabled until the authenticated remote check succeeds.
    (private/'client.env').write_text(
        f'MONGODB_URI=mongodb://zhanggui_app:{credentials["app_password"]}@{server_ip}:27017/'
        'zhanggui?authSource=zhanggui&directConnection=true&retryWrites=false\n'
        'MONGODB_DATABASE=zhanggui\nMONGODB_COLLECTION=kb002\n', encoding='utf-8')
    print('[INFO] Server installer ready:',target)
    print('[INFO] Pending remote client settings prepared; project .env unchanged. No local database installed.')
    return target


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--server-ip',required=True)
    prepare(parser.parse_args().server_ip)
