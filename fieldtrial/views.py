from django.shortcuts import render
import json
import os

from django.conf import settings
import numpy as np

from django import template
from plotly.offline import plot
from plotly.graph_objs import Scatter
from urllib.parse import urljoin

register = template.Library()


# Create your views here.

from django.http import HttpResponse
from .grassroots_fieldtrial_requests import get_all_fieldtrials
from .grassroots_fieldtrial_requests import get_all_fieldtrials_mongo
from .grassroots_fieldtrial_requests import get_fieldtrial
from .grassroots_fieldtrial_requests import get_study
from .grassroots_fieldtrial_requests import get_plot
from .grassroots_fieldtrial_requests import search_fieldtrial

from .grassroots_plots import numpy_data
from .grassroots_plots import plotly_plot
from .grassroots_plots import seaborn_plot
from .grassroots_plots import treatments
from .grassroots_plots import dict_phenotypes
from .grassroots_plots import observation_dates

from .grassroots_csv import create_CSV

# path to the local directory where the images are stored. Currently in the apache directory
local_base_path = settings.MEDIA_ROOT  
# url to access the images from the web. grassroots.tools/media or grassroots.tools/beta/media
web_base_url = settings.PHOTO_URL_SERVER.rstrip('/') + '/' + settings.MEDIA_URL.lstrip('/') 

'''
Field trial index page request, pre-load the template
'''
def index_loading(request):
    #return render(request, 'fieldtrial_loading.html', {})
    return render(request, 'fieldtrial/loading.html', {})

'''
Field trial index page request, with all field trials
'''
def index(request):
    data = get_all_fieldtrials_mongo () 
    #return render(request, 'fieldtrial.html', {'data': get_all_fieldtrials, 'type': 'AllFieldTrials'})
    return render(request, 'fieldtrial/fieldtrial.html', {'data': data, 'type': 'AllFieldTrials'})

'''
One Field trial page request
'''
def single_fieldtrial(request, fieldtrial_id):
    #return render(request, 'fieldtrial.html', {'data': get_fieldtrial(fieldtrial_id), 'type': 'Grassroots:FieldTrial'})
    return render(request, 'fieldtrial/fieldtrial.html', {'data': get_fieldtrial(fieldtrial_id), 'type': 'Grassroots:FieldTrial'})

