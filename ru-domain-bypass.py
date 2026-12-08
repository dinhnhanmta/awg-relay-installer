#!/usr/bin/env python3
"""Optional mosdns adapter for the Ubuntu 24.04 AWG relay installer.

Run after restoring the relay DB. Installs only the .ru DNS/routing extension;
uses ru-bypass for Russian IPv4 networks. Does not edit VPN keys or databases.
"""
import argparse
import hashlib
import io
import ipaddress
import json
import os
from pathlib import Path
import platform
import re
import secrets
import shutil
import socket
import struct
import subprocess
import sys
import time
import urllib.request
import zipfile

BASE = Path('/opt/awg-ru-domain')
UNIT = 'awg-ru-domain.service'
UNIT_PATH = Path('/etc/systemd/system') / UNIT
TABLE = 'awg_ru_domain'
TAG = 'awg-ru-domain:input'
MARK = '0x53000000'
MASK = '0xff000000'
PRIORITIES = (10023, 10024)
REPLY_PRIORITY = 10019
VERSION = '0.1.0-candidate1'
MOSDNS_URL = 'https://github.com/IrineSistiana/mosdns/releases/download/v5.3.4/mosdns-linux-amd64.zip'
MOSDNS_SHA256 = '3abcc73080789eb1ccca78dab5049b85ac1e9b8f865ab60158a527b77cd72e85'
RU_URL = 'https://raw.githubusercontent.com/dinhnhanmta/awg-relay-installer/dbdcec8b41642896432b4efca8de40fe57d470f6/ru-bypass.sh'
RU_SHA256 = '0847f2844b67ecdcbc48ac9220dce3499f103ee3f4f575f45319953eb1c8d3e4'


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def run(*args, check=True, data=None, timeout=30):
    p = subprocess.run(args, input=data, capture_output=True, text=True, timeout=timeout)
    if check and p.returncode:
        raise RuntimeError(' '.join(map(str, args[:4])) + ': ' + p.stderr.strip()[-600:])
    return p


def write(path, text, mode=0o600):
    require(not path.is_symlink(), 'Refusing symlink: ' + str(path))
    temp = path.with_suffix(path.suffix + '.new')
    temp.write_text(text, encoding='utf-8')
    temp.chmod(mode)
    os.replace(temp, path)


def download(url, digest):
    request = urllib.request.Request(url, headers={'User-Agent': 'awg-ru-domain/1'})
    with urllib.request.urlopen(request, timeout=60) as response:
        payload = response.read(12 * 1024 * 1024 + 1)
    require(len(payload) <= 12 * 1024 * 1024, 'Download exceeds size limit')
    require(hashlib.sha256(payload).hexdigest() == digest, 'Download SHA256 mismatch')
    return payload


def binary_from_zip(payload):
    # Read a single regular member; never extract paths from a downloaded archive.
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        members = [x for x in archive.infolist() if x.filename == 'mosdns' and not x.is_dir()]
        require(len(members) == 1, 'Expected exactly one mosdns executable')
        require(members[0].file_size < 40 * 1024 * 1024, 'Executable exceeds size limit')
        binary = archive.read(members[0])
    require(binary.startswith(b'\x7fELF'), 'Expected a Linux ELF executable')
    return binary


def configuration(wan):
    require(re.fullmatch(r'[A-Za-z0-9_.:-]{1,15}', wan), 'Invalid physical interface')
    plugins = [
        {'tag': 'ru_upstream', 'type': 'forward', 'args': {'concurrent': 2, 'upstreams': [
            {'addr': 'udp://77.88.8.8', 'bind_to_device': wan},
            {'addr': 'udp://77.88.8.1', 'bind_to_device': wan}]}},
        {'tag': 'world_upstream', 'type': 'forward', 'args': {'concurrent': 2, 'upstreams': [
            {'addr': 'udp://1.1.1.1', 'so_mark': int(MARK, 16), 'bind_to_device': 'awg32'},
            {'addr': 'udp://9.9.9.9', 'so_mark': int(MARK, 16), 'bind_to_device': 'awg32'}]}},
        {'tag': 'ru_query', 'type': 'sequence', 'args': [
            {'exec': 'cache 512'},
            {'matches': ['!has_resp'], 'exec': '$ru_upstream'},
            {'exec': 'ttl 0-600'},
            # /32 is intentional: never bypass a whole CDN /24.
            {'exec': 'nftset inet,' + TABLE + ',ru_domains4,ipv4_addr,32'},
            {'exec': 'accept'}]},
        {'tag': 'main', 'type': 'sequence', 'args': [
            {'matches': ['qname domain:ru'], 'exec': 'goto ru_query'},
            {'exec': 'cache 1024'},
            {'matches': ['has_resp'], 'exec': 'accept'},
            {'exec': '$world_upstream'}]}
    ]
    for address in ('127.0.0.1:15353', '10.8.0.1:15353'):
        for protocol in ('udp', 'tcp'):
            plugins.append({'type': protocol + '_server', 'args': {'entry': 'main', 'listen': address}})
    return {'log': {'level': 'warn'}, 'plugins': plugins}


