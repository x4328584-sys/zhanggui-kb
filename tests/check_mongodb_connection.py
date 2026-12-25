"""Explicit real remote MongoDB verification, with optional activation after success only."""
import argparse
from datetime import datetime, timezone
from pathlib import Path
import shutil
import sys
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from dotenv import dotenv_values
from pymongo import MongoClient


def verify_and_activate(activate=False):
    """Write/read/delete only a unique probe record, never business history; optionally activate config."""
    settings = dotenv_values(ROOT/'.local/mongodb-deploy/client.env')
    uri = settings.get('MONGODB_URI')
    if not uri:
        raise ValueError('No pending server configuration')
    with MongoClient(uri,serverSelectionTimeoutMS=5000,connectTimeoutMS=5000,
                     socketTimeoutMS=5000,timeoutMS=10000) as client:
        client.admin.command('ping')
        probe = client[settings['MONGODB_DATABASE']]['_deployment_probe']
        identifier = 'client-' + str(uuid4())
        try:
            probe.insert_one({'_id':identifier,'purpose':'connection-check'})
            if not probe.find_one({'_id':identifier}):
                raise RuntimeError('Probe read failed')
        finally:
            probe.delete_one({'_id':identifier})
    print('PASS: remote MongoDB authenticated write/read/delete')
    if activate:
        env_file = ROOT/'.env'
        previous = env_file.read_text(encoding='utf-8-sig') if env_file.exists() else ''
        if env_file.exists():
            stamp = datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S%f')
            shutil.copy2(env_file, ROOT/'.local/mongodb-deploy'/f'project-env-before-{stamp}.bak')
        retained = [line for line in previous.splitlines()
                    if line.split('=',1)[0].strip() not in settings]
        result = '\n'.join(retained).rstrip() + '\n\n# Remote Docker MongoDB\n'
        result += ''.join(f'{key}={value}\n' for key,value in settings.items())
        env_file.write_text(result,encoding='utf-8')
        print('PASS: project .env updated; restart the web service to apply')


if __name__ == '__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--activate-env',action='store_true')
    args=parser.parse_args()
    try:
        verify_and_activate(args.activate_env)
    except Exception as error:
        print('FAIL:',type(error).__name__,'(credentials and exception details omitted)')
        raise SystemExit(1)
