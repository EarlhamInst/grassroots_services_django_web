'''
Security tests for the photo receiver: uploads need an API key, and request data can
never reach files outside MEDIA_ROOT.

Run with: python manage.py test photo_receiver
'''

import io
import json
import os
import shutil
import tempfile

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, override_settings
from PIL import Image
from rest_framework.test import APIClient

KEY = "test-key-0123456789"


def image_file(name="photo_plot_1_20260101.jpg", fmt="JPEG", size=(80, 60)):
    buf = io.BytesIO()
    Image.new("RGB", size, "green").save(buf, fmt)
    return SimpleUploadedFile(name, buf.getvalue(), content_type="image/jpeg")


class PhotoReceiverTestCase(SimpleTestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.media = os.path.join(self.root, "media")
        os.makedirs(self.media)
        # a file outside MEDIA_ROOT that must never be readable or writable through the API
        self.secret = os.path.join(self.root, "secret.jpg")
        with open(self.secret, "w") as f:
            f.write("outside")
        self.settings_override = override_settings(MEDIA_ROOT=self.media, PHOTO_RECEIVER_API_KEYS=[KEY],
                                                   ALLOWED_HOSTS=["testserver"])
        self.settings_override.enable()
        self.client = APIClient()

    def tearDown(self):
        self.settings_override.disable()
        shutil.rmtree(self.root)

    def upload(self, key=KEY, header="HTTP_AUTHORIZATION", **fields):
        data = {"image": image_file(), "subfolder": "study1", "plot_number": 1}
        data.update(fields)
        extra = {}
        if key is not None:
            extra[header] = f"Api-Key {key}" if header == "HTTP_AUTHORIZATION" else key
        return self.client.post("/photo_receiver/upload/", data, format="multipart", **extra)

    def files_outside_media(self):
        found = []
        for dirpath, _, names in os.walk(self.root):
            if not os.path.realpath(dirpath).startswith(os.path.realpath(self.media)):
                found += [os.path.join(dirpath, n) for n in names]
        return sorted(found)


class ApiKeyTests(PhotoReceiverTestCase):

    def test_upload_with_key_works(self):
        r = self.upload()
        self.assertEqual(r.status_code, 201, r.content)
        saved = os.listdir(os.path.join(self.media, "study1", "plot_1"))
        self.assertEqual(sorted(saved), ["photo_plot_1_20260101.jpg", "thumb_photo_plot_1_20260101.jpg"])

    def test_x_api_key_header_works(self):
        self.assertEqual(self.upload(header="HTTP_X_API_KEY").status_code, 201)

    def test_upload_without_or_with_wrong_key_is_refused(self):
        for key in (None, "", "wrong", KEY + "x"):
            with self.subTest(key=key):
                self.assertIn(self.upload(key=key).status_code, (401, 403))
        self.assertFalse(os.path.exists(os.path.join(self.media, "study1")))

    def test_no_keys_configured_refuses_writes(self):
        for keys in ([], None, "", [""]):
            with self.subTest(keys=keys), override_settings(PHOTO_RECEIVER_API_KEYS=keys):
                self.assertIn(self.upload().status_code, (401, 403))
                r = self.client.post("/photo_receiver/update_limits/study1/", {"PH_M_cm": {"min": 1, "max": 2}},
                                     format="json", HTTP_AUTHORIZATION=f"Api-Key {KEY}")
                self.assertIn(r.status_code, (401, 403))

    def test_limits_update_needs_key(self):
        body = {"PH_M_cm": {"min": 10, "max": 200}}
        r = self.client.post("/photo_receiver/update_limits/study1/", body, format="json")
        self.assertIn(r.status_code, (401, 403))
        r = self.client.post("/photo_receiver/update_limits/study1/", body, format="json",
                             HTTP_AUTHORIZATION=f"Api-Key {KEY}")
        self.assertEqual(r.status_code, 200, r.content)
        r = self.client.get("/photo_receiver/retrieve_limits/study1/")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(json.loads(b"".join(r.streaming_content)), {"PH_M_cm": {"min": 10, "max": 200}})

    def test_reads_stay_open(self):
        self.upload()
        r = self.client.get("/photo_receiver/retrieve_latest_photo/study1/1/")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["filename"], "photo_plot_1_20260101.jpg")
        # retrieve_photo reads <subfolder>/<name> directly under MEDIA_ROOT
        shutil.copy(os.path.join(self.media, "study1", "plot_1", "photo_plot_1_20260101.jpg"),
                    os.path.join(self.media, "study1", "p.jpg"))
        r = self.client.get("/photo_receiver/retrieve_photo/study1/p.jpg/")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r["Content-Type"], "image/jpeg")