'''
One study page request
'''
def single_study(request, study_id):
   # base_url="https://grassroots.tools"
    base_url=settings.BASE_URL
    
    print (settings)
    study = get_study(study_id)
    result_json = json.loads (study)
    
    
    study_json = get_study_from_json (result_json)
    
    if study_json:
        if  "phenotypes" in study_json: 
            phenotypes = study_json ['phenotypes']  # for CSV file
        if  'plots' in study_json: 
            plot_array = study_json ['plots']       # for CSV 
        if  'treatment_factors' in study_json:
            treatment_factors = study_json ['treatment_factors'] # for CSV

        full_path = base_url + request.get_full_path ()
        full_path = full_path.replace ("//", "/")
        print ("full path: ", full_path)
        
        ft_id         = study_json['parent_field_trial']['_id']['$oid']
        individual_id = study_json['_id']['$oid']
        
        N_t=0
        counters=[]
        flag=False
        ## number of treatment factors
        if treatment_factors:
            #print(len(study_json['treatment_factors']))
            N_t = len(treatment_factors)
            value1 = treatment_factors
        
            #values per treatment. create array for nested for loop 
            for i in range(N_t):
                ranges=range(len(value1[i]['values']))
                counters.append (ranges)
                flag=True
    
        ## create CSV file /filedownload/Files for link grassroots.tools/download/ID 
        if phenotypes: 
            create_CSV(plot_array, phenotypes, treatment_factors, study_id)

        ### replace 'study' for 'plots' to create the link to the plots in given study ###
        full_path_plots=full_path.replace('study', 'plots')
        print ("full path plots 1: ", full_path_plots)

        full_path_plots=full_path_plots.replace("http://127.0.0.1:8000", base_url)
        print ("full path plots 2: ", full_path_plots)
        
        ### link for field trial name replace indiviual id for id of the field trial ###
        field_trial_link=full_path.replace('study/', '')
        field_trial_link=field_trial_link.replace(individual_id, ft_id)
        field_trial_link=field_trial_link.replace("http://127.0.0.1:8000", base_url)

        ## FIND IMAGES FOR CAROUSEL 
        ##local_base_path = "/home/daniel/Applications/apache/htdocs/TEST"
        #web_base_url="https://grassroots.tools/newbeta/media"
        
        imageUrls = []

        for plot in plot_array:
            if plot.get('rows') and plot['rows'][0].get('study_index'):
                study_index = plot['rows'][0]['study_index']  # Extract study_index from the first row
                #print(study_index)
                plot_dir = f"{local_base_path}{study_id}/plot_{study_index}"
                web_plot_dir = f"{web_base_url}{study_id}/plot_{study_index}"            
                plot_images = list_image_files(web_plot_dir, plot_dir)
                imageUrls.extend(plot_images)
        
        #imageUrls = [
        #    'http://127.0.0.1:2000/TEST/64b6449ad6500621c01c65e2/plot_1/photo_plot_1_2024_02_09.jpg',
        #    'http://127.0.0.1:2000/TEST/64b6449ad6500621c01c65e2/plot_2/photo_plot_2_2024_02_14.jpg'
        #]
        #imageUrls = [
        #    'https://grassroots.tools/beta/field_trial_data/APItest/64f1e4e77c486e019b4e3017/photo_plot_1_2024_02_09.jpg',
        #    'https://grassroots.tools/beta/field_trial_data/APItest/64f1e4e77c486e019b4e3017/photo_plot_1_2024_02_13.jpg',
        #    'https://grassroots.tools/beta/field_trial_data/APItest/64f1e4e77c486e019b4e3017/photo_plot_2_2024_02_09.jpg',
        #]
        ##imageUrls = []
        
        print ("full path plots 3: ", full_path_plots)
        print ("base_url: ", base_url)

        #return render(request, 'study.html', {'data': study, 'study_json': study_json, 'type': 'Grassroots:Study', 'path_plots':full_path_plots, 'ft_path':field_trial_link, 'N_treatments':range(N_t), 'counters':counters, 'flag':flag} )
    return render(request, 'fieldtrial/study.html', {'data': study, 
                                                    'study_json': study_json, 
                                                    'type': 'Grassroots:Study', 
                                                    'path_plots':full_path_plots, 
                                                    'ft_path':field_trial_link, 
                                                    'N_treatments':range(N_t), 
                                                    'counters':counters, 
                                                    'flag':flag, 
                                                    'imageUrls':imageUrls } )


def list_image_files(base_url, directory_path):
    """
    Generate web-accessible URLs for image files in a specified directory.
    """
    image_files = []
    supported_extensions = ['.jpg', '.jpeg', '.png']
    try:
        # List all files in the directory
        for item in os.listdir(directory_path):
            # Check if the file is an image
            if any(item.endswith(ext) for ext in supported_extensions):
                # Construct web-accessible URL
                image_url = f"{base_url}/{item}"
                image_files.append(image_url)
    except FileNotFoundError:
        print("Directory not found:", directory_path)

    return image_files

    
