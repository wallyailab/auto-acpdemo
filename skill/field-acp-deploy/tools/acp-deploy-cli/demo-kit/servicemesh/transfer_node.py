"""One-shot internal transfer. Both endpoints come from SSH."""
import hashlib
import os
from pathlib import Path
import socket
import ssl
import subprocess
import sys
import tempfile
import time


def receive(master, worker, cache, destination):
    os.umask(0o077)
    cache, destination = Path(cache), Path(destination)
    cache.parent.mkdir(parents=True, exist_ok=True)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=str(cache.parent)) as tmp, socket.socket() as sock:
        key, cert = tmp+"/key", tmp+"/cert"
        subprocess.run(["openssl","req","-x509","-newkey","rsa:2048","-nodes","-days","1",
                        "-subj","/CN=mesh-transfer","-keyout",key,"-out",cert],
                       stderr=subprocess.DEVNULL, check=True)
        server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        server.load_cert_chain(cert,key)
        sock.bind((master,0))
        sock.listen(1)
        sock.settimeout(60)
        pin = hashlib.sha256(ssl.PEM_cert_to_DER_cert(Path(cert).read_text())).hexdigest()
        print(sock.getsockname()[1], pin, flush=True)
        incoming, address = sock.accept()
        if address[0] != worker:
            raise ValueError("unexpected transfer source")
        incoming.settimeout(120)

        with server.wrap_socket(incoming,server_side=True) as stream, open(tmp+"/archive","wb") as out:
            with stream.makefile("rb") as src:
                header = src.read(8)
                if len(header) != 8:
                    raise ValueError("Missing length")
                remaining = int.from_bytes(header,"big")
                if not 0 < remaining <= 4 * 1024**3:
                    raise ValueError("Unexpected archive size")
                while remaining:
                    block = src.read(min(1024*1024, remaining))
                    if not block:
                        raise ValueError("Incomplete transfer")

                    out.write(block)
                    remaining -= len(block)
            out.flush()
            os.replace(tmp+"/archive",str(cache))
            link = tmp+"/plugin"
            os.link(str(cache),link)
            os.replace(link,str(destination))
            stream.sendall(b"1")


def send(master, port, pin, path):
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE  # Pin the ephemeral DER certificate received over SSH.
    with socket.create_connection((master,int(port)),timeout=120) as sock, ctx.wrap_socket(sock) as stream:
        if hashlib.sha256(stream.getpeercert(binary_form=True)).hexdigest() != pin:
            raise ValueError("Mesh transfer certificate mismatch")
        started = time.time()
        stream.sendall(os.stat(path).st_size.to_bytes(8,"big"))
        with open(path,"rb") as src:
            for block in iter(lambda: src.read(1024*1024),b""):
                stream.sendall(block)
        if stream.recv(1) != b"1":
            raise ValueError("No receiver acknowledgement")
        print(started, time.time(), os.stat(path).st_size, flush=True)


if __name__ == "__main__":
    {"send":send, "receive":receive}[sys.argv[1]](*sys.argv[2:])
