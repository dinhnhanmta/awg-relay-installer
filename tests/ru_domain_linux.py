"""Exercise the real mosdns binary and kernel forwarding in isolated namespaces.

No production routes, firewall rules, VPN peers, services or databases are edited.
Run with the addon in the repository root and mosdns in this tests directory.
"""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
import uuid

BASE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('addon', BASE.parent / 'ru-domain-bypass.py')
addon = importlib.util.module_from_spec(spec)
spec.loader.exec_module(addon)
prefix = os.environ.get('AWG_RU_TEST_PREFIX') or 'rudiag-' + uuid.uuid4().hex[:8]
spaces = {key: prefix + '-' + key for key in ('r', 'c', 'w', 'o')}
created = []
links = []
processes = []
records = []


def run(*a, data=None, check=True, timeout=20):
    p = subprocess.run(a, input=data, capture_output=True, text=True, timeout=timeout)
    if check and p.returncode:
        raise RuntimeError(str(a[:8]) + ': ' + p.stderr[-700:])
    return p.stdout.strip()


def ns(role, *a, **kwargs):
    return run('ip', 'netns', 'exec', spaces[role], *a, **kwargs)


def nft(role, text):
    ns(role, 'nft', '-c', '-f', '-', data=text)
    ns(role, 'nft', '-f', '-', data=text)


def production():
    document=json.loads(run('nft','-j','-s','list','ruleset'))
    static=[]
    for item in document['nftables']:
        if 'metainfo' in item or 'element' in item:continue
        for kind in ('set','map'):
            if kind in item:item[kind].pop('elem',None)
        static.append(item)
    return {
        'routes': run('ip', '-4', 'route', 'show', 'table', 'all'),
        'rules': run('ip', '-4', 'rule'),
        'firewall_static_sha256': hashlib.sha256(json.dumps(static,sort_keys=True).encode()).hexdigest(),
        'services': run('systemctl', 'show', 'amnezia-native32.service', 'x-ui.service', '-p', 'MainPID', '-p', 'ActiveState', check=False)
    }


def veth(left, lname, lip, right, rname, rip, index):
    a = 'rd' + prefix[7:15] + str(index) + 'a'
    b = a[:-1] + 'b'
    run('ip', 'link', 'add', a, 'type', 'veth', 'peer', 'name', b)
    links.extend([a, b])
    for role, old, new, address in [(left, a, lname, lip), (right, b, rname, rip)]:
        run('ip', 'link', 'set', old, 'netns', spaces[role])
        ns(role, 'ip', 'link', 'set', old, 'name', new)
        ns(role, 'ip', 'addr', 'add', address, 'dev', new)
        ns(role, 'ip', 'link', 'set', new, 'up')


