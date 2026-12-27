"""Isolated regression checks for login policy and login UI response data."""
import json
import time
import unittest
from unittest.mock import AsyncMock, patch

from starlette.requests import Request

from app import security
from app.routers import public


class GuardTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.config = {name: spec[2] for name, spec in security.LOGIN_GUARD_FIELDS.items()}
        self.config['lockout_seconds'] = 90
        self.enterContext(patch.object(security, 'login_guard_config', return_value=self.config))
        self.enterContext(patch.object(public, 'audit_request'))
        self.enterContext(patch.object(public.storage, 'setup_required', return_value=False))
        self.request = Request({'type': 'http', 'client': ('127.0.0.1', 1000),
                                'headers': [], 'query_string': b'status=1'})

    def test_pause_keeps_verification_preference(self):
        paused = security.normalize_login_guard_config({'enabled': False})
        self.assertTrue(paused['captcha_enabled'])
        self.config.update(paused)
        self.assertFalse(security.login_captcha_enabled())
        self.config.update(security.normalize_login_guard_config({'enabled': True}))
        self.assertTrue(security.login_captcha_enabled())

    def test_partial_save_and_reset(self):
        with patch.object(security.storage, 'set_settings') as write, \
                patch.object(security.storage, 'delete_settings') as clear, \
                patch.object(security, 'refresh_login_guard_config'):
            security.save_login_guard_config({'lockout_seconds': 10})
            write.assert_called_once_with({'login_guard_lockout_seconds': '10'})
            security.save_login_guard_config({'reset': True})
            clear.assert_called_once_with(security.LOGIN_GUARD_SETTING_KEYS)

    def test_threshold(self):
        for value in (3, 4):
            with self.assertRaisesRegex(ValueError, "captcha_after_failures"):
                security.normalize_login_guard_config({'captcha_after_failures': value})
        config = security.normalize_login_guard_config({'captcha_enabled': False, 'lockout_threshold': 1})
        self.assertTrue(config['enabled'])
        self.assertFalse(config['captcha_enabled'])

    async def test_locked_and_expired(self):
        with patch.object(security, 'login_rate_limit_status') as status:
            status.return_value = dict(limited=True, failures=3, retry_after=17)
            result = await public.api_auth_challenge(self.request)
            self.assertEqual(json.loads(result.body)['locked']['retry_after_ms'], 17000)
            status.return_value = dict(limited=False, captcha_required=True)
            for enabled in (True, False):
                self.config['captcha_enabled'] = enabled
                result = await public.api_auth_challenge(self.request)
                self.assertEqual(json.loads(result.body), dict(challenge=None, captcha_enabled=enabled,
                                                              captcha_required=enabled, setup_required=False,
                                                              min_password_length=public.storage.MIN_PASSWORD_LENGTH))

    async def test_duration_and_required(self):
        body = {'username': 'fixture', 'password': 'fixture'}
        with patch.object(public, 'parse_body', AsyncMock(return_value=body)), \
                patch.object(security, 'login_rate_limit_status') as status, \
                patch.object(security, 'reserve_login_attempt', return_value={'allowed': True}), \
                patch.object(security, 'login_failure_from_reservation',
                             return_value=dict(limited=False, failures=1, max_attempts=3)), \
                patch.object(public.storage, 'authenticate', return_value=None) as auth:
            status.side_effect = [dict(limited=False, failures=int(v), captcha_required=v) for v in (False, True, True)]
            response = await public.api_auth_login(self.request)
            data = json.loads(response.body)
            self.assertEqual(data['lockout_seconds'], 90)
            self.assertTrue(data['captcha_required'])
            response = await public.api_auth_login(self.request)
            self.assertEqual(json.loads(response.body)['code'], 'CAPTCHA_REQUIRED')
            auth.assert_called_once()

    async def test_relative_lifetime(self):
        request = Request(dict(self.request.scope, query_string=b''))
        with patch.object(security, 'login_rate_limit_status',
                          return_value=dict(limited=False, failures=1, captcha_required=True)), \
                patch.object(public.login_guard, 'issue_challenge', return_value={'expires_at': time.time()+30}):
            result = await public.api_auth_challenge(request)
            self.assertTrue(28000 < json.loads(result.body)['expires_in_ms'] <= 30000)
