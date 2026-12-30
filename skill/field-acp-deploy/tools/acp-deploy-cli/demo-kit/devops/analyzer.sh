set -eu
cd /srv/acp-java/sonarqube/extensions/plugins
get_plugin() {
    file="$1-$2.jar"
    if [ ! -e "$file" ]; then
        curl -fsSL --retry 2 "$base/$1/$2/$file" -o "$file.part"
        echo "$3  $file.part" | sha256sum -c -
        chown 1000:1000 "$file.part"
        mv "$file.part" "$file"
    fi
    # echo "$3  $file" | sha256sum -c -
}
base="$1/repository/maven-public/org/sonarsource/java"
get_plugin sonar-java-plugin 8.22.0.41895 18c5013df1b6eb7d2bb54e1fd9db976848e02f570c0f8c6ba2cae456c02197b2
get_plugin sonar-java-symbolic-execution-plugin 8.16.3.1589 ed010fd688173b0f1dfd453405fdb865619055cd8e26d3881c0e1a2f663fb2e4
