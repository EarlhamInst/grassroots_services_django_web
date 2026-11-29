import logging
import os
from io import BytesIO

from django.conf import settings
from PIL import Image
from rest_framework import serializers

from .security import is_safe_name, safe_path, set_apache_grassroots_ownership

logger = logging.getLogger(__name__)

# Only these formats are accepted, checked from the file's first bytes before Pillow parses
# it, so other image formats (TIFF etc.) are never decoded
IMAGE_SIGNATURES = {
    b"\xff\xd8\xff": "JPEG",
    b"\x89PNG\r\n\x1a\n": "PNG",
}
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png"}
MAX_IMAGE_BYTES = 30 * 1024 * 1024


def _image_format(upload):
    upload.seek(0)
    head = upload.read(8)
    upload.seek(0)
    for signature, fmt in IMAGE_SIGNATURES.items():
        if head.startswith(signature):
            return fmt
    return None


class JpegOrPngImageField(serializers.ImageField):
    def to_internal_value(self, data):
        name = getattr(data, "name", None)
        if not name or not is_safe_name(name) or os.path.splitext(name)[1].lower() not in IMAGE_EXTENSIONS:
            raise serializers.ValidationError("The file name must be a plain .jpg, .jpeg or .png name.")
        if getattr(data, "size", 0) > MAX_IMAGE_BYTES:
            raise serializers.ValidationError("The image is too large.")
        if _image_format(data) is None:
            raise serializers.ValidationError("Only JPEG and PNG images are accepted.")
        return super().to_internal_value(data)


class SafeNameField(serializers.CharField):
    def to_internal_value(self, data):
        value = super().to_internal_value(data)
        if not is_safe_name(value):
            raise serializers.ValidationError(
                "Use only letters, digits, spaces, '_', '-' and '.', not starting with '.'.")
        return value


class PhotoSerializer(serializers.Serializer):
    image = JpegOrPngImageField(use_url=True)
    subfolder = SafeNameField(max_length=100)
    plot_number = serializers.IntegerField(min_value=0)

    def save(self):
        image = self.validated_data['image']
        subfolder = self.validated_data['subfolder']
        plot_number = self.validated_data['plot_number']

        # MEDIA_ROOT/<subfolder>/plot_<n>, checked to be inside MEDIA_ROOT
        full_path = safe_path(subfolder, f'plot_{plot_number}')
        if not os.path.exists(full_path):
            os.makedirs(full_path)
            set_apache_grassroots_ownership(full_path)

        img = Image.open(image, formats=[_image_format(image)])
        if img.mode not in ('RGB', 'L'):
            img = img.convert('RGB')

        # Thumbnail a quarter of the original size
        original_size = img.size
        thumbnail_size = (max(1, original_size[0] // 4), max(1, original_size[1] // 4))
        img.thumbnail(thumbnail_size, Image.LANCZOS)

        thumb_io = BytesIO()
        img.save(thumb_io, format='JPEG', quality=85)
        thumb_io.seek(0)

        thumbnail_path = safe_path(subfolder, f'plot_{plot_number}', 'thumb_' + image.name)
        with open(thumbnail_path, 'wb') as thumb_file:
            thumb_file.write(thumb_io.read())

        image.seek(0)
        original_path = safe_path(subfolder, f'plot_{plot_number}', image.name)
        with open(original_path, 'wb') as original_file:
            for chunk in image.chunks():
                original_file.write(chunk)

        logger.info("photo_receiver: saved %s", original_path)
        relative_image_path = os.path.relpath(original_path, os.path.realpath(settings.MEDIA_ROOT))
        self.saved_image_url = os.path.join(settings.MEDIA_URL, relative_image_path)
