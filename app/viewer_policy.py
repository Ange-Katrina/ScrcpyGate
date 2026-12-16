"""Viewer deadlines use the server's monotonic clock. Client ages can only shorten them."""
from dataclasses import dataclass, field
import time

# Default, minimum, maximum. Zero disables the corresponding optional timer.
LIMITS = {
    "viewer_idle_minutes": (30, 0, 1440),
    "control_idle_minutes": (5, 0, 1440),
    "viewer_warning_seconds": (60, 0, 300),
    "disconnect_seconds": (15, 1, 86400),
    "unwatched_seconds": (30, 0, 86400),
}
DEFAULTS = {key: str(bounds[0]) for key, bounds in LIMITS.items()}
DEFAULTS["viewer_grid_idle_enabled"] = "true"


def values(source):
    result = {}
    for key, (default, low, high) in LIMITS.items():
        try:
            value = int(str(source.get(key, default)))
        except ValueError:
            value = default
        result[key] = value if low <= value <= high else default
    result["viewer_grid_idle_enabled"] = str(source.get("viewer_grid_idle_enabled", True)).lower() in ("true", "1", "yes", "on")
    return result


@dataclass
class ViewerActivity:
    last_input: float = field(default_factory=time.monotonic)
    hidden: float | None = None
    blur: float | None = None

    def update(self, msg, now):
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
            self.blur = None
        elif self.blur is None:
            self.blur = since("blurMs")

    def expired(self, policy, grid, now):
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
