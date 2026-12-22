"""Explicit local HTTP chat adapter; no credentials, redirects, proxies or retries."""
import base64
import hashlib
import ipaddress
import io
import json
import threading
from http.client import HTTPException
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import Request, build_opener, ProxyHandler
from urllib.error import HTTPError, URLError
from .portal_model import ModelAPIError, _NoRedirect, _patch, _write, _now
LIMIT = 4 * 1024 * 1024

def _timeout(settings):
    value = settings.get('requestTimeoutSeconds',180)
    if type(value) is not int or not 30 <= value <= 600:
        raise ModelAPIError('本地模型单次等待上限必须为30到600秒的整数')
    return value


def _response_metadata(raw: dict, settings: dict) -> dict:
    """Preserve reported accounting even when the response is rejected later."""
    choices = raw.get('choices')
    choice = (choices[0] if isinstance(choices, list) and len(choices) == 1
              and isinstance(choices[0], dict) else {})
    usage = raw.get('usage') or {key: raw[key] for key in ('prompt_eval_count', 'eval_count') if key in raw}
    metadata = dict(responseReceived=True, model=raw.get('model', settings['model']),
                responseId=raw.get('id'), usage=usage or None,
                finishReason=raw.get('done_reason') if settings['protocol'] == 'ollama'
                else choice.get('finish_reason'))
    if settings['protocol'] == 'openai-compatible':
        message = choice.get('message')
        message = message if isinstance(message, dict) else {}
        content, reasoning = message.get('content'), message.get('reasoning_content')
        metadata['responseChannels'] = dict(
            contentChars=len(content) if isinstance(content, str) else None,
            reasoningChars=len(reasoning) if isinstance(reasoning, str) else None,
            contentBlank=not content.strip() if isinstance(content, str) else None,
            contentReasoningIdentical=(isinstance(content, str) and bool(content)
                                       and isinstance(reasoning, str) and content == reasoning))
    return metadata


def _request_failure(message, error, stage, response_received):
    """Carry bounded transport facts; exception messages may contain credentials."""
    known = {'HTTPError', 'URLError', 'TimeoutError', 'SSLError', 'SSLCertVerificationError',
             'ConnectionError', 'ConnectionResetError', 'ConnectionRefusedError',
             'ConnectionAbortedError', 'OSError', 'gaierror', 'RemoteDisconnected',
             'IncompleteRead', 'HTTPException', 'JSONDecodeError', 'ValueError',
             'PermissionError', 'FileNotFoundError'}
    name = type(error).__name__
    cause = error.reason if isinstance(error, URLError) and isinstance(error.reason, BaseException) else None
    cause_name = type(cause).__name__ if cause is not None else None
    detail = dict(stage=stage, exceptionType=name if name in known else 'unknown',
                  causeType=cause_name if cause_name in known else None)
    if isinstance(error, HTTPError) and type(error.code) is int and 100 <= error.code <= 599:
        detail['httpStatus'] = error.code
    failure = ModelAPIError(message)
    failure.response_metadata = dict(responseReceived=response_received, usage=None,
                                     finishReason=None, transportFailure=detail)
    return failure


