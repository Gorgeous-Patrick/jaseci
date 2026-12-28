"""Fixed login binding on the Jac Scale password path, with no live DB."""
import asyncio
import os
import secrets
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

from jaclang.scale.identity import user_manager as identity
from jaclang.scale.server.serve import JacAPIServerAuth
from jaclang.server.serving.authcrypt import jwt_encode

Manager = identity.JacScaleUserManager


def manager():
    m = Manager.__new__(Manager)
    m._gateway_owned_identity = False
    m._identity_storage = Mock()
    return m


class LoginRootTests(unittest.TestCase):
    def setUp(self):
        self.cache = identity._root_id_request_cache
        self.addCleanup(self.cache.reset, self.cache.set(None))
        self.enterContext(patch.object(identity, 'JWT_SECRET', secrets.token_hex(32)))
        self.user = uuid4().hex
        self.root = uuid4().hex
        self.reader = manager()
        self.storage = self.reader._identity_storage
        self.storage.get_root_id.return_value = uuid4().hex
        self.enabled = os.environ.get('JAC_BIND_LOGIN_ROOT', '1') == '1'
        self.assertEqual(identity.BIND_LOGIN_ROOT, self.enabled)

    def login(self, root, user=None):
        writer = manager()
        writer._identity_storage.authenticate.return_value = dict(
            user_id=user or self.user, root_id=root)
        server = Mock()
        api = SimpleNamespace(user_manager=writer, server=server)
        JacAPIServerAuth.register_login_endpoint(api)
        handler = server.add_endpoint.call_args.args[0].callback
        request = SimpleNamespace(identity=SimpleNamespace(value='user'),
                                  credential=SimpleNamespace(password='test'))
        with patch.object(Manager, 'get_username', return_value='user'), \
             patch.object(Manager, 'get_user_role', return_value='user'):
            response = handler(request)
        self.assertTrue(response.ok)
        return response.data['token']

    def token(self, **extra):
        data = dict(sub=self.user, user_id=self.user, exp=int(time.time())+60)
        data.update(extra)
        return jwt_encode(data, identity.JWT_SECRET, algorithm=identity.JWT_ALGORITHM)

    def test_login_and_fresh_reader(self):
        token = self.login(self.root)
        claims = self.reader.get_jwt_claims(token)
        self.assertEqual(claims.get('jac_login_root'), self.root if self.enabled else None)
        self.assertEqual(self.reader.validate_jwt_token(token), self.user)
        target = self.root if self.enabled else self.storage.get_root_id.return_value
        self.assertEqual(self.reader.get_root_id(self.user), target)
        self.assertEqual(asyncio.run(self.reader.aget_root_id(self.user)), target)
        self.assertEqual(self.storage.get_root_id.call_count, int(not self.enabled))

    def test_invalid_session_cannot_prime(self):
        token = self.login(self.root)
        for bad in (token+'x', self.token(exp=1, jac_login_root=self.root),
                    self.token(type='api_key', jac_login_root=self.root), ''):
            self.reader.validate_jwt_token(token)
            self.assertIsNone(self.reader.validate_jwt_token(bad))
            self.assertIsNone(self.cache.get())

    def test_legacy_unusable_and_inconsistent_claims(self):
        for token in (self.token(), self.token(jac_login_root='invalid'),
                      self.token(jac_login_root='0'*32),
                      self.token(user_id=uuid4().hex, jac_login_root=self.root),
                      self.login(None), self.login('0'*32)):
            self.storage.reset_mock()
            self.assertEqual(self.reader.validate_jwt_token(token), self.user)
            self.assertEqual(self.reader.get_root_id(self.user), self.storage.get_root_id.return_value)
            self.storage.get_root_id.assert_called_once_with(self.user)

    def test_next_request_and_other_user(self):
        self.reader.validate_jwt_token(self.login(self.root))
        other = uuid4().hex
        self.reader.get_root_id(other)
        self.storage.get_root_id.assert_called_once_with(other)
        self.reader.validate_jwt_token(self.token())
        self.assertEqual(self.reader.get_root_id(self.user), self.storage.get_root_id.return_value)

    def test_gateway_identity_uses_local_lookup(self):
        self.reader._gateway_owned_identity = True
        self.reader.validate_jwt_token(self.login(self.root))
        self.assertEqual(self.reader.get_root_id(self.user), self.storage.get_root_id.return_value)
        self.storage.get_root_id.assert_called_once_with(self.user)

    def test_disable_also_ignores_previously_issued_binding(self):
        with patch.object(identity, 'BIND_LOGIN_ROOT', False):
            self.reader.validate_jwt_token(self.token(jac_login_root=self.root))
            self.assertEqual(self.reader.get_root_id(self.user), self.storage.get_root_id.return_value)
            self.storage.get_root_id.assert_called_once_with(self.user)


if __name__ == '__main__':
    unittest.main(verbosity=2)
