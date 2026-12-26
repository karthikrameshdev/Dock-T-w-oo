"""Text-only cloud transport with thread-safe HTTPS keep-alive connection pooling."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
import http.client
import json
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

NOT_CONFIGURED = 'Model is not configured. Open Voice Assistant settings and assign an agent model profile.'
PRESETS = {
    'gemini': 'https://generativelanguage.googleapis.com/v1beta/openai',
    'openai': 'https://api.openai.com/v1',
    'anthropic': 'https://api.anthropic.com/v1',
    'openrouter': 'https://openrouter.ai/api/v1',
    'deepseek': 'https://api.deepseek.com/v1',
    'xai': 'https://api.x.ai/v1',
    'huggingface': 'https://router.huggingface.co/v1',
    'custom': '',
}

_ORIG_URLOPEN = urllib.request.urlopen


class CloudError(RuntimeError):
    def __init__(self, message, *, retryable=False):
        super().__init__(message)
        self.retryable = retryable


class ModelNotConfigured(CloudError):
    pass


@dataclass
class ModelTurn:
    message: dict
    calls: list[dict]
    text: str
    truncated: bool = False
    usage: dict = field(default_factory=dict)


class _KeepAlivePool:
    """Thread-safe HTTP/1.1 keep-alive connection pool eliminating cold TCP+TLS handshakes."""

    def __init__(self, max_per_origin: int = 4):
        self._lock = threading.Lock()
        self._pools: dict[tuple[str, str, int], list[tuple[http.client.HTTPConnection, float]]] = defaultdict(list)
        self._max = max_per_origin
        self._ssl_ctx: ssl.SSLContext | None = None

    def _get_ssl_context(self) -> ssl.SSLContext:
        if self._ssl_ctx is None:
            try:
                import truststore
                self._ssl_ctx = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            except Exception:
                self._ssl_ctx = ssl.create_default_context()
        return self._ssl_ctx

    def _checkout(self, scheme: str, host: str, port: int, timeout: float) -> http.client.HTTPConnection:
        key = (scheme, host, port)
        now = time.monotonic()
        with self._lock:
            bucket = self._pools.get(key)
            while bucket:
                conn, ts = bucket.pop()
                if now - ts < 55.0 and getattr(conn, 'sock', None) is not None:
                    try:
                        conn.sock.settimeout(timeout)
                        return conn
                    except OSError:
                        try:
                            conn.close()
                        except Exception:
                            pass
                else:
                    try:
                        conn.close()
                    except Exception:
                        pass
        if scheme == 'https':
            return http.client.HTTPSConnection(host, port, timeout=timeout, context=self._get_ssl_context())
        return http.client.HTTPConnection(host, port, timeout=timeout)

    def _checkin(self, scheme: str, host: str, port: int, conn: http.client.HTTPConnection) -> None:
        if getattr(conn, 'sock', None) is None:
            return
        key = (scheme, host, port)
        with self._lock:
            bucket = self._pools[key]
            if len(bucket) < self._max:
                bucket.append((conn, time.monotonic()))
                return
        try:
            conn.close()
        except Exception:
            pass

    def post_json(self, url: str, body: bytes, headers: dict[str, str], timeout: float) -> tuple[int, bytes]:
        parsed = urllib.parse.urlsplit(url)
        scheme = parsed.scheme.lower()
        host = parsed.hostname or ''
        port = parsed.port or (443 if scheme == 'https' else 80)
        path = parsed.path or '/'
        if parsed.query:
            path = f'{path}?{parsed.query}'
        req_headers = {**headers, 'Connection': 'keep-alive', 'Content-Length': str(len(body))}

        last_exc: Exception | None = None
        for attempt in range(2):
            conn = self._checkout(scheme, host, port, timeout)
            try:
                conn.request('POST', path, body=body, headers=req_headers)
                resp = conn.getresponse()
                raw = resp.read(4 * 1024 * 1024)
                status = resp.status
                will_close = resp.headers.get('Connection', '').lower() == 'close'
                if will_close:
                    conn.close()
                else:
                    self._checkin(scheme, host, port, conn)
                return status, raw
            except (http.client.RemoteDisconnected, BrokenPipeError, ConnectionResetError) as exc:
                last_exc = exc
                try:
                    conn.close()
                except Exception:
                    pass
                if attempt == 0:
                    continue
                raise
            except Exception:
                try:
                    conn.close()
                except Exception:
                    pass
                raise
        if last_exc:
            raise last_exc
        raise OSError('HTTP connection failed.')


_HTTP_POOL = _KeepAlivePool()


def validate_config(config, *, allow_test_endpoint=False, allow_network_endpoint=False):
    provider = config.get('provider', 'custom')
    if provider not in PRESETS:
        raise ValueError('Choose an external cloud provider.')
    url = str(config.get('base_url') or PRESETS[provider]).rstrip('/')
    address = urllib.parse.urlsplit(url)
    if address.username or address.password or address.query or address.fragment:
        raise ValueError('Use a provider base URL without credentials, query parameters or fragments.')
    if not address.hostname or (
        address.scheme != 'https'
        and not ((allow_network_endpoint or (allow_test_endpoint and address.hostname in ('localhost', '127.0.0.1'))) and address.scheme == 'http')
    ):
        raise ValueError('The cloud provider URL must use HTTPS.')
    if address.hostname in ('localhost', '127.0.0.1', '::1') and not (allow_test_endpoint or allow_network_endpoint):
        raise ValueError('Choose an explicit Network/Ollama profile for local model endpoints.')
    model = str(config.get('model', '')).strip()
    if not model:
        raise ValueError('Enter the cloud model ID.')
    protocol = config.get('protocol') or ('anthropic' if provider == 'anthropic' else 'openai')
    if protocol not in ('openai', 'anthropic'):
        raise ValueError('Choose OpenAI-compatible or Anthropic Messages protocol.')
    return {**config, 'provider': provider, 'base_url': url, 'model': model, 'protocol': protocol}


class CloudClient:
    def __init__(self, config, key, *, timeout=45, allow_test_endpoint=False):
        if not key or not str(config.get('model', '')).strip():
            raise ModelNotConfigured(NOT_CONFIGURED)
        from dock_twoo.brain.ecosystem.models import validate_agent_model
        self.config = validate_agent_model(config, allow_test_endpoint=allow_test_endpoint)
        self.key = key.strip()
        self.timeout = timeout
        from dock_twoo.brain.security.privacy import PrivacyFilter
        self.privacy = PrivacyFilter([self.key])
        self._cached_tools_id = None
        self._cached_clean_tools = None

    def payload(self, messages, tools):
        messages = self.privacy.messages(messages)
        if id(tools) == self._cached_tools_id and self._cached_clean_tools is not None:
            clean_tools = self._cached_clean_tools
        else:
            clean_tools = self.privacy.clean(tools, ner=False)
            self._cached_tools_id = id(tools)
            self._cached_clean_tools = clean_tools
        maximum = max(128, min(16384, int(getattr(self, 'max_output_tokens', 4096))))
        if self.config['protocol'] == 'anthropic':
            payload = {
                'model': self.config['model'],
                'max_tokens': maximum,
                'system': '\n'.join(m['content'] for m in messages if m['role'] == 'system'),
                'messages': [m for m in messages if m['role'] != 'system'],
                'tools': [
                    {
                        'name': t['function']['name'],
                        'description': t['function']['description'],
                        'input_schema': t['function']['parameters'],
                    }
                    for t in clean_tools
                ],
            }
            from dock_twoo.brain.ecosystem.cache import native_cache_payload
            return native_cache_payload(self.config, payload, getattr(self, 'prompt_cache_key', ''))
        limit_key = 'max_completion_tokens' if self.config['provider'] == 'openai' else 'max_tokens'
        payload = {
            'model': self.config['model'],
            'messages': messages,
            'tools': clean_tools,
            'tool_choice': 'auto',
            'stream': False,
            limit_key: maximum,
        }
        from dock_twoo.brain.ecosystem.cache import native_cache_payload
        return native_cache_payload(self.config, payload, getattr(self, 'prompt_cache_key', ''))

    def turn(self, messages, tools, cancel=None, *, prepared_payload=None):
        from dock_twoo.brain.activity import ActivityStore, provider_usage
        cancel = cancel or threading.Event()
        if cancel.is_set():
            raise InterruptedError('Request stopped.')
        anthropic = self.config['protocol'] == 'anthropic'
        payload = prepared_payload if prepared_payload is not None else self.payload(messages, tools)
        headers = (
            {'Content-Type': 'application/json', 'Authorization': 'Bearer ' + self.key, 'anthropic-version': '2023-06-01'}
            if anthropic and self.config['provider'] == 'openrouter'
            else {'Content-Type': 'application/json', 'x-api-key': self.key, 'anthropic-version': '2023-06-01'}
            if anthropic
            else {'Content-Type': 'application/json', 'Authorization': 'Bearer ' + self.key}
        )
        endpoint = '/messages' if anthropic else '/chat/completions'
        tracker = getattr(self, 'tracker', None)
        if tracker is None:
            from dock_twoo.brain.storage import BrainStore
            tracker = ActivityStore(BrainStore().data_dir / 'activity')
        run_id = getattr(self, 'run_id', None)
        own_run = not run_id
        if own_run:
            run_id = tracker.start('Cloud connection / direct model request', source='connection_test')
        step = getattr(self, 'step', 1)
        call_id = tracker.begin_call(run_id, self.config, payload, step, getattr(self, 'retry', False), self.key)
        started = time.monotonic()
        data = {}
        status = 'error'
        error = ''
        try:
            full_url = self.config['base_url'] + endpoint
            encoded_body = json.dumps(payload).encode()
            try:
                if urllib.request.urlopen is not _ORIG_URLOPEN:
                    request = urllib.request.Request(full_url, data=encoded_body, headers=headers)
                    with urllib.request.urlopen(request, timeout=self.timeout) as response:
                        data = json.loads(response.read(4 * 1024 * 1024))
                else:
                    http_status, raw_bytes = _HTTP_POOL.post_json(full_url, encoded_body, headers, float(self.timeout))
                    if http_status >= 400:
                        data = {'http_status': http_status, 'error_body': raw_bytes[:4000].decode(errors='replace')}
                        labels = {
                            401: 'The provider rejected the API key.',
                            403: 'The provider denied access to this model.',
                            404: 'The provider URL or model ID was not found.',
                            429: 'The provider rate or credit limit was reached.',
                        }
                        raise CloudError(
                            labels.get(http_status, f'The cloud provider returned HTTP {http_status}. Check its model and tool-calling support.'),
                            retryable=http_status in (408, 500, 502, 503, 504),
                        )
                    data = json.loads(raw_bytes)
            except urllib.error.HTTPError as exc:
                try:
                    data = {'http_status': exc.code, 'error_body': exc.read(4000).decode(errors='replace')}
                except OSError:
                    data = {'http_status': exc.code}
                labels = {
                    401: 'The provider rejected the API key.',
                    403: 'The provider denied access to this model.',
                    404: 'The provider URL or model ID was not found.',
                    429: 'The provider rate or credit limit was reached.',
                }
                raise CloudError(
                    labels.get(exc.code, f'The cloud provider returned HTTP {exc.code}. Check its model and tool-calling support.'),
                    retryable=exc.code in (408, 500, 502, 503, 504),
                ) from None
            except CloudError:
                raise
            except (OSError, ValueError):
                raise CloudError('The cloud provider did not return a valid response. Check connectivity and the provider URL.', retryable=True) from None

            usage = provider_usage(data, self.config['protocol'])
            if cancel.is_set():
                status = 'cancelled'
                raise InterruptedError('Request stopped.')
            try:
                if anthropic:
                    blocks = data['content']
                    calls = [{'id': block['id'], 'name': block['name'], 'arguments': block['input']} for block in blocks if block['type'] == 'tool_use']
                    text = '\n'.join(block['text'] for block in blocks if block['type'] == 'text')
                    result = ModelTurn({'role': 'assistant', 'content': blocks}, calls, text, data.get('stop_reason') == 'max_tokens', usage)
                else:
                    choice = data['choices'][0]
                    message = choice['message']
                    calls = []
                    for call in message.get('tool_calls') or []:
                        args = call['function']['arguments']
                        try:
                            args = json.loads(args) if isinstance(args, str) else args
                        except ValueError:
                            args = {'__invalid_json__': True}
                        calls.append({'id': call['id'], 'name': call['function']['name'], 'arguments': args})
                    result = ModelTurn(message, calls, message.get('content') or '', choice.get('finish_reason') == 'length', usage)
            except (KeyError, IndexError, TypeError):
                raise CloudError('The provider response did not match the selected API protocol.') from None
            result.message = self.privacy.restore(result.message)
            result.calls = self.privacy.restore(result.calls)
            result.text = self.privacy.restore(result.text)
            status = 'success'
            return result
        except Exception as exc:
            error = str(exc)
            raise
        finally:
            tracker.end_call(
                call_id,
                data,
                self.config['protocol'],
                status=status,
                error=error,
                latency_ms=round((time.monotonic() - started) * 1000),
                secret=self.key,
            )
            if own_run:
                tracker.finish(run_id, 'complete' if status == 'success' else status, reason=error)

    def append_results(self, messages, results):
        if self.config['protocol'] == 'anthropic':
            messages.append({
                'role': 'user',
                'content': [
                    {
                        'type': 'tool_result',
                        'tool_use_id': ident,
                        'content': json.dumps(result, ensure_ascii=False),
                        'is_error': not result.get('ok', False),
                    }
                    for ident, result in results
                ],
            })
        else:
            messages.extend(
                {'role': 'tool', 'tool_call_id': ident, 'content': json.dumps(result, ensure_ascii=False)}
                for ident, result in results
            )
