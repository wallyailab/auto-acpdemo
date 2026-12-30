"""Fetch a 4.4 archive over the internal object-store hop, restricting redirect targets."""
import hashlib
import os
import re
import subprocess
import sys
from urllib.parse import urlsplit

def fetch(url, dest):
    def curl(*args, **kw):
        return subprocess.check_output(["curl","-q","-fsS","--retry","2","--max-time","850", *args], **kw).decode()
    origin = urlsplit(url)
    if origin.scheme != "https" or not origin.path.startswith("/example-bucket/"):
        raise ValueError("Unrecognized package origin")
    # curl -f 处理下载失败，不再发 HEAD 或重读文件。
    redirect = curl("-o",dest,"-w","%{redirect_url}",url)
    if redirect:
        target = urlsplit(redirect)
        if (target.scheme,target.netloc) not in {
            ("http","object-internal.invalid"), ("https","object-public.invalid")
        } or target.path != origin.path or re.search(r'[\s"\\]', redirect):
            raise ValueError("Unexpected object store redirect")
        if curl("-o",dest,"-w","%{redirect_url}","-K","-",input=('url = "' + redirect + '"\n').encode()):
            raise ValueError("Unexpected second redirect")

if __name__ == "__main__":
    fetch(*sys.argv[1:])
