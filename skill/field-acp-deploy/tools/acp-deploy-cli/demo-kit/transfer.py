"""Per-job process limits and append-only duration evidence."""
import fcntl, json, os, time
from contextlib import contextmanager
from pathlib import Path

def record(folder, name, kind, start, **more):
    row=dict(component=name,activity=kind,started=start,finished=time.time(),**more)
    with (Path(folder)/'operations.jsonl').open('a') as f:
        fcntl.flock(f,fcntl.LOCK_EX)
        f.write(json.dumps(row)+'\n')

@contextmanager
def slot(folder,name,kind='push',limit=2):
    folder=Path(folder)
    start=time.time()
    while True:
        for n in range(limit):
            lock=(folder/f'{kind}-{n}.lock').open('a')
            try:
                fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
                break
            except BlockingIOError:
                lock.close()
        else:
            time.sleep(.15)
            continue
        break
    with lock:
        record(folder,name,kind+'-queue',start)
        start=time.time()
        ok=False
        try:
            yield
            ok=True
        finally:
            record(folder,name,kind,start,success=ok)
