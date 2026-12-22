from gitlab import gitlab
from connect import read
def hook(api,project):
    host='el-java-push.acp-java.svc.cluster.local'
    url='http://'+host+':8080'
    settings=api('GET','/application/settings')
    key='outbound_local_requests_allowlist_raw'
    allowed=(settings.get(key) or '').split()
    if host not in allowed:
        api('PUT','/application/settings',ci_job_live_trace_enabled=False,**{key:'\n'.join(allowed+[host])})
    path='/projects/'+str(project)+'/hooks'
    import time
    for attempt in range(7):
        if any(h['url']==url for h in api('GET',path)):
            break
        try:
            api('POST',path,url=url,token=read('java-push','token'),push_events=True,push_events_branch_filter='main')
            break
        except RuntimeError as exc:
            if attempt==6 or exc.args[0][:2] != (path,422):
                raise
            time.sleep(5)
    print('hook ready')
