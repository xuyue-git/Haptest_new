"""Bounded GPT repair requests; the portal executes and verifies returned edits."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

ENDPOINT = 'https://api.openai.com/v1/responses'
DEFAULT_MODEL = 'gpt-5.4-2026-03-05'
MAX_RESPONSE = 4 * 1024 * 1024
PATCH_SCHEMA = {'type':'object','properties':{
    'rationale':{'type':'string'},
    'edits':{'type':'array','items':{'type':'object','properties':{
        'path':{'type':'string'},'old':{'type':'string'},'new':{'type':'string'}},
        'required':['path','old','new'],'additionalProperties':False}}},
    'required':['rationale','edits'],'additionalProperties':False}


class ModelAPIError(ValueError):
    """Safe, user-facing error. Never includes provider bodies or credentials."""


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


# Do not forward the Authorization header to a redirect target.
urlopen = build_opener(_NoRedirect()).open


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _write(path: Path, value: dict) -> None:
    temporary = path.with_suffix(path.suffix + '.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
    temporary.replace(path)


def _output(envelope: dict) -> dict:
    if not isinstance(envelope, dict) or envelope.get('status') != 'completed':
        raise ModelAPIError('GPT回答未完整结束，未应用补丁；请查看本轮调用记录。')
    texts = []
    output = envelope.get('output')
    if not isinstance(output, list):
        raise ModelAPIError('GPT没有返回可读取的完整回答。')
    for item in output:
        if not isinstance(item, dict) or item.get('type') != 'message':
            continue
        for content in item.get('content', []):
            if not isinstance(content, dict):
                continue
            if content.get('type') == 'refusal':
                raise ModelAPIError('GPT拒绝了本轮修复，未应用任何补丁。')
            if content.get('type') == 'output_text' and isinstance(content.get('text'), str):
                texts.append(content['text'])
    try:
        result = json.loads(''.join(texts))
    except (ValueError, TypeError) as error:
        raise ModelAPIError('GPT回答不是完整JSON，未应用补丁。') from error
    if not isinstance(result, dict):
        raise ModelAPIError('GPT回答必须是JSON对象。')
    return result


def _patch(response: dict, handoff: dict) -> dict:
    if set(response) != {'rationale','edits'} or not isinstance(response['rationale'], str):
        raise ModelAPIError('GPT补丁结构不符合要求。')
    edits = response['edits']
    allowed = set(handoff.get('source_hashes', {}))
    if not isinstance(edits, list) or len(edits) > 30:
        raise ModelAPIError('GPT补丁数量超出允许范围。')
    for edit in edits:
        if (not isinstance(edit, dict) or set(edit) != {'path','old','new'}
                or any(not isinstance(edit[key], str) for key in ('path','old','new'))
                or edit['path'] not in allowed or not edit['old'] or edit['old'] == edit['new']):
            raise ModelAPIError('GPT补丁包含未提供文件或无效替换，未应用。')
    return response


class PortalModel:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._key = os.environ.get('OPENAI_API_KEY', '').strip()
        self._model = os.environ.get('HAPTEST_GPT_MODEL', DEFAULT_MODEL).strip()
        if not re.fullmatch(r'[A-Za-z0-9_.:-]{1,128}', self._model):
            self._model = DEFAULT_MODEL

    def public(self) -> dict:
        with self._lock:
            return dict(provider='openai', model=self._model, configured=bool(self._key),
                        endpoint=ENDPOINT, maxOutputTokens=8192, timeoutSeconds=180,
                        keyStorage='仅当前服务内存；重启后需重新填写，或使用OPENAI_API_KEY启动环境变量。')

    def configure(self, payload: dict) -> dict:
        if not isinstance(payload, dict) or set(payload) - {'apiKey','model','clearKey'}:
            raise ModelAPIError('只允许设置API密钥、模型ID或清除密钥。')
        key, model = payload.get('apiKey', ''), payload.get('model')
        clear = payload.get('clearKey', False)
        if not isinstance(key, str) or type(clear) is not bool:
            raise ModelAPIError('API设置格式无效。')
        key = key.strip()
        if key and (len(key) < 8 or len(key) > 4096 or not key.isascii() or any(c.isspace() for c in key)):
            raise ModelAPIError('API密钥格式无效，请检查完整密钥。')
        if model is not None and (not isinstance(model, str) or not re.fullmatch(r'[A-Za-z0-9_.:-]{1,128}', model)):
            raise ModelAPIError('模型ID只能包含字母、数字、点、下划线、冒号及短横线。')
        if clear and key:
            raise ModelAPIError('清除密钥与设置新密钥不能同时进行。')
        with self._lock:
            if model is not None: self._model = model
            if clear: self._key = ''
            elif key: self._key = key
            return self.public()

    def _snapshot(self) -> tuple[str, str]:
        with self._lock:
            if not self._key:
                raise ModelAPIError('请先在本机页面填写GPT API密钥，再确认修复。')
            return self._key, self._model

    @staticmethod
    def _body(messages: list, model: str, schema: dict, limit: int) -> dict:
        return dict(model=model, input=messages, store=False, max_output_tokens=limit,
                    text={'format':{'type':'json_schema','name':'portal_response',
                                    'strict':True,'schema':schema}})

    @staticmethod
    def _request(body: dict, key: str) -> dict:
        raw = json.dumps(body, ensure_ascii=False).encode('utf-8')
        if len(raw) > 1024 * 1024:
            raise ModelAPIError('待发送的报告与源码超过1MB，请缩小输入。')
        if key in raw.decode('utf-8'):
            raise ModelAPIError('待发送内容包含API密钥，已拒绝发送。')
        request = Request(ENDPOINT, data=raw, method='POST', headers={
            'Authorization':'Bearer ' + key, 'Content-Type':'application/json',
            'User-Agent':'HapTestPortal/1'})
        try:
            with urlopen(request, timeout=180) as reply:
                data = reply.read(MAX_RESPONSE + 1)
            if len(data) > MAX_RESPONSE:
                raise ModelAPIError('GPT回答超过4MB上限，未应用补丁。')
            text = data.decode('utf-8')
            if key in text:
                raise ModelAPIError('GPT响应含敏感凭据，已拒绝保存和应用。')
            result = json.loads(text)
            if not isinstance(result, dict): raise ValueError('object required')
            return result
        except HTTPError as error:
            details = {401:'密钥无效，请检查API密钥',403:'当前密钥没有所需权限',
                       404:'模型或接口不可用，请检查模型ID与访问权限',
                       429:'额度不足或请求频率受限，请检查API账户'}
            raise ModelAPIError(f'GPT API返回HTTP {error.code}：{details.get(error.code, "服务请求失败")}；未自动重试。') from None
        except (TimeoutError, URLError):
            raise ModelAPIError('GPT API连接失败或等待超时；未自动重试，请检查网络。') from None
        except (UnicodeError, ValueError) as error:
            if isinstance(error, ModelAPIError): raise
            raise ModelAPIError('GPT API没有返回有效JSON，未应用补丁。') from None

    def generate(self, handoff: dict, attempt_dir: Path) -> dict:
        key, model = self._snapshot()
        messages = handoff.get('messages')
        if not isinstance(messages, list) or not messages:
            raise ModelAPIError('修复交接中缺少报告与源码输入。')
        attempt_dir = Path(attempt_dir)
        try:
            attempt_dir.mkdir(parents=True, exist_ok=False)
        except OSError:
            raise ModelAPIError('本次模型调用目录已存在或无法创建，未重复请求。') from None
        body = self._body(messages, model, PATCH_SCHEMA, 8192)
        # This file deliberately excludes HTTP headers and credentials.
        encoded = json.dumps(body, ensure_ascii=False)
        if key in encoded:
            raise ModelAPIError('待发送内容包含API密钥，已拒绝保存和发送。')
        invocation = dict(provider='openai', endpoint=ENDPOINT, requestedModel=model, model=model,
                          startedAt=_now(), status='requesting', responseId=None, usage=None,
                          requestSha256=hashlib.sha256(encoded.encode()).hexdigest())
        started = time.monotonic()
        _write(attempt_dir / 'request.json', body)
        _write(attempt_dir / 'invocation.json', invocation)
        try:
            raw = self._request(body, key)
            _write(attempt_dir / 'response.json', raw)
            invocation.update(model=raw.get('model', model), responseId=raw.get('id'), usage=raw.get('usage'))
            response = _patch(_output(raw), handoff)
            invocation.update(status='completed', finishedAt=_now(), elapsedSeconds=round(time.monotonic()-started,3))
            _write(attempt_dir / 'parsed-response.json', response)
            _write(attempt_dir / 'invocation.json', invocation)
            result = dict(response=response, invocation=invocation)
            _write(attempt_dir / 'result.json', result)
            return result
        except (ModelAPIError, OSError) as error:
            safe = str(error) if isinstance(error, ModelAPIError) else '无法保存模型调用记录，未继续应用补丁。'
            safe = safe.replace(key, '[已移除密钥]')
            invocation.update(status='error', finishedAt=_now(), elapsedSeconds=round(time.monotonic()-started,3), error=safe)
            _write(attempt_dir / 'invocation.json', invocation)
            _write(attempt_dir / 'error.json', dict(error=safe))
            raise ModelAPIError(safe) from None

    def check(self) -> dict:
        key, model = self._snapshot()
        schema = {'type':'object','properties':{'ok':{'type':'boolean'}},'required':['ok'],'additionalProperties':False}
        raw = self._request(self._body([{'role':'user','content':'Return JSON with ok set to true to confirm API access.'}], model, schema, 128), key)
        response = _output(raw)
        if response != {'ok':True}:
            raise ModelAPIError('模型连接测试未返回成功确认。')
        return dict(ok=True, model=raw.get('model', model), responseId=raw.get('id'), usage=raw.get('usage'))
