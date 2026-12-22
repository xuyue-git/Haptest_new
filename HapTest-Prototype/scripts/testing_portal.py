"""Start the local testing workbench; jobs only start on UI requests."""
from __future__ import annotations
import argparse
import json
import os
from pathlib import Path
import sys
import webbrowser
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from haprepair.testing_portal import create_server
from haprepair.portal_jobs import PORTAL_SCOPE as SCOPE


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=61880)
    parser.add_argument('--open', action='store_true')
    parser.add_argument('--state-dir', type=Path)
    args = parser.parse_args()
    target = ROOT / 'out/testing-portal-server.json'
    try:
        server = create_server(args.port, args.state_dir)
    except (OSError, RuntimeError) as startup_error:
        # Reuse only this workbench's recorded service and exact protocol identity.
        if isinstance(startup_error, RuntimeError) and str(startup_error) != '工作台数据目录已被另一服务占用，请使用已有页面或独立 --state-dir。':
            raise
        if args.port == 0 or args.state_dir is not None: raise
        metadata = json.loads(target.read_text(encoding='utf-8')) if target.is_file() else {}
        expected = f'http://127.0.0.1:{args.port}'
        if metadata.get('url') != expected or metadata.get('root') != str(ROOT): raise
        with urlopen(expected + '/api/identity', timeout=3) as response:
            state = json.loads(response.read())
            if not response.headers.get('Server', '').startswith('HapTestPortal/1') or state.get('scope') != SCOPE or not isinstance(state.get('csrfToken'), str):
                raise RuntimeError('Port belongs to another service')
        print(json.dumps(dict(metadata, reused=True), ensure_ascii=True), flush=True)
        if args.open: webbrowser.open(expected)
        return
    url = f'http://127.0.0.1:{server.server_port}'
    metadata = dict(pid=os.getpid(), url=url, root=str(ROOT))
    target.parent.mkdir(exist_ok=True)
    target.write_text(json.dumps(metadata, ensure_ascii=True, indent=2), encoding='utf-8')
    print(json.dumps(metadata, ensure_ascii=True), flush=True)
    if args.open: webbrowser.open(url)
    try: server.serve_forever()
    except KeyboardInterrupt: pass
    finally: server.server_close()


if __name__ == '__main__': main()
