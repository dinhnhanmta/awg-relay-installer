"""Local security checks and an optional real mosdns DNS classification smoke test.

Windows smoke test excludes Linux nftset/SO_MARK; it does not certify kernel routing.
"""
import importlib.util
import hashlib
import io
import json
import re
from pathlib import Path
import socket
import socketserver
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zipfile

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('ru_domain_bypass', HERE.parent / 'ru-domain-bypass.py')
addon = importlib.util.module_from_spec(spec)
spec.loader.exec_module(addon)


class Checks(unittest.TestCase):
    def test_launcher_pins_published_sources(self):
        root = HERE.parent
        launcher = (root / 'ru-bypass-all.sh').read_text(encoding='utf-8')
        entry = (root / 'install.sh').read_text(encoding='utf-8')
        for filename, contents in [('ru-domain-bypass.py', launcher), ('ru-bypass.sh', launcher),
                                   ('ru-bypass-all.sh', entry), ('panel_access.py', launcher),
                                   ('panel_access.py', entry)]:
            digest = hashlib.sha256((root / filename).read_bytes()).hexdigest()
            self.assertIn("'" + digest + "'", contents, filename)

    def test_archive_paths_are_not_extracted(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, 'w') as archive:
            archive.writestr('../../outside', 'unexpected')
            archive.writestr('mosdns', b'\x7fELFtest')
        self.assertEqual(addon.binary_from_zip(buf.getvalue()), b'\x7fELFtest')

    def test_wrong_executable_is_rejected(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, 'w') as archive:
            archive.writestr('mosdns', b'#!/bin/sh\necho wrong')
        with self.assertRaises(RuntimeError):
            addon.binary_from_zip(buf.getvalue())

    def test_missing_executable_is_rejected(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, 'w') as archive:
            archive.writestr('unrelated', b'\x7fELF')
        with self.assertRaises(RuntimeError):
            addon.binary_from_zip(buf.getvalue())

    def test_interface_injection_is_rejected(self):
        for value in ('ens3\nmalicious', 'ens3;echo', 'ens3"', '../outside'):
            with self.subTest(value=value), self.assertRaises(RuntimeError):
                addon.configuration(value)


def dns_classification_smoke(binary):
    class Server(socketserver.ThreadingUDPServer):
        allow_reuse_address = False
        daemon_threads = True

    def handler(ip):
        class Handler(socketserver.BaseRequestHandler):
            def handle(self):
                data, sock = self.request
                cursor = 12
                while data[cursor]:
                    cursor += data[cursor] + 1
                end = cursor + 5
                answer = b'\xc0\x0c' + struct.pack('!HHIH', 1, 1, 120, 4) + socket.inet_aton(ip)
                packet = data[:2] + struct.pack('!HHHHH', 0x8180, 1, 1, 0, 0) + data[12:end] + answer
                sock.sendto(packet, self.client_address)
        return Handler

    ru = Server(('127.0.0.1', 0), handler('198.51.100.10'))
    world = Server(('127.0.0.1', 0), handler('203.0.113.10'))
    for server in (ru, world):
        threading.Thread(target=server.serve_forever, daemon=True).start()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.bind(('127.0.0.1', 0))
        port = probe.getsockname()[1]
    config = addon.configuration('ens3')
    for plugin in config['plugins']:
        if plugin.get('type') == 'forward':
            target = ru if plugin['tag'] == 'ru_upstream' else world
            plugin['args']['upstreams'] = [{'addr': 'udp://127.0.0.1:' + str(target.server_address[1])}]
        if plugin.get('tag') == 'ru_query':
            plugin['args'] = [r for r in plugin['args'] if not r['exec'].startswith('nftset ')]
    config['plugins'] = [p for p in config['plugins'] if p.get('type') not in ('udp_server', 'tcp_server')]
    config['plugins'] += [{'type': 'udp_server', 'args': {'entry': 'main', 'listen': '127.0.0.1:' + str(port)}}]
    result = []
    try:
        test_root = (HERE.parent / 'tmp').resolve()
        with tempfile.TemporaryDirectory(prefix='mosdns-classification-', dir=test_root) as tmp:
            if Path(tmp).resolve().parent != test_root:
                raise RuntimeError('Test temporary path escaped workspace')
            path = Path(tmp) / 'config.json'
            path.write_text(json.dumps(config), encoding='utf-8')
            log = (Path(tmp) / 'mosdns.log').open('w+')
            kw = {'creationflags': subprocess.CREATE_NO_WINDOW} if sys.platform == 'win32' else {}
            process = subprocess.Popen([str(binary), 'start', '-c', str(path)], stdout=log, stderr=log, **kw)
            try:
                time.sleep(.8)
                if process.poll() is not None:
                    log.seek(0)
                    raise RuntimeError(log.read())
                names = ['yandex.ru', 'www.yandex.ru', 'test.RU', 'example.ru.com', 'notru.com', 'example.com', 'yandex.ru']
                for ident, name in enumerate(names, 100):
                    labels = b''.join(bytes([len(p)]) + p.encode() for p in name.split('.'))
                    packet = struct.pack('!HHHHHH', ident, 0x100, 1, 0, 0, 0) + labels + b'\0\0\1\0\1'
                    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                        sock.settimeout(4)
                        sock.sendto(packet, ('127.0.0.1', port))
                        answer, _ = sock.recvfrom(65535)
                    if len(answer) < 16 or answer[:2] != packet[:2]:
                        raise AssertionError('Invalid reply: ' + name)
                    ip = socket.inet_ntoa(answer[-4:])
                    expected = '198.51.100.10' if name.lower().endswith('.ru') else '203.0.113.10'
                    if ip != expected:
                        raise AssertionError((name, ip, expected))
                    result.append({'domain': name, 'resolver': 'relay-RU' if ip == '198.51.100.10' else 'exit'})
            finally:
                process.terminate()
                process.wait(timeout=10)
                log.close()
    finally:
        for server in (ru, world):
            server.shutdown()
            server.server_close()
    return result


if __name__ == '__main__':
    if len(sys.argv) == 3 and sys.argv[1] == '--mosdns':
        print(json.dumps({'dns_classification': dns_classification_smoke(Path(sys.argv[2]).resolve()),
                          'linux_routing_tested': False}, indent=2))
    else:
        unittest.main()
