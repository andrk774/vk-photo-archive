"""Local credentials shared by the browser UI and the message bot.

Only explicit credential fields are edited. Secrets are never returned by status().
The existing .env format is retained; it is local plaintext, not a secret vault.
"""
import io
import os
import re
import tempfile
import threading
import time
from pathlib import Path

from dotenv import dotenv_values
from dotenv.parser import parse_stream


class SettingsConflict(RuntimeError):
    pass


def usable_token(value):
    return isinstance(value, str) and bool(value.strip()) and not value.strip().startswith('PASTE_')


def validate_token(value):
    if not isinstance(value, str):
        raise ValueError('Вставьте токен текстом.')
    value = value.strip()
    if not re.fullmatch(r'[A-Za-z0-9._~+/=-]{16,2048}', value) or not usable_token(value):
        raise ValueError('Вставьте сам токен без ссылки, кавычек и пробелов. Допустимо 16–2048 символов.')
    return value


class LocalSettings:
    KEYS = {'search': 'VK_SEARCH_TOKEN', 'community': 'VK_COMMUNITY_TOKEN'}

    def __init__(self, path):
        self.path = Path(path)
        self.lock = threading.RLock()
        self.revision = 0

    def _text(self):
        return self.path.read_text(encoding='utf-8-sig') if self.path.exists() else ''

    def values(self):
        with self.lock:
            return dict(dotenv_values(stream=io.StringIO(self._text()), interpolate=False))

    def status(self):
        with self.lock:
            values = self.values()
            return {
                'search_configured': usable_token(values.get('VK_SEARCH_TOKEN')),
                'community_configured': usable_token(values.get('VK_COMMUNITY_TOKEN')),
                'group_id': values.get('VK_GROUP_ID') or '',
                'revision': self.revision,
            }

    def bot_ready(self):
        values = self.values()
        group = values.get('VK_GROUP_ID') or ''
        return (group.isascii() and group.isdigit() and 0 < int(group) <= 2**63-1
                and usable_token(values.get('VK_SEARCH_TOKEN'))
                and usable_token(values.get('VK_COMMUNITY_TOKEN'))
                and values['VK_SEARCH_TOKEN'] != values['VK_COMMUNITY_TOKEN'])

    def update(self, scope, action, data):
        if scope not in self.KEYS or action not in ('save', 'delete'):
            raise ValueError('Неизвестная операция с токеном.')
        with self.lock:
            if type(data.get('revision')) is not int or data['revision'] != self.revision:
                raise SettingsConflict('Настройки изменились в другом окне. Откройте настройки заново и повторите действие.')
            text = self._text()
            values = dict(dotenv_values(stream=io.StringIO(text), interpolate=False))
            key = self.KEYS[scope]
            changes = {key: ''} if action == 'delete' else {}
            if action == 'save':
                raw = data.get('token', '')
                # An empty community field allows changing only the group ID.
                if raw or scope == 'search':
                    changes[key] = validate_token(raw)
                elif not usable_token(values.get(key)):
                    raise ValueError('Введите ключ сообщества.')
                other = self.KEYS['community' if scope == 'search' else 'search']
                if changes.get(key) and changes[key] == values.get(other):
                    raise ValueError('Для поиска и сообщений нужны разные токены. Ключ сообщества не подходит для photos.search.')
                if scope == 'community':
                    group = data.get('group_id')
                    if not isinstance(group, str) or not re.fullmatch(r'[0-9]{1,19}', group.strip()) or not 0 < int(group) <= 2**63-1:
                        raise ValueError('Укажите положительный числовой ID сообщества, без club и минуса.')
                    changes['VK_GROUP_ID'] = str(int(group))
            output = []
            # parse_stream preserves comments and multi-line unrelated values.
            # Remove every previous occurrence, including exported/quoted keys.
            for binding in parse_stream(io.StringIO(text)):
                if binding.key not in changes:
                    output.append(binding.original.string)
            document = ''.join(output)
            if document and not document.endswith('\n'):
                document += '\n'
            document += ''.join(f"{name}='{value}'\n" for name, value in changes.items())
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, temp_name = tempfile.mkstemp(prefix='.env.', suffix='.tmp', dir=self.path.parent)
            try:
                with os.fdopen(fd, 'w', encoding='utf-8', newline='\n') as handle:
                    handle.write(document)
                    handle.flush()
                    os.fsync(handle.fileno())
                # Windows can briefly block a rename while a new file is being scanned.
                for delay in (0.025, 0.050, 0.100, None):
                    try:
                        os.replace(temp_name, self.path)
                        break
                    except PermissionError as error:
                        if delay is None or getattr(error, 'winerror', None) not in (5, 32, 33):
                            raise
                        time.sleep(delay)
            finally:
                if os.path.exists(temp_name):
                    os.unlink(temp_name)
            self.revision += 1
            return self.status()


if __name__ == '__main__':
    # Local launcher preflight only; never prints credential values or calls VK.
    raise SystemExit(0 if LocalSettings(Path(__file__).with_name('.env')).bot_ready() else 1)
