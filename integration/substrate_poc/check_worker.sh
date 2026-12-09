#!/usr/bin/env bash
# Read-only inventory for Substrate 1.0.1 / AX 0.4.0-rc.3 worker prerequisites.
set -u
export LC_ALL=C

section() { printf '\n== %s ==\n' "$1"; }
section 'Host and kernel'
hostname
uname -srm
if [ -r /etc/os-release ]; then
  awk -F= '/^(PRETTY_NAME|ID|VERSION_ID)=/ {print}' /etc/os-release
fi
section 'CPU'
if command -v lscpu >/dev/null 2>&1; then
  lscpu | awk -F: '/^(Architecture|CPU\(s\)|Model name|Thread\(s\) per core|Core\(s\) per socket|Socket\(s\)|Virtualization):/ {print}'
else
  printf 'lscpu unavailable\n'
fi
if [ -r /proc/cpuinfo ]; then
  for flag in avx avx2 vmx svm; do
    if awk -v flag="$flag" '/^(flags|Features)[[:space:]]*:/ {for (i=3;i<=NF;i++) if ($i==flag) found=1} END {exit !found}' /proc/cpuinfo; then
      printf '%s: present\n' "$flag"
    else
      printf '%s: absent or not exposed\n' "$flag"
    fi
  done
fi
section 'Memory and filesystems'
if command -v free >/dev/null 2>&1; then free -h; else awk '/^(MemTotal|MemAvailable|SwapTotal):/' /proc/meminfo; fi
df -h / /var/lib
if command -v findmnt >/dev/null 2>&1; then
  for path in /var/lib/ate /var/lib; do
    if [ -e "$path" ]; then findmnt -T "$path" -o TARGET,FSTYPE,OPTIONS; fi
  done
fi
section 'cgroups'
if [ -e /sys/fs/cgroup/cgroup.controllers ]; then
  printf 'cgroup v2: available\ncontrollers: '
  cat /sys/fs/cgroup/cgroup.controllers
else
  printf 'cgroup v2: not detected\n'
fi
section 'Network'
if [ -r /proc/sys/net/ipv4/conf/all/proxy_arp ]; then
  printf 'net.ipv4.conf.all.proxy_arp: '
  cat /proc/sys/net/ipv4/conf/all/proxy_arp
else
  printf 'proxy_arp: unavailable\n'
fi
section 'OverlayFS'
if [ -r /proc/filesystems ] && awk '$NF == "overlay" {found=1} END {exit !found}' /proc/filesystems; then
  printf 'overlay filesystem: registered\n'
else
  printf 'overlay filesystem: not registered (may be a loadable module)\n'
fi
if [ -d /sys/module/overlay ]; then printf 'overlay module: loaded\n'; else printf 'overlay module: not loaded\n'; fi
printf 'lowerdir+ via fsconfig: NOT TESTED (requires a privileged mount test); kernel version alone does not prove support.\n'
section 'Optional KVM'
if [ -e /dev/kvm ]; then ls -l /dev/kvm; else printf '/dev/kvm: absent (not required for gVisor)\n'; fi
section 'Kubernetes agent'
if command -v k3s >/dev/null 2>&1; then k3s --version 2>/dev/null | head -n 2 || true; else printf 'k3s executable: not found\n'; fi
printf '\nDone. This inventory does not test CNI enforcement, feature gates, image CPU compatibility, or actor execution.\n'
