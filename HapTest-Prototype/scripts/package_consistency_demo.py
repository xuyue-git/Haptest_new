"""Package only saved test evidence into a local, browseable results folder."""
from __future__ import annotations
import argparse
from html import escape
import json
from pathlib import Path
import shutil

ROOT = Path(__file__).resolve().parents[1]
BASELINE = ROOT / 'out/consistency-flatnotes-baseline-v3-20261018'
RETEST = ROOT / 'out/consistency-flatnotes-retest-01-20261018'
REPAIR = ROOT / 'out/consistency-flatnotes-repair-01-20261018'
LABELS = ('新建并保存', '修改并刷新', '搜索并打开', '放弃未保存修改', '改变窗口后保存',
          '快捷键与触摸保存', '多配置接力与删除', '保存请求失败后重试')


def read(path):
    return json.loads(path.read_text(encoding='utf-8'))


def copy_evidence(source, target):
    target.mkdir()
    for name in ('report.html', 'report.json', 'test-freeze.json', 'trace.zip', 'native.png', 'native-business-taps.json', 'audit-note.json'):
        if (source / name).is_file():
            shutil.copy2(source / name, target / name)
    for profile in ('phone', 'tablet', 'desktop'):
        folder = source / profile
        if folder.is_dir():
            (target / profile).mkdir()
            for file in folder.iterdir():
                if file.is_file() and file.suffix in ('.png', '.zip', '.json'):
                    shutil.copy2(file, target / profile / file.name)
    for file in source.glob('T*.png'):
        shutil.copy2(file, target / file.name)


