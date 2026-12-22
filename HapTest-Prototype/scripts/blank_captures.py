"""Count recorded screenshots that hold a single colour (failed captures). No device or model access."""
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'scripts')]
from PIL import Image
from haprepair.layout_consistency import ROLES
from layout_corpus import CORPORA, aligned

if __name__ == '__main__':
    result = {}
    for name, (_, *folders) in CORPORA.items():
        if not all((ROOT / 'out' / f / 'observations').is_dir() for f in folders):
            continue
        blank, total = [], 0
        for label, files in aligned(dict(zip(ROLES, folders))):
            for role, path in files.items():
                total += 1
                with Image.open(path.with_name('native.png')) as image:
                    ranges = image.convert('RGB').getextrema()
                if all(low == high for low, high in ranges):
                    blank.append(dict(role=role, capture=path.parent.name, colour=[low for low, _ in ranges]))
        result[name] = dict(captures=total, blank=blank)
        print(name, total, len(blank), json.dumps(blank, ensure_ascii=False), flush=True)
    Path(sys.argv[1]).write_text(json.dumps(result, ensure_ascii=False, indent=1) + '\n', encoding='utf-8')