'''
One study's plots page request
'''
def single_plot(request, plot_id):
    plot = get_plot(plot_id)
    res_json = json.loads(plot)
    study_name = None
    study_data = None
    plot_div = None
    dictTraits = None
    imageUrls = None

    
    study_data = get_study_from_json (res_json)

    if study_data:
        study_name = study_data ['so:name']
        plot_array = study_data ['plots']     
        treatment_factors = study_data ['treatment_factors']

        total_rows    = study_data ['num_rows']
        total_columns = study_data ['num_columns']


        if  'phenotypes' in study_data:
            phenotypes = study_data ['phenotypes']  #
            dictTraits = dict_phenotypes(phenotypes, plot_array)  # dictionary to fill dropdown menu
            default_name = list(dictTraits.keys())[0]             # select first phenotype as default
        else:
            dictTraits = {'No Data':'No data'}  #
            phenotypes = {'No Data': 'No Data'}
            default_name = list(dictTraits.keys())[0]       

    
        print("Default phenotype: ", default_name )

        if 'singlePhenotype' in request.GET:
            selected_phenotype = request.GET['singlePhenotype']
        else:
            selected_phenotype = default_name

        matrices   = numpy_data(plot_array, phenotypes, selected_phenotype, total_rows, total_columns)

        if ((matrices != None) and (len (matrices) == 7)):        
            row     = matrices[0]
            column  = matrices[1]
            row_raw = matrices[2]
            row_acc = matrices[3]
            traitName = matrices[4]
            units     = matrices[5]
            plotID    = matrices[6]

            plotIDs      =  plotID.reshape(row,column)
            accession    = row_acc.reshape(row,column)
        #plotlyMatrix = row_raw.reshape(row,column) #reshape in plotly_div()
            static    = row_raw.reshape(row,column)
        
            treatment=[]
            if ( len(treatment_factors)>0):
                treatment = treatments(plot_array, row, column)

            # Generate the observation dates matrix
            dates = observation_dates(plot_array, row, column, selected_phenotype)
            #print ("dates__________", dates)
            # Check if all dates are "N/A"
            if np.all(dates == "N/A"):
                dates = []  # Empty list if all dates are "N/A"

            create_CSV(plot_array, phenotypes, treatment_factors, plot_id)
            plot_div = plotly_plot(row_raw, accession, traitName, units, plotIDs, treatment, dates)
        else:
            plot_div = ""  	
            
            
        data = plot
        imageUrls = []
        ## FIND IMAGES FOR CAROUSEL 
        #####local_base_path = "/home/daniel/Applications/apache/htdocs/TEST"
        ##web_base_url="https://grassroots.tools/newbeta/media"
        for plot in plot_array:
            if plot.get('rows') and plot['rows'][0].get('study_index'):
                study_index = plot['rows'][0]['study_index']  # Extract study_index from the first row
                #print(study_index)
                plot_dir = f"{local_base_path}{plot_id}/plot_{study_index}"
                web_plot_dir = f"{web_base_url}{plot_id}/plot_{study_index}"            
                plot_images = list_image_files(web_plot_dir, plot_dir)
                imageUrls.extend(plot_images)
        #print("Image URLs: ", imageUrls)

        #return render(request, 'plots.html', {'data': data, 'plot_id': plot_id, 'study_name': study_name, 
        #    'plot_div': plot_div, 'dictTraits':dictTraits, 'imageUrls':imageUrls})
    return render(request, 'fieldtrial/plots.html', {'data': json.dumps(study_data), 'plot_id': plot_id, 'study_name': study_name, 
            'plot_div': plot_div, 'dictTraits':dictTraits, 'imageUrls':imageUrls})

    

def get_plot_images(plot, image_name):
    """
    Normalise the "images" array of a plot into a list of
    {"thumbnail": ..., "full": ...} dicts. Each entry may be in the client
    format {"contentUrl", "thumbnail"} or the storage format
    {"so:url", "so:thumbnail"}. A lone "so:image" on the plot is used as a
    fallback if there is no "images" array.
    """
    images = []
    image_sets = plot.get('images')


    if not isinstance(image_sets, list):
        image_sets = []

    if not image_sets and plot.get('so:image'):
        image_sets = [{'so:url': plot.get('so:image'), 'so:thumbnail': plot.get('so:thumbnail')}]

    for image_set in image_sets:
        if not isinstance (image_set, dict):
            continue

        image_objects = image_set.get ("images")
        if image_objects: 
            requested_image_obj = None

			# find the image object with the given image name 			
            for image_object in image_objects: 					
                image_object_name =  image_object.get ("name")

                if image_object_name:
                    if image_object_name == image_name:
                        requested_image_obj = {}
                        full = image_object.get ('contentUrl') or image_set.get ('so:url')
                        requested_image_obj ["contentUrl"] = full
                        requested_image_obj ["thumbnailUrl"] = image_object.get('thumbnailUrl') or image_set.get('so:thumbnail') or full
                        requested_image_obj ["date"] = image_object.get ('datePublished')     
                        requested_image_obj ["index"] = image_set.get ('index')
                        requested_image_obj ["wavelength"] = image_set.get ('wavelength')
                        break;

        if requested_image_obj:
            images.append (requested_image_obj)

    return images


def find_plot(plot_array, plot_ref):
    """
    Find a plot by either its _id.$oid or the study_index of its first row,
    matching the ids that plotModal () is called with.
    """
    for plot in plot_array:
        oid = (plot.get('_id') or {}).get('$oid')

        if oid is not None and oid == plot_ref:
            return plot

        rows = plot.get('rows') or []

        if rows and str(rows[0].get('study_index')) == plot_ref:
            return plot

    return None


