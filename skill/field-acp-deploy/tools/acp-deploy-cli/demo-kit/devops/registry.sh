set -eu
host=$1
case "$host" in *[!0-9.:]*|'') exit 1;;esac
grep -Eq "^[[:space:]]*config_path[[:space:]]*=[[:space:]]*['\"]/etc/containerd/certs[.]d['\"]" /etc/containerd/config.toml
dir=/etc/containerd/certs.d/$host
mkdir -p "$dir"
if test ! -e "$dir/hosts.toml"; then
    printf 'server = "http://%s"\n[host."http://%s"]\n  capabilities = ["pull", "resolve"]\n' "$host" "$host" >"$dir/hosts.toml"
fi
grep -Fq "http://$host" "$dir/hosts.toml"
