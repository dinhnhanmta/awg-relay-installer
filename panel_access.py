"""Persist access to LucX / on TCP 2444 for kernel AWG VPN customers."""
import argparse
import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import time

PORT = 2444
BASE_PATH = '/'
TAG = 'awg-panel-vpn-access'
CHAIN = 'panel_vpn_dnat'
GUARD = Path('/root/amnezia-relay-deploy/kernel-legacy/guard.nft')
DATABASE = Path('/etc/x-ui/x-ui.db')


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def run(*args, data=None, check=True):
    p = subprocess.run(args, input=data, capture_output=True, text=True, timeout=90)
    require(not check or p.returncode == 0, ' '.join(args[:4]) + ': ' + p.stderr[-350:])
    return p


def panel_rule(local_ip):
    address = str(ipaddress.IPv4Address(local_ip))
    require(not ipaddress.ip_address(address).is_loopback, 'Panel target must be a WAN address')
    return (f'iifname "xui-awg1" ip saddr 10.8.0.0/24 ip daddr {address} '
            f'tcp dport {PORT} ct state {{ new, established, related }} '
            f'counter accept comment "{TAG}"')


def nat_chain(public_ip, local_ip):
    public = ipaddress.IPv4Address(public_ip)
    local = ipaddress.IPv4Address(local_ip)
    require(public.is_global, 'Relay IP must be a public IPv4')
    return (f'chain {CHAIN} {{\n type nat hook prerouting priority -111; policy accept;\n'
            f' iifname "xui-awg1" ip saddr 10.8.0.0/24 ip daddr {public} tcp dport {PORT} '
            f'counter dnat ip to {local}:{PORT}\n}}\n')


def render_guard(original, public_ip, local_ip):
    # Only replace our marked block/rule, including the earlier one-line server fix.
    text = re.sub(r'(?ms)^# awg-panel-vpn:nat begin\n.*?^# awg-panel-vpn:nat end\n', '', original)
    text = re.sub(r'(?m)^.*comment "' + TAG + r'"[^\n]*\n', '', text)
    hook = re.compile(r'(?m)^(\s*type filter hook input priority -10; policy accept;\n)')
    require(len(hook.findall(text)) == 1, 'Cannot identify the repository input guard')
    text = hook.sub(lambda m: m[1] + '  ' + panel_rule(local_ip) + '\n', text, count=1)
    require(text.count('table inet amnezia_legacy_relay {') == 1, 'Unexpected guard table')
    require(not re.search(r'\bchain\s+' + CHAIN + r'\b', text), 'Unmanaged panel DNAT chain exists')
    block = '# awg-panel-vpn:nat begin\n' + nat_chain(public_ip, local_ip) + '# awg-panel-vpn:nat end\n'
    return text.replace('table inet amnezia_legacy_relay {\n', 'table inet amnezia_legacy_relay {\n' + block, 1)


def normalize_panel(backup):
    """Change only the requested port/path; preserve login, keys and customer data."""
    with sqlite3.connect(DATABASE) as db:
        settings = dict(db.execute('select key,value from settings'))
        previous = {k: settings.get(k) for k in ('webPort', 'webBasePath')}
        desired = {'webPort': str(PORT), 'webBasePath': BASE_PATH}
        if previous == desired:
            return False
        with sqlite3.connect(backup / 'panel.before.db') as copy:
            db.backup(copy)
        with db:
            for key, value in desired.items():
                changed = db.execute('update settings set value=? where key=?', (value, key))
                if not changed.rowcount:
                    db.execute('insert into settings(key,value) values(?,?)', (key, value))
        try:
            run('systemctl', 'restart', 'x-ui.service')
        except BaseException:
            with db:
                for key, value in previous.items():
                    if value is None:
                        db.execute('delete from settings where key=?', (key,))
                    else:
                        db.execute('update settings set value=? where key=?', (value, key))
            run('systemctl', 'restart', 'x-ui.service', check=False)
            raise
    return True


