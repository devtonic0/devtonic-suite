"""Private per-window phone credentials, separate from chats and the renderer.

The OS user is trusted. The wrapping key lives in its own owner-only file; a
copied link record alone can't be used in another window or after unlink.
"""
from contextlib import contextmanager
import os
from secrets import token_bytes

from . import workspace_store as files
from .project import ProjectError


_BAD = 'Cannot use the saved phone link. Check this workspace and its profile permissions.'
_LIMIT = 2048


class PhoneStore:
    def __init__(self, store):
        self.store = store
        self.window = store._window
        if not self.window:
            raise ProjectError('Remember this workspace before linking a phone.')
        self.name = self.window.name + '.phone'
        self.key_name = self.name + '-key'
        self.controls = self.work = self.windows = False

    @contextmanager
    def _access(self):
        # The same OS gate as open/save/forget. Never follow the store to a
        # different lease, even if it reopened the very same window number.
        with self.store._access() as folder:
            if self.store._window is not self.window:
                raise ProjectError(_BAD)
            self.window.check(folder)
            yield folder

    def check_identity(self):
        if not self.window.identity[-1]:
            raise ProjectError('Linking a phone requires a folder with a stable creation time.')

    def _binding(self, version):
        self.check_identity()
        lease = files._identity(os.fstat(self.window.lease.fileno()))
        return bytes(files._encode(['phone:1', self.name, self.store._scope, lease, version[:4]], _LIMIT))

    def load(self):
        self.controls = self.work = self.windows = False
        with self._access() as folder:
            raw, _ = files._read(folder, self.name, _LIMIT)
            if raw is None:
                return None
            try:
                from cryptography.hazmat.primitives.ciphers.aead import AESGCM
                wrapped = bytes.fromhex(files._decode(raw)['sealed'])
                material, version = files._read(folder, self.key_name, 128)
                key = bytes.fromhex(files._decode(material)['key'])
                plain = AESGCM(key).decrypt(wrapped[:12], wrapped[12:], self._binding(version))
                value = files._decode(plain)
                if (value.keys() not in ({'url', 'key'}, {'url', 'key', 'controls'},
                                         {'url', 'key', 'controls', 'work', 'windows'})
                        or not isinstance(value['url'], str)
                        or any(type(value.get(k, False)) is not bool for k in ('controls', 'work', 'windows'))
                        or 'work' in value and not value['controls']):
                    raise ValueError
                session = bytes.fromhex(value['key'])
                if len(session) != 32:
                    raise ValueError
            except Exception:
                raise ProjectError(_BAD) from None
            self.store._check()
            self.window.check(folder)
            # Do not expand a pairing made before the worker disclosure.
            self.controls = value.get('controls', False)
            self.work, self.windows = value.get('work', False), value.get('windows', False)
            return value['url'], session

    def save(self, url, session):
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        self.check_identity()
        with self._access() as folder:
            if files._revision(folder, self.name) is not None:
                raise ProjectError('Unlink the current phone before linking another.')
            plain = bytes(files._encode({'url': url, 'key': session.hex(), 'controls': True,
                                         'work': self.work is True, 'windows': self.windows is True}, 768))
            key, nonce = token_bytes(32), token_bytes(12)
            # A crash before the sealed record is published leaves only an
            # unused wrapping key. Never reuse it for another pairing.
            version = self.store._publish(folder, self.key_name, {'key': key.hex()},
                                          files._revision(folder, self.key_name), 128, self.window)
            try:
                sealed = nonce + AESGCM(key).encrypt(nonce, plain, self._binding(version))
                self.store._publish(folder, self.name, {'sealed': sealed.hex()}, None, _LIMIT, self.window)
            except Exception:
                if files._revision(folder, self.key_name) == version:
                    os.unlink(folder.child(self.key_name), dir_fd=folder.fd)
                raise

    def clear(self):
        # Unlink must also work with a damaged envelope. Refuse to touch links,
        # foreign files or a replacement workspace; retire the wrapping key first.
        with self._access() as folder:
            versions = {n: files._revision(folder, n) for n in (self.key_name, self.name)}
            for name, version in versions.items():
                if version is not None:
                    self.store._check()
                    self.window.check(folder)
                    if files._revision(folder, name) != version:
                        raise ProjectError(_BAD)
                    os.unlink(folder.child(name), dir_fd=folder.fd)
