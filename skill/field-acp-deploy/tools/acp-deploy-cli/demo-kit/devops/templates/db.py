"""Executed on the target master. Credentials never leave the cluster host."""
import base64
import json
import re
import secrets
import subprocess
import sys
import time

NS = "acp-demo-workloads"
LABEL = "acp.autodemo/data-service"
DATABASES = {"gitlab":"gitlabhq_production", "harbor":"registry", "sonarqube":"sonarqube"}


def kubectl(*args, body=None):
    p = subprocess.run(["kubectl","-n",NS,*args],input=json.dumps(body).encode() if body else None,
                       stdout=subprocess.PIPE,stderr=subprocess.PIPE)
    if p.returncode:
        raise RuntimeError("kubectl 操作失败，请在目标集群检查 " + " ".join(args[:3]))
    return json.loads(p.stdout) if p.stdout.strip() else {}


def get(kind, name):
    return kubectl("get",kind,name,"--ignore-not-found","-o","json")


def create(obj):
    kind = obj["kind"]
    name = obj["metadata"]["name"]
    obj["metadata"].update(namespace=NS,labels={LABEL:"managed"})
    current = get(kind,name)
    if current:
        if current["metadata"].get("labels",{}).get(LABEL) != "managed":
            raise RuntimeError("拒绝复用来源未知的对象 "+name)
        if kind == "Secret":
            for key, value in obj["stringData"].items():
                if decode(current).get(key) != value:
                    raise RuntimeError("已有凭据与数据服务不一致 "+name)
        elif current["spec"].get("version") != obj["spec"].get("version") or current["spec"].get("postgresql",{}).get("version") != obj["spec"].get("postgresql",{}).get("version"):
            raise RuntimeError("实例版本冲突 "+name)
        return
    kubectl("create","-f","-","-o","json",body=obj)


def secret(name, values):
    create(dict(apiVersion="v1",kind="Secret",metadata=dict(name=name),stringData=values))


def password(name, keys):
    current = get("secret",name)
    value = decode(current)[keys[0]] if current else secrets.token_hex(12)+"Az9!"
    secret(name,{key:value for key in keys})


def decode(obj):
    return {k:base64.b64decode(v).decode() for k,v in obj.get("data",{}).items()}


def instances(sc):
    resources = dict(requests=dict(cpu="1",memory="2Gi"),limits=dict(cpu="1",memory="2Gi"))
    yield dict(apiVersion="acid.zalan.do/v1",kind="postgresql",metadata=dict(name="demo-pg"),
               spec=dict(teamId="demo",numberOfInstances=1,enablePgpool2=False,enableReadinessProbe=True,
                         spiloRunAsGroup=103,spiloRunAsUser=101,spiloPrivileged=False,
                         spiloAllowPrivilegeEscalation=False,restrictedPsaEnabled=True,
                         postgresql=dict(version="16",parameters={"max_locks_per_transaction":"512"}),
                         volume=dict(size="16Gi",storageClass=sc),resources=resources,
                         users={app:[] for app in DATABASES},databases={db:app for app,db in DATABASES.items()}))
    for app in ("gitlab","harbor"):
        name = "demo-"+app
        yield dict(apiVersion="middleware.alauda.io/v1",kind="Redis",metadata=dict(name=name),
                   spec=dict(arch="sentinel",version="7.2",passwordSecret=name+"-auth",
                             customConfig={"save":"60 10000 300 100 600 1","databases":"16"},
                             replicas=dict(sentinel=dict(master=1,slave=1)),
                             sentinel=dict(replicas=3,passwordSecret=name+"-auth",
                                           monitorConfig={"down-after-milliseconds":"30000","failover-timeout":"180000","parallel-syncs":"1"}),
                             persistent=dict(storageClassName=sc),persistentSize="2Gi",resources=resources))


def ready(obj):
    s = obj.get("status",{})
    return any(s.get(k) in ("Running","Ready") for k in ("PostgresClusterStatus","phase","status","state")) or any(
        c.get("type")=="Ready" and c.get("status")=="True" for c in s.get("conditions",[]))


def matches(meta, name):
    return name in meta.get("labels",{}).values() or any(o["name"]==name for o in meta.get("ownerReferences",[])) or bool(
        re.search(r"(^|[.-])"+re.escape(name)+r"([.-]|$)",meta["name"]))


