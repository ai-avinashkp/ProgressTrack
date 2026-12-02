"""Screenshot uploads: check them, clean them, attach them (Phase 6 step 3).

An upload is attacker-controlled bytes with an attacker-chosen name and
Content-Type, so none of those are trusted:

1. **Size** first, before reading anything (MAX_SCREENSHOT_BYTES).
2. **Magic bytes** decide the type — PNG, JPEG or WebP. The browser's
   Content-Type and the filename extension are ignored. An .exe renamed
   .png fails here.
3. **Pillow verify()** proves the bytes really parse as that image, and a
   decompression-bomb warning is promoted to an error.
4. **Dimensions** capped (MAX_SCREENSHOT_DIMENSION) on both sides.
5. **Re-encoded** from pixels only, which drops EXIF, GPS, and every other
   metadata chunk — a remote worker's photo must not publish where they live.
   Orientation is applied first so the picture still faces the right way.
6. **Checksum** of the original bytes, so the same file can't be attached to
   one update twice (unique constraint).

The stored file name is a fresh UUID (screenshot_upload_path); the uploader's
name is never used. Files are only ever served by the permission-checked view.
"""

import hashlib
import io
import warnings

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.db import IntegrityError, transaction
from PIL import Image, ImageOps, UnidentifiedImageError

from apps.core.models import AuditAction, record_audit
from apps.core.queue import enqueue

from .models import Screenshot
from .tasks import process_screenshot

#: Magic bytes → (MIME type, Pillow format, file extension).
SIGNATURES = [
    (b"\x89PNG\r\n\x1a\n", ("image/png", "PNG", "png")),
    (b"\xff\xd8\xff", ("image/jpeg", "JPEG", "jpg")),
]


def sniff(head):
    """The real type of the file, from its first bytes. None if not allowed."""
    for magic, kind in SIGNATURES:
        if head.startswith(magic):
            return kind
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return ("image/webp", "WEBP", "webp")
    return None


def check_and_clean(uploaded):
    """Validate an uploaded file and return (clean_bytes, info). Raises ValidationError."""
    if uploaded.size > settings.MAX_SCREENSHOT_BYTES:
        mb = settings.MAX_SCREENSHOT_BYTES // (1024 * 1024)
        raise ValidationError(f"That file is larger than {mb} MB.")

    raw = uploaded.read()
    kind = sniff(raw[:16])
    if kind is None or kind[0] not in settings.ALLOWED_SCREENSHOT_TYPES:
        raise ValidationError("Only PNG, JPEG, or WebP images can be attached.")
    mime, pil_format, extension = kind

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(raw)) as probe:
                if probe.format != pil_format:
                    raise ValidationError("The file's contents don't match its type.")
                probe.verify()
            # verify() leaves the image unusable; open again to read pixels.
            with Image.open(io.BytesIO(raw)) as image:
                width, height = image.size
                limit = settings.MAX_SCREENSHOT_DIMENSION
                if width > limit or height > limit:
                    raise ValidationError(
                        f"That image is {width}x{height}; the limit is {limit}x{limit}."
                    )
                upright = ImageOps.exif_transpose(image)
                if pil_format == "JPEG" and upright.mode not in ("RGB", "L"):
                    upright = upright.convert("RGB")
                out = io.BytesIO()
                # No exif=, no pnginfo=: only pixels are written back out.
                upright.save(
                    out, format=pil_format, **({"quality": 90} if pil_format != "PNG" else {})
                )
    except (
        UnidentifiedImageError,
        OSError,
        SyntaxError,
        Image.DecompressionBombError,
        Image.DecompressionBombWarning,
    ) as exc:
        raise ValidationError("That file isn't a readable image.") from exc

    clean = out.getvalue()
    return clean, {
        "content_type": mime,
        "extension": extension,
        "width": upright.width,
        "height": upright.height,
        "byte_size": len(clean),
        "checksum_sha256": hashlib.sha256(raw).hexdigest(),
    }


def attach(uploaded, actor, *, update=None, subtask=None, caption="", request=None):
    """Check, clean, and store a screenshot on an update or a subtask."""
    if update is not None:
        existing = update.screenshots.count()
        if existing >= settings.MAX_SCREENSHOTS_PER_UPDATE:
            raise ValidationError(
                f"An update can carry at most {settings.MAX_SCREENSHOTS_PER_UPDATE} screenshots."
            )
    else:
        existing = subtask.screenshots.count()

    clean, info = check_and_clean(uploaded)
    extension = info.pop("extension")
    shot = Screenshot(
        update=update, subtask=subtask, caption=caption.strip()[:255], order=existing + 1, **info
    )
    try:
        with transaction.atomic():
            shot.image.save(f"upload.{extension}", ContentFile(clean), save=False)
            shot.save()
    except IntegrityError as exc:
        shot.image.delete(save=False)
        raise ValidationError("That image is already attached here.") from exc

    # After commit: the worker reads the row, which must exist by then.
    transaction.on_commit(lambda: enqueue(process_screenshot, str(shot.pk)))

    record_audit(
        AuditAction.SCREENSHOT_ATTACHED,
        actor=actor,
        target=shot.parent_task,
        request=request,
        screenshot_id=str(shot.pk),
        on="update" if update is not None else "subtask",
        bytes=shot.byte_size,
    )
    return shot


def remove(shot, actor, request=None):
    task = shot.parent_task
    shot.image.delete(save=False)
    if shot.thumbnail:
        shot.thumbnail.delete(save=False)
    shot.delete()
    record_audit(
        AuditAction.SCREENSHOT_REMOVED,
        actor=actor,
        target=task,
        request=request,
        screenshot_id=str(shot.pk),
    )
