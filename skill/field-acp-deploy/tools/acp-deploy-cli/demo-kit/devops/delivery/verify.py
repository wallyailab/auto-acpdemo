import urllib.request as u,json,time,os
for url in ['http://delivery-live','http://__A__:32101']:
    for i in range(20):
        try:
            info=json.load(u.urlopen(url+'/version',timeout=4))
            page=u.urlopen(url+'/',timeout=4).read().decode()
            if info==dict(commit=os.environ['REV'],version=os.environ['VERSION']) and 'v'+info['version'] in page and info['commit'][:12] in page and u.urlopen(url+'/healthz',timeout=4).read()==b'ok':
                print('Verified',url,info)
                break
        except OSError:pass
        time.sleep(2)
    else:raise RuntimeError('application version mismatch')
