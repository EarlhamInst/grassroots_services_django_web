import glob
import json
import logging
import mimetypes
import os

from django.conf import settings
from django.http import FileResponse, Http404, JsonResponse
from pymongo import MongoClient
from pymongo.errors import ConnectionFailure
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from .security import HasPhotoReceiverApiKey, safe_path, set_apache_grassroots_ownership
from .serializers import PhotoSerializer

logger = logging.getLogger(__name__)

# Reading is open (photos are public through MEDIA_URL anyway); writing needs an API key,
# see security.py
READ = [AllowAny]
WRITE = [HasPhotoReceiverApiKey]

MAX_LIMITS_FILE_BYTES = 1024 * 1024


class LatestPhoto(APIView):
    permission_classes = READ

    def get(self, request, subfolder, plot_number):
        plot_folder = 'plot_{}'.format(plot_number)
        folder = safe_path(subfolder, plot_folder)
        # subfolder is a checked plain name, so it cannot add glob wildcards
        photos = glob.glob(os.path.join(folder, 'photo_plot_{}_*.jpg'.format(plot_number)))
        if not photos:
            raise Http404("No photos found for the plot")

        latest_photo_filename = os.path.basename(max(photos, key=os.path.getctime))
        photo_url = request.build_absolute_uri(
            os.path.join(settings.MEDIA_URL, subfolder, plot_folder, latest_photo_filename))
        return JsonResponse({'status': 'success', 'filename': latest_photo_filename, 'url': photo_url})


class PhotoUploadView(APIView):
    permission_classes = WRITE

    def post(self, request, format=None):
        serializer = PhotoSerializer(data=request.data)
        if serializer.is_valid():
            serializer.save()
            return Response(serializer.data, status=status.HTTP_201_CREATED)
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)


class PhotoRetrieveView(APIView):
    permission_classes = READ

    def get(self, request, subfolder, photo_name):
        photo_path = safe_path(subfolder, photo_name)
        content_type = mimetypes.guess_type(photo_path)[0]
        if not os.path.isfile(photo_path) or content_type not in ('image/jpeg', 'image/png'):
            raise Http404("Photo not found")
        return FileResponse(open(photo_path, 'rb'), content_type=content_type)


class LimitsFileRetrieve(APIView):
    permission_classes = READ

    def get(self, request, subfolder):
        limits_file_path = safe_path(subfolder, 'limits.json')
        if not os.path.isfile(limits_file_path):
            raise Http404("limits.json not found")
        return FileResponse(open(limits_file_path, 'rb'), content_type='application/json')


def _limit_value(value):
    if value is None or (isinstance(value, (int, float)) and not isinstance(value, bool)):
        return value
    if isinstance(value, str):
        try:
            return float(value) if value.strip() else None
        except ValueError:
            pass
    raise ValueError("min and max must be numbers")


class LimitsFileUpdate(APIView):
    permission_classes = WRITE

    def post(self, request, subfolder):
        # Expects one trait per request, e.g. {"PH_M_cm": {"min": 10, "max": 200}}
        try:
            if len(request.data) != 1:
                raise ValueError("send exactly one trait")
            trait_key = next(iter(request.data.keys()))
            data = request.data.get(trait_key)
            if not isinstance(trait_key, str) or not trait_key.strip() or len(trait_key) > 100:
                raise ValueError("invalid trait name")
            if isinstance(data, str):   # form-encoded requests carry the limits as JSON text
                data = json.loads(data)
            if not isinstance(data, dict):
                raise ValueError("the trait's value must be an object with min and max")
            min_value, max_value = _limit_value(data.get('min')), _limit_value(data.get('max'))
        except (ValueError, TypeError, AttributeError) as e:
            return JsonResponse({'error': f'Invalid limits: {e}'}, status=status.HTTP_400_BAD_REQUEST)

        subfolder_path = safe_path(subfolder)
        limits_file_path = safe_path(subfolder, 'limits.json')
        try:
            if not os.path.exists(subfolder_path):
                os.makedirs(subfolder_path)
                set_apache_grassroots_ownership(subfolder_path)

            limits = {}
            if os.path.isfile(limits_file_path) and os.path.getsize(limits_file_path) <= MAX_LIMITS_FILE_BYTES:
                with open(limits_file_path, 'r') as file:
                    limits = json.load(file)
                if not isinstance(limits, dict):
                    limits = {}
            limits[trait_key] = {'min': min_value, 'max': max_value}

            with open(limits_file_path, 'w') as file:
                json.dump(limits, file, indent=4)
            set_apache_grassroots_ownership(limits_file_path)
        except (OSError, ValueError):
            logger.exception("photo_receiver: could not update %s", limits_file_path)
            return JsonResponse({'error': 'Could not update the limits'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

        return JsonResponse({'message': f'Limits for {trait_key} updated successfully'}, status=status.HTTP_200_OK)


class AllowedStudiesView(APIView):
    permission_classes = READ

    def get(self, request):
        studies_file_path = os.path.join(settings.BASE_DIR, 'Studies_for_app.txt')
        if not os.path.exists(studies_file_path):
            return JsonResponse({'error': 'Studies_for_app.txt not found'}, status=404)
        try:
            # Ignore blank lines and lines starting with "//"
            with open(studies_file_path, 'r') as file:
                allowed_studies = [
                    line.strip() for line in file
                    if line.strip() and not line.strip().startswith("//")
                ]
        except OSError:
            logger.exception("photo_receiver: could not read %s", studies_file_path)
            return JsonResponse({'error': 'Could not read the allowed studies'}, status=500)
        return JsonResponse({'allowed_studies': allowed_studies}, status=200)


class OnlineCheckView(APIView):
    permission_classes = READ

    def get(self, request):
        response = {
            'django': 'running',  # Explicit confirmation that Django is running
            'mongo': 'unknown'
        }
        try:
            client = MongoClient('mongodb://localhost:27017/', serverSelectionTimeoutMS=1000)
            client.server_info()  # Forces a call to test the connection
            response['mongo'] = 'available'
        except ConnectionFailure:
            response['mongo'] = 'unreachable'
        except Exception:
            logger.exception("photo_receiver: MongoDB check failed")
            response['mongo'] = 'error'
        return JsonResponse(response)
