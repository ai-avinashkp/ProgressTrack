"""Background jobs for tasks and their evidence (hard rule 7: IDs in, idempotent)."""

import io
import logging

from celery import shared_task
from django.core.files.base import ContentFile
from PIL import Image

from .models import Screenshot

logger = logging.getLogger(__name__)

#: Longest side of a gallery thumbnail, in pixels. Twice the displayed size, for
#: high-density screens.
THUMBNAIL_SIZE = 480


def make_thumbnail(source):
    """WebP bytes of a downscaled copy. Only pixels are written — no metadata."""
    with Image.open(source) as image:
        image.thumbnail((THUMBNAIL_SIZE, THUMBNAIL_SIZE))
        if image.mode not in ("RGB", "RGBA"):
            image = image.convert("RGBA" if "A" in image.getbands() else "RGB")
        out = io.BytesIO()
        image.save(out, format="WEBP", quality=80, method=4)
    return out.getvalue()


@shared_task(
    bind=True,
    autoretry_for=(OSError,),
    retry_backoff=True,
    max_retries=3,
    ignore_result=True,
)
def process_screenshot(self, screenshot_id):
    """Make the gallery thumbnail for one screenshot.

    The upload itself was already checked, cleaned, and stripped of EXIF in the
    request (tasks/screenshots.py) — that is a security step and never waits on
    a queue. This is only the slow, cosmetic part. Safe to repeat: a processed
    screenshot is left alone, and a removed one is simply gone.
    """
    shot = Screenshot.objects.filter(pk=screenshot_id).first()
    if shot is None:
        return "gone"
    if shot.is_processed and shot.thumbnail:
        return "already"

    with shot.image.open("rb") as handle:
        data = make_thumbnail(handle)

    if shot.thumbnail:
        shot.thumbnail.delete(save=False)
    shot.thumbnail.save(f"{shot.pk}.webp", ContentFile(data), save=False)
    shot.is_processed = True
    shot.save(update_fields=["thumbnail", "is_processed", "updated_at"])
    return "done"
