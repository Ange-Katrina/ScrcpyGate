"""Stop the ALAS configs of an account whose expiry has just been enforced.

后台设置 ``stop_alas_on_expiry`` 打开时，对已经到期或停用账户的配置检查是否仍在
运行；如果另有可运行该配置的有效账户则保留。默认关闭。

与 :mod:`app.services.alas_exit_guard` 的关系：那个负责「最后一个页面关闭后重启
掉线的配置」，本模块只负责「账户到期后停止配置」，两者互补。
"""

from __future__ import annotations

import logging
import threading
import time
from bisect import bisect_right
from collections import OrderedDict, deque
from collections.abc import Callable, Iterable

from .. import alas, storage
from ..logging_config import log_event

log = logging.getLogger("webscrcpy.alas")

# 与 alas_exit_guard.RESTARTABLE_STATUSES 互补：只有明确「不在跑」的状态才跳过，
# 其余（running/未知状态）都按「在跑」处理，避免因为不认识的状态而漏停。
NON_RUNNING_ALAS_STATUSES = frozenset({"stopped", "idle", "error", "disabled", "disconnected", "unknown", ""})


def _may_stop(
    username: str, config_name: str, runtime_name: str, expected_access: tuple[bool, int | None] | None,
) -> bool:
    try:
        options = {"expected_access": expected_access} if expected_access is not None else {}
        return storage.alas_expiry_stop_allowed(username, config_name, runtime_name, **options)
    except Exception:
        log_event(
            log, "ALAS_EXPIRY_GUARD_PERMISSION_CHECK_FAILED", level=logging.WARNING,
            user=username, config=config_name,
        )
        return False


def stop_expired_user_alas(
    username: str,
    *,
    should_continue: Callable[[], bool] = lambda: True,
    on_stopped: Callable[[str], None] | None = None,
    deadline: float | None = None,
    after_config: str = "",
    on_examined: Callable[[str], None] | None = None,
    expected_access: tuple[bool, int | None] | None = None,
) -> list[str]:
    """Stop running ALAS configs only when no authorized co-runner remains.

    Returns the config names that were actually stopped (empty when the feature
    is disabled, the account is gone, or nothing was running).
    """
    name = str(username or "").strip()
    if not name or not should_continue():
        return []
    try:
        if not storage.get_ui_settings().get("stop_alas_on_expiry"):
            return []
    except Exception:
        log_event(log, "ALAS_EXPIRY_GUARD_SETTINGS_FAILED", level=logging.WARNING, user=name)
        return []
    try:
        bindings = storage.list_user_alas_bindings(name) or []
    except Exception:
        log_event(log, "ALAS_EXPIRY_GUARD_BINDINGS_FAILED", level=logging.WARNING, user=name)
        return []

    if after_config:
        # The next periodic job rereads current bindings and continues past
        # any earlier slow configs instead of revisiting the same prefix.
        for index, binding in enumerate(bindings):
            if str(binding.get("config_name") or "").strip() == after_config:
                bindings = bindings[index + 1:] + bindings[:index + 1]
                break
    options = {"deadline": deadline, "before_open": should_continue} if deadline is not None else {}
    stopped: list[str] = []
    seen: set[str] = set()
    for binding in bindings:
        if not should_continue():
            break
        config_name = str(binding.get("config_name") or "").strip()
        if not config_name or config_name in seen:
            continue
        seen.add(config_name)
        if on_examined is not None:
            on_examined(config_name)
        try:
            runtime_name = alas.sanitize_config_name(config_name)
        except ValueError:
            continue
        if not _may_stop(name, config_name, runtime_name, expected_access) or not should_continue():
            continue
        try:
            state = alas.status_for_config(config_name, False, **options)
            status = str(state.get("status") or "").strip().lower()
            if state.get("ok") is not True or state.get("config") != runtime_name:
                continue
        except Exception:
            log_event(log, "ALAS_EXPIRY_GUARD_STATUS_FAILED", level=logging.WARNING, user=name, config=config_name)
            continue
        if status in NON_RUNNING_ALAS_STATUSES:
            continue
        # The Runtime status request can take seconds. Re-read the policy and
        # current bindings so a renewal or a late co-runner can cancel the stop.
        def stop_allowed() -> bool:
            return should_continue() and _may_stop(name, config_name, runtime_name, expected_access) and should_continue()

        if not stop_allowed():
            continue
        try:
            # Check again after Runtime DNS resolution, immediately before
            # opening the POST. The automated lane needs no post-stop GET.
            kwargs = dict(deadline=deadline, before_open=stop_allowed, refresh_status=False) if options else {}
            result = alas.control_for_config("stop", config_name, **kwargs)
            ok = bool(result.get("ok"))
        except Exception:
            log_event(log, "ALAS_EXPIRY_GUARD_STOP_FAILED", level=logging.WARNING, user=name, config=config_name)
            continue
        log_event(
            log,
            "ALAS_EXPIRY_GUARD_STOP",
            level=logging.INFO if ok else logging.WARNING,
            user=name,
            config=config_name,
            status=status,
            ok=ok,
        )
        if ok:
            stopped.append(config_name)
            if on_stopped is not None:
                on_stopped(config_name)
    return stopped