'''
Grid of all of the images for a single plot within a study
'''
def single_plot_images(request, study_id, plot_ref):
    plot_json = json.loads(get_plot(study_id))
    study_name = ''
    plot = None
    study_data = get_study_from_json (plot_json)

    if study_data:
        try:
            study_name = study_data.get('so:name', '')
            plot = find_plot(study_data.get('plots') or [], plot_ref)
        except (KeyError, IndexError, TypeError):
            study_data = None

    images = []
    details = {}

    if plot:
        images = get_plot_images(plot, "rotated")
        rows = plot.get('rows') or []
        first_row = rows[0] if rows else {}

        details = {
            'study_index': first_row.get('study_index'),
            'row': plot.get('row_index'),
            'column': plot.get('column_index'),
            'accession': (first_row.get('material') or {}).get('accession'),
        }

    return render(request, 'fieldtrial/plot_images.html', {
        'study_id': study_id,
        'study_name': study_name,
        'plot_ref': plot_ref,
        'plot_found': plot is not None,
        'details': details,
        'images': images,
    })


'''
Search field trial page request
'''
def search_fieldtrial(request):
    data = request.POST.get('search_str', False)
    response_json = search_fieldtrial(data)
    return HttpResponse(response_json)


'''
Get the Study JSON from a Grassroots response
'''
def get_study_from_json (response_json):
    study_json = None
    try:
        study_json = response_json['results'][0]['results'][0]['data']
    except (KeyError, IndexError, TypeError):
        study_json = None

    return study_json

'''
Natural language chatbot over the field trial data
GET renders the chat page. POST {"messages": [{"role", "content"}, ...], "page_study": optional study id, "page_view": optional page kind} streams progress events
as newline-delimited JSON (see chatbot.py), ending with {"type": "done", "reply": markdown} or
{"type": "error", "error": message}. Validation failures return a plain JSON error instead.
'''
from django.core.cache import cache
from django.http import JsonResponse, StreamingHttpResponse
from django.views.decorators.http import require_http_methods

CHAT_MAX_MESSAGES = 20
CHAT_MAX_CHARS = 4000

@require_http_methods(["GET", "POST"])
def chat(request):
    if request.method == "GET":
        return render(request, 'fieldtrial/chat.html', {})

    from .chatbot import stream, get_config, ChatbotConfigError   # lazy: the rest of the site works without an LLM SDK

    try:
        rate_limit = get_config()["RATE_LIMIT_PER_HOUR"]
    except ChatbotConfigError as e:
        print(f"chatbot configuration error: {e}")
        message = "The assistant is not configured correctly."
        if settings.DEBUG:
            message += f" ({e})"
        return JsonResponse({"error": message}, status=500)

    try:
        body = json.loads(request.body)
        history = [
            {"role": m["role"], "content": str(m["content"])[:CHAT_MAX_CHARS]}
            for m in body.get("messages", [])
            if m.get("role") in ("user", "assistant") and m.get("content")
        ][-CHAT_MAX_MESSAGES:]
        page_study = body.get("page_study")   # the study page the chat was opened on, if any
        page_study = page_study if isinstance(page_study, str) else None
        page_view = body.get("page_view")     # the kind of study page, e.g. "plots"
        page_view = page_view if isinstance(page_view, str) else None
    except (ValueError, KeyError, TypeError, AttributeError):
        return JsonResponse({"error": "Invalid request"}, status=400)

    while history and history[0]["role"] != "user":
        history.pop(0)
    if not history or history[-1]["role"] != "user":
        return JsonResponse({"error": "No question supplied"}, status=400)

    client_key = "chatbot-rate:" + (request.META.get("HTTP_X_FORWARDED_FOR", "").split(",")[0].strip()
                                    or request.META.get("REMOTE_ADDR", "unknown"))
    count = cache.get(client_key, 0)
    if rate_limit and count >= rate_limit:
        return JsonResponse({"error": "Too many questions, please try again later."}, status=429)
    cache.set(client_key, count + 1, 3600)

    def events():
        try:
            for event in stream(history, page_study, page_view):
                yield json.dumps(event) + "\n"
        except Exception as e:
            print(f"chatbot error: {e!r}")
            message = "The assistant is unavailable right now. Please try again later."
            if settings.DEBUG:   # show the real cause while developing; never to the public
                message += f" ({type(e).__name__}: {e})"
            yield json.dumps({"type": "error", "error": message}) + "\n"

    response = StreamingHttpResponse(events(), content_type="application/x-ndjson")
    response["Cache-Control"] = "no-cache"
    response["X-Accel-Buffering"] = "no"   # stop proxies such as nginx buffering the stream
    return response
