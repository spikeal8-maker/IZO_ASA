"""Only safe owner review status; never print upstream or accounting data."""
from __future__ import annotations

TICK = "polzaVideoScheduleV1"
MANUAL = frozenset({"unknown_hold","receipt_review","admission_review"})
MESSAGE = "Запрос на проверке. Не запускайте его повторно: списание ещё сверяется."


def required(provider, mode, state, settings) -> bool:
    if provider != "polza" or mode != "text_to_video" or state not in {"queued","pending","in_progress"}:
        return False
    marker = settings.get(TICK) if isinstance(settings,dict) else None
    return (isinstance(marker,dict) and marker.get("manual") is True
            and type(marker.get("state")) is str and marker["state"] in MANUAL)
