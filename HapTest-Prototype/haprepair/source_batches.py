"""Bounded text-only source passes; retain every excerpt and reject conflicting patches."""
import hashlib
import json
from pathlib import Path
import shutil

from .portal_model import ModelAPIError, _now, _write, _patch

TEXT_BYTES = 6000
MAX_BATCHES = 256


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def read(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def prepare(handoff):
    """Full source stays in the handoff. Each failed check is shown, without native-tree duplication."""
    payload = json.loads(handoff['messages'][-1]['content'])
    files = payload['files']
    evidence = payload.get('runtime_evidence', {})
    units = ([{'failed_check': c} for c in evidence.get('checks', []) if c.get('status') == 'failed']
             + [{'human_confirmed_visual': f} for f in payload.get('human_confirmed_visual', {}).get('findings', [])])
    groups = [[]]
    for unit in units:
        if len(json.dumps(unit, ensure_ascii=False).encode()) > 1800:
            raise ModelAPIError('单项证据超过分批预算；未截断证据或发送请求，请缩小已确认差异范围')
        if len(json.dumps(groups[-1] + [unit], ensure_ascii=False).encode()) > 1800:
            groups.append([])
        groups[-1].append(unit)
    batches = []
    for group_index, group in enumerate(groups):
        for name, source in files.items():
            start = 0
            while start < len(source):
                def batch(end):
                    data = dict(task=payload['task'], files={name: source[start:end]},
                        source_character_range=[start, end], evidence=group,
                        collection=payload.get('collection'),
                        evidence_group=group_index + 1, evidence_group_count=len(groups),
                        source_manifest_sha256=digest(handoff['source_hashes']),
                        scope='One exact excerpt of a larger source. All editable excerpts are visited; this is not full application coverage. Only failed semantic checks and human-confirmed visual findings are supplied here. Healthy checks are preserved by frozen-plan replay. Original screenshots/native trees remain bound in the handoff, but are not sent in these text-only batches. Abstain if omitted context is needed.')
                    return dict(source_hashes={name: handoff['source_hashes'][name]},
                        messages=[handoff['messages'][0], dict(role='user', content=json.dumps(data, ensure_ascii=False))],
                        reply_tokens=1024)
                low, high = start, len(source)
                while low < high:
                    middle = (low + high + 1)//2
                    if len(json.dumps(batch(middle)['messages'], ensure_ascii=False).encode()) <= TEXT_BYTES:
                        low = middle
                    else:
                        high = middle - 1
                if low == start:
                    raise ModelAPIError('固定证据或指令超过分批上下文预算；未截断或请求模型')
                batches.append(batch(low))
                if len(batches) > MAX_BATCHES:
                    raise ModelAPIError('源码和差异组合超过256批上限；未发出请求，请缩小范围')
                start = low
    if not batches:
        raise ModelAPIError('没有可供分批检查的源码')
    return batches


def validate(handoff):
    batches = prepare(handoff)
    if handoff.get('source_batches') != batches:
        raise ModelAPIError('源码分批与原始交接内容不符')
    return batches


def merge(handoff, results):
    files = json.loads(handoff['messages'][-1]['content'])['files']
    edits, spans = [], {}
    for batch, result in zip(handoff['source_batches'], results):
        excerpts = json.loads(batch['messages'][-1]['content'])['files']
        for edit in result['response']['edits']:
            name, old = edit['path'], edit['old']
            if name not in excerpts or old not in excerpts[name] or files[name].count(old) != 1:
                raise ModelAPIError('分批补丁超出已提供片段或完整源码中并非唯一匹配')
            if edit in edits:
                continue
            start = files[name].index(old)
            end = start + len(old)
            if any(start < right and left < end for left, right in spans.get(name, [])):
                raise ModelAPIError('不同分批补丁修改范围重叠；未猜测合并顺序')
            spans.setdefault(name, []).append((start, end))
            edits.append(edit)
    return _patch(dict(rationale=f'Completed {len(results)} bounded source passes. Individual model rationales and raw responses are retained in batch directories; native and visual acceptance remain separate.', edits=edits), handoff)


def generate(model, handoff, directory, resume_dir=None):
    batches, directory, settings = validate(handoff), Path(directory), model.public()
    directory.mkdir(parents=True, exist_ok=False)
    invocation = dict(provider=settings.get('provider', 'local'), kind='source-batches', endpoint=settings['endpoint'],requestTimeoutSeconds=settings.get('requestTimeoutSeconds',180),
        protocol=settings['protocol'], model=settings['model'], handoffSha256=digest(handoff),
        status='requesting', startedAt=_now(), batchCount=len(batches), newRequests=0, reusedRequests=0)
    _write(directory/'invocation.json', invocation)
    results = []
    try:
        reusable = {}
        if resume_dir:
            previous = Path(resume_dir)
            try:
                prior = read(previous/'invocation.json')
            except (ValueError, OSError, TypeError):
                prior = {}
            if not isinstance(prior, dict):
                prior = {}
            completed = prior.get('completedBatches', 0)
            # A completed abstention or a complete conflicting patch needs a fresh answer.
            if (isinstance(prior, dict) and prior.get('handoffSha256') == digest(handoff) and prior.get('status') != 'abstained'
                    and type(completed) is int and 0 < completed < len(batches)
                    and prior.get('provider', 'local') == settings.get('provider', 'local')
                    and all(prior.get(k) == settings[k] for k in ('endpoint','protocol','model'))):
                try:
                    prefix = [model.recover(batches[i], previous/f'batch-{i:03}') for i in range(completed)]
                    if all(item is not None for item in prefix):
                        merge(handoff, prefix)
                        reusable = dict(enumerate(prefix))
                except (ValueError, OSError, KeyError, TypeError):
                    pass  # Preserve invalid saved evidence; explicit retry requests new answers.
        if settings.get('provider') == 'deepseek-relay':
            remaining = len(batches) - len(reusable)
            limit = settings['maxRequestsPerAction']
            invocation.update(maxRequestsPerAction=limit, plannedNewRequests=remaining)
            if remaining > limit:
                raise ModelAPIError(f'额度保护：本次需要{remaining}个请求，超过已保存请求上限{limit}；未发出任何新请求')
        for index, batch in enumerate(batches):
            folder = directory/f'batch-{index:03}'
            result = reusable.get(index)
            if result is not None:
                shutil.copytree(Path(resume_dir)/folder.name, folder)
                invocation['reusedRequests'] += 1
            if result is None:
                invocation['newRequests'] += 1
                result = model.generate(batch, folder)
            results.append(result)
            merge(handoff, results)  # Reject unsafe/conflicting edits before marking a batch reusable.
            invocation['completedBatches'] = len(results)
            _write(directory/'invocation.json', invocation)
        response = merge(handoff, results)
        invocation.update(status='completed' if response['edits'] else 'abstained', finishedAt=_now())
        result = dict(response=response, invocation=invocation)
        _write(directory/'invocation.json', invocation)
        _write(directory/'result.json', result)
        return result
    except Exception as error:
        invocation.update(status='error', error=str(error), finishedAt=_now())
        _write(directory/'invocation.json', invocation)
        raise


def recover(model, handoff, directory):
    batches, directory = validate(handoff), Path(directory)
    if not (directory/'invocation.json').is_file():
        return None
    invocation = read(directory/'invocation.json')
    if invocation.get('handoffSha256') != digest(handoff):
        raise ModelAPIError('分批回答与本轮交接内容不符')
    results = [model.recover(batch, directory/f'batch-{index:03}') for index, batch in enumerate(batches)]
    if any(result is None for result in results):
        return None
    try:
        response = merge(handoff, results)
    except ModelAPIError:
        return None  # A bad saved aggregate must not trap the explicit retry endpoint.
    invocation.update(status='completed' if response['edits'] else 'abstained')
    result = dict(response=response, invocation=invocation)
    _write(directory/'result.json', result)
    return result
