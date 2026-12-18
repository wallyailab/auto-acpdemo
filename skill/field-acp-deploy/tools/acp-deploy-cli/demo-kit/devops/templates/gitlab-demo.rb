user=User.find_by_username('root')
project=Project.find_by_full_path('root/acp-demo')
project ||= Projects::CreateService.new(user,{name:'acp-demo',path:'acp-demo',namespace_id:user.namespace_id,visibility_level:0,initialize_with_readme:true,description:'ACP 4.4.2 delivery demo'}).execute
abort project.errors.full_messages.join(',') unless project.persisted?
puts project.full_path
puts project.repository.commit&.id
content = <<~PYTHON
def version():
    return 'ACP 4.4.2'

if __name__ == '__main__':
    print(version())
PYTHON
branch = project.default_branch
unless project.repository.blob_at_branch(branch, 'delivery.py')
  project.repository.create_file(user, 'delivery.py', content, message: 'Add delivery sample for ACP 4.4.2', branch_name: branch)
end
abort 'source mismatch' unless project.repository.blob_at_branch(branch,'delivery.py').data == content
puts project.repository.commit.id
