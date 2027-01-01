"""When a photo was taken, in words. One place, so that every screen says it the same way."""
from datetime import datetime
from typing import Optional

from app.core.models import Photo


def _taken(photo: Photo) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(photo.exif_datetime)
    except (TypeError, ValueError):
        return None


def day_text(photo: Photo) -> str:
    """Such as "5 Nov 2026"; empty if the photo does not say when it was taken."""
    taken = _taken(photo)
    return f"{taken.day} {taken:%b} {taken.year}" if taken else ""


def taken_text(photo: Photo) -> str:
    """Such as "5 Nov 2026, 14:30"; empty if the photo does not say when it was taken."""
    taken = _taken(photo)
    return f"{day_text(photo)}, {taken:%H:%M}" if taken else ""
