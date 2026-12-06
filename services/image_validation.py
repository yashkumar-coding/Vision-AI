from io import BytesIO
from pathlib import Path
import warnings

from fastapi import UploadFile
from PIL import Image, UnidentifiedImageError


MAX_IMAGE_BYTES = 10 * 1024 * 1024
ALLOWED_FORMATS = {
    ".jpg": ("JPEG", "image/jpeg"),
    ".jpeg": ("JPEG", "image/jpeg"),
    ".png": ("PNG", "image/png"),
    ".webp": ("WEBP", "image/webp"),
    ".bmp": ("BMP", "image/bmp"),
}


class ImageValidationError(ValueError):
    pass


async def read_valid_image(upload: UploadFile) -> tuple[bytes, str, str]:
    extension = Path(upload.filename or "").suffix.lower()
    expected = ALLOWED_FORMATS.get(extension)
    if expected is None:
        raise ImageValidationError("Choose a JPG, PNG, WEBP, or BMP image.")

    content = await upload.read(MAX_IMAGE_BYTES + 1)
    if not content:
        raise ImageValidationError("The selected image is empty.")
    if len(content) > MAX_IMAGE_BYTES:
        raise ImageValidationError("Images must be 10 MB or smaller.")

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(BytesIO(content)) as image:
                image.verify()
                image_format = image.format
            with Image.open(BytesIO(content)) as image:
                image.load()
    except (
        Image.DecompressionBombError,
        Image.DecompressionBombWarning,
        UnidentifiedImageError,
        OSError,
        ValueError,
    ) as exc:
        raise ImageValidationError("The uploaded file is not a valid, safe image.") from exc

    if image_format != expected[0]:
        raise ImageValidationError("The image contents do not match the selected file type.")
    return content, extension, expected[1]
