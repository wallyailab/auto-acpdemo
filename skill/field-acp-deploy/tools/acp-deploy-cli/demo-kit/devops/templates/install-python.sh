set -eu
cd /srv/acp-demo/sonarqube/extensions/plugins
target=sonar-python-plugin-5.16.0.29940.jar
cat > "$target.part"
echo "161047717514eb4299847263ccb553df5e5be8fc9ceb081aaf4015fa834c734a  $target.part" | sha256sum -c -
chown 1000:1000 "$target.part"
mv "$target.part" "$target"