def firewall():
    return f'''table inet {TABLE} {{
 set ru_domains4 {{ type ipv4_addr; flags timeout; timeout 1h; gc-interval 1m; size 65536; }}
 chain classify {{ type filter hook prerouting priority -151; policy accept;
  iifname "xui-awg1" ip saddr 10.8.0.0/24 ct state new ip daddr @ru_domains4 counter ct mark set (ct mark & 0x00ffffff) | 0x52000000 meta mark set (meta mark & 0x00ffffff) | 0x52000000
 }}
 chain dns_redirect {{ type nat hook prerouting priority -110; policy accept;
 }}
 chain dns_guard {{ type filter hook input priority -11; policy accept;
  ip daddr 10.8.0.1 meta l4proto {{ tcp, udp }} th dport 15353 iifname != "xui-awg1" drop
  iifname "xui-awg1" ip daddr 10.8.0.1 meta l4proto {{ tcp, udp }} th dport 15353 ip saddr != 10.8.0.0/24 drop
 }}
}}
insert rule inet amnezia_legacy_relay input_guard iifname "xui-awg1" ip saddr 10.8.0.0/24 ip daddr 10.8.0.1 meta l4proto {{ tcp, udp }} th dport 15353 counter accept comment "{TAG}"
'''


def unit_text():
    return f'''[Unit]
Description=Russian IPv4 and .ru bypass for kernel AWG clients (mosdns)
Requires=amnezia-native32.service amnezia-legacy-kernel-guard.service
After=network-online.target x-ui.service amnezia-native32.service amnezia-legacy-kernel-guard.service
PartOf=x-ui.service
[Service]
Type=simple
UMask=0077
ExecStartPre=/usr/bin/python3 {BASE}/control.py up
ExecStart={BASE}/mosdns start -c {BASE}/config.json
ExecStartPost=/usr/bin/python3 {BASE}/control.py activate
ExecStopPost=/usr/bin/python3 {BASE}/control.py down
TimeoutStartSec=120
TimeoutStopSec=30
Restart=no
NoNewPrivileges=yes
ProtectSystem=strict
ReadWritePaths={BASE} /root/amnezia-relay-deploy
[Install]
WantedBy=multi-user.target
'''


def root_host():
    require(sys.platform == 'linux' and os.geteuid() == 0, 'Run as root on the RELAY, not the exit')
    require(platform.machine() == 'x86_64', 'This installer targets Ubuntu 24.04 amd64')
    info = Path('/etc/os-release').read_text()
    require('ID=ubuntu' in info and 'VERSION_ID="24.04"' in info, 'Ubuntu 24.04 required')
    for command in ('ip', 'nft', 'python3', 'systemctl', 'curl'):
        require(shutil.which(command), 'Missing command: ' + command)


def preflight():
    require(Path('/sys/class/net/xui-awg1').exists(), 'Restore LucX DB and start kernel AWG inbound first')
    require(Path('/sys/class/net/awg32').exists(), 'Repository backhaul awg32 is missing')
    route = json.loads(run('ip', '-j', '-4', 'route', 'get', '1.1.1.1', 'from', '10.8.0.31', 'iif', 'xui-awg1').stdout)[0]
    require(route.get('dev') == 'awg32', 'Customer route is not the repository awg32 route; inspect before installing')
    require(run('nft', 'list', 'table', 'inet', 'meta_dns_all', check=False).returncode != 0,
            'Existing Meta DNS override detected; a separate integration review is required')
    run('nft', 'list', 'chain', 'inet', 'amnezia_legacy_relay', 'input_guard')
    addresses = run('ip', '-4', 'addr', 'show', 'dev', 'xui-awg1').stdout
    require('10.8.0.1/' in addresses, 'Expected client gateway 10.8.0.1')
    table = json.loads(run('ip', '-j', '-4', 'route', 'show', 'table', '51832').stdout)
    require(any(x.get('dst') == 'default' and x.get('dev') == 'awg32' and x.get('prefsrc') == '10.203.32.2' for x in table),
            'Expected the repository backhaul route/source in table 51832')
    return json.loads(run('ip', '-j', '-4', 'route', 'get', '1.1.1.1').stdout)[0]['dev']


