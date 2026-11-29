'''
Access control and safe file paths for the photo receiver.

Writing (uploading photos, updating plot limits) needs one of the API keys in the
PHOTO_RECEIVER_API_KEYS setting, sent as either of:

    Authorization: Api-Key <key>
    X-Api-Key: <key>

(Under Apache mod_wsgi the Authorization header is only passed to Django with
"WSGIPassAuthorization On"; X-Api-Key always is.) With no keys configured, every write
is refused.

Every path built from request data goes through safe_path(), which only accepts plain
names (no "/", "..", or leading ".") and checks the result is inside MEDIA_ROOT.
'''

import grp
import hmac
import logging
import os
import pwd
import re

from django.conf import settings
from django.http import Http404
from rest_framework.permissions import BasePermission

logger = logging.getLogger(__name__)


# --- API keys ----------------------------------------------------------------------------

def _configured_keys():
    keys = getattr(settings, "PHOTO_RECEIVER_API_KEYS", None) or ()
    if isinstance(keys, str):
        keys = (keys,)
    return [k for k in keys if isinstance(k, str) and k.strip()]


def _request_key(request):
    auth = request.META.get("HTTP_AUTHORIZATION", "")
    scheme, _, value = auth.partition(" ")
    if scheme.lower() == "api-key" and value.strip():
        return value.strip()
    return request.META.get("HTTP_X_API_KEY", "").strip()


class HasPhotoReceiverApiKey(BasePermission):
    '''Allow the request only with a valid API key from PHOTO_RECEIVER_API_KEYS.'''
    message = "A valid API key is required."

    def has_permission(self, request, view):
        keys = _configured_keys()
        if not keys:
            logger.warning("photo_receiver: refusing %s %s because PHOTO_RECEIVER_API_KEYS is not set",
                           request.method, request.path)
            return False
        supplied = _request_key(request)
        # compare against every key in constant time
        ok = bool(supplied) and any(hmac.compare_digest(supplied.encode(), k.encode()) for k in keys)
        if not ok:
            logger.warning("photo_receiver: refused %s %s from %s: missing or wrong API key",
                           request.method, request.path, request.META.get("REMOTE_ADDR"))
        return ok


# --- Safe paths --------------------------------------------------------------------------

# A single path component: letters, digits, "_", "-", "." and spaces, not starting with "."
_SAFE_NAME = re.compile(r"^[\w\- ][\w.\- ]{0,127}$")


def is_safe_name(name):
    return isinstance(name, str) and bool(_SAFE_NAME.match(name)) and name.strip() == name and ".." not in name


def safe_path(*parts, base=None):
    '''The path base/part1/part2/... (base defaults to MEDIA_ROOT), where every part is a plain
    name. Raises Http404 for anything else, including a result outside base (e.g. via symlinks).'''
    base = os.path.realpath(base or settings.MEDIA_ROOT)
    for part in parts:
        if not is_safe_name(str(part)):
            logger.warning("photo_receiver: rejected unsafe path component %r", part)
            raise Http404("Not found")
    path = os.path.realpath(os.path.join(base, *(str(p) for p in parts)))
    if os.path.commonpath([base, path]) != base:
        logger.warning("photo_receiver: rejected path outside MEDIA_ROOT: %r", path)
        raise Http404("Not found")
    return path


# --- File ownership ----------------------------------------------------------------------

def set_apache_grassroots_ownership(path):
    '''Give path to settings.USER and settings.GROUP (e.g. apache:grassroots) where the server
    is allowed to; otherwise leave it as it is.'''
    try:
        uid = pwd.getpwnam(settings.USER).pw_uid
        gid = grp.getgrnam(settings.GROUP).gr_gid
        os.chown(path, uid, gid)
    except (AttributeError, KeyError, PermissionError, OSError) as e:
        logger.debug("photo_receiver: could not set ownership of %s: %s", path, e)