class AlasExpiryWorker:
    """One app-owned optional Runtime lane; never put network calls in the auth pool.

    Pending capacity includes the running account. The periodic sweep revisits
    rejected/failed work and rotates past admitted names rather than starving
    the end of a stable list of expired accounts.
    """

    def __init__(self, *, max_pending: int = 32, job_timeout: float = 30.0, retry_seconds: float = 10.0):
        if max_pending <= 0 or job_timeout <= 0 or retry_seconds < 0:
            raise ValueError("invalid ALAS expiry worker limits")
        self._max_pending = max_pending
        self._job_timeout = job_timeout
        self._retry_seconds = retry_seconds
        self._condition = threading.Condition()
        self._stopped = threading.Event()
        self._queue: deque[str] = deque()
        self._pending: set[str] = set()
        self._recent: OrderedDict[str, tuple[float, str]] = OrderedDict()
        self._sweep_after = ""
        self._thread: threading.Thread | None = None

    def _enqueue_locked(self, name: str, now: float) -> bool:
        if name in self._pending or now < self._recent.get(name, (0.0, ""))[0]:
            return False
        self._queue.append(name)
        self._pending.add(name)
        return True

    def _wake_locked(self) -> bool:
        if self._thread is None or not self._thread.is_alive():
            # An underlying synchronous Runtime call may already have started
            # at shutdown. Its socket timeout is independent of our bounded join.
            thread = threading.Thread(target=self._run, name="scrcpygate-alas-expiry", daemon=True)
            try:
                thread.start()
            except RuntimeError:
                self._pending.difference_update(self._queue)
                self._queue.clear()
                log.warning("ALAS_EXPIRY_WORKER_UNAVAILABLE")
                return False
            self._thread = thread
        self._condition.notify()
        return True

    def submit(self, username: str) -> bool:
        name = str(username or "").strip()
        with self._condition:
            if (not name or self._stopped.is_set() or len(self._pending) >= self._max_pending
                    or not self._enqueue_locked(name, time.monotonic())):
                return False
            return self._wake_locked()

    def submit_many(self, usernames: Iterable[str]) -> int:
        names = sorted({str(name or "").strip() for name in usernames} - {""})
        accepted = 0
        with self._condition:
            if self._stopped.is_set():
                return 0
            now = time.monotonic()
            start = bisect_right(names, self._sweep_after)
            for index in range(len(names)):
                if len(self._pending) >= self._max_pending:
                    break
                name = names[(start + index) % len(names)]
                if self._enqueue_locked(name, now):
                    self._sweep_after = name
                    accepted += 1
            if accepted and not self._wake_locked():
                return 0
        return accepted

    def begin_shutdown(self) -> None:
        with self._condition:
            self._stopped.set()
            self._pending.difference_update(self._queue)
            self._queue.clear()
            self._condition.notify_all()

    def stop(self, timeout: float = 0.5) -> bool:
        self.begin_shutdown()
        thread = self._thread
        if thread is None:
            return True
        thread.join(max(0.0, timeout))
        return not thread.is_alive()

    def _run(self) -> None:
        while True:
            with self._condition:
                self._condition.wait_for(lambda: self._queue or self._stopped.is_set())
                if self._stopped.is_set():
                    return
                name = self._queue.popleft()
                _, cursor = self._recent.get(name, (0.0, ""))
            deadline = time.monotonic() + self._job_timeout
            try:
                cursor = self._process(name, deadline, cursor)
            except Exception as exc:
                log_event(log, "ALAS_EXPIRY_WORK_FAILED", level=logging.WARNING, error_type=type(exc).__name__)
            finally:
                with self._condition:
                    self._pending.discard(name)
                    self._recent[name] = (time.monotonic() + self._retry_seconds, cursor)
                    self._recent.move_to_end(name)
                    while len(self._recent) > self._max_pending * 4:
                        # Empty/completed accounts do not displace a bounded
                        # continuation for a job interrupted by its deadline.
                        completed = next((item for item, (_, resume) in self._recent.items() if not resume), None)
                        if completed is None:
                            self._recent.popitem(last=False)
                        else:
                            del self._recent[completed]
                    self._condition.notify_all()

    def _process(self, username: str, deadline: float, cursor: str) -> str:
        if self._stopped.is_set():
            return cursor
        user = storage.get_user(username)
        if not user or storage.user_is_active(user):
            return ""
        expires_at = user["expires_at"]

        def audit_stop(config_name: str) -> None:
            try:
                storage.record_audit_event(
                    "system",
                    "account_expired_alas_stop",
                    actor_role="system",
                    outcome="success",
                    target_type="alas_config",
                    target_id=f"{username}:{config_name}",
                    metadata={"expires_at": expires_at, "config_name": config_name},
                    dedupe_key=f"account_expired_alas:{username}:{config_name}:{expires_at}",
                )
            except Exception as exc:
                log_event(log, "ALAS_EXPIRY_AUDIT_FAILED", level=logging.WARNING, error_type=type(exc).__name__)

        def examined(config_name: str) -> None:
            nonlocal cursor
            cursor = config_name

        stop_expired_user_alas(
            username,
            deadline=deadline,
            should_continue=lambda: not self._stopped.is_set() and time.monotonic() < deadline,
            on_stopped=audit_stop,
            after_config=cursor,
            on_examined=examined,
            expected_access=(bool(user["enabled"]), expires_at),
        )
        return cursor if time.monotonic() >= deadline else ""


__all__ = ["AlasExpiryWorker", "NON_RUNNING_ALAS_STATUSES", "stop_expired_user_alas"]
