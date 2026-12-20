"""Check the scheduled ALAS policy using temporary SQLite and no Runtime requests."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.testclient import TestClient

from app import runtime, security, storage, storage_schema
from app.account_access import UserConnectionRegistry, revoke_expired_user_connections
from app.routers import admin_access
from app.routers.alas import router as alas_router
from app.services import alas_expiry_guard


real_control = alas_expiry_guard.alas.control_for_config


class AlasExpiryGuardTests(unittest.TestCase):
    now = 1_775_000_000

    def setUp(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        database = directory / "test.db"

        def connect(readonly=False):
            db = sqlite3.connect(database.as_uri() + "?mode=ro" if readonly else database, uri=readonly)
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            return closing(db)

        self.enterContext(patch.object(storage, "db_connect", connect))
        self.enterContext(patch.object(storage, "readonly_db_connect", lambda: connect(readonly=True)))
        self.enterContext(patch.object(storage, "now_ts", lambda: self.now))
        with connect() as db:
            storage_schema.create_base_schema(db)
            storage_schema.ensure_compatibility_schema(db)
            storage._migrate_audit_log(db)
            db.commit()
        self.device = storage.create_device("Lab Android", "test-android")
        self.add_user("expired", expires=self.now)
        self.add_user("unbound-admin", role="admin")
        self.bind("expired")
        storage.set_setting("stop_alas_on_expiry", "true")
        self.status = self.enterContext(patch.object(
            alas_expiry_guard.alas, "status_for_config",
            return_value={"ok": True, "config": "alpha", "status": "running"},
        ))
        self.control = self.enterContext(patch.object(
            alas_expiry_guard.alas, "control_for_config", return_value={"ok": True, "action": "stop"},
        ))

    def add_user(self, username, *, role="user", enabled=True, expires=None, must_change=False):
        with storage.db_connect() as db:
            db.execute(
                "INSERT INTO users(username,password_hash,role,created_at,enabled,expires_at,must_change_password)"
                " VALUES(?,'-',?,'now',?,?,?)",
                (username, role, enabled, expires, must_change),
            )
            db.commit()

    def bind(self, user, config="alpha", *, run=True, view=True, with_device=True):
        if view and with_device:
            storage.set_permission(user, self.device, True, False)
        storage.upsert_user_alas_binding(
            user, config, run, False, device_id=self.device if with_device else None,
        )

    def guard(self):
        return alas_expiry_guard.stop_expired_user_alas("expired")

    def worker(self, **options):
        worker = alas_expiry_guard.AlasExpiryWorker(**options)
        self.addCleanup(worker.stop, 2.0)
        return worker

    def wait_idle(self, worker):
        with worker._condition:
            self.assertTrue(worker._condition.wait_for(lambda: not worker._pending, timeout=2.0))

    def test_active_peer_with_view_keeps_case_insensitive_shared_config_running(self):
        self.add_user("keeper", expires=self.now + 1)
        self.bind("keeper", "ALPHA")  # Device view, not device control, is enough.
        self.assertEqual(self.guard(), [])
        self.status.assert_not_called()
        self.control.assert_not_called()

    def test_explicit_admin_binding_is_effective_even_without_run_bit(self):
        self.bind("unbound-admin", run=False, with_device=False)
        self.assertEqual(self.guard(), [])
        self.status.assert_not_called()
        self.control.assert_not_called()

    def test_legacy_json_name_can_share_the_same_runtime_config(self):
        self.add_user("keeper")
        self.bind("keeper", "alpha.json")
        self.assertEqual(self.guard(), [])
        self.control.assert_not_called()

    def test_no_effective_peer_keeps_last_owner_stop(self):
        self.add_user("also-expired", expires=self.now)
        self.bind("also-expired")
        self.add_user("disabled", enabled=False)
        self.bind("disabled")
        self.add_user("view-only")
        self.bind("view-only", run=False)
        self.add_user("view-revoked")
        self.bind("view-revoked")
        storage.set_permission("view-revoked", self.device, False, False)
        self.add_user("unscoped")
        self.bind("unscoped", with_device=False)
        self.add_user("different-config")
        self.bind("different-config", "beta")
        self.add_user("pending-password", must_change=True)
        self.bind("pending-password")
        self.assertEqual(self.guard(), ["alpha"])
        self.status.assert_called_once_with("alpha", False)
        self.control.assert_called_once_with("stop", "alpha")

    def test_disabled_peer_device_does_not_veto_stop(self):
        self.add_user("keeper")
        self.bind("keeper")
        storage.update_device(self.device, "Lab Android", "test-android", enabled=False)
        self.assertEqual(self.guard(), ["alpha"])
        self.control.assert_called_once_with("stop", "alpha")

    def test_disabled_owner_and_audit_still_hit_automatic_stop_path(self):
        with storage.db_connect() as db:
            db.execute("UPDATE users SET enabled=0, expires_at=NULL WHERE username='expired'")
            db.commit()
        worker = self.worker()
        with patch.object(storage, "record_audit_event") as audit:
            self.assertEqual(asyncio.run(revoke_expired_user_connections(
                runtime.revoke_expired_access_with_audit,
                registry=UserConnectionRegistry(),
                after_revoke=worker.submit_many,
            )), 0)
            self.wait_idle(worker)
        self.control.assert_called_once()
        self.assertEqual(self.control.call_args.args, ("stop", "alpha"))
        self.assertFalse(self.control.call_args.kwargs["refresh_status"])
        self.assertEqual([call.args[1] for call in audit.call_args_list],
                         ["account_expired", "account_expired_alas_stop"])

    def test_authoritative_expiry_never_waits_for_alas_runtime(self):
        order = []

        class VideoSocket:
            async def close(self, *, code, reason):
                order.append(("close", code, reason))

        async def expire():
            registry = UserConnectionRegistry()
            await registry.register("expired", VideoSocket())
            return await revoke_expired_user_connections(runtime.revoke_expired_access_with_audit, registry=registry)

        def status(*_):
            order.append("runtime status")
            return {"ok": True, "config": "alpha", "status": "running"}

        self.status.side_effect = status
        self.assertEqual(asyncio.run(expire()), 1)
        self.assertEqual(order, [("close", 4403, "account expired")])
        self.control.assert_not_called()

    def test_blocked_runtime_does_not_hold_registry_or_only_auth_worker(self):
        worker = self.worker()
        order = []
        entered, release = threading.Event(), threading.Event()
        login = storage.create_session("expired")
        with storage.db_connect() as db:
            db.execute(
                "INSERT INTO control_locks(device_id,username,client_id,acquired_at,expires_at) VALUES(?,?,?,?,?)",
                (self.device, "expired", "video", self.now, self.now + 90),
            )
            db.commit()

        class VideoSocket:
            async def close(self, *, code, reason):
                order.append((code, reason))

        def slow_status(*_args, **_kwargs):
            order.append("runtime")
            entered.set()
            if not release.wait(3):
                raise TimeoutError("test did not release Runtime")
            return {"ok": True, "config": "alpha", "status": "running"}

        self.status.side_effect = slow_status

        async def expire():
            asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(max_workers=1))
            registry = UserConnectionRegistry()
            await registry.register("expired", VideoSocket(), login["sid"])
            self.assertEqual(await asyncio.wait_for(revoke_expired_user_connections(
                runtime.revoke_expired_access_with_audit, registry=registry, after_revoke=worker.submit_many,
            ), 1), 1)
            self.assertTrue(await asyncio.wait_for(asyncio.to_thread(entered.wait, 1), 1.5))
            def session_survived_and_lock_removed():
                with storage.db_connect() as db:
                    return bool(storage.get_session(login["sid"])) and not db.execute(
                        "SELECT 1 FROM control_locks WHERE device_id=?", (self.device,),
                    ).fetchone()

            self.assertTrue(await asyncio.wait_for(asyncio.to_thread(session_survived_and_lock_removed), 1))

        try:
            asyncio.run(expire())
            self.assertEqual(order, [(4403, "account expired"), "runtime"])
            self.assertEqual(storage.recent_audit()[0]["action"], "account_expired")
            self.assertFalse(worker.submit("expired"))
            self.control.assert_not_called()
        finally:
            release.set()
        self.wait_idle(worker)
        self.control.assert_called_once()

    def test_audit_exception_does_not_skip_revoking_existing_connections(self):
        closed = []

        class VideoSocket:
            async def close(self, **kwargs):
                closed.append(kwargs)

        async def expire():
            registry = UserConnectionRegistry()
            await registry.register("expired", VideoSocket())
            return await revoke_expired_user_connections(runtime.revoke_expired_access_with_audit, registry=registry)

        with (patch.object(storage, "record_audit_event", side_effect=sqlite3.OperationalError("fixture")),
              self.assertLogs("webscrcpy.main", level="ERROR")):
            self.assertEqual(asyncio.run(expire()), 1)
        self.assertEqual(closed, [{"code": 4403, "reason": "account expired"}])
        self.status.assert_not_called()

    def test_shutdown_is_bounded_and_cancels_future_commands(self):
        worker = self.worker(max_pending=2)
        self.add_user("second", expires=self.now)
        self.bind("second", "beta")
        entered, release = threading.Event(), threading.Event()

        def slow_status(*_args, **_kwargs):
            entered.set()
            release.wait(3)
            return {"ok": True, "config": "alpha", "status": "running"}

        self.status.side_effect = slow_status
        self.assertTrue(worker.submit("expired"))
        try:
            self.assertTrue(entered.wait(1))
            self.assertFalse(worker.submit("expired"))
            self.assertTrue(worker.submit("second"))
            self.assertFalse(worker.submit("out-of-capacity"))
            self.assertFalse(worker.stop(0.01))
            self.assertFalse(worker.submit("second"))
        finally:
            release.set()
        self.assertTrue(worker.stop(1))
        self.status.assert_called_once()
        self.control.assert_not_called()

    def test_account_with_slow_first_config_continues_on_next_bounded_job(self):
        worker = self.worker(max_pending=1, job_timeout=0.15, retry_seconds=0)
        self.bind("expired", "beta")
        visited = []

        def status(name, _include, *, deadline, **_kwargs):
            visited.append(name)
            if name == "alpha":
                time.sleep(max(0, deadline - time.monotonic()) + 0.005)
            return {"ok": True, "config": name, "status": "running"}

        self.status.side_effect = status
        self.assertTrue(worker.submit("expired"))
        self.wait_idle(worker)
        self.control.assert_not_called()
        # Enough empty accounts to overflow the cooldown LRU must not evict
        # the only interrupted job's continuation.
        for i in range(6):
            self.add_user(f"empty-{i}", expires=self.now)
            self.assertTrue(worker.submit(f"empty-{i}"))
            self.wait_idle(worker)
        self.assertTrue(worker.submit("expired"))
        self.wait_idle(worker)
        self.assertEqual(visited[:2], ["alpha", "beta"])
        self.assertEqual(self.control.call_args.args, ("stop", "beta"))

    def test_old_expiry_observation_cannot_stop_an_account_that_expired_again(self):
        worker = self.worker(retry_seconds=0)
        next_expiry = self.now + 2

        def status(*_args, **_kwargs):
            with storage.db_connect() as db:
                db.execute("UPDATE users SET expires_at=? WHERE username='expired'", (next_expiry,))
                db.commit()
            self.now = next_expiry
            return {"ok": True, "config": "alpha", "status": "running"}

        self.status.side_effect = status
        self.assertTrue(worker.submit("expired"))
        self.wait_idle(worker)
        self.control.assert_not_called()
        self.assertTrue(worker.submit("expired"))
        self.wait_idle(worker)
        self.control.assert_called_once()
        self.assertEqual(storage.recent_audit()[0]["metadata"]["expires_at"], next_expiry)

    def test_optional_stop_rechecks_after_resolution_before_post(self):
        worker = self.worker()
        opener = Mock()
        self.control.side_effect = real_control

        def resolve(*_args):
            self.add_user("online-peer")
            self.bind("online-peer")
            return opener, None

        with (patch.object(alas_expiry_guard.alas, "_settings", return_value={
            "enabled": True, "token": "fixture", "base_url": "http://fixture.invalid",
        }), patch.object(alas_expiry_guard.alas, "build_outbound_opener", side_effect=resolve)):
            self.assertTrue(worker.submit("expired"))
            self.wait_idle(worker)
        opener.open.assert_not_called()
        self.status.assert_called_once()
        self.assertEqual(storage.recent_audit(), [])

    def test_admin_disables_and_closes_before_optional_qq_runtime_work(self):
        app = FastAPI()
        registry = UserConnectionRegistry()
        state = runtime.install_runtime(app)
        state.alas_expiry_worker = worker = self.worker()
        app.include_router(admin_access.router)
        sockets = []
        admin_session = storage.create_session("unbound-admin")

        @app.websocket("/fixture-video")
        async def video(websocket: WebSocket):
            sockets.append(websocket)
            await registry.register("expired", websocket)
            await websocket.accept()
            try:
                await websocket.receive_text()
            except WebSocketDisconnect:
                pass
            finally:
                await registry.unregister("expired", websocket)

        sync_result = {"status": "error", "reason": "fixture_runtime_unavailable"}

        def optional_sync(username):
            self.assertEqual(username, "expired")
            self.assertEqual(sockets[0].application_state.name, "DISCONNECTED")
            return sync_result

        with (patch.object(admin_access, "account_connections", registry),
              patch.object(admin_access, "sync_user_bindings", side_effect=optional_sync),
              TestClient(app, base_url="https://testserver") as client):
            client.cookies.set(security.session_cookie_name(), admin_session["sid"])
            with client.websocket_connect("/fixture-video") as ws:
                result = client.put("/api/admin/users", json={
                    "username": "expired", "enabled": False, "qq": "12345",
                }, headers={"X-CSRF-Token": admin_session["csrf_token"]})
                self.assertEqual(result.status_code, 200, result.text)
                self.assertEqual(result.json()["push_setup"], sync_result)
                close = ws.receive()
                self.assertEqual((close["code"], close["reason"]), (4403, "account expired"))
        self.wait_idle(worker)
        self.control.assert_called_once()

    def test_policy_disabled_does_no_runtime_work(self):
        storage.set_setting("stop_alas_on_expiry", "false")
        self.assertEqual(self.guard(), [])
        self.status.assert_not_called()
        self.control.assert_not_called()

    def test_new_peer_during_status_cancels_stop(self):
        def read_status(*_):
            self.add_user("keeper")
            self.bind("keeper")
            return {"ok": True, "config": "alpha", "status": "running"}

        self.status.side_effect = read_status
        self.assertEqual(self.guard(), [])
        self.status.assert_called_once()
        self.control.assert_not_called()

    def test_renewal_during_status_cancels_stop(self):
        def read_status(*_):
            with storage.db_connect() as db:
                db.execute("UPDATE users SET expires_at=NULL WHERE username='expired'")
                db.commit()
            return {"ok": True, "config": "alpha", "status": "running"}

        self.status.side_effect = read_status
        self.assertEqual(self.guard(), [])
        self.control.assert_not_called()

    def test_read_failure_never_stops_runtime(self):
        with (patch.object(storage, "readonly_db_connect", side_effect=sqlite3.OperationalError("fixture offline")),
              self.assertLogs("webscrcpy.alas", level="WARNING") as logs):
            self.assertEqual(self.guard(), [])
        self.assertIn("alas_expiry_guard_permission_check_failed", "\n".join(logs.output))
        self.status.assert_not_called()
        self.control.assert_not_called()

    def test_wrong_unknown_or_stopped_status_never_stops_runtime(self):
        for result in (
            {"ok": False, "config": "alpha", "status": "running"},
            {"ok": True, "config": "different", "status": "running"},
            {"ok": True, "config": "alpha", "status": "disabled"},
            {"ok": True, "config": "alpha", "status": "stopped"},
        ):
            with self.subTest(result=result):
                self.status.return_value = result
                self.assertEqual(self.guard(), [])
        self.control.assert_not_called()

    def test_manual_stop_is_not_blocked_by_sharing(self):
        self.add_user("operator")
        self.bind("operator")
        self.add_user("keeper")
        self.bind("keeper")
        app = FastAPI()
        runtime.install_runtime(app)
        app.include_router(alas_router)
        session = storage.create_session("operator")
        with TestClient(app, base_url="https://testserver") as client:
            client.cookies.set(security.session_cookie_name(), session["sid"])
            response = client.post(
                "/api/alas/toggle",
                json={"config_name": "alpha", "action": "stop"},
                headers={"X-CSRF-Token": session["csrf_token"]},
            )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(response.json()["ok"])
        self.control.assert_called_once_with("stop", "alpha")
