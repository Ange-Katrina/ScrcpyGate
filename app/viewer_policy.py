"""Viewer deadlines use the server's monotonic clock. Client ages can only shorten them."""
from dataclasses import dataclass, field
import time

# Default, minimum, maximum. Zero disables the corresponding optional timer.
LIMITS = {
    "viewer_focus_grace_seconds": (30, 0, 3600),
    "viewer_focus_timeout_seconds": (300, 1, 86400),
    "viewer_focus_reset_seconds": (10, 1, 300),
    "viewer_idle_minutes": (30, 0, 1440),
    "control_idle_minutes": (5, 0, 1440),
    "viewer_warning_seconds": (60, 0, 300),
    "disconnect_seconds": (15, 1, 86400),
    "unwatched_seconds": (30, 0, 86400),
}
DEFAULTS = {key: str(bounds[0]) for key, bounds in LIMITS.items()}
DEFAULTS["viewer_grid_idle_enabled"] = "true"
DEFAULTS["viewer_control_renew_enabled"] = "true"
DEFAULTS["viewer_focus_enabled"] = "true"


def values(source):
    result = {}
    for key, (default, low, high) in LIMITS.items():
        try:
            value = int(str(source.get(key, default)))
        except ValueError:
            value = default
        result[key] = value if low <= value <= high else default
    for key in ("viewer_grid_idle_enabled", "viewer_control_renew_enabled", "viewer_focus_enabled"):
        result[key] = str(source.get(key, True)).lower() in ("true", "1", "yes", "on")
    return result


@dataclass
class ViewerActivity:
    last_input: float = field(default_factory=time.monotonic)
    hidden: float | None = None
    blur: float | None = None

    paused_away: float = 0
    returned_at: float | None = None

    def update(self, msg, now, policy=None):
        def since(key):
            age = msg.get(key)
            return now - min(age, 86400000) / 1000 if type(age) is int and age > 0 else now

        if msg.get("active") is True:
            self.last_input = now
        self.last_input = min(self.last_input, since("idleMs"))
        hidden = msg.get("hidden") is True
        blurred = hidden or msg.get("blur") is True
        if not hidden:
            self.hidden = None
        elif self.hidden is None:
            self.hidden = since("hiddenMs")
        if not blurred:
            if self.blur is not None:
                self.paused_away += max(0, now - self.blur)
                self.returned_at = now
            self.blur = None
        elif self.blur is None:
            self.blur = since("blurMs")
            # Use the start of this absence, not receipt of a delayed report.
            if self.returned_at is not None and self.blur - self.returned_at >= (policy or {}).get("viewer_focus_reset_seconds", 10):
                self.paused_away = 0
            self.returned_at = None
        if blurred and policy and policy.get("viewer_focus_enabled"):
            # A reconnect may carry earlier periods of absence. Client ages
            # may shorten but never extend the server's remaining time.
            self.paused_away = max(self.paused_away, self.blur - since("awayMs"))

    def focus_deadline(self, policy):
        if self.blur is None or not policy.get("viewer_focus_enabled"):
            return None
        return self.blur - self.paused_away + policy["viewer_focus_grace_seconds"] + policy["viewer_focus_timeout_seconds"]

    def expired(self, policy, grid, now):
        if policy.get("viewer_focus_enabled"):
            deadline = self.focus_deadline(policy)
            if deadline is not None and now >= deadline:
                return "hidden" if self.hidden is not None else "blur"
            return None
        deadlines = []
        for mode in ("hidden", "blur"):
            start = getattr(self, mode)
            if start is not None and policy[f"viewer_{mode}_stop_enabled"]:
                deadlines.append((start + 60 * policy[f"viewer_{mode}_stop_minutes"], mode))
        idle = policy["viewer_idle_minutes"]
        if idle and (not grid or policy["viewer_grid_idle_enabled"]):
            deadlines.append((self.last_input + 60 * idle, "idle"))
        if deadlines:
            deadline, mode = min(deadlines)
            if now >= deadline:
                return mode
        return None
