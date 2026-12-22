#!/bin/bash
set -eu
if [ "$1" = check ]; then
    grep -qw transparent_hugepage=never /proc/cmdline
    grep -F '[never]' /sys/kernel/mm/transparent_hugepage/enabled
    systemctl show --property=DefaultTasksMax | grep -Fx DefaultTasksMax=infinity
    df -Pk /
    exit
fi
if ! grep -qw transparent_hugepage=never /proc/cmdline; then
    grep -q '^GRUB_CMDLINE_LINUX="' /etc/default/grub
    cp -n /etc/default/grub /etc/default/grub.acp45.orig
    sed -Ei '/^GRUB_CMDLINE_LINUX="/{s/transparent_hugepage=[^ "]+//g;s/"$/ transparent_hugepage=never"/;}' /etc/default/grub
    grub2-mkconfig -o /boot/grub2/grub.cfg
    if command -v grubby >/dev/null; then
        grubby --update-kernel=ALL --args=transparent_hugepage=never
    fi
fi
if ! systemctl show --property=DefaultTasksMax | grep -Fxq DefaultTasksMax=infinity; then
    mkdir -p /etc/systemd/system.conf.d
    printf '[Manager]\nDefaultTasksMax=infinity\n' > /etc/systemd/system.conf.d/90-acp45.conf
    systemctl daemon-reexec
fi
