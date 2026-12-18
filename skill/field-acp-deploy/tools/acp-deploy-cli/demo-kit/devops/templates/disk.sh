set -eu
dir=/srv/acp-demo
if ! mountpoint -q "$dir"; then
 test -b /dev/vdb
 test -z "$(lsblk -nr -o MOUNTPOINT /dev/vdb | tr -d '[:space:]')"
 test "$(lsblk -nr -o NAME /dev/vdb | wc -l)" = 1
 test -z "$(wipefs -n --noheadings -o TYPE /dev/vdb)"
 test ! -d "$dir" || test -z "$(ls -A "$dir")"
 mkdir -p "$dir"
 mkfs.ext4 /dev/vdb
 echo "UUID=$(blkid -s UUID -o value /dev/vdb) $dir ext4 defaults,nofail 0 2" >> /etc/fstab
 mount "$dir"
fi
test "$(findmnt -no SOURCE "$dir")" = /dev/vdb
rpm -q nfs-utils || dnf install -y nfs-utils
if [ "$1" = master ];then
 install -d -o 65534 -g 65534 -m 0770 "$dir/nfs"
 printf '%s' "$dir/nfs" >/etc/exports.d/acp-demo.exports
 for ip in __MASTER__ __A__ __B__ __C__; do printf ' %s(rw,sync,root_squash,no_subtree_check)' "$ip" >>/etc/exports.d/acp-demo.exports; done
 echo >>/etc/exports.d/acp-demo.exports
 systemctl enable --now nfs-server
 exportfs -ra
else
 install -d -o 200 -g 200 -m 0770 "$dir/nexus"
 for folder in '' data logs temp extensions extensions/jdbc-driver extensions/plugins;do
   install -d -o 1000 -g 1000 -m 0770 "$dir/sonarqube/$folder"
 done
fi