def owned():
    require((BASE / 'owner.json').is_file(), 'Extension not installed')
    require(json.loads((BASE / 'owner.json').read_text()).get('owner') == 'awg-ru-domain', 'Unknown extension directory')


def cleanup():
    owned()
    # Only remove exact resources recorded by this extension, never flush a shared table.
    if not (BASE / 'active.json').exists():
        return
    chain = run('nft', '-j', 'list', 'chain', 'inet', 'amnezia_legacy_relay', 'input_guard', check=False)
    lines = []
    if chain.returncode == 0:
        for item in json.loads(chain.stdout).get('nftables', []):
            r = item.get('rule', {})
            if r.get('comment') == TAG:
                lines.append('delete rule inet amnezia_legacy_relay input_guard handle ' + str(r['handle']))
    if run('nft', 'list', 'table', 'inet', TABLE, check=False).returncode == 0:
        lines.append('delete table inet ' + TABLE)
    if lines:
        run('nft', '-f', '-', data='\n'.join(lines) + '\n')
    for priority in PRIORITIES:
        args = ['ip', '-4', 'rule', 'del', 'priority', str(priority), 'fwmark', MARK + '/' + MASK]
        args += ['table', '51832'] if priority == PRIORITIES[0] else ['unreachable']
        run(*args, check=False)
    run('ip', '-4', 'rule', 'del', 'priority', str(REPLY_PRIORITY), 'from', '10.8.0.1/32',
        'to', '10.8.0.0/24', 'table', 'main', check=False)
    (BASE / 'active.json').unlink(missing_ok=True)


def prepare():
    owned()
    cleanup()
    wan = preflight()
    require(not any(x.get('priority') in (*PRIORITIES, REPLY_PRIORITY) for x in json.loads(run('ip', '-j', '-4', 'rule').stdout)), 'DNS policy priority already in use')
    require(run('nft', 'list', 'table', 'inet', TABLE, check=False).returncode != 0, 'Unmanaged extension table exists')
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.bind(('127.0.0.1', 15353))
    run('ru-bypass', 'on', timeout=90)
    write(BASE / 'config.json', json.dumps(configuration(wan), indent=2))
    nft = firewall()
    run('nft', '-c', '-f', '-', data=nft)
    # Owner record precedes mutations, so ExecStopPost can undo partial setup.
    write(BASE / 'active.json', json.dumps({'version': VERSION, 'created': int(time.time())}))
    try:
        # The existing source-based VPN rule also matches the gateway address.
        # Keep locally generated DNS replies on the connected customer interface.
        run('ip', '-4', 'rule', 'add', 'priority', str(REPLY_PRIORITY), 'from', '10.8.0.1/32',
            'to', '10.8.0.0/24', 'table', 'main')
        run('ip', '-4', 'rule', 'add', 'priority', str(PRIORITIES[0]), 'fwmark', MARK + '/' + MASK, 'table', '51832')
        run('ip', '-4', 'rule', 'add', 'priority', str(PRIORITIES[1]), 'fwmark', MARK + '/' + MASK, 'unreachable')
        run('nft', '-f', '-', data=nft)
    except BaseException:
        cleanup()
        raise


def dns_query(name):
    ident = secrets.randbits(16)
    question = b''.join(bytes([len(part)]) + part.encode('ascii') for part in name.split('.')) + b'\0\0\1\0\1'
    request = struct.pack('!HHHHHH', ident, 0x100, 1, 0, 0, 0) + question
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(8)
        sock.sendto(request, ('127.0.0.1', 15353))
        packet, _ = sock.recvfrom(65535)
    require(len(packet) >= 12 and packet[:2] == request[:2], 'Invalid DNS response')
    _, flags, _, answers, _, _ = struct.unpack('!HHHHHH', packet[:12])
    require(flags & 0x8000 and flags & 15 == 0 and answers > 0, 'DNS query failed: ' + name)


def activate():
    owned()
    for _ in range(5):
        try:
            dns_query('yandex.ru')
            dns_query('yandex.ru')
            dns_query('example.com')
            break
        except (OSError, RuntimeError):
            time.sleep(.3)
    else:
        raise RuntimeError('DNS readiness failed; client DNS redirection was not enabled')
    # No forced DNS cutover until both RU and foreign upstreams respond.
    data = f'''add rule inet {TABLE} dns_redirect iifname "xui-awg1" ip saddr 10.8.0.0/24 udp dport 53 counter meta mark set meta mark & 0x00ffffff ct mark set ct mark & 0x00ffffff dnat ip to 10.8.0.1:15353
add rule inet {TABLE} dns_redirect iifname "xui-awg1" ip saddr 10.8.0.0/24 tcp dport 53 counter meta mark set meta mark & 0x00ffffff ct mark set ct mark & 0x00ffffff dnat ip to 10.8.0.1:15353
'''
    run('nft', '-c', '-f', '-', data=data)
    run('nft', '-f', '-', data=data)
    print('READY: IPv4 Russia OR DNS-observed .ru -> relay; other destinations -> existing awg32')


