set -euo pipefail
dev=/dev/vdb
serial=$(cat /sys/block/vdb/serial)
test "${#serial}" -ge 16
[[ "$3" == "$serial"* || "$4" == "$serial"* ]]
vg=${6:-acp_demo_vg}
[[ "$vg" =~ ^[a-zA-Z0-9_][a-zA-Z0-9_.-]*$ ]]
test "$(lsblk -dn -o TYPE "$dev")" = disk
# test "$(lsblk -bn -d -o SIZE "$dev")" = "$1"
# test "$(lsblk -dn -o NAME "$dev" | wc -l)" = 1
test -z "$(lsblk -dn -o MOUNTPOINT "$dev" | xargs)"
test -z "$(ls -A /sys/block/vdb/holders)" || vgs "$vg" >/dev/null
if ! command -v vgcreate >/dev/null; then
 if command -v dnf >/dev/null; then dnf install -y lvm2; else apt-get install -y lvm2; fi
fi
if vgs "$vg" >/dev/null 2>&1; then
 test "$5" = owned
 test "$(pvs --noheadings -o vg_name "$dev" | xargs)" = "$vg"
 test "$(vgs --noheadings -o pv_count "$vg" | xargs)" = 1
else
 test "$(lsblk -n -o NAME "$dev" | wc -l)" = 1
 test -z "$(wipefs -n --noheadings "$dev")"
#  test -z "$(ls -A /sys/block/vdb/holders)"
#  if blkid -p "$dev"; then exit 1; else test "$?" = 2; fi
fi
