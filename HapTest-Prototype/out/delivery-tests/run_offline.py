"""Current complete regression receipt, with loopback-only Python networking."""
import sys
sys.dont_write_bytecode = True
import ipaddress
import json
from pathlib import Path
import socket
import time
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))

def main():
    logfile, receipt = HERE / 'full-suite.log', HERE / 'full-suite.json'
    assert not logfile.exists() and not receipt.exists()
    blocked = []
    connect, connect_ex, resolve = socket.socket.connect, socket.socket.connect_ex, socket.getaddrinfo
    def permitted(host):
        if isinstance(host, bytes):
            host = host.decode('ascii')
        try:
            return ipaddress.ip_address(host).is_loopback
        except ValueError:
            return host.lower() == 'localhost'
    def guard_address(address):
        if isinstance(address, tuple) and not permitted(address[0]):
            blocked.append('external-address-blocked')
            raise AssertionError('Offline regression prohibits external networking')
    def safe_connect(sock, address):
        guard_address(address)
        return connect(sock, address)
    def safe_connect_ex(sock, address):
        guard_address(address)
        return connect_ex(sock, address)
    def safe_resolve(host, *args, **kwargs):
        if host is not None and not permitted(host):
            blocked.append('external-dns-blocked')
            raise AssertionError('Offline regression prohibits external DNS')
        return resolve(host, *args, **kwargs)
    suite = unittest.defaultTestLoader.discover(str(ROOT / 'tests'))
    start = time.monotonic()
    with logfile.open('x', encoding='utf-8') as log, patch('socket.socket.connect', safe_connect), patch('socket.socket.connect_ex', safe_connect_ex), patch('socket.getaddrinfo', safe_resolve):
        result = unittest.TextTestRunner(stream=log, verbosity=2).run(suite)
    data = dict(tests=result.testsRun, passed=result.testsRun-len(result.failures)-len(result.errors)-len(result.skipped),
                distinctTestIDs=len({test.id() for test, _ in result.failures + result.errors}),
                failures=len(result.failures), errors=len(result.errors), skipped=len(result.skipped),
                skipReasons=[reason for _, reason in result.skipped], successful=result.wasSuccessful(),
                elapsedSeconds=round(time.monotonic()-start, 3), blockedExternalAttempts=blocked,
                inferenceRequests=0, scope='current offline tool suite; not native or live model acceptance')
    data.pop('distinctTestIDs')
    receipt.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(data, ensure_ascii=True), flush=True)
    if not result.wasSuccessful() or blocked:
        raise SystemExit(1)

if __name__ == '__main__':
    main()
