"""Normalize HapTest artifacts without claiming unavailable DOM observations."""
from __future__ import annotations

import base64
from collections import Counter
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import re
from typing import Any
import urllib.parse
import urllib.request

UPSTREAM = 'c6ccd7a418a4e14456905f57bf33d23e04730ced'


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + '\n', encoding='utf-8')


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding='utf-8-sig'))


def timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def rect_of(node: dict) -> dict | None:
    value = node.get('rect')
    if isinstance(value, dict):
        result = {k: float(value[k]) for k in ('x', 'y', 'width', 'height')}
    else:
        bounds = node.get('bounds')
        if isinstance(bounds, str):
            points = re.findall(r'\[\s*(-?[\d.]+)\s*,\s*(-?[\d.]+)\s*\]', bounds)
        elif isinstance(bounds, list):
            points = [(p['x'], p['y']) if isinstance(p, dict) else p for p in bounds]
        else:
            return None
        if len(points) != 2:
            return None
        (x, y), (right, bottom) = [tuple(map(float, p)) for p in points]
        result = dict(x=min(x, right), y=min(y, bottom), width=abs(right-x), height=abs(bottom-y))
    if not all(math.isfinite(v) for v in result.values()) or min(result['width'], result['height']) < 0:
        raise ValueError('Invalid node rectangle')
    return result


def import_haptest(raw: dict, scenario: str) -> dict:
    if not scenario.strip():
        raise ValueError('A scenario identifier is required')
    if 'success' in raw:
        if raw['success'] is not True or not isinstance(raw.get('data'), dict):
            raise ValueError('HapTest API response failed or has no hierarchy')
        raw = raw['data']
    viewport = raw.get('windowSize')
    if 'jsonHierarchy' in raw:
        root, format_name = raw['jsonHierarchy'], 'ui-viewer'
    elif isinstance(raw.get('viewTree'), dict) and 'root' in raw['viewTree']:
        root, format_name = raw['viewTree']['root'], 'serialized-page'
        snapshot = raw.get('snapshot', {})
        viewport = [snapshot.get('screenWidth'), snapshot.get('screenHeight')]
    elif 'attributes' in raw and 'children' in raw:
        root, format_name = raw, 'raw-dump'
    else:
        raise ValueError('Unrecognized HapTest format: expected viewer, Page or attributes dump')
    if not isinstance(root, dict):
        raise ValueError('Hierarchy root must be an object')
    root_rect = rect_of(root.get('attributes', root))
    if not viewport or any(v is None for v in viewport):
        if not root_rect or root_rect['x'] != 0 or root_rect['y'] != 0:
            raise ValueError('Cannot infer viewport; supply a viewer or Page export with screen dimensions')
        viewport = [root_rect['width'], root_rect['height']]
    width, height = map(float, viewport)
    if not all(math.isfinite(v) and v > 0 for v in (width, height)):
        raise ValueError('Invalid viewport')
    nodes: list[dict] = []

    def walk(node: dict, path: str, parent: str | None, depth: int = 0) -> None:
        if depth > 200 or len(nodes) >= 20000:
            raise ValueError('Hierarchy exceeds prototype limits')
        attributes = node.get('attributes', node)
        rect = rect_of(attributes)
        node_id = str(attributes.get('id') or '')
        key = node_id or path
        item = {'key': key, 'match': 'id' if node_id else 'structural-path', 'parent': parent,
                'type': attributes.get('_type', attributes.get('type', '')),
                'text': attributes.get('text', ''), 'rect': rect,
                'clickable': attributes.get('clickable') in (True, 'true'),
                'visible': attributes.get('visible') not in (False, 'false'),
                'enabled': attributes.get('enabled') not in (False, 'false'),
                'description': attributes.get('description', attributes.get('hint', '')),
                'source_hint': attributes.get('debugLine'), 'path': path}
        nodes.append(item)
        for index, child in enumerate(node.get('children', [])):
            walk(child, f'{path}/{index}', key, depth + 1)

    walk(root, 'root', None)
    counts = Counter(n['key'] for n in nodes)
    for node in nodes:
        if counts[node['key']] > 1:
            node['key'] = f"{node['key']}@{node['path']}"
            node['match'] = 'ambiguous-id'
    return {'schema': 1, 'scenario': scenario, 'producer': 'haptest-import', 'captured_at': raw.get('updatedAt'),
            'imported_at': timestamp(), 'upstream_commit': UPSTREAM, 'input_format': format_name,
            'viewport': {'width': width, 'height': height}, 'capabilities': ['geometry', 'text'],
            'page': raw.get('pagePath', ''), 'package': raw.get('packageName', raw.get('bundleName', '')),
            'nodes': nodes, 'warnings': ['Native hierarchy is not DOM; text clipping and hit testing are unavailable.',
                                       'Imported geometry findings require manual review of scrollable regions.']}


def capture_haptest(base_url: str, output: Path, scenario: str, bundle: str | None = None,
                    target: str | None = None) -> dict:
    parts = urllib.parse.urlsplit(base_url)
    if parts.scheme != 'http' or parts.hostname not in ('localhost', '127.0.0.1', '::1') or parts.username:
        raise ValueError('HapTest viewer must use a local http URL')
    output.mkdir(parents=True, exist_ok=True)

    def request(route: str, body: dict | None = None) -> Any:
        req = urllib.request.Request(base_url.rstrip('/') + route,
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={'Content-Type': 'application/json'})
        with urllib.request.urlopen(req, timeout=60) as response:
            data = json.load(response)
        if data.get('success') is not True:
            raise ValueError('HapTest viewer request failed')
        return data['data']

    if bundle or target:
        request('/api/harmony/connect', {k: v for k, v in {'bundleName': bundle, 'connectKey': target}.items() if v})
    # The upstream screenshot endpoint refreshes; hierarchy reads that same cached Page.
    screenshot = request('/api/harmony/screenshot')
    raw = request('/api/harmony/hierarchy')
    write_json(output / 'haptest-original.json', raw)
    encoded = screenshot.split(',', 1)[1] if screenshot.startswith('data:') else screenshot
    image = base64.b64decode(encoded, validate=True)
    if not image.startswith(b'\x89PNG\r\n\x1a\n'):
        raise ValueError('Viewer did not return a PNG screenshot')
    (output / 'screenshot.png').write_bytes(image)
    evidence = import_haptest(raw, scenario)
    evidence.update(producer='haptest-viewer', captured_at=timestamp(), screenshot='screenshot.png')
    evidence['warnings'].append('Use an exclusive viewer session; other clients can refresh the shared cache.')
    write_json(output / 'evidence.json', evidence)
    return evidence
