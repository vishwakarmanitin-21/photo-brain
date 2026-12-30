"""Which subfolder a photo goes to when photos are sorted or copied (FEAT-16).

All together, one folder per event named by its date, or as the photos are arranged
now. Pure logic: it names folders and creates none.
"""
import os
import re
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from enum import Enum
from typing import Iterable, Optional

from app.core.models import Photo
from app.util.paths import OUTPUT_FOLDERS


class Arrange(Enum):
    """Values are stored in the user's settings."""
    TOGETHER = "together"
    EVENTS = "events"
    ORIGINAL = "original"


NO_DATE = "No date"

# A party that ends in the small hours belongs to the day it began.
_NIGHT_ENDS = 6
# WhatsApp takes the time out of a picture, but its name still has the day.
_DAY_IN_NAME = re.compile(r"(?<!\d)((?:19|20)\d\d)[-_]?(0[1-9]|1[0-2])[-_]?(0[1-9]|[12]\d|3[01])(?!\d)")


def subfolders(photos: Iterable[Photo], arrange: Arrange, source_folder: str) -> dict[str, str]:
    """By photo id, where in the target folder it goes; "" is the folder itself.

    Give all photos of the folder, not only those moved now: the name of an event
    must not depend on which of its photos are asked for.
    """
    photos = list(photos)
    if arrange == Arrange.EVENTS:
        return _by_event(photos)
    if arrange == Arrange.ORIGINAL:
        return {p.id: _as_it_is(p.filepath, source_folder) for p in photos}
    return {p.id: "" for p in photos}


def _as_it_is(filepath: str, source_folder: str) -> str:
    try:
        parts = os.path.relpath(os.path.dirname(filepath), source_folder).split(os.sep)
    except ValueError:      # on another drive
        return ""
    if parts[0] == os.pardir:
        return ""
    if parts[0] in OUTPUT_FOLDERS:      # sorted before
        parts = parts[1:]
    return os.path.join("", *(part for part in parts if part != os.curdir))


def _taken(photo: Photo) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(photo.exif_datetime).replace(tzinfo=None)
    except (TypeError, ValueError):
        return None


def _day_in_name(photo: Photo) -> Optional[date]:
    match = _DAY_IN_NAME.search(photo.filename)
    try:
        return date(*map(int, match.groups())) if match else None
    except ValueError:      # 31 February
        return None


def _by_event(photos: list[Photo]) -> dict[str, str]:
    times: dict[str, list[datetime]] = defaultdict(list)
    for photo in photos:
        taken = _taken(photo)
        if taken is not None and photo.event_id:
            times[photo.event_id].append(taken)
    spans = {event: (min(taken), max(taken)) for event, taken in times.items()}
    names = _event_names(spans)

    result = {}
    for photo in photos:
        taken = _taken(photo)
        if taken is not None:
            result[photo.id] = names.get(photo.event_id or "") or taken.date().isoformat()
            continue
        day = _day_in_name(photo)
        if day is None:
            result[photo.id] = NO_DATE
            continue
        # With that day's photos if there was one event, else in a folder for the day.
        that_day = [names[event] for event, (start, end) in spans.items() if start.date() <= day <= _last_day(start, end)]
        result[photo.id] = that_day[0] if len(that_day) == 1 else day.isoformat()
    return result


def _last_day(start: datetime, end: datetime) -> date:
    if end.date() == start.date() + timedelta(days=1) and end.hour < _NIGHT_ENDS:
        return start.date()
    return end.date()


def _event_names(spans: dict[str, tuple[datetime, datetime]]) -> dict[str, str]:
    """2026-11-30, 2026-11-30 evening if that day has more events, or 2026-11-30 to 2026-12-02."""
    in_order = sorted(spans, key=lambda event: (spans[event], event))
    days = {event: (spans[event][0].date(), _last_day(*spans[event])) for event in in_order}
    events_on = Counter(day for day in days.values() if day[0] == day[1])
    names: dict[str, str] = {}
    used: Counter = Counter()
    for event in in_order:
        first, last = days[event]
        name = first.isoformat()
        if last != first:
            name += f" to {last.isoformat()}"
        elif events_on[(first, last)] > 1:
            hour = spans[event][0].hour
            name += " morning" if hour < 12 else " afternoon" if hour < 17 else " evening"
        used[name] += 1
        names[event] = name if used[name] == 1 else f"{name} {used[name]}"
    return names
