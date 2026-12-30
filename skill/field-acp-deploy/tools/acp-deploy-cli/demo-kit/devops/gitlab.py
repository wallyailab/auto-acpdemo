import json,requests,sys,datetime
from connect import connector,read
def gitlab(url):
    session=requests.Session()
    result=session.post(url+'/oauth/token',data=dict(grant_type='password',username='root',password=read('gitlab-root-password'),scope='api'),timeout=40)
    result.raise_for_status()
    session.headers['Authorization']='Bearer '+result.json()['access_token']
    def api(method,path,**data):
        r=session.request(method,url+'/api/v4'+path,json=data or None,timeout=40)
        if r.status_code==404 and method=='GET': return None
        if not r.ok:raise RuntimeError((path,r.status_code,list(r.json().keys())))
        if path.endswith('/test/push_events'):
            return {}
        return r.json() if r.content else {}
    return api
def seed(url,files):
    api=gitlab(url)
    project=api('GET','/projects/root%2Fjava-board')
    if not project:
        project=api('POST','/projects',name='java-board',visibility='private',default_branch='main')
    path='/projects/'+str(project['id'])
    if project['empty_repo']:
        actions=[dict(action='create',file_path=f,content=v) for f,v in files.items()]
        print(api('POST',path+'/repository/commits',branch='main',commit_message='Java 发布看板',actions=actions)['id'])
    expiry=(datetime.date.today()+datetime.timedelta(days=30)).isoformat()
    deploy=api('POST',path+'/deploy_tokens',name='java-ci',scopes=['read_repository'],expires_at=expiry)
    connector('git',url,deploy['username'],deploy['token'])
    print('project',project['id'])
if __name__=='__main__':seed(sys.argv[1],json.load(sys.stdin))
