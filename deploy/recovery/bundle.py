"""制作腾讯云自动化助手 Linux 部署文件，只打包白名单源码与两把公钥。"""
import argparse
from base64 import b64encode
import datetime as dt
import gzip
from hashlib import sha256
import json
from pathlib import Path
import re
import textwrap

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID, ExtendedKeyUsageOID

HERE = Path(__file__).resolve().parent
DEPLOY = HERE.parent
PRIVATE = DEPLOY.parent/".local/recovery"
ALLOWED = {"mineru": ("Dockerfile","compose.yaml",".dockerignore"),
           "minio": ("Dockerfile","compose.yaml",".dockerignore","initialize.py"),
           "milvus": ("compose.yaml","server_install.py"),
           "mongodb": ("compose.yaml","initialize.js","server_install.py")}


def local_key(path):
    if not path.exists():
        key = rsa.generate_private_key(public_exponent=65537,key_size=3072)
        with path.open("xb") as f:
            f.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                     serialization.NoEncryption()))
    return serialization.load_pem_private_key(path.read_bytes(),password=None)


def certificate(key, server=False):
    name = "zhanggui.internal" if server else "zhanggui-client"
    cn = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME,name)])
    now = dt.datetime.now(dt.timezone.utc)
    usage = ExtendedKeyUsageOID.SERVER_AUTH if server else ExtendedKeyUsageOID.CLIENT_AUTH
    builder = (x509.CertificateBuilder().subject_name(cn).issuer_name(cn)
        .public_key(key.public_key()).serial_number(x509.random_serial_number())
        .not_valid_before(now-dt.timedelta(days=1)).not_valid_after(now+dt.timedelta(days=825))
        .add_extension(x509.BasicConstraints(ca=False,path_length=None),critical=True)
        .add_extension(x509.ExtendedKeyUsage([usage]),critical=False)
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(name)]),critical=False))
    return builder.sign(key,hashes.SHA256()).public_bytes(serialization.Encoding.PEM)


def sources(directory):
    directory.mkdir(mode=0o700,exist_ok=True,parents=True)
    client = local_key(directory/"client.key")
    cert = directory/"client.crt"
    if not cert.exists():
        cert.write_bytes(certificate(client))
    if x509.load_pem_x509_certificate(cert.read_bytes()).public_key() != client.public_key():
        raise RuntimeError("Client key mismatch")
    public = local_key(directory/"receipt.key").public_key()
    files = {"client.crt":cert.read_text(), "receipt.pub":public.public_bytes(
        serialization.Encoding.PEM,serialization.PublicFormat.SubjectPublicKeyInfo).decode()}
    for name in ("install.py","settings.py","channel.py"):
        files[name] = (HERE/name).read_text(encoding="utf-8")
    for component, names in ALLOWED.items():
        folder = DEPLOY if component=="mineru" else DEPLOY/component
        for name in names:
            path = folder/name
            if path.is_symlink() or path.resolve().parent != folder:
                raise ValueError("Unexpected deployment file")
            files[component+"/"+name] = path.read_text(encoding="utf-8")
    return files


def render(instance, directory):
    if not re.fullmatch(r"ins-[a-z0-9]{8,20}",instance) or instance == "ins-6y5r8dzc":
        raise ValueError("Require the newly created instance ID")
    files = sources(directory)
    payload = json.dumps(files, ensure_ascii=False, sort_keys=True).encode()
    encoded = b64encode(gzip.compress(payload,mtime=0)).decode()
    script = """#!/bin/bash
set -eu
umask 077
python3 - <<'ZG_LINUX_JOB'
import base64,gzip,hashlib,json,os,subprocess,sys,tempfile
from pathlib import Path
payload = gzip.decompress(base64.b64decode('''
""" + "\n".join(textwrap.wrap(encoded, 100)) + """
'''))
if hashlib.sha256(payload).hexdigest() != 'DIGEST':
    raise SystemExit("Payload truncated or changed")
if os.getuid()!=0 or Path('/var/lib/cloud/data/instance-id').read_text().strip()!='HOSTID':
    raise SystemExit("Wrong instance or execution user")
with tempfile.TemporaryDirectory(prefix='zg-install-') as d:
    base = Path(d)
    for name,content in json.loads(payload).items():
        path = (base/name).resolve()
        if not path.is_relative_to(base):
            raise SystemExit('Rejected path')
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    import time,re
    count, last = 0, time.monotonic()
    with subprocess.Popen([sys.executable,'-u',str(base/'install.py'),'HOSTID'], cwd=d,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as proc:
        for raw in proc.stdout:
            line = raw.decode(errors='replace').strip()
            if line.startswith('ZG1.') and re.fullmatch(r'ZG1[.][a-zA-Z0-9+/=]+[.][a-zA-Z0-9+/=]+',line):
                print(line,flush=True)
            elif line.startswith('[ERROR]') and re.match(r'^.ERROR. [a-zA-Z]+Error ',line):
                print(line[:250],flush=True)
            elif re.search(r'Permission denied|port is already allocated|manifest unknown|TLS handshake timeout|context deadline exceeded|no space left on device|connection refused|i/o timeout|no matching distribution|failed to resolve|no such host|network is unreachable|unauthorized|no matching manifest',line,re.I) and count < 115:
                count+=1
                hint=re.search(r'Permission denied|port is already allocated|manifest unknown|TLS handshake timeout|context deadline exceeded|no space left on device|connection refused|i/o timeout|no matching distribution|failed to resolve|no such host|network is unreachable|unauthorized|no matching manifest',line,re.I)
                print('[WARN] stage',count,hint[0],flush=True)
            elif count < 110 and (line.startswith('[INFO]') or time.monotonic()-last > 60):
                last = time.monotonic()
                count += 1
                print('[INFO] stage',count,line[:94] if line.startswith('[INFO]') else 'in progress',flush=True)
        sys.exit(proc.wait())
ZG_LINUX_JOB
"""
    script = script.replace("'HOSTID'", repr(instance)).replace("'DIGEST'",repr(sha256(payload).hexdigest()))
    if len(b64encode(script.encode())) > 65536 or "PRIVATE KEY" in payload.decode():
        raise ValueError("Invalid TAT bundle")
    return script


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--instance", required=True)
    args = parser.parse_args()
    directory = PRIVATE/args.instance
    job = render(args.instance, directory)
    target = directory/"install-linux.txt"
    target.write_text(job,encoding="utf-8",newline="\n")
    print("[INFO] Linux job",target,"bytes",len(job.encode()))
