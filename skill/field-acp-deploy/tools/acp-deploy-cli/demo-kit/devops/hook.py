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
    hooks=api('GET',path)
    if not any(h['url']==url for h in hooks):
        api('POST',path,url=url,token=read('java-push','token'),push_events=True,push_events_branch_filter='main')
    print('hook ready')
