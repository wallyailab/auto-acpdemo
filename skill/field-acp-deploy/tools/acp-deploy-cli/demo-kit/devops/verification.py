"""Record intent before dispatch. Resume only the exact build for the current run."""

import copy
import hashlib
import json
import re
import time
import subprocess
from run_progress import read, write, now
from devops.catalog import hub_ref


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()[:24]


def succeeded(obj):
    return next(
        (
            c["status"]
            for c in obj.get("status", {}).get("conditions", [])
            if c.get("type") == "Succeeded"
        ),
        "Unknown",
    )


def live_digest(cluster, url, revision):
    # The Harbor API uses the tag; the deployment must use its immutable digest.
    from devops.demo import source

    code = (
        source("connect")
        + """
host,revision=json.load(sys.stdin)
api=client('http://'+host+'/api/v2.0',read('harbor-password','HARBOR_ADMIN_PASSWORD'))
digest=api('GET','/projects/java-board/repositories/app/artifacts/'+revision).json()['digest']
deployment=json.loads(kub('get','deployment','java-board','-o','json'))
image,=[c['image'] for c in deployment['spec']['template']['spec']['containers'] if c['name']=='app']
if image!=host+'/java-board/app@'+digest:
    raise ValueError('Harbor and deployment digest differ')
print(digest)
"""
    )
    digest = cluster.python(code, [cluster.harbor, revision]).strip()
    if not re.fullmatch("sha256:[0-9a-f]{64}", digest):
        raise ValueError("Harbor 摘要异常")
    if (
        json.loads(cluster.ssh("curl -fsS --max-time 10 " + url + "version"))["commit"]
        != revision
    ):
        raise RuntimeError("页面版本与 GitLab 不一致")
    return digest


def get_run(c, name):
    if not re.fullmatch("[a-z0-9][-a-z0-9.]{0,252}", name):
        raise ValueError("非法 PipelineRun 名称")
    command = f"kubectl -n acp-java get pipelinerun {name} --ignore-not-found --request-timeout=10s -o json"
    # Read the same PipelineRun only. Never auto-replay a create, hook or push.
    for attempt in range(4):
        try:
            return json.loads(c.ssh(command) or "{}")
        except subprocess.CalledProcessError as exc:
            if exc.returncode != 255 or attempt == 3:
                raise
            print("SSH interrupted, rechecking", name, flush=True)
            time.sleep(3 * (attempt + 1))


def validate(obj, key, mode, revision):
    labels = obj["metadata"].get("labels", {})
    ref = obj["spec"]["pipelineRef"]
    if (
        labels.get("demo.acp/build") != key
        or labels.get("demo.acp/source") != mode
        or (mode != "hub" and ref.get("name") != "java-board")
        or (mode == "hub" and ref.get("resolver") != "hub")
    ):
        raise ValueError("流水线归属或来源冲突")
    params = {p["name"]: p["value"] for p in obj["spec"]["params"]}
    if params.get("git-revision",params.get("revision")) != revision:
        raise ValueError("流水线提交冲突")


def direct(c, mode, revision, key, path):
    obj = copy.deepcopy(c.runobj)
    meta = obj["metadata"]
    meta.pop("generateName", None)
    meta.setdefault("labels", {}).update(
        {"demo.acp/source": mode, "demo.acp/build": key}
    )
    obj["spec"]["params"][0]["value"] = revision
    if mode == "hub":
        obj["spec"]["pipelineRef"] = hub_ref("pipeline", "java-board", "1.0")
    prior = read(path)
    seq = prior.get("sequence", 0)
    while True:
        name = f"java-{mode}-{key}-{seq}"
        live = get_run(c, name)
        if live:
            validate(live, key, mode, revision)
            if (
                prior.get("name") == name
                and prior.get("uid")
                and prior["uid"] != live["metadata"]["uid"]
            ):
                raise RuntimeError("PipelineRun 已被替换")
            if succeeded(live) == "False":
                seq += 1
                continue
        elif prior.get("name") == name and prior.get("uid"):
            raise RuntimeError("已记录的 PipelineRun 不存在，先核对集群记录")
        else:
            meta["name"] = name
            write(
                path, dict(name=name, sequence=seq, commit=revision, status="CREATING")
            )
            live = json.loads(
                c.ssh("kubectl -n acp-java create -f - -o json", json.dumps(obj))
            )
            validate(live, key, mode, revision)
        write(
            path,
            dict(
                prior if prior.get("name") == name else {},
                name=name,
                uid=live["metadata"]["uid"],
                sequence=seq,
                commit=revision,
            ),
        )
        return live


