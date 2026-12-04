from django.conf import settings


def root_dir(request):
    """
    Make settings.ROOT_DIR available to every template as root_dir, so that
    the javascript variable of the same name can be set from it.
    """
    return {"root_dir": getattr(settings, "ROOT_DIR", "/")}
