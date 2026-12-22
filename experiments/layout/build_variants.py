"""Build two isolated packages from the dual-repair source. No model request, no device access.

toolbar: reference fix written by hand (by the assistant, not by a model request in the repair workflow).
faults:  five hard-coded sizes or positions, each reasonable on one device class and wrong on another, written before any device run.
"""
import json
import os
from pathlib import Path
import subprocess
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
PRIOR = HERE.with_name('deepseek-dual-native-20261207')
sys.path.insert(0, str(PRIOR))
from verify_dual import APP_SCOPE, IGNORED_SOURCE_NAMES, copy_source, inspect_project, read, read_hap, select_hap, sha, tree_hashes, write_json

PAGES = 'entry/src/main/ets/pages/'
TOOLBAR = [
    (PAGES+'NoteEditor.ets', "import router from '@ohos.router';\n", "import router from '@ohos.router';\nimport { LengthMetrics } from '@kit.ArkUI';\n"),
    (PAGES+'NoteEditor.ets', "        Scroll() {\n          Row({ space: 6 }) {\n            Button('B')",
     "        // 窄屏自动换行，避免后面的按钮被挤到屏幕外\n        Flex({ wrap: FlexWrap.Wrap, space: { main: LengthMetrics.vp(6), cross: LengthMetrics.vp(6) } }) {\n            Button('B')"),
    (PAGES+'NoteEditor.ets', "              .onClick(() => { this.pickDocument(); })\n          }\n          .padding({ left: 12, right: 12 })\n        }\n"
     "        .scrollable(ScrollDirection.Horizontal)\n        .scrollBar(BarState.Off)\n        .width('100%')\n        .height(40)\n        .align(Alignment.Start)\n",
     "              .onClick(() => { this.pickDocument(); })\n        }\n        .width('100%')\n        .padding({ left: 12, right: 12, top: 5, bottom: 5 })\n"),
]
FAULTS = [
    # 1. Tag field given a tablet-sized fixed width: the add button leaves the phone window.
    (PAGES+'NoteEditor.ets', "TextInput({ placeholder: I18n.attachTagHint, text: this.tagInput })\n          .layoutWeight(1)",
     "TextInput({ placeholder: I18n.attachTagHint, text: this.tagInput })\n          .width(340)"),
    # 2. Save button indented by a fixed wide-screen offset: leaves the phone window.
    (PAGES+'Settings.ets', "Button(I18n.syncSave)\n            .margin({ top: 18 })", "Button(I18n.syncSave)\n            .margin({ top: 18, left: 320 })"),
    # 3. Search field fixed to its phone width: wide screens keep a short field and blank space. No rule covers this; expected miss.
    (PAGES+'NoteSearch.ets', "TextInput({ placeholder: I18n.searchHint, text: this.query })\n          .layoutWeight(1)",
     "TextInput({ placeholder: I18n.searchHint, text: this.query })\n          .width(196)"),
    # 4. Sidebar given a phone-sized fixed height: its sync row falls below the shorter tablet and PC windows.
    (PAGES+'Index.ets', "    .width('42%')\n    .height('100%')\n    .backgroundColor('#FFFFFF')\n  }\n\n  @Builder\n  coverDialog()",
     "    .width('42%')\n    .height(688)\n    .backgroundColor('#FFFFFF')\n  }\n\n  @Builder\n  coverDialog()"),
    # 5. Preview button placed at tablet coordinates: lands on the delete button on the phone.
    (PAGES+'NoteEditor.ets', "          .margin({ right: 8 })\n          .onClick(() => {\n            this.showPreview = !this.showPreview;",
     "          .position({ x: 240, y: 10 })\n          .onClick(() => {\n            this.showPreview = !this.showPreview;"),
]
VARIANTS = {'toolbar': TOOLBAR, 'faults': FAULTS}


def build(name):
    base = read(PRIOR/'build.json')
    source = Path(base['source'])
    assert tree_hashes(source, IGNORED_SOURCE_NAMES) == base['sourceHashes']
    target = Path.home()/('HapTestLayout20261217'+name)
    copy_source(source, target)
    bundle = 'cn.lancenas.joplinhap.haptest20261217'+name
    manifest = target/APP_SCOPE
    former = base['application']['bundle'].encode()
    assert manifest.read_bytes().count(former) == 1
    manifest.write_bytes(manifest.read_bytes().replace(former, bundle.encode()))
    touched, edits = {APP_SCOPE}, []
    for relative, before, after in VARIANTS[name]:
        path = target/relative
        raw = path.read_bytes().decode('utf-8')
        newline = '\r\n' if '\r\n' in raw else '\n'
        text = raw.replace('\r\n', '\n')
        assert text.count(before) == 1, (relative, text.count(before), before[:60])
        path.write_bytes(text.replace(before, after).replace('\n', newline).encode('utf-8'))
        touched.add(relative)
        edits.append(dict(path=relative, before=before, after=after))
    expected = tree_hashes(target, IGNORED_SOURCE_NAMES)
    assert set(expected) == set(base['sourceHashes']) and {f for f, d in expected.items() if d != base['sourceHashes'][f]} == touched
    tools = read(ROOT/'out/harmony-app-qualification-20261018/toolchain.json')
    with (HERE/(name+'-build.log')).open('xb') as log:
        result = subprocess.run(tools['command'], cwd=target, env=dict(os.environ, **tools['session_environment']), stdout=log, stderr=subprocess.STDOUT, timeout=400)
    assert result.returncode == 0 and b'BUILD SUCCESSFUL' in (HERE/(name+'-build.log')).read_bytes()
    assert tree_hashes(target, IGNORED_SOURCE_NAMES) == expected
    app, hap = inspect_project(target), None
    hap = select_hap(target, app)
    assert read_hap(hap)['bundle'] == app['bundle'] == bundle
    write_json(HERE/(name+'-build.json'), dict(source=str(target), sourceHashes=expected, hap=str(hap), hapSHA256=sha(hap),
               application=app, edits=edits, baseHAPSHA256=base['hapSHA256'], modelCalls=0))
    print(name, 'built', sha(hap), flush=True)


if __name__ == '__main__':
    for name in sys.argv[1:]:
        build(name)