def install(relay_ip=None):
    require(os.geteuid() == 0, 'Run as root on the relay')
    require(GUARD.is_file() and not GUARD.is_symlink() and DATABASE.is_file(),
            'Repository kernel guard and LucX database are required')
    route = json.loads(run('ip', '-j', '-4', 'route', 'get', '1.1.1.1').stdout)[0]
    local = str(ipaddress.IPv4Address(route.get('prefsrc') or route.get('src')))
    public = str(ipaddress.IPv4Address(relay_ip or local))
    require(ipaddress.ip_address(public).is_global,
            'Floating/NAT relay: pass --relay-ip PUBLIC_IPV4')
    original = GUARD.read_text()
    updated = render_guard(original, public, local)
    current = json.loads(run('nft', '-j', 'list', 'table', 'inet', 'amnezia_legacy_relay').stdout)
    old_rules = [x['rule'] for x in current['nftables'] if x.get('rule', {}).get('comment') == TAG]
    existing_chain = any(x.get('chain', {}).get('name') == CHAIN for x in current['nftables'])
    if existing_chain:
        require('# awg-panel-vpn:nat begin\n' in original, 'Unmanaged runtime panel chain exists')
    commands = ['delete rule inet amnezia_legacy_relay input_guard handle ' + str(x['handle']) for x in old_rules]
    if existing_chain:
        commands += ['flush chain inet amnezia_legacy_relay ' + CHAIN,
                     'delete chain inet amnezia_legacy_relay ' + CHAIN]
    commands += ['add table inet amnezia_legacy_relay {\n' + nat_chain(public, local) + '}\n',
                 'insert rule inet amnezia_legacy_relay input_guard ' + panel_rule(local)]
    batch = '\n'.join(commands) + '\n'
    run('nft', '-c', '-f', '-', data=batch)
    backup = GUARD.parent.parent / ('panel-access-' + str(time.time_ns()))
    backup.mkdir(mode=0o700)
    (backup / 'guard.before.nft').write_text(original)
    (backup / 'nft.before.json').write_text(json.dumps(current))
    if shutil.which('ufw') and 'Status: active' in run('ufw', 'status', check=False).stdout:
        run('ufw', 'allow', str(PORT) + '/tcp', 'comment', 'LucX panel')
    restarted = normalize_panel(backup)
    # A panel restart may recreate the guard, so rebuild the runtime transaction after it.
    if restarted:
        current = json.loads(run('nft', '-j', 'list', 'table', 'inet', 'amnezia_legacy_relay').stdout)
        commands = ['delete rule inet amnezia_legacy_relay input_guard handle ' + str(x['rule']['handle'])
                    for x in current['nftables'] if x.get('rule', {}).get('comment') == TAG]
        if any(x.get('chain', {}).get('name') == CHAIN for x in current['nftables']):
            commands += ['flush chain inet amnezia_legacy_relay ' + CHAIN,
                         'delete chain inet amnezia_legacy_relay ' + CHAIN]
        commands += ['add table inet amnezia_legacy_relay {\n' + nat_chain(public, local) + '}\n',
                     'insert rule inet amnezia_legacy_relay input_guard ' + panel_rule(local)]
        batch = '\n'.join(commands) + '\n'
        run('nft', '-c', '-f', '-', data=batch)
    temporary = GUARD.with_name('guard.nft.panel-new')
    require(not temporary.exists() and not temporary.is_symlink(), 'Temporary guard file occupied')
    try:
        temporary.write_text(updated)
        temporary.chmod(GUARD.stat().st_mode & 0o777)
        os.replace(temporary, GUARD)
        try:
            run('nft', '-f', '-', data=batch)
        except BaseException:
            GUARD.write_text(original)
            raise
    finally:
        temporary.unlink(missing_ok=True)
    print(f'PANEL VPN READY: https://{public}:{PORT}/; guard persisted; panel restarted={restarted}')
    print('Panel hostname and HTTPS certificate are retained. Provider firewall must allow TCP 2444.')
    return {'port': PORT, 'path': BASE_PATH, 'relay_ip': public, 'local_ip': local,
            'panel_restarted': restarted, 'backup': str(backup)}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--relay-ip')
    args = parser.parse_args()
    os.umask(0o077)
    try:
        install(args.relay_ip)
    except (RuntimeError, OSError, ValueError, sqlite3.Error) as exc:
        parser.exit(1, 'ERROR: ' + str(exc) + '\n')
