from runtime import *
import base64,re
version=sys.argv[2]
if not re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+',version):raise ValueError(version)
code=Path('app.py').read_text().replace('VERSION = "1.0.0"',f'VERSION = "{version}"')
script="""user=User.find_by_username('root')
project=Project.find_by_full_path('root/acp-demo')
repo=project.repository
branch=project.default_branch
file='release_app.py'
content=Base64.strict_decode64('%s').force_encoding('UTF-8')
previous=repo.blob_at_branch(branch,file)
if previous
  abort 'unrecognized sample file' unless previous.data.lines.first.include?('Live release page for the ACP delivery pipeline.')
  if previous.data.b!=content.b
    repo.update_file(user,file,content,message:'Release v%s',branch_name:branch)
  end
else
  repo.create_file(user,file,content,message:'Release v%s',branch_name:branch)
end
abort 'commit mismatch' unless repo.blob_at_branch(branch,file).data.b==content.b
puts repo.commit(branch).id
""" % (base64.b64encode(code.encode()).decode(),version,version)
sha=master(k+"exec -i deploy/gitlab-webservice-default -c webservice -- sh -c 'cd /srv/gitlab && bin/rails runner -'",script.encode(),True).decode().strip().splitlines()[-1]
if not re.fullmatch('[0-9a-f]{40}',sha):raise ValueError('missing commit')
(d.out/('release-'+version+'.txt')).write_text(sha)
print(version,sha)
