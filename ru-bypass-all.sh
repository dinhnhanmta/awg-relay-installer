#!/usr/bin/env bash
# Combined Russian IPv4 + .ru installer. Existing IP-only ru-bypass stays compatible.
set -Eeuo pipefail
umask 077

if [[ "${1:-}" == --help || "${1:-}" == -h ]]; then
  cat <<'HELP'
Bypass IP Nga va .ru cho relay Ubuntu 24.04 amd64 da Restore LucX DB.
Khong tham so (hoac install): cai va bat cho toan bo 10.8.0.0/24.
Relay floating/NAT: them --relay-ip PUBLIC_IPV4.
Sau khi cai: ru-bypass-all on | off | status
Khong chay tren exit. Khong sua key, database, MTU hoac TLS gia.
HELP
  exit 0
fi
[[ "${1:-}" != install ]] || shift
relay_ip=''
if [[ "$#" -gt 0 ]]; then
  [[ "$#" -eq 2 && "$1" == --relay-ip ]] || { echo 'Use [install] [--relay-ip PUBLIC_IPV4] or --help.' >&2; exit 1; }
  relay_ip=$2
fi
[[ "$EUID" -eq 0 ]] || { echo 'Run as root on the relay.' >&2; exit 1; }
for dependency in curl python3; do command -v "$dependency" >/dev/null || { echo "Missing $dependency" >&2; exit 1; }; done

work_dir=$(mktemp -d /root/awg-ru-install.XXXXXXXX)
cleanup() { rm -f -- "$work_dir/ru-domain-bypass.py" "$work_dir/ru-bypass.sh" "$work_dir/panel_access.py"; rmdir -- "$work_dir" 2>/dev/null || true; }
trap cleanup EXIT
curl --fail --silent --show-error --location --proto '=https' --tlsv1.2 --retry 2 --connect-timeout 15 --max-time 120 \
  https://raw.githubusercontent.com/dinhnhanmta/awg-relay-installer/main/ru-domain-bypass.py -o "$work_dir/ru-domain-bypass.py"
curl --fail --silent --show-error --location --proto '=https' --tlsv1.2 --retry 2 --connect-timeout 15 --max-time 120 \
  https://raw.githubusercontent.com/dinhnhanmta/awg-relay-installer/dbdcec8b41642896432b4efca8de40fe57d470f6/ru-bypass.sh -o "$work_dir/ru-bypass.sh"
curl --fail --silent --show-error --location --proto '=https' --tlsv1.2 --retry 2 --connect-timeout 15 --max-time 120 \
  https://raw.githubusercontent.com/dinhnhanmta/awg-relay-installer/main/panel_access.py -o "$work_dir/panel_access.py"
printf '%s  %s\n' \
  '04f4d11a16c05b4f6b72759d347f08bf4edced0deff090d527d46fa29fd46b20' "$work_dir/ru-domain-bypass.py" \
  '2720d31207b76230f3bec799a5a9377504ff4a87212c61ebbcb6adeae2f34050' "$work_dir/panel_access.py" \
  '0847f2844b67ecdcbc48ac9220dce3499f103ee3f4f575f45319953eb1c8d3e4' "$work_dir/ru-bypass.sh" | sha256sum -c -

PYTHONDONTWRITEBYTECODE=1 /usr/bin/python3 - "$work_dir" "$relay_ip" <<'PY'
import hashlib,importlib.util,os,subprocess,sys
from pathlib import Path
temp=Path(sys.argv[1])
spec=importlib.util.spec_from_file_location('ru_domain',temp/'ru-domain-bypass.py')
addon=importlib.util.module_from_spec(spec);spec.loader.exec_module(addon)
addon.root_host();addon.preflight()
sys.path.insert(0,str(temp))
import panel_access
command=Path('/usr/local/sbin/ru-bypass-all')
wrapper='''#!/bin/sh
# Managed by awg-relay-installer/ru-bypass-all.sh
set -eu
case "${1:-status}" in
  on)
    # enable starts the DNS service and its IP-bypass startup hook.
    python3 /opt/awg-ru-domain/control.py enable
    ru-bypass on
    ;;
  off)
    python3 /opt/awg-ru-domain/control.py disable
    ru-bypass off
    ;;
  status) python3 /opt/awg-ru-domain/control.py status ;;
  *) echo 'Usage: ru-bypass-all on|off|status' >&2; exit 1 ;;
esac
'''
addon.require(not command.is_symlink(),'Refusing symlink '+str(command))
if command.exists():addon.require(command.read_text()==wrapper,'An unrelated ru-bypass-all command exists')
installed=addon.BASE.exists() or addon.UNIT_PATH.exists()
if installed:
 addon.owned()
 addon.require(hashlib.sha256((addon.BASE/'control.py').read_bytes()).hexdigest()==
               '04f4d11a16c05b4f6b72759d347f08bf4edced0deff090d527d46fa29fd46b20',
               'Existing .ru controller differs; inspect before upgrading')
was_active=addon.run('systemctl','is-active',addon.UNIT,check=False).stdout.strip()=='active'
was_enabled=addon.run('systemctl','is-enabled',addon.UNIT,check=False).stdout.strip()=='enabled'
ip_before=addon.run('ru-bypass','status',check=False).stdout if addon.shutil.which('ru-bypass') else ''
try:
 # Upgrade the existing IP-only command without enabling it yet; includes isolated routing checks.
 subprocess.run(['bash',str(temp/'ru-bypass.sh'),'setup'],check=True,timeout=240)
 panel_access.install(sys.argv[2] or None)
 if installed:addon.run('python3',str(addon.BASE/'control.py'),'enable',timeout=150)
 else:addon.install()
 addon.run('ru-bypass','on',timeout=90)
 addon.write(command,wrapper,0o700)
except BaseException:
 if not was_active and (addon.BASE/'owner.json').exists():
  addon.run('python3',str(addon.BASE/'control.py'),'disable',check=False,timeout=45)
  if was_enabled:addon.run('systemctl','enable',addon.UNIT,check=False)
 if 'ON ALL:' not in ip_before and addon.shutil.which('ru-bypass'):
  addon.run('ru-bypass','off',check=False,timeout=60)
 raise
print('READY: IP Nga hoac .ru -> relay; traffic khac -> awg32. Tu bat lai sau reboot.')
print('Quan ly: ru-bypass-all status | on | off')
print('Ket noi lai VPN va dong/mo lai ung dung. DNS bao mat DoH/DoT khong duoc nhan dien.')
PY