def triggered(c, mode, revision, key, path):
    # Preserve the unique trigger token when reconnecting after an ambiguous response.
    from devops.demo import remote_source

    prior = read(path)
    token = prior.get("token") or fingerprint([key, mode, c.attempt])
    if not prior:
        if mode == "webhook":
            c.ssh(
                "kubectl -n acp-java wait --for=condition=Ready eventlistener/java-push --timeout=180s"
            )
        write(path, dict(token=token, status="REQUESTED", commit=revision))
        if mode == "webhook":
            code = (
                remote_source()
                + """
url,token=json.load(sys.stdin)
api=gitlab(url)
project=api('GET','/projects/root%2Fjava-board')['id']
base='/projects/'+str(project)+'/hooks'
hook,=[h for h in api('GET',base) if h['url']=='http://el-java-push.acp-java.svc.cluster.local:8080']
api('POST',base+'/'+str(hook['id'])+'/test/push_events')
"""
            )
            c.python(code, [c.git, token])
        else:
            c.ssh(
                "kubectl -n acp-java create job --from=cronjob/java-schedule java-check-"
                + token
            )
    deadline = time.monotonic() + 240
    while time.monotonic() < deadline:
        rows = json.loads(
            c.ssh(
                "kubectl -n acp-java get pipelineruns --request-timeout=10s -o json -l "
                + "demo.acp/source="
                + mode
                + ",demo.acp/check="
                + token
            )
        )["items"]
        if rows:
            if len(rows) != 1:
                raise RuntimeError("同一次验收出现多个触发结果，需核对")
            obj = rows[0]
            validate(obj, key, mode, revision if mode == "webhook" else "main")
            if prior.get("uid") and prior["uid"] != obj["metadata"]["uid"]:
                raise RuntimeError("触发结果已被替换")
            write(
                path,
                dict(
                    prior,
                    token=token,
                    name=obj["metadata"]["name"],
                    uid=obj["metadata"]["uid"],
                    commit=revision,
                ),
            )
            return obj
        time.sleep(3)
    raise TimeoutError("触发结果未知，保留记录，避免重复触发 " + mode)


def check(c, revision, key):
    url = "http://" + c.workers[2] + ":30085/"
    modes = ["direct", "webhook", "schedule", "hub"]
    record = dict(
        run=c.run,
        attemptId=c.attempt,
        commit=revision,
        checks={k: dict(status="NOT_RUN") for k in modes},
    )
    report = c.folder / "verification.json"
    write(report, record)
    for mode in modes if c.full else modes[:1]:
        path = c.folder / "builds" / (key + "-" + mode + ".json")
        entry = record["checks"][mode]
        entry.update(status="RUNNING", started=now())
        write(report, record)
        try:
            obj = (direct if mode in ("direct", "hub") else triggered)(
                c, mode, revision, key, path
            )
            name = obj["metadata"]["name"]
            entry.update(pipelineRun=name, uid=obj["metadata"]["uid"])
            write(report, record)
            deadline = time.monotonic() + 1800
            while succeeded(obj) != "True":
                if succeeded(obj) == "False":
                    if mode in ("schedule", "webhook"):
                        write(path, dict(read(path), status="FAILED"))
                    raise RuntimeError("PipelineRun 失败 " + name)
                if time.monotonic() > deadline:
                    raise TimeoutError(name)
                time.sleep(5)
                obj = get_run(c, name)
                if not obj or obj["metadata"]["uid"] != entry["uid"]:
                    raise RuntimeError("PipelineRun 已消失或被替换")
            results = {r["name"]: r["value"] for r in obj["status"].get("results", [])}
            if results.get("revision") != revision:
                raise RuntimeError("实际检出提交与验收目标不一致")
            # Later acceptance modes can publish different images for the same Git tag.
            # A proven earlier run may be superseded, but the last run must always be live.
            previous = read(path)
            earlier = (
                c.full
                and mode != modes[-1]
                and previous.get("verifiedUID") == entry["uid"]
                and previous.get("verifiedDigest") == results.get("digest")
            )
            if earlier and results.get("digest"):
                entry.update(
                    status="PASS", digest=results["digest"], reverifiedRun=True
                )
            else:
                digest = live_digest(c, url, revision)
                if results.get("digest") != digest:
                    raise RuntimeError("本次构建与 Harbor 摘要不一致")
                entry.update(status="PASS", digest=digest)
                write(
                    path,
                    dict(previous, verifiedUID=entry["uid"], verifiedDigest=digest),
                )
        except Exception as exc:
            entry.update(status="FAILED", errorType=type(exc).__name__)
            raise
        finally:
            entry["finished"] = now()
            write(report, record)
    write(
        c.folder / "java-acceptance.json",
        dict(
            record,
            status="PASS",
            finished=now(),
            url=url,
            pipelineRun=record["checks"]["direct"]["pipelineRun"],
        ),
    )
    print("Java Demo 已就绪", url, flush=True)
    return url