class PathTests(PhotoReceiverTestCase):

    def test_upload_subfolder_traversal_is_rejected(self):
        for subfolder in ("..", "../..", "../outside", "/tmp", "a/../../b", ".hidden", "a\\..\\b", "*", ""):
            with self.subTest(subfolder=subfolder):
                self.assertEqual(self.upload(subfolder=subfolder).status_code, 400)
        self.assertEqual(self.files_outside_media(), [self.secret])

    def test_upload_file_name_is_checked(self):
        for name in (".x.jpg", "x.php", "x.tiff", "x"):
            with self.subTest(name=name):
                self.assertEqual(self.upload(image=image_file(name)).status_code, 400)
        # Django strips any directories from uploaded file names, so this is saved as x.jpg
        self.assertEqual(self.upload(image=image_file("../../x.jpg")).status_code, 201)
        self.assertTrue(os.path.exists(os.path.join(self.media, "study1", "plot_1", "x.jpg")))
        self.assertEqual(self.files_outside_media(), [self.secret])

    def test_only_jpeg_and_png_are_parsed(self):
        # a TIFF named .jpg is refused before Pillow decodes it
        self.assertEqual(self.upload(image=image_file("x.jpg", fmt="TIFF")).status_code, 400)
        self.assertEqual(self.upload(image=image_file("x.png", fmt="PNG")).status_code, 201)
        bad = SimpleUploadedFile("x.jpg", b"not an image", content_type="image/jpeg")
        self.assertEqual(self.upload(image=bad).status_code, 400)

    def test_negative_plot_number_is_rejected(self):
        self.assertEqual(self.upload(plot_number=-1).status_code, 400)

    def test_reads_cannot_leave_media_root(self):
        for url in ("/photo_receiver/retrieve_photo/../secret.jpg/",
                    "/photo_receiver/retrieve_photo/..%2F../secret.jpg/",
                    "/photo_receiver/retrieve_photo/../../secret.jpg/",
                    "/photo_receiver/retrieve_limits/../",
                    "/photo_receiver/retrieve_latest_photo/../1/"):
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 404)

    def test_symlink_out_of_media_root_is_not_followed(self):
        os.symlink(self.root, os.path.join(self.media, "escape"))
        r = self.client.get("/photo_receiver/retrieve_photo/escape/secret.jpg/")
        self.assertEqual(r.status_code, 404)

    def test_limits_cannot_leave_media_root(self):
        r = self.client.post("/photo_receiver/update_limits/../", {"PH_M_cm": {"min": 1, "max": 2}},
                             format="json", HTTP_AUTHORIZATION=f"Api-Key {KEY}")
        self.assertEqual(r.status_code, 404)
        self.assertFalse(os.path.exists(os.path.join(self.root, "limits.json")))

    def test_retrieve_limits_does_not_create_folders(self):
        self.assertEqual(self.client.get("/photo_receiver/retrieve_limits/newstudy/").status_code, 404)
        self.assertFalse(os.path.exists(os.path.join(self.media, "newstudy")))

    def test_invalid_limits_are_rejected(self):
        for body in ({}, {"a": 1}, {"a": {"min": "x"}}, {"a": {"min": 1}, "b": {"min": 2}}):
            with self.subTest(body=body):
                r = self.client.post("/photo_receiver/update_limits/study1/", body, format="json",
                                     HTTP_AUTHORIZATION=f"Api-Key {KEY}")
                self.assertEqual(r.status_code, 400)