def package(output):
    output = output.resolve()
    if not output.is_relative_to(ROOT / 'out'):
        raise ValueError('Fresh results folder inside out required')
    output.mkdir(parents=True, exist_ok=False)
    before, after, closure = read(BASELINE / 'report.json'), read(RETEST / 'report.json'), read(REPAIR / 'closure.json')
    copy_evidence(BASELINE, output / 'baseline')
    copy_evidence(RETEST, output / 'retest')
    (output / 'repair').mkdir()
    for name in ('model-handoff.json', 'model-response.json', 'patch.diff', 'patch.json', 'closure.json', 'build.log'):
        shutil.copy2(REPAIR / name, output / 'repair' / name)
    native = []
    for source in sorted((ROOT / 'out').glob('consistency-flatnotes-native-*'), key=lambda p: p.stat().st_mtime):
        if (source / 'report.json').is_file():
            packet = read(source / 'report.json')
            name = source.name.removeprefix('consistency-flatnotes-')
            copy_evidence(source, output / name)
            native.append((name, packet))
    rows = ''
    classifications = {'pass': '通过', 'common-failure': '三个配置同一功能失败'}
    for label, b, a in zip(LABELS, before['rows'], after['rows']):
        rows += '<tr><th>' + escape(label) + '</th><td>' + escape(classifications.get(b['classification'], b['classification'])) + '</td><td>' + escape(classifications.get(a['classification'], a['classification'])) + '</td></tr>'
    html = '''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>HapTest · 真实应用测试与修复记录</title><style>body{font:16px/1.8 'Microsoft YaHei',sans-serif;background:#f4f7fb;color:#20394d;max-width:1100px;padding:24px;margin:auto}section{background:white;border-radius:10px;padding:24px;margin:18px 0}h1{font-size:30px}h2{font-size:21px}a{color:#145d9b}table{width:100%;border-collapse:collapse}td,th{padding:10px;border-bottom:1px solid #dce5ed;text-align:left}code,pre{white-space:pre-wrap;overflow-wrap:anywhere}small{color:#506575}.note{border-left:5px solid #dd9c30}img{max-width:100%;border:1px solid #dce5ed}</style>
<h1>真实应用测试与修复记录</h1>
<p>被测对象：开源笔记应用 flatnotes，官方 v5.5.5 固定源码。在本机实际启动，模拟用户操作，同时核对界面、接口返回、Markdown 数据文件和运行错误。</p>'''
    html += '<section><h2>本次浏览器闭环</h2><p>修复前：' + str(before['counts']['passed']) + '/24 通过；修复后：' + str(after['counts']['passed']) + '/24 通过。验收：' + ('通过' if closure['accepted'] else '未通过') + '。</p>'
    html += '<p>发现 1 个真实共同功能缺陷：快速放弃编辑后，延迟回调访问已经关闭的编辑器，抛出空引用异常。三个尺寸都能复现；因此不能称为某一端独有的不一致。</p><p>模型按报告提出一行修改：关闭编辑器前取消待执行的回调。系统在独立副本应用补丁、重新构建，并用完全相同的测试复验。</p>'
    html += '<p><a href="baseline/report.html">查看修复前报告</a>　<a href="retest/report.html">查看修复后报告</a>　<a href="repair/patch.diff">查看真实补丁</a>　<a href="repair/closure.json">核对验收记录</a></p>'
    html += '<table><tr><th>实际测试内容</th><th>修复前（三配置）</th><th>修复后（三配置）</th></tr>' + rows + '</table></section>'
    html += '<section><h2>报告怎样交给模型</h2><p><a href="repair/model-handoff.json">实际交付内容</a>　<a href="repair/model-response.json">模型回答</a>　<a href="repair/build.log">重新构建日志</a></p><p>当前 Codex 助手参与分析和修复；未调用独立模型服务。此记录证明本次有助手参与的闭环，尚不代表无人值守通用修复平台。</p></section>'
    html += '<section><h2>实际 Android 手机／平板记录</h2><p>手机和平板系统模拟器都已实际启动。手机加载了研究 WebView 容器，业务前出现系统无响应；平板第一轮停在安装前检查。原生驱动设计为 adb 真触点保存，其他 DOM 操作、接口与磁盘核对分别记录；本轮尚未获得已验证的保存触点。研究容器不是 flatnotes 官方原生包，模拟器也不是物理真机。</p><ul>'
    for name, packet in native:
        selected = packet.get('selected_business_summary', {}).get('counts', {})
        html += '<li><a href="' + escape(name) + '/report.html">' + escape(name) + '</a>：完整范围 ' + escape(packet['verdict']) + '；执行位置 ' + escape(json.dumps(packet['counts'], ensure_ascii=False)) + '；已选业务 ' + escape(json.dumps(selected, ensure_ascii=False)) + '</li>'
        audit = output / name / 'audit-note.json'
        if audit.is_file():
            note = read(audit)
            html += '<p class="note">历史记录说明：' + escape(note.get('observed', '')) + ' ' + escape(note.get('report_issue', note.get('application_claim', ''))) + ' <a href="' + escape(name) + '/audit-note.json">查看更正说明</a></p>'
    html += '<p><strong>当前实际模拟器业务验证尚未完成。</strong>上面的原始失败报告保留，包括早期驱动误分类；手机系统无响应与平板首次安装检查失败均不能计为 flatnotes 应用缺陷。后续正确安装及业务复验仍需运行。</p>'
    html += '</ul></section><section class="note"><h2>证据边界</h2><p>浏览器为手机390×844、平板820×1180、电脑1366×768配置。同一缺陷在三个位置失败，不是三个独立缺陷。24项通过只覆盖此应用和已声明任务，不能保证没有其他问题。</p><p>原生扩展没有执行窗口缩放、快捷键／独立触摸上下文、多上下文接力三类测试；没有验证真机输入法、系统后台恢复、旋转、完整可访问性。测试工具错误和未测项目保留，不能算通过。</p><p>未发现跨配置不一致，不能据此推导测试方法的准确率、召回率或科研创新性；后续需要更多应用和独立标注样本。</p></section>'
    html += '<section><h2>在电脑上观看</h2><p>打开项目中的 Run-TestingFirst.ps1：TestOriginal／TestRepaired 可慢速可见运行；ReplayOriginal／ReplayRepaired 可逐步查看动作、页面和网络；NativePhone／NativeTablet 串行启动系统模拟器。具体命令见 TESTING_FIRST_GUIDE_20261018.md。</p></section></html>'
    (output / 'index.html').write_text(html, encoding='utf-8')
    entry = ROOT / 'TESTING_FIRST_RESULTS_20261018.html'
    entry.write_text('<!doctype html><meta charset="utf-8"><meta http-equiv="refresh" content="0;url=' + output.relative_to(ROOT).as_posix() + '/index.html"><a href="' + output.relative_to(ROOT).as_posix() + '/index.html">查看实际测试结果</a>', encoding='utf-8')
    print(output / 'index.html')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, required=True)
    package(parser.parse_args().out)
