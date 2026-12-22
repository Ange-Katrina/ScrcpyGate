"""Consent/connection changes in the recording registry without live data or devices."""
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from app.mirror_record import MirrorRecordRegistry, RECORD_DELIVERY_GRACE_SECONDS, RECORD_UPLOAD_GRACE_SECONDS
from app.mirror_runtime import ClientSession


class RecordingReconnectTests(TestCase):
    def viewer(self, ident, name="viewer", browser="tab-browser", *, grid=False, login="login-fixture"):
        client = self.clients[ident] = ClientSession(ident, name, SimpleNamespace(cookies={"wsid": login}))
        client.browser_id = browser
        client.grid_view = grid
        return client

    def notice(self, client, name):
        result = []
        while not client.queue.empty():
            message = client.queue.get_nowait().payload
            if message["type"] == name:
                result.append(message)
        return result

    def setUp(self):
        self.registry = MirrorRecordRegistry()
        self.clients = {}
        self.device = SimpleNamespace(clients=self.clients)
        mock = patch.object(self.registry, "_device_session", side_effect=lambda d: self.device if d == "device-A" else None)
        mock.start()
        self.addCleanup(mock.stop)
        self.owner, self.original = self.viewer("init", "admin"), self.viewer("old")
        started = self.registry.start("device-A", self.owner.id, self.owner.username, actor_session="login-fixture")
        self.session = started["session"]["session"]
        self.owner_token = started["resume_token"]

    def accept(self):
        response = self.registry.respond(self.session, "old", "viewer", True, device_id="device-A", actor_session="login-fixture")
        self.assertTrue(response["ok"])
        self.assertNotIn("resume_token", response["participant"])
        return response["resume_token"]

    def attach(self, ident, token="", *, name="viewer", session=None, device="device-A", login="login-fixture"):
        return self.registry.attach_client(device, ident, name, session or self.session, "participant", token, actor_session=login)

    def leave(self):
        self.clients.pop("old")
        self.registry.note_client_left("device-A", "old")

    def stop(self):
        return self.registry.stop(self.session, "admin", device_id="device-A", actor_session="login-fixture")

    def receive(self, ident="init", ack="", *, login="login-fixture", token=None, device="device-A"):
        return self.registry.receive(self.session, ident, "admin", self.owner_token if token is None else token, ack,
                                     device_id=device, actor_session=login)

    def attach_owner(self, ident, *, login="login-fixture", token=None):
        return self.registry.attach_client("device-A", ident, "admin", self.session, "initiator",
                                           self.owner_token if token is None else token, actor_session=login)

    def upload(self, timeline=None):
        return self.registry.upload(self.session, "old", "viewer", timeline or {"entries": [{"sample": 1}]},
                                    device_id="device-A", actor_session="login-fixture")

    def test_selective_checkpoints_require_invitation_consent_and_same_login(self):
        self.stop()
        args = ("device-A", "init", "admin")
        login = "login-fixture"
        self.session = self.registry.start(*args, actor_session=login, selective=True)["session"]["session"]
        key = ("device-A", self.session)
        check = self.registry.checkpoint
        self.assertIsNone(check(*key, "old", "viewer", login))
        self.assertEqual(check(*key, "init", "admin", login)["seat"], "owner")
        result = self.registry.invite(*key, "init", "admin", login, ["old", "old"], ["later"])
        self.assertEqual(result["delivered"], 1)
        self.assertIsNone(check(*key, "old", "viewer", login))
        self.accept()
        self.assertIsNone(check(*key, "old", "viewer", "another"))
        self.assertIsNone(check(*key, "old", "admin", login))
        self.assertTrue(check(*key, "old", "viewer", login))
        self.registry.respond(self.session, "old", "viewer", False, device_id="device-A", actor_session=login)
        self.assertIsNone(check(*key, "old", "viewer", login))
        self.viewer("late", "later")
        self.assertEqual(self.attach("late", name="later")["role"], "invited")
        self.viewer("other", "other")
        self.assertNotEqual(self.attach("other", name="other")["role"], "invited")

    def test_terminal_invites_do_not_cross_logins_or_merge_seats(self):
        self.stop()
        registry = self.registry
        owner = ("init", "admin", "login-fixture")
        sid = registry.start("device-A", *owner[:2], actor_session=owner[2], selective=True)["session"]["session"]
        key = ("device-A", sid)
        terminals = []
        for login in ("phone", "desktop"):
            client = self.viewer(login, browser=login, login=login)
            terminals.append(registry.terminal_key(client))
            self.clients.pop(login)
        result = registry.invite(*key, *owner, [], [], terminals + terminals)
        self.assertEqual(result["reserved"], terminals)
        self.assertNotIn("pending_terminals", result["session"])
        self.assertEqual(registry.invite(*key, *owner, [], [], terminals)["reserved"], [])
        self.assertEqual(registry.attach_client("device-A", "old", "viewer")["role"], "none")
        for login in ("phone", "desktop"):
            self.viewer(login, browser=login, login=login)
            self.assertEqual(registry.attach_client("device-A", login, "viewer")["role"], "invited")
            self.assertIsNone(registry.checkpoint(*key, login, "viewer", login))
            self.assertTrue(registry.respond(sid, login, "viewer", True, device_id=key[0], actor_session=login)["ok"])
        phone = registry.checkpoint(*key, "phone", "viewer", "phone")
        desktop = registry.checkpoint(*key, "desktop", "viewer", "desktop")
        self.assertNotEqual(phone["seat"], desktop["seat"])
        registry.respond(sid, "phone", "viewer", False, device_id=key[0], actor_session="phone")
        self.assertIsNone(registry.checkpoint(*key, "phone", "viewer", "phone"))
        self.assertEqual(registry.checkpoint(*key, "desktop", "viewer", "desktop"), desktop)

    def test_presence_deduplicates_tabs_but_keeps_other_logins(self):
        from app.routers.mirror_record import _idle_terminals

        phone = self.viewer("p", login="mobile")
        tab = self.viewer("tab", login="mobile")
        laptop = self.viewer("l", login="desktop")
        events = {"p": phone, "tab": tab, "l": laptop, "own": self.owner}
        events = {k: SimpleNamespace(username=c.username, websocket=c.websocket, ready=True)
                  for k, c in events.items()}
        request = self.owner.websocket
        self.assertEqual(list(_idle_terminals(events, [], {"admin", "viewer"}, request)), ["p", "l"])
        self.assertEqual(list(_idle_terminals(events, [phone], {"viewer"}, request)), ["l"])
        self.assertEqual(_idle_terminals(events, [], set(), request), {})

    def test_reconnect_keeps_original_seat_and_relays_once(self):
        token = self.accept()
        self.leave()
        new = self.viewer("new")
        self.assertEqual(self.attach("new", token)["role"], "participant")
        self.assertFalse(self.notice(new, "record_invite"))
        state = self.registry.status("device-A")["session"]
        self.assertEqual(len(state["participants"]), 1)
        self.assertEqual(state["participants"][0]["client_id"], "new")
        self.assertEqual(state["participants"][0]["participant_id"], "old")
        self.assertFalse(state["participants"][0]["away"])
        self.assertNotIn(token, str(state))
        self.assertEqual(self.stop()["upload_requests"], 1)
        result = self.registry.upload(self.session, "new", "viewer", {"entries": [{"sample": 1}]}, device_id="device-A", actor_session="login-fixture")
        self.assertFalse(result["delivered"])
        self.assertTrue(result["pending"])
        self.assertFalse(self.notice(self.owner, "record_bundle"))
        received = self.receive()["bundle"]
        self.assertEqual(received["from"]["client_id"], "new")
        self.assertEqual(received["upload_id"], result["upload_id"])
        self.assertTrue(self.receive(ack=result["upload_id"])["session"]["participants"][0]["uploaded"])
        self.assertEqual(self.registry.upload(self.session, "new", "viewer", {"entries": []}, device_id="device-A", actor_session="login-fixture")["error"],
                         "record_already_uploaded")

    def test_stopped_record_waits_for_receipt_after_initiator_disconnect(self):
        token = self.accept()
        stopped = self.stop()["session"]
        self.clients.pop("init")
        original = {"entries": [{"sample": 1, "unrecognized": {"kept": True}}], "tag": "fixture"}
        saved = self.upload(original)
        self.assertTrue(saved["ok"])
        self.assertFalse(saved["delivered"])
        seat = self.registry.status("device-A")["session"]["participants"][0]
        self.assertEqual(seat["state"], "accepted", "enqueue/offline is not browser receipt")
        self.assertFalse(seat["uploaded"])
        self.assertEqual(self.upload({"tag": "fixture", "entries": original["entries"]}), saved)
        self.assertEqual(self.registry._sessions[self.session].participants["old"].resume_token, token)
        self.viewer("return-admin", "admin")
        self.assertEqual(self.attach_owner("return-admin")["role"], "initiator")
        self.assertEqual(self.receive("return-admin", saved["upload_id"])["error"], "record_invalid_ack")
        self.assertNotIn(self.owner_token, str(stopped))
        offer = self.receive("return-admin")
        self.assertEqual(offer["bundle"]["timeline"], original)
        self.assertEqual(offer["bundle"], self.receive("return-admin")["bundle"])
        self.assertFalse(offer["session"]["participants"][0]["uploaded"])

        # An offered response can get lost during the reconnect. The new socket
        # cannot blindly ACK it, but can fetch and confirm the same snapshot.
        self.clients.pop("return-admin")
        self.viewer("retry-admin", "admin")
        self.assertEqual(self.attach_owner("retry-admin")["role"], "initiator")
        self.assertEqual(self.receive("retry-admin", saved["upload_id"])["error"], "record_invalid_ack")
        self.assertEqual(self.receive("retry-admin")["bundle"], offer["bundle"])
        ack = self.receive("retry-admin", saved["upload_id"])
        self.assertIsNone(ack["bundle"])
        self.assertTrue(ack["session"]["participants"][0]["uploaded"])
        self.assertFalse(ack["in_progress"])
        self.assertTrue(self.receive("retry-admin", saved["upload_id"])["ok"])
        self.assertEqual(self.upload(original), dict(saved, delivered=True, pending=False))
        self.assertEqual(self.registry._pending_bytes, 0)
        self.assertEqual(self.registry._sessions[self.session].participants["old"].resume_token, "")
        # The lost ACK response is also idempotent after the owner migrates.
        self.clients.pop("retry-admin")
        self.viewer("last-admin", "admin")
        self.assertEqual(self.attach_owner("last-admin")["role"], "initiator")
        self.assertIsNone(self.receive("last-admin", saved["upload_id"])["bundle"])
        # If the sender was offline during ACK, it can learn only receipt status.
        self.clients.pop("old")
        self.viewer("reconnected")
        result = self.attach("reconnected", token)
        self.assertEqual(result["role"], "upload_confirmed")
        self.assertNotIn("bundle", result)
        self.assertFalse(self.notice(self.clients["reconnected"], "record_upload_request"))

    def test_receipt_scope_is_limited_to_the_initiating_tab_and_login(self):
        self.accept()
        self.stop()
        saved = self.upload()
        self.viewer("new-admin", "admin")
        self.assertEqual(self.attach_owner("new-admin")["role"], "resume_pending")
        self.clients.pop("init")
        self.viewer("different-browser", "admin", browser="other")
        self.viewer("different-login", "admin", login="other-login")
        self.viewer("grid", "admin", grid=True)
        for client_id, login, token in [
            ("different-browser", "login-fixture", self.owner_token),
            ("different-login", "other-login", self.owner_token),
            ("new-admin", "login-fixture", "x" * 43),
            ("grid", "login-fixture", self.owner_token),
        ]:
            self.assertEqual(self.attach_owner(client_id, login=login, token=token)["role"], "none")
            self.assertEqual(self.receive(client_id, login=login, token=token)["error"], "record_not_initiator")
        self.assertEqual(self.attach_owner("new-admin")["role"], "initiator")
        self.assertEqual(self.receive("new-admin", device="device-B")["error"], "record_not_initiator")
        offer = self.receive("new-admin")["bundle"]
        self.assertEqual(offer["upload_id"], saved["upload_id"])
        self.assertEqual(self.upload({"entries": [{"changed": 1}]})["error"], "record_already_uploaded")

    def test_delivery_grace_is_bounded_and_late_receipts_do_not_create_new_uploads(self):
        self.accept()
        before = self.upload()
        self.assertEqual(before["error"], "record_window_closed")
        stopped = self.stop()["session"]
        first = self.upload()
        with patch("app.mirror_record.time.time", return_value=stopped["upload_deadline"] + 1):
            again = self.stop()["session"]
            self.assertEqual(again["upload_deadline"], stopped["upload_deadline"])
            self.assertEqual(again["expires_at"], stopped["expires_at"])
            self.assertEqual(self.upload(), first)
            self.assertEqual(self.receive()["bundle"]["upload_id"], first["upload_id"])
        with patch("app.mirror_record.time.time", return_value=stopped["expires_at"] + RECORD_DELIVERY_GRACE_SECONDS):
            self.registry.purge()
            self.assertEqual(self.registry._pending_bytes, 0)
            self.assertIsNone(self.registry.status("device-A")["session"])
            self.assertEqual(self.receive(ack=first["upload_id"])["error"], "record_session_missing")

    def test_full_queue_does_not_block_receipt_and_rejected_capacity_does_not_consume_seat(self):
        self.accept()
        self.stop()
        while not self.owner.queue.full():
            self.owner.push_notice({"type": "fixture"})
        with patch("app.mirror_record.RECORD_PENDING_MAX_BYTES", 0):
            self.assertEqual(self.upload()["error"], "record_delivery_busy")
            self.assertEqual(self.registry._pending_bytes, 0)
        accepted = self.upload()
        self.assertTrue(accepted["pending"])
        offer = self.receive()["bundle"]
        self.assertEqual(offer["upload_id"], accepted["upload_id"])
        self.assertTrue(self.owner.queue.full())
        self.assertTrue(self.receive(ack=accepted["upload_id"])["ok"])
        self.assertEqual(self.registry._pending_bytes, 0)

    def test_reconnect_after_stop_with_a_new_record_still_gets_own_upload(self):
        token = self.accept()
        self.leave()
        self.assertEqual(self.stop()["upload_requests"], 0)
        later = self.registry.start("device-A", self.owner.id, self.owner.username,
                                    actor_session="login-fixture")["session"]["session"]
        new = self.viewer("new")
        self.assertEqual(self.attach("new", token)["role"], "upload")
        self.assertEqual(self.notice(new, "record_upload_request")[0]["session"], self.session)
        self.assertEqual(self.registry.status("device-A")["session"]["session"], later)

    def test_claim_does_not_move_live_or_unrelated_connections(self):
        token = self.accept()
        self.viewer("new")
        self.assertEqual(self.attach("new", token)["role"], "resume_pending")
        self.leave()
        self.viewer("other-browser", browser="other")
        self.viewer("other-user", name="other")
        self.viewer("other-login", login="different-login")
        self.viewer("grid", grid=True)
        self.assertEqual(self.attach("grid", token)["role"], "none")
        self.assertEqual(self.attach("other-user", token, name="other")["role"], "invited")
        self.assertEqual(self.attach("other-browser", token)["role"], "invited")
        self.assertEqual(self.attach("other-login", token, login="different-login")["role"], "invited")
        self.assertEqual(self.registry.respond(self.session, "new", "viewer", True, device_id="device-A",
                                               actor_session="different-login")["error"], "record_not_invited")
        self.assertEqual(self.attach("new")["role"], "invited")
        self.assertEqual(self.attach("new", token, session="unrelated")["role"], "invited")
        self.assertEqual(self.attach("new", token, device="device-B")["error"], "record_client_required")
        self.assertEqual(self.attach("new", token)["role"], "participant")  # replace unused invitation

    def test_directed_waiter_stop_and_release_preserve_seat_until_authorized_reattach(self):
        token = self.accept()
        waiter = self.viewer("new")
        outsider = self.viewer("other-tab", browser="other-browser")
        pending = self.attach("new", token)
        self.assertEqual(pending["role"], "resume_pending")
        self.assertFalse(pending["stopped"])
        self.assertGreater(pending["expires_in_ms"], 8_000)
        self.assertEqual(self.attach("other-tab", token)["role"], "invited")
        self.registry.note_client_left("device-A", "old")  # still live, not a release
        self.assertFalse(self.notice(waiter, "record_resume_ready"))
        stopped = self.stop()["session"]
        self.registry.notify_resume_waiters_stopped("device-A", self.session)
        stop_notice, = self.notice(waiter, "record_resume_stopped")
        self.assertEqual((stop_notice["session"], stop_notice["client_id"]), (self.session, "new"))
        self.assertNotIn(token, str(stop_notice))
        self.assertFalse(self.notice(outsider, "record_resume_stopped"))
        exact_deadline = self.registry._sessions[self.session].upload_deadline
        self.assertEqual(int(exact_deadline), stopped["upload_deadline"])
        with patch("app.mirror_record.time.time", return_value=exact_deadline - 3):
            pending = self.attach("new", token)
            self.assertEqual(pending["role"], "resume_pending")
            self.assertTrue(pending["stopped"])
            self.assertEqual(pending["expires_in_ms"], 3_000)
            self.leave()
            notice, = self.notice(waiter, "record_resume_ready")
            self.assertEqual((notice["session"], notice["role"]), (self.session, "participant"))
            self.assertFalse(self.notice(outsider, "record_resume_ready"))
            self.assertNotIn(token, str(notice))
            participant = self.registry._sessions[self.session].participants["old"]
            self.assertEqual(participant.client_id, "old", "release hint is not reassignment")
            result = self.attach("new", token)
            self.assertEqual(result["role"], "upload")
            self.assertEqual(result["upload_request"]["client_id"], "new")
            self.assertEqual(self.registry._sessions[self.session].participants["new"].participant_id, "old")

    def test_delayed_older_waiter_does_not_replace_the_newest_exact_connection(self):
        token = self.accept()
        older = self.viewer("older")
        newer = self.viewer("newest")
        self.original.watch_since, older.watch_since, newer.watch_since = 1.0, 2.0, 3.0
        self.assertEqual(self.attach(newer.id, token)["role"], "resume_pending")
        self.stop()
        self.assertEqual(self.attach(older.id, token)["role"], "resume_pending")
        self.leave()
        self.assertFalse(self.notice(older, "record_resume_ready"))
        notice, = self.notice(newer, "record_resume_ready")
        self.assertEqual(notice["client_id"], newer.id)
        self.assertEqual(self.attach(older.id, token)["role"], "resume_pending", "a late call can't grab the waking seat")
        self.registry.note_client_left("device-A", "old")
        self.assertFalse(self.notice(newer, "record_resume_ready"))
        self.assertEqual(self.attach(newer.id, token)["role"], "upload")
        self.assertEqual(self.registry._sessions[self.session].participants[newer.id].participant_id, "old")

    def test_expired_unstaged_waiter_cannot_restore_but_a_staged_receipt_can(self):
        for staged in (False, True):
            with self.subTest(staged=staged):
                self.setUp()
                token = self.accept()
                waiter = self.viewer("next")
                self.assertEqual(self.attach("next", token)["role"], "resume_pending")
                stopped = self.stop()["session"]
                if staged:
                    self.assertTrue(self.upload()["pending"])
                with patch("app.mirror_record.time.time", return_value=stopped["upload_deadline"] + 1):
                    pending = self.attach("next", token)
                    self.assertEqual(pending["role"], "resume_pending" if staged else "none")
                    if staged:
                        self.assertGreater(pending["expires_in_ms"], 50_000)
                    self.leave()
                    self.assertEqual(bool(self.notice(waiter, "record_resume_ready")), staged)
                    response = self.attach("next", token)
                    self.assertEqual(response["role"], "upload_pending" if staged else "none")
                    self.assertNotIn("upload_request", response)

    def test_more_than_thirteen_unanswered_reconnects_do_not_use_the_real_seats(self):
        self.clients.pop("old")
        self.registry.note_client_left("device-A", "old")
        for i in range(15):
            client = self.viewer(f"connection-{i}", browser="same-tab")
            result = self.registry.attach_client("device-A", client.id, client.username)
            self.assertEqual(result["role"], "invited", f"real connection {i} must still get an invite")
            self.assertEqual(len(self.notice(client, "record_invite")), 1)
            self.clients.pop(client.id)
            self.registry.note_client_left("device-A", client.id)
        newcomer = self.viewer("last", browser="same-tab")
        self.assertEqual(self.registry.attach_client("device-A", newcomer.id, newcomer.username)["role"], "invited")
        self.assertTrue(self.registry.respond(self.session, newcomer.id, newcomer.username, True, device_id="device-A",
                                              actor_session="login-fixture")["ok"])
        self.assertEqual(self.stop()["upload_requests"], 1)
        saved = self.registry.upload(self.session, newcomer.id, newcomer.username, {"entries": [{"sample": 1}]},
                                     device_id="device-A", actor_session="login-fixture")
        self.assertTrue(saved["pending"])
        self.assertEqual(self.receive()["bundle"]["upload_id"], saved["upload_id"])
        self.assertTrue(self.receive(ack=saved["upload_id"])["ok"])

    def test_capacity_preserves_active_invites_and_accepted_away_seat(self):
        with patch("app.mirror_record.RECORD_MAX_PARTICIPANTS", 2):
            token = self.accept()
            self.leave()
            active = self.viewer("online", browser="same-id")
            candidate = self.viewer("candidate", browser="same-id")
            self.assertEqual(self.registry.attach_client("device-A", active.id, active.username)["role"], "invited")
            self.assertEqual(self.registry.attach_client("device-A", candidate.id, candidate.username)["role"], "rejected")
            self.assertEqual(set(self.registry._sessions[self.session].participants), {active.id, "old"})
            self.clients.pop(active.id)
            self.registry.note_client_left("device-A", active.id)
            self.assertEqual(self.registry.attach_client("device-A", candidate.id, candidate.username)["role"], "invited")
            accepted = self.registry.respond(self.session, active.id, active.username, True,
                                             device_id="device-A", actor_session="login-fixture")
            self.assertFalse(accepted["ok"])
            recovered = self.viewer("true-resume")
            self.assertEqual(self.attach(recovered.id, token)["role"], "participant")
            self.assertEqual(self.registry._sessions[self.session].participants[recovered.id].participant_id, "old")

    def test_online_declines_release_capacity_without_another_invite_to_the_same_connection(self):
        with patch("app.mirror_record.RECORD_MAX_PARTICIPANTS", 1):
            self.registry.respond(self.session, "old", "viewer", False, device_id="device-A", actor_session="login-fixture")
            last = None
            for i in range(5):
                last = self.viewer(f"decliner-{i}")
                self.assertEqual(self.registry.attach_client("device-A", last.id, last.username)["role"], "invited")
                self.assertTrue(self.registry.respond(self.session, last.id, last.username, False, device_id="device-A",
                                                      actor_session="login-fixture")["ok"])
            self.notice(self.original, "record_invite")
            self.assertNotEqual(self.registry.attach_client("device-A", "old", "viewer")["role"], "invited")
            self.assertFalse(self.notice(self.original, "record_invite"))
            pending = self.viewer("new")
            self.assertEqual(self.registry.attach_client("device-A", pending.id, pending.username)["role"], "invited")
            # A declined viewer intentionally changing their mind cannot bypass the now-full limit.
            self.assertFalse(self.registry.respond(self.session, last.id, last.username, True, device_id="device-A",
                                                   actor_session="login-fixture")["ok"])
            states = [p.state for p in self.registry._sessions[self.session].participants.values()]
            self.assertEqual(states.count("declined"), 1)
            self.assertEqual(states.count("invited"), 1)

    def test_pruning_declined_history_does_not_allow_an_old_consent_to_replace_the_refusal(self):
        with patch("app.mirror_record.RECORD_MAX_PARTICIPANTS", 2):
            old_claim = self.accept()
            for ident in ("first-refusal", "later-one", "later-two"):
                peer = self.viewer(ident)
                self.assertEqual(self.registry.attach_client("device-A", peer.id, peer.username)["role"], "invited")
                self.assertTrue(self.registry.respond(self.session, peer.id, peer.username, False,
                                                      device_id="device-A", actor_session="login-fixture")["ok"])
            self.assertNotIn("first-refusal", self.registry._sessions[self.session].participants)
            self.leave()
            refused = self.attach("first-refusal", old_claim)
            self.assertEqual(refused["role"], "none")
            self.viewer("restored")
            self.assertEqual(self.attach("restored", old_claim)["role"], "participant")
            self.assertEqual(self.registry._sessions[self.session].participants["restored"].participant_id, "old")

    def test_roster_messages_follow_actual_leaving_and_resuming_mutation_order(self):
        queued = []
        self.device.loop = SimpleNamespace(is_closed=lambda: False,
                                           call_soon_threadsafe=lambda fn, *args: queued.append((fn, args)))

        def receive_owner():
            for fn, args in queued:
                fn(*args)
            queued.clear()
            return self.notice(self.owner, "record_participant")

        claim = self.accept()
        receive_owner()
        self.leave()
        ended = self.viewer("leaving-invite")
        self.assertEqual(self.registry.attach_client("device-A", ended.id, ended.username)["role"], "invited")
        self.clients.pop(ended.id)
        self.registry.note_client_left("device-A", ended.id)
        self.assertTrue(self.owner.queue.empty(), "all roster writes use the same owner-loop ordering")
        notices = receive_owner()
        self.assertTrue(notices[0]["participant"]["away"])
        self.assertEqual(notices[1]["participant"]["state"], "invited")
        self.assertEqual(notices[2]["removed_client_ids"], ["leaving-invite"])

        returned = self.viewer("new-id")
        self.assertEqual(self.registry.attach_client("device-A", returned.id, returned.username)["role"], "invited")
        self.assertEqual(self.attach(returned.id, claim)["role"], "participant")
        self.assertTrue(self.owner.queue.empty())
        invited, accepted = receive_owner()
        self.assertEqual(invited["participant"]["state"], "invited")
        self.assertEqual(accepted["participant"]["state"], "accepted")
        self.assertEqual(accepted["removed_client_ids"], ["old", "new-id"])

    def test_stream_pause_snapshot_follows_pending_roster_deltas(self):
        queued = []
        self.device.loop = SimpleNamespace(is_closed=lambda: False,
                                           call_soon_threadsafe=lambda fn, *args: queued.append((fn, args)))
        self.accept()
        self.registry.cancel_for_device("device-A")
        self.assertTrue(self.owner.queue.empty())
        for fn, args in queued:
            fn(*args)
        accepted = self.owner.queue.get_nowait().payload
        paused = self.owner.queue.get_nowait().payload
        self.assertFalse(accepted["participant"]["away"])
        self.assertEqual(paused["type"], "record_session")
        self.assertTrue(paused["session"]["participants"][0]["away"])
        self.assertEqual(paused["session"]["participants"][0]["state"], "accepted")

    def test_stop_omits_abandoned_unanswered_rows_without_pruning_accepted_away(self):
        self.accept()
        other = self.viewer("abandoned")
        self.assertEqual(self.registry.attach_client("device-A", other.id, other.username)["role"], "invited")
        self.clients.pop(other.id)  # e.g. application teardown skipped the record detach notification
        self.leave()
        roster = self.stop()["session"]["participants"]
        self.assertEqual([(p["client_id"], p["state"]) for p in roster], [("old", "accepted")])

    def test_reclaim_notifies_initiator_of_exact_removed_identity(self):
        with patch("app.mirror_record.RECORD_MAX_PARTICIPANTS", 1):
            self.clients.pop("old")  # no detach notice: admission pressure still repairs the orphan
            self.notice(self.owner, "record_participant")
            newcomer = self.viewer("new")
            self.assertEqual(self.registry.attach_client("device-A", newcomer.id, newcomer.username)["role"], "invited")
            delta, = self.notice(self.owner, "record_participant")
            self.assertEqual(delta["removed_client_ids"], ["old"])
            self.assertEqual(delta["participant"]["client_id"], "new")
            self.registry.note_client_left("device-A", "old")  # delayed cleanup cannot remove the replacement
            self.assertFalse(self.notice(self.owner, "record_participant"))
            roster = self.registry.status("device-A")["session"]["participants"]
            self.assertEqual([item["client_id"] for item in roster], ["new"])

    def test_withdraw_and_timeout_do_not_restore_consent(self):
        token = self.accept()
        self.registry.respond(self.session, "old", "viewer", False, device_id="device-A", actor_session="login-fixture")
        self.leave()
        self.viewer("new")
        self.assertEqual(self.attach("new", token)["role"], "invited")
        renewed = self.registry.respond(self.session, "new", "viewer", True, device_id="device-A", actor_session="login-fixture")["resume_token"]
        self.assertNotEqual(renewed, token)
        self.clients.pop("new")
        self.stop()
        stopped = self.registry.status("device-A")["session"]
        self.viewer("late")
        with patch("app.mirror_record.time.time", return_value=stopped["upload_deadline"] + RECORD_UPLOAD_GRACE_SECONDS):
            self.assertEqual(self.attach("late", renewed)["role"], "none")
