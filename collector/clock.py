"""Resolve a Scheduler dispatch using its creation time, even if a runner starts late."""
from datetime import datetime
import os
from zoneinfo import ZoneInfo

SOFIA = ZoneInfo("Europe/Sofia")
TIMES = {"09:30": "collect", "10:00": "publish", "18:00": "collect", "18:30": "publish"}


def window(created):
    local = created.astimezone(SOFIA)
    start = local.replace(minute=local.minute // 30 * 30)
    slot = start.strftime("%H:%M")
    if slot not in TIMES:
        raise ValueError("Unexpected scheduler slot")
    return TIMES[slot], start.strftime("%Y-%m-%dT%H:%M")


if __name__ == "__main__":
    mode = os.environ["MODE"]
    slot = ""
    if mode == "clock":
        mode, slot = window(datetime.fromisoformat(os.environ["CREATED"].replace("Z", "+00:00")))
        now = datetime.now(SOFIA)
        if slot != now.replace(minute=now.minute // 30 * 30).strftime("%Y-%m-%dT%H:%M"):
            raise SystemExit("Expired scheduled run. Review before running manually.")
    elif mode == "publish":
        slot = datetime.now(SOFIA).strftime("%Y-%m-%dT%H:%M")
    elif mode not in {"collect", "check"}:
        raise SystemExit("Unknown action")
    print(f"mode={mode}")
    print(f"slot={slot}")