def install(stage=False):
    wan = preflight()
    require(not BASE.exists() and not UNIT_PATH.exists(), 'Already installed or directory occupied; use status/enable/disable')
    binary = binary_from_zip(download(MOSDNS_URL, MOSDNS_SHA256))
    ru_script = None if shutil.which('ru-bypass') else download(RU_URL, RU_SHA256).decode()
    BASE.mkdir(mode=0o700)
    write(BASE / 'owner.json', json.dumps({'owner': 'awg-ru-domain', 'version': VERSION}))
    write(BASE / 'control.py', Path(__file__).read_text(encoding='utf-8'), 0o700)
    (BASE / 'mosdns').write_bytes(binary)
    (BASE / 'mosdns').chmod(0o700)
    write(BASE / 'config.json', json.dumps(configuration(wan), indent=2))
    if ru_script is not None:
        write(BASE / 'ru-bypass.sh', ru_script, 0o700)
        run('bash', str(BASE / 'ru-bypass.sh'), 'setup', timeout=240)
    ip_was_on = 'ON ALL:' in run('ru-bypass', 'status').stdout
    write(UNIT_PATH, unit_text(), 0o644)
    try:
        run('systemctl', 'daemon-reload')
        run('systemd-analyze', 'verify', str(UNIT_PATH))
        if stage:
            print('STAGED: files installed; customer DNS/routing unchanged. Enable only after reviewing the configuration.')
            print('Enable: python3 /opt/awg-ru-domain/control.py enable')
            return
        run('systemctl', 'start', UNIT, timeout=150)
        require(run('systemctl', 'is-active', UNIT).stdout.strip() == 'active', 'DNS service not active')
        run('systemctl', 'enable', UNIT)
    except BaseException:
        run('systemctl', 'disable', '--now', UNIT, check=False, timeout=40)
        cleanup()
        if not ip_was_on:
            run('ru-bypass', 'off', check=False, timeout=60)
        raise
    print('Installed. Reconnect VPN and clear application DNS caches; existing connections keep their previous route.')
    print('Disable .ru extension: python3 /opt/awg-ru-domain/control.py disable')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['install', 'enable', 'disable', 'status', 'up', 'activate', 'down', 'render'])
    parser.add_argument('--stage', action='store_true', help='Install files without starting DNS or enabling routing changes')
    args = parser.parse_args()
    require(not args.stage or args.action == 'install', '--stage is supported only with install')
    if args.action == 'render':
        print(json.dumps({'mosdns': configuration('ens3'), 'firewall': firewall(), 'service': unit_text()}, indent=2))
        return
    root_host()
    os.umask(0o077)
    if args.action == 'install':
        install(stage=args.stage)
    elif args.action == 'up':
        prepare()
    elif args.action == 'activate':
        activate()
    elif args.action == 'down':
        cleanup()
    elif args.action == 'disable':
        owned()
        run('systemctl', 'disable', '--now', UNIT, timeout=40)
        cleanup()
        print('.ru extension disabled; original DNS restored for new connections. IP-Russia bypass remains unchanged.')
    elif args.action == 'enable':
        owned()
        run('systemctl', 'start', UNIT, timeout=150)
        run('systemctl', 'enable', UNIT)
    else:
        print(run('systemctl', 'show', UNIT, '-p', 'ActiveState', '-p', 'UnitFileState', check=False).stdout.strip())
        print(run('ru-bypass', 'status', check=False).stdout.strip())
        p = run('nft', '-j', 'list', 'set', 'inet', TABLE, 'ru_domains4', check=False)
        if p.returncode == 0:
            sets=[x['set'] for x in json.loads(p.stdout).get('nftables',[]) if 'set' in x]
            elements=sets[0].get('elem',[]) if sets else []
            print(json.dumps({'ru_domain_ipv4_entries':len(elements),'sample':elements[:8]}))
        else:
            print('.ru set inactive')


if __name__ == '__main__':
    try:
        main()
    except (RuntimeError, OSError, subprocess.SubprocessError, ValueError) as exc:
        print('ERROR: ' + str(exc), file=sys.stderr)
        sys.exit(1)