class PortalLocalModel:

    def __init__(self):
        self._lock = threading.RLock()
        self._settings = dict(endpoint='http://127.0.0.1:11435/api/chat', protocol='ollama', model='', visionEnabled=False,requestTimeoutSeconds=180)

    def public(self):
        with self._lock:
            return dict(self._settings, provider='local', configured=bool(self._settings['model']))

    def configure(self, payload):
        if not isinstance(payload, dict) or set(payload) - set(self._settings):
            raise ModelAPIError('本地模型设置无效')
        with self._lock:
            settings = dict(self._settings, **payload)
            try:
                url = urlsplit(settings['endpoint'])
                port = url.port
                host = url.hostname
                allowed = host == 'localhost'
                if not allowed:
                    address = ipaddress.ip_address(host)
                    allowed = address.is_loopback or (address.version == 4 and any((address in ipaddress.ip_network(net) for net in ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16')))) or (address.version == 6 and address in ipaddress.ip_network('fc00::/7'))
                if url.scheme != 'http' or not allowed or url.username or url.password or url.query or url.fragment or (not url.path) or (port == 11434):
                    raise ValueError()
            except (ValueError, TypeError):
                raise ModelAPIError('请填写本地或私有地址的 HTTP 接口，不可包含凭据或使用共享端口 11434') from None
            if settings['protocol'] not in ('ollama', 'openai-compatible') or not isinstance(settings['model'], str) or len(settings['model']) > 128 or any((ord(c) < 32 for c in settings['model'])) or (type(settings['visionEnabled']) is not bool):
                raise ModelAPIError('本地模型配置格式无效')
            settings['model'] = settings['model'].strip()
            _timeout(settings)
            self._settings = settings
        return self.public()

    def _body(self, handoff, settings):
        messages = json.loads(json.dumps(handoff.get('messages')))
        if not isinstance(messages, list) or not messages:
            raise ModelAPIError('缺少模型输入消息')
        images = handoff.get('images', [])
        if images and (not settings['visionEnabled']):
            raise ModelAPIError('截图输入需要明确启用支持视觉的模型')
        if images:
            encoded = []
            for item in images:
                path = Path(item['path'])
                raw = path.read_bytes()
                if len(raw) > 2 * 1024 * 1024 or hashlib.sha256(raw).hexdigest() != item['sha256'] or (not raw.startswith(b'\x89PNG\r\n\x1a\n')):
                    raise ModelAPIError('截图哈希绑定无效')
                transform = item.get('input_transform', 'none')
                if transform not in ('none', 'flipY'):
                    raise ModelAPIError('未知模型截图转换，未发送请求')
                if transform == 'flipY':
                    from PIL import Image
                    try:
                        with Image.open(io.BytesIO(raw)) as opened:
                            width, height = opened.size
                            if (not 1 <= width <= 16384 or not 1 <= height <= 16384
                                    or width * height > 80_000_000 or opened.n_frames != 1):
                                raise ValueError('Unsupported image dimensions or frames')
                            buffer = io.BytesIO()
                            opened.transpose(Image.Transpose.FLIP_TOP_BOTTOM).save(buffer, format='PNG')
                        raw = buffer.getvalue()
                    except (OSError, ValueError, Image.DecompressionBombError) as error:
                        raise ModelAPIError('模型截图转换失败，原图保持不变') from error
                    if len(raw) > 2 * 1024 * 1024:
                        raise ModelAPIError('转换后模型截图超过2MiB，未缩图或截断')
                encoded.append(base64.b64encode(raw).decode())
            if settings['protocol'] == 'ollama':
                messages[-1]['images'] = encoded
            else:
                messages[-1]['content'] = [dict(type='text', text=messages[-1]['content'])] + [dict(type='image_url', image_url={'url': 'data:image/png;base64,' + v}) for v in encoded]
        body = dict(model=settings['model'], messages=messages, stream=False)
        if settings['protocol'] == 'ollama':
            body['format'] = 'json'
        else:
            body['response_format'] = {'type': 'json_object'}
            body['max_tokens'] = handoff.get('reply_tokens', 8192)
        if 'reply_tokens' in handoff and settings['protocol'] == 'ollama':
            body['options'] = {'num_predict': handoff['reply_tokens'], 'num_ctx': 8192}
        if 'response_schema' in handoff:
            schema = handoff['response_schema']
            if not isinstance(schema, dict) or schema.get('type') != 'object':
                raise ModelAPIError('本地模型结构约束必须为JSON对象schema')
            schema = json.loads(json.dumps(schema))
            if settings['protocol'] == 'ollama':
                body['format'] = schema
            else:
                body['response_format'] = dict(type='json_schema', json_schema=dict(
                    name='haptest_response', strict=True, schema=schema))
        if 'temperature' in handoff:
            temperature = handoff['temperature']
            if type(temperature) not in (int,float) or not 0 <= temperature <= 2:
                raise ModelAPIError('本地模型temperature必须为0到2的有限数值')
            if settings['protocol'] == 'ollama':
                body.setdefault('options', {})['temperature'] = temperature
            else:
                body['temperature'] = temperature
        return body

    def _headers(self, settings):
        return {'Content-Type': 'application/json'}

    def _safe_data(self, data):
        return data

    def _request(self, settings, body, attempt=None):
        timeout = _timeout(settings)
        encoded = json.dumps(body, ensure_ascii=False).encode()
        if len(encoded) > 10 * 1024 * 1024:
            raise ModelAPIError('模型输入超过大小上限')
        request = Request(settings['endpoint'], data=encoded, headers=self._headers(settings), method='POST')
        stage, response_received = 'open', False
        try:
            with build_opener(ProxyHandler({}), _NoRedirect()).open(request, timeout=timeout) as response:
                stage, response_received = 'read', True
                data = response.read(LIMIT + 1)
                oversized = len(data) > LIMIT
                data = self._safe_data(data)
            if attempt:
                stage = 'save'
                (attempt / 'response.raw').write_bytes(data)
            stage = 'parse'
            if oversized:
                raise ValueError('Response exceeds limit')
            raw = json.loads(data)
            if not isinstance(raw, dict):
                raise ValueError('Expected object')
            return raw
        except HTTPError as error:
            detail = {}
            try:
                with error:
                    data = self._safe_data(error.read(LIMIT + 1))
                if attempt:
                    (attempt / 'response-error.raw').write_bytes(data)
                raw = json.loads(data) if len(data) <= LIMIT else None
                if isinstance(raw, dict) and isinstance(raw.get('error'), dict):
                    detail = raw['error']
            except (OSError, ValueError, TypeError, HTTPException):
                pass
            count, context = detail.get('n_prompt_tokens'), detail.get('n_ctx')
            if (error.code == 400 and detail.get('type') == 'exceed_context_size_error'
                    and type(count) is int and type(context) is int and count > context > 0):
                raise _request_failure(f'本地模型上下文不足：输入 {count} token，上限 {context} token；未截断或自动重试',
                                       error, 'http_error', True) from None
            raise _request_failure(f'模型服务请求失败，未自动重试：HTTP {error.code}', error, 'http_error', True) from None
        except Exception as error:
            raise _request_failure('模型服务请求失败，未自动重试：' + type(error).__name__,
                                   error, stage, response_received) from None

    @staticmethod
    def _json_reply(raw, settings):
        try:
            if settings['protocol'] == 'ollama':
                if raw.get('done') is not True or raw.get('done_reason') not in (None, 'stop'):
                    raise ValueError('Incomplete reply')
                content = raw['message']['content']
            elif settings['protocol'] == 'openai-compatible':
                choices = raw['choices']
                if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict) or choices[0].get('finish_reason') != 'stop':
                    raise ValueError('Incomplete reply')
                content = choices[0]['message']['content']
            else:
                raise ValueError('Unknown local protocol')
            result = json.loads(content)
            if not isinstance(result, dict):
                raise ValueError('Object required')
            return result
        except (ValueError, KeyError, TypeError, IndexError, AttributeError) as error:
            raise ModelAPIError('模型返回的 JSON 补丁无效或不完整') from error

    def _parse(self, raw, settings, handoff):
        return _patch(self._json_reply(raw, settings), handoff)

    def generate(self, handoff, attempt_dir, *, resume_dir=None):
        settings = self.public()
        if not settings['configured']:
            raise ModelAPIError('请先配置模型服务，未发送请求')
        if 'source_batches' in handoff:
            from . import source_batches
            return source_batches.generate(self, handoff, attempt_dir, resume_dir)
        body = self._body(handoff, settings)
        attempt = Path(attempt_dir)
        attempt.mkdir(parents=True, exist_ok=False)
        invocation = dict(provider=settings.get('provider', 'local'), endpoint=settings['endpoint'], protocol=settings['protocol'], model=settings['model'], visionEnabled=settings['visionEnabled'], startedAt=_now(), status='requesting', handoffSha256=hashlib.sha256(json.dumps(handoff, sort_keys=True).encode()).hexdigest())
        invocation['requestTimeoutSeconds'] = settings.get('requestTimeoutSeconds',180)
        _write(attempt / 'request.json', body)
        _write(attempt / 'invocation.json', invocation)
        try:
            raw = self._request(settings, body, attempt)
            _write(attempt / 'response.json', raw)
            invocation.update(_response_metadata(raw, settings))
            response = self._parse(raw, settings, handoff)
            invocation.update(status='abstained' if not response['edits'] else 'completed', finishedAt=_now())
            result = dict(response=response, invocation=invocation)
            _write(attempt / 'invocation.json', invocation)
            _write(attempt / 'result.json', result)
            return result
        except Exception as error:
            invocation.update(status='error', error=str(error), finishedAt=_now())
            _write(attempt / 'invocation.json', invocation)
            raise

    def recover(self, handoff, attempt_dir):
        if 'source_batches' in handoff:
            from . import source_batches
            return source_batches.recover(self, handoff, attempt_dir)
        attempt = Path(attempt_dir)
        if not (attempt / 'response.json').exists():
            return None
        invocation = json.loads((attempt / 'invocation.json').read_text(encoding='utf-8'))
        if invocation.get('handoffSha256') != hashlib.sha256(json.dumps(handoff, sort_keys=True).encode()).hexdigest():
            raise ModelAPIError('已保存回答与本轮交接内容不符')
        try:
            response = self._parse(json.loads((attempt / 'response.json').read_text(encoding='utf-8')), invocation, handoff)
        except (ModelAPIError, ValueError, UnicodeError):
            # Preserve the failed attempt. Only explicit caller retry may create another request.
            return None
        invocation['status'] = 'abstained' if not response['edits'] else 'completed'
        result = dict(response=response, invocation=invocation)
        _write(attempt / 'result.json', result)
        return result

    def _check_response(self, handoff: dict, settings: dict) -> dict:
        raw = self._request(settings, self._body(handoff, settings))
        metadata = _response_metadata(raw, settings)
        try:
            self._parse(raw, settings, handoff)
        except ValueError:
            # Only bounded facts cross the user-facing error boundary; never provider text or IDs.
            reason = metadata['finishReason']
            reason = reason if reason in ('stop','length','content_filter','tool_calls','function_call') else 'unknown'
            usage = metadata['usage']
            counts = {k:usage[k] for k in ('prompt_tokens','completion_tokens','total_tokens','prompt_eval_count','eval_count')
                      if isinstance(usage, dict) and type(usage.get(k)) is int and 0 <= usage[k] <= 2**53}
            detail = '服务回报用量：' + ', '.join(f'{k}={v}' for k,v in counts.items()) if counts else '用量未回报'
            channels = metadata.get('responseChannels', {})
            if channels.get('contentBlank') is True:
                detail += '；正文为空白'
            if channels.get('contentReasoningIdentical') is True:
                detail += '；正文与推理字段逐字相同'
            error = ModelAPIError('连接检查已收到回复，但结果校验失败；终止原因=' + reason + '；' + detail + '；未自动重试')
            error.response_metadata = dict(responseReceived=True, finishReason=reason, usage=counts or None,
                                           **({'responseChannels':channels} if channels else {}))
            raise error from None
        return dict(ok=True, **metadata)

    def check(self):
        settings = self.public()
        if not settings['configured']:
            raise ModelAPIError('请先配置已部署的本地模型')
        handoff = {'messages': [{'role': 'user', 'content': 'Return JSON {"rationale":"connection check","edits":[]}'}], 'source_hashes': {}}
        return self._check_response(handoff, settings)