def spawn(role, code):
    p = subprocess.Popen(['ip', 'netns', 'exec', spaces[role], 'python3', '-u', '-c', code],
                         stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    processes.append(p)
    return p


def query(name, role='c', server='1.1.1.1', port=53, transport='udp'):
    code = r'''import socket,struct,json
name=__NAME__
q=struct.pack('!HHHHHH',12345,256,1,0,0,0)+b''.join(bytes([len(p)])+p.encode() for p in name.split('.'))+b'\0\0\1\0\1'
if __TRANSPORT__=='tcp':
 s=socket.socket();s.settimeout(4);s.connect((__SERVER__,__PORT__))
 s.sendall(struct.pack('!H',len(q))+q);header=s.recv(2);n=struct.unpack('!H',header)[0];a=b''
 while len(a)<n:a+=s.recv(n-len(a))
else:
 s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM);s.settimeout(4)
 s.sendto(q,(__SERVER__,__PORT__));a,_=s.recvfrom(65535)
assert len(a)>16 and a[:2]==q[:2] and a[3]&15==0,a.hex()
print(socket.inet_ntoa(a[-4:]))
'''.replace('__NAME__', repr(name)).replace('__SERVER__', repr(server)).replace('__PORT__', str(port)).replace('__TRANSPORT__',repr(transport))
    return ns(role, 'python3', '-c', code)


def http(source, destination, expected):
    text = ns('c', 'curl', '--noproxy', '*', '--interface', source, '-fsS', '--max-time', '4',
              'http://' + destination + ':18080/')
    answer = json.loads(text)
    assert answer['path'] == expected, (destination, answer, expected)
    records.append({'source': source, 'destination': destination, 'path': answer['path']})


def terminate(_sig, _frame):
    raise SystemExit('Bounded test terminated')


signal.signal(signal.SIGTERM, terminate)
before = production()
result = {}
try:
    for key in spaces:
        run('ip', 'netns', 'add', spaces[key])
        created.append(spaces[key])
        ns(key, 'ip', 'link', 'set', 'lo', 'up')
    veth('r', 'xui-awg1', '10.8.0.1/24', 'c', 'client0', '10.8.0.31/24', 1)
    veth('r', 'ens3', '192.0.2.1/24', 'w', 'wan0', '192.0.2.2/24', 2)
    veth('r', 'awg32', '10.203.32.2/30', 'o', 'exit0', '10.203.32.1/30', 3)
    ns('r', 'sysctl', '-q', '-w', 'net.ipv4.ip_forward=1', 'net.ipv4.conf.all.rp_filter=0',
       'net.ipv4.conf.default.rp_filter=0')
    for name in ('xui-awg1', 'ens3', 'awg32'):
        ns('r', 'sysctl', '-q', '-w', 'net.ipv4.conf.' + name + '.rp_filter=0')
    ns('r', 'ip', 'route', 'add', 'default', 'via', '192.0.2.2')
    ns('c', 'ip', 'route', 'add', 'default', 'via', '10.8.0.1')
    for table, target in [('51832', ['dev', 'awg32', 'src', '10.203.32.2']),
                          ('51833', ['via', '192.0.2.2', 'dev', 'ens3'])]:
        ns('r', 'ip', 'route', 'add', 'table', table, 'default', *target)
    ns('r', 'ip', 'rule', 'add', 'pref', '10021', 'from', '10.8.0.0/24', 'fwmark', '0x52000000/0xff000000', 'table', '51833')
    ns('r', 'ip', 'rule', 'add', 'pref', str(addon.REPLY_PRIORITY), 'from', '10.8.0.1/32', 'to', '10.8.0.0/24', 'table', 'main')
    for pref, command in [(10023, ['table', '51832']), (10024, ['unreachable'])]:
        ns('r', 'ip', 'rule', 'add', 'pref', str(pref), 'fwmark', addon.MARK + '/' + addon.MASK, *command)
    ns('r', 'ip', 'rule', 'add', 'pref', '10031', 'from', '10.8.0.0/24', 'table', '51832')
    for role, ips in [('w', ['77.88.8.8', '77.88.8.1']), ('o', ['1.1.1.1', '9.9.9.9'])]:
        for address in ips + ['198.51.100.10', '203.0.113.10', '77.88.55.80']:
            ns(role, 'ip', 'addr', 'add', address + '/32', 'dev', 'lo')
        # Fake resolvers and websites exist entirely inside the isolated network.
        code = r'''import socketserver,socket,struct,threading,json,http.server
IP=__IP__;ROLE=__ROLE__;IPS=__IPS__
class DNS(socketserver.BaseRequestHandler):
 def handle(self):
  q,s=self.request;i=12
  while q[i]:i+=q[i]+1
  question=q[12:i+5]
  a=q[:2]+struct.pack('!HHHHH',0x8180,1,1,0,0)+question+b'\xc0\x0c'+struct.pack('!HHIH',1,1,120,4)+socket.inet_aton(IP)
  s.sendto(a,self.client_address)
class HTTP(http.server.BaseHTTPRequestHandler):
 def do_GET(self):
  b=json.dumps({'path':ROLE,'source':self.client_address[0]}).encode()
  self.send_response(200);self.send_header('Content-Length',str(len(b)));self.end_headers();self.wfile.write(b)
 def log_message(self,*a):pass
servers=[]
for address in IPS:
 server=socketserver.ThreadingUDPServer((address,53),DNS);servers.append(server)
 threading.Thread(target=server.serve_forever,daemon=True).start()
http.server.ThreadingHTTPServer(('0.0.0.0',18080),HTTP).serve_forever()
'''.replace('__IP__', repr('198.51.100.10' if role == 'w' else '203.0.113.10')).replace('__ROLE__', repr('relay' if role == 'w' else 'out')).replace('__IPS__',repr(ips))
        spawn(role, code)
    base_rules = '''table inet amnezia_legacy_relay {
 chain input_guard { type filter hook input priority -10; policy accept;
  iifname "xui-awg1" drop
 }
 chain forward_guard { type filter hook forward priority -10; policy accept;
  iifname "xui-awg1" ip saddr 10.8.0.0/24 oifname "ens3" ct mark & 0xff000000 == 0x52000000 accept
  iifname "ens3" oifname "xui-awg1" ct state established,related accept
  iifname "xui-awg1" oifname != "awg32" drop
  oifname "xui-awg1" iifname != "awg32" drop
 }
 chain postrouting_nat { type nat hook postrouting priority 99; policy accept;
  ip saddr 10.8.0.0/24 oifname "awg32" snat ip to 10.203.32.2
  ip saddr 10.8.0.0/24 oifname "ens3" masquerade
 }
}
table inet ip_ru {
 chain classify { type filter hook prerouting priority -150; policy accept;
  iifname "xui-awg1" ct mark & 0xff000000 == 0x52000000 meta mark set (meta mark & 0x00ffffff) | 0x52000000 return
  iifname "xui-awg1" ip daddr 77.88.0.0/16 ct mark set (ct mark & 0x00ffffff) | 0x52000000 meta mark set (meta mark & 0x00ffffff) | 0x52000000
 }
}
'''
    nft('r', base_rules)
    nft('r', addon.firewall())
    config = BASE / 'namespace-config.json'
    settings=addon.configuration('ens3');settings['log']['level']='debug'
    config.write_text(json.dumps(settings))
    log = (BASE / 'namespace-mosdns.log').open('w+')
    process = subprocess.Popen(['ip', 'netns', 'exec', spaces['r'], str(BASE / 'mosdns'), 'start', '-c', str(config)], stdout=log, stderr=log)
    processes.append(process)
    time.sleep(.8)
    if process.poll() is not None:
        log.seek(0)
        raise RuntimeError(log.read())
    print('DIRECT_UPSTREAM',query('yandex.ru','r','77.88.8.8'),file=sys.stderr)
    print('LOCAL_MOSDNS',query('yandex.ru','r','127.0.0.1',15353),file=sys.stderr)
    dns_redirect = f'''add rule inet {addon.TABLE} dns_redirect iifname "xui-awg1" ip saddr 10.8.0.0/24 udp dport 53 meta mark set meta mark & 0x00ffffff ct mark set ct mark & 0x00ffffff dnat ip to 10.8.0.1:15353
add rule inet {addon.TABLE} dns_redirect iifname "xui-awg1" ip saddr 10.8.0.0/24 tcp dport 53 meta mark set meta mark & 0x00ffffff ct mark set ct mark & 0x00ffffff dnat ip to 10.8.0.1:15353
'''
    nft('r', dns_redirect)
    for name in ['yandex.ru', 'www.yandex.ru', 'test.RU', 'example.ru.com', 'notru.com', 'example.com', 'yandex.ru']:
        ip = query(name)
        expected = '198.51.100.10' if name.lower().endswith('.ru') else '203.0.113.10'
        assert ip == expected, (name, ip)
        records.append({'domain': name, 'answer': ip})
    for name in ['yandex.ru','example.com']:
        ip=query(name,transport='tcp')
        assert ip==('198.51.100.10' if name.endswith('.ru') else '203.0.113.10')
        records.append({'domain':name,'transport':'tcp','answer':ip})
    ns('r','nft','flush','set','inet',addon.TABLE,'ru_domains4')
    assert query('yandex.ru')=='198.51.100.10'
    learned = ns('r', 'nft', 'list', 'set', 'inet', addon.TABLE, 'ru_domains4')
    assert '198.51.100.10' in learned and '/24' not in learned, learned
    for source in ['10.8.0.31', '10.8.0.88']:
        if source.endswith('.88'):
            ns('c', 'ip', 'addr', 'add', source + '/24', 'dev', 'client0')
        http(source, '77.88.55.80', 'relay')  # country-IP rule
        http(source, '198.51.100.10', 'relay')  # foreign IP learned from .ru
        http(source, '203.0.113.10', 'out')  # other DNS/IP
    # Remove only extension resources; IP-country bypass must keep working.
    chain = json.loads(ns('r', 'nft', '-j', 'list', 'chain', 'inet', 'amnezia_legacy_relay', 'input_guard'))
    handles = [x['rule']['handle'] for x in chain['nftables'] if x.get('rule', {}).get('comment') == addon.TAG]
    nft('r', '\n'.join('delete rule inet amnezia_legacy_relay input_guard handle ' + str(h) for h in handles) + '\ndelete table inet ' + addon.TABLE + '\n')
    http('10.8.0.31', '198.51.100.10', 'out')
    http('10.8.0.31', '77.88.55.80', 'relay')
    assert query('yandex.ru')=='203.0.113.10','Original client DNS was not restored'
    result = {'linux_dns_and_nft_routing_passed': True, 'new_client_automatic': True,
              'domain_set_exact_ipv4': True, 'cache_repopulates_domain_set':True,
              'tcp_dns_passed':True,'rollback_restores_original_dns':True,
              'rollback_preserves_ip_country_bypass': True, 'records': records}
except BaseException:
    print('ISOLATED_TEST_DEBUG', file=sys.stderr)
    if 'log' in globals():
        log.flush(); log.seek(0)
        print(log.read()[-6000:], file=sys.stderr)
    if 'r' in spaces and spaces['r'] in created:
        print(ns('r', 'nft', 'list', 'ruleset', check=False), file=sys.stderr)
        print(ns('r', 'ip', '-4', 'route', 'show', 'table', 'all', check=False), file=sys.stderr)
        print(ns('r','ss','-lun',check=False),file=sys.stderr)
        print(ns('r','ip','-4','rule',check=False),file=sys.stderr)
    for p in processes:
        if p.poll() is not None and p.stderr:
            print(p.stderr.read()[-1000:], file=sys.stderr)
    raise
finally:
    for p in reversed(processes):
        p.terminate()
        try:
            p.wait(timeout=5)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait()
    for name in reversed(created):
        run('ip', 'netns', 'delete', name, check=False)
    for name in links:
        run('ip', 'link', 'delete', name, check=False)
    after = production()
    result['production_comparison']={k:before[k]==after[k] for k in before}
    result['production_host_network_and_services_unchanged'] = before == after
    if before!=after:print('CHANGED_HOST_FIELDS',list(k for k in before if before[k]!=after[k]),file=sys.stderr)
    print(json.dumps(result, indent=2))
    assert before == after, 'Production state changed externally during test'