def connections():
    items = kubectl("get","secret","-o","json")["items"]
    def select(name, fields, service=None, user=None):
        candidates = []
        for obj in items:
            m = obj["metadata"]
            if not matches(m,name) or not set(fields)<=set(obj.get("data",{})):
                continue
            if service and m.get("labels",{}).get("middleware.instance/type") != service:
                continue
            d = decode(obj)
            if not user or d.get("username")==user:
                candidates.append(d)
        if len(candidates)>1:
            raise RuntimeError("连接凭据不唯一 "+name+" "+str(user))
        return candidates[0] if candidates else None
    pg = select("demo-pg",["host","port","username","password"],"PostgreSQL","postgres")
    if not pg:
        return
    result = {}
    for app,db in DATABASES.items():
        account = select("demo-pg",["username","password"],user=app)
        if not account:
            return
        result[app]=dict(host=pg["host"],port=pg["port"],database=db,username=app,
                         password=account["password"],sslmode="enable" if app=="gitlab" else "require")
        if app!="sonarqube":
            redis = select("demo-"+app,["address","masterName","password"],"Redis")
            if not redis:
                return
            result[app+"-redis"]=redis
    return result


def bind(configs, data):
    for app in DATABASES:
        pg=data[app]
        helm=configs[app]["spec"]["helmValues"]
        values=dict(pg)
        if app=="sonarqube":
            values["jdbc-password"]=pg["password"]
            helm["jdbcOverwrite"].update(jdbcUsername=pg["username"],
                jdbcUrl="jdbc:postgresql://{host}:{port}/{database}?sslmode=require&socketTimeout=1500".format(**pg))
        elif app=="harbor":
            helm["database"]["external"].update(host=pg["host"],port=int(pg["port"]),sslmode="require",
                                              username=pg["username"],coreDatabase=pg["database"])
            r=data["harbor-redis"]
            helm["redis"]["external"].update(addr=r["address"],sentinelMasterSet=r["masterName"])
        else:
            global_values=helm["global"]
            global_values["psql"].update(host=pg["host"],port=int(pg["port"]),database=pg["database"],username=pg["username"],sslMode="require")
            r=data["gitlab-redis"]
            nodes=[]
            for endpoint in r["address"].split(","):
                host,port=endpoint.strip().rsplit(":",1)
                nodes.append(dict(host=host,port=int(port)))
            global_values["redis"].update(host=r["masterName"],sentinels=nodes)
            global_values["redis"].pop("port",None)
        secret("harbor-database" if app=="harbor" else app+"-postgresql",values)
        if app!="sonarqube":
            secret(app+"-redis",data[app+"-redis"])


def main():
    configs=json.load(sys.stdin)
    scs=kubectl("get","storageclass","-o","json")["items"]
    defaults=[x["metadata"]["name"] for x in scs if x["metadata"].get("annotations",{}).get("storageclass.kubernetes.io/is-default-class")=="true"]
    if len(defaults)>1:
        raise RuntimeError("多个默认存储类")
    sc=defaults[0] if defaults else "acp-demo-nfs"
    if not any(x["metadata"]["name"]==sc for x in scs):
        raise RuntimeError("缺少可用存储类")
    objects=list(instances(sc))
    for name in ("demo-gitlab-auth","demo-harbor-auth"):
        password(name,["password"])
    for obj in objects:
        create(obj)
    for _ in range(180):
        if all(ready(get(o["kind"],o["metadata"]["name"])) for o in objects):
            data=connections()
            if data:
                bind(configs,data)
                break
        time.sleep(5)
    else:
        raise RuntimeError("数据服务实例或关联 Secret 未就绪，停止部署下游应用")
    for name,keys in [("sonarqube-root-password",["password","admin-password","adminPassword"]),
                      ("gitlab-root-password",["password"]),("harbor-password",["HARBOR_ADMIN_PASSWORD"]),
                      ("nexus-password",["password"])]:
        password(name,keys)
    secret("gitlab-object-store",dict(connection="provider: Local"))
    for config in configs.values():
        kubectl("apply","-f","-","-o","json",body=config)


if __name__=="__main__":
    main()
