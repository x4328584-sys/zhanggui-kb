"""使用腾讯云自动化助手返回的加密回执，连接固定的四个远端应用。"""
import argparse
import asyncio
import base64
from hashlib import sha256
import ipaddress
from pathlib import Path
import re

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding

from bundle import PRIVATE
from channel import serve


def folder(instance):
    if not re.fullmatch(r"ins-[a-z0-9]{8,20}",instance) or instance == "ins-6y5r8dzc":
        raise ValueError("wrong instance")
    directory = PRIVATE/instance
    if not (directory/"receipt.key").is_file():
        raise ValueError("unknown instance")
    return directory


def unpack(directory, line):
    prefix, server, blob = line.strip().split(".")
    if prefix != "ZG1":
        raise ValueError("bad receipt")
    cert = base64.b64decode(server,validate=True)
    private = serialization.load_pem_private_key((directory/"receipt.key").read_bytes(), password=None)
    result = private.decrypt(base64.b64decode(blob,validate=True), padding.OAEP(
        mgf=padding.MGF1(algorithm=hashes.SHA256()),algorithm=hashes.SHA256(),label=None))
    if result[32:] != sha256(cert).digest()+directory.name.encode():
        raise ValueError("receipt does not match this instance")
    x509.load_pem_x509_certificate(cert)
    return result[:32], cert


def configure(directory, receipt):
    # Only import the result from the matching authenticated console task.
    lines = [x.strip() for x in receipt.read_text(encoding="utf-8-sig").splitlines() if x.startswith("ZG1.")]
    if len(lines)!=1:
        raise ValueError("expected one receipt")
    seed, cert = unpack(directory, lines[0])
    for filename, content in [("server.crt",cert),("receipt.txt",lines[0].encode())]:
        p = directory/filename
        if p.exists():
            if filename == "receipt.txt" and unpack(directory, p.read_text()) == (seed,cert):
                continue
            if p.read_bytes()!=content:
                raise RuntimeError("pinned identity changed")
        else:
            with p.open("xb") as file:
                file.write(content)


if __name__ == "__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--instance",required=True)
    parser.add_argument("--host",required=True)
    parser.add_argument("--receipt",type=Path)
    options=parser.parse_args()
    directory=folder(options.instance)
    host=ipaddress.IPv4Address(options.host)
    if not host.is_global or host.is_multicast or str(host) in ("119.45.225.240","119.45.243.238"):
        raise SystemExit("Only use the verified replacement CVM public address.")
    if options.receipt:
        configure(directory,options.receipt)
    _,cert=unpack(directory,(directory/"receipt.txt").read_text())
    if cert!=(directory/"server.crt").read_bytes():
        raise SystemExit("Server certificate mismatch")
    asyncio.run(serve(directory,str(host)))
