"""Small OpenAI Responses/transcription adapter; API keys stay on the desktop."""

from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import secrets
import socket
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


class ProviderError(RuntimeError):
    """A safe, user-facing error that never includes request headers or API bodies."""


@dataclass(frozen=True)
class Settings:
    api_key: str = field(default='', repr=False)
    model: str = 'gpt-6.2-sol'
    effort: str = 'low'
    transcription_model: str = 'gpt-transcribe'

    @classmethod
    def load(cls, path=Path('.env')):
        values = {}
        if Path(path).is_file():
            for line in Path(path).read_text(encoding='utf-8-sig').splitlines():
                if not line.strip() or line.lstrip().startswith('#') or '=' not in line:
                    continue
                key, value = line.split('=', 1)
                values[key.strip()] = value.strip().strip('\"\'')
        def get(name, default):
            return os.environ.get(name, values.get(name, default)).strip()
        settings = cls(get('OPENAI_API_KEY', ''), get('BUDDY_MODEL', 'gpt-6.2-sol'),
                       get('BUDDY_REASONING_EFFORT', 'low'),
                       get('BUDDY_TRANSCRIBE_MODEL', 'gpt-transcribe'))
        if settings.effort not in ('low', 'medium', 'high'):
            raise ProviderError('BUDDY_REASONING_EFFORT must be low, medium, or high.')
        if not settings.model or not settings.transcription_model:
            raise ProviderError('Configure a conversation model and a transcription model.')
        return settings

    def public(self):
        return {'configured': bool(self.api_key), 'model': self.model,
                'reasoning_effort': self.effort, 'transcription_model': self.transcription_model}


class OpenAIProvider:
    def __init__(self, settings, transport=None):
        self.settings = settings
        self.transport = transport or urlopen

    def _post(self, endpoint, body, content_type):
        if not self.settings.api_key:
            raise ProviderError('Add OPENAI_API_KEY to your local .env file to enable conversation and voice.')
        request = Request('https://api.openai.com/v1/' + endpoint, data=body,
                          headers={'Authorization': 'Bearer ' + self.settings.api_key,
                                   'Content-Type': content_type}, method='POST')
        try:
            with self.transport(request, timeout=30) as response:
                raw = response.read(2_000_001)
                if len(raw) > 2_000_000:
                    raise ProviderError('The model response exceeded Buddy’s size limit.')
                data = json.loads(raw)
                if not isinstance(data, dict):
                    raise ProviderError('The provider returned an invalid response.')
                return data
        except HTTPError as exc:
            messages = {401: 'The OpenAI API key was rejected. Check your local .env file.',
                        403: 'This API project cannot access the requested model.',
                        404: 'The selected model is unavailable to this API project.',
                        429: 'OpenAI rate or credit limit reached. Check API billing, credit grants and usage limits.'}
            raise ProviderError(messages.get(exc.code, 'OpenAI could not complete the request. Try again later.')) from None
        except (URLError, TimeoutError, socket.timeout, OSError):
            raise ProviderError('Could not reach OpenAI within 30 seconds. Check the connection and retry.') from None
        except (ValueError, UnicodeError):
            raise ProviderError('The provider returned an unreadable response.') from None

    def respond(self, instructions, inputs, tools):
        return self._post('responses', json.dumps({
            'model': self.settings.model, 'instructions': instructions, 'input': inputs,
            'tools': tools, 'parallel_tool_calls': False, 'store': False,
            'include': ['reasoning.encrypted_content'],
            'reasoning': {'effort': self.settings.effort}, 'max_output_tokens': 4096,
        }).encode(), 'application/json')

    def transcribe(self, audio, mime):
        types = {'audio/webm': 'webm', 'audio/mp4': 'mp4', 'audio/ogg': 'ogg', 'audio/wav': 'wav'}
        if mime not in types or not 1 <= len(audio) <= 5_000_000:
            raise ValueError('Expected a recording of at most 5 MB in WebM, MP4, Ogg or WAV format.')
        boundary = 'buddy-' + secrets.token_hex(16)
        body = (f'--{boundary}\r\nContent-Disposition: form-data; name="model"\r\n\r\n'
                f'{self.settings.transcription_model}\r\n--{boundary}\r\n'
                f'Content-Disposition: form-data; name="file"; filename="recording.{types[mime]}"\r\n'
                f'Content-Type: {mime}\r\n\r\n').encode() + audio + f'\r\n--{boundary}--\r\n'.encode()
        data = self._post('audio/transcriptions', body, 'multipart/form-data; boundary=' + boundary)
        text = data.get('text')
        if not isinstance(text, str) or len(text) > 8000:
            raise ProviderError('No usable transcript was returned. Try a shorter recording.')
        return {'text': text}
