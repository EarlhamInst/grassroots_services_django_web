from django.shortcuts import render
import json
import logging

from pathlib import Path
from django import forms
from django.conf import settings
from django.http import JsonResponse
import requests


# Create your views here.

from django.http import HttpResponse
from .grassroots_requests import get_all_services
from .grassroots_requests import get_service
from .grassroots_requests import search_treatment_return_ols
from .grassroots_requests import interact_backend

'''
index page
'''

ontologies = {
  "so": "http://schema.org/",
  "eo": "http://edamontology.org/",
  "efo": "http://www.ebi.ac.uk/efo/",
  "swo": "http://www.ebi.ac.uk/swo/",
  "co": "http://www.cropontology.org/terms/",

  "envo": "http://purl.obolibrary.org/obo/ENVO_",
  "agro": "http://purl.obolibrary.org/obo/AGRO_",
  "ncit": "http://purl.obolibrary.org/obo/NCIT_",
  "stato": "http://purl.obolibrary.org/obo/STATO_"
};


def index (request):
  return real_index (request, "public")


def private_index (request):
  return real_index (request, "private")

def queen_index (request):
  return real_index (request, "queen")


def real_index (request, path):
  services = []
  user = None
  service_list_json = get_all_services (request, path)
	

  if service_list_json != None:
    services_json = service_list_json ["services"]  
    
    if "user" in service_list_json:
      user = service_list_json ["user"]
      # Django doesn't like keys containing colons so add the non-colon versions of the values
      if user ["so:email"] != None:
        user ["email"] = user ["so:email"]

    for service_json in services_json:
      service = {};

      if "so:name" in service_json:
        service ["name"] = service_json ["so:name"];
  
      if "so:description" in service_json:
        service ["description"] = service_json ["so:description"];

      if "so:alternateName" in service_json:
        service ["alt_name"] = service_json ["so:alternateName"];

      try:
        if (service_json ["operation"] is not None):
           if (service_json ["operation"]["so:image"] is not None):
            service ["image"] = service_json ["operation"]["so:image"];
      except KeyError:
        print (service_json)

      
      category = service_json ["category"]

      if (category is not None):    
        if "application_category" in category:
          AddCategoryLinks (category, "application_category", service, "category");
  
        if "application_subcategory" in category:
          AddCategoryLinks (category, "application_subcategory", service, "subcategory");

#          if "so:name" in category ["application_subcategory"]:
#            name = category ["application_subcategory"] ["so:name"]
#            service ["subcategory"] = name;


        AddOntologyLinks (category, "input", service, "input");

        AddOntologyLinks (category, "output", service, "output");


      AddProviderLinks (service_json, service)

      services.append (service)        

  return render(request, 'index.html', {'private': '', 'services': services, 'user': user})



def AddProviderLinks (src, dest): 
  providers = []

  if "provider" in src  :
    provider = GetProvider (src ["provider"]);
    providers.append (provider)

  elif "providers" in src:
            
    for provider_json in providers:
      provider = GetProvider (provider_json);
      providers.append (provider)

  dest ["provider"] = providers
  
  return providers



def GetProvider (provider_json):
  provider = {}

  if "so:name" in provider_json:
    provider ["name"] = provider_json ["so:name"]
  
  if "so:description" in provider_json:
    provider ["description"] = provider_json ["so:description"]

  if "so:url" in provider_json:
    provider ["url"] = provider_json ["so:url"]

  if "so:logo" in provider_json:
    provider ["logo"] = provider_json ["so:logo"]
        
  return provider




def AddCategoryLinks (src, src_name, dest, dest_name):


  category = {}

  if src_name in src:
    i = src [src_name];

    if "so:name" in i:
      category ["name"] = i ["so:name"]
    
    if "so:description" in i:
      category ["description"] = i ["so:description"]

    if "so:sameAs" in i:
      parts = i ["so:sameAs"].split (":")
      
      if len (parts) == 2:
        prefix = ontologies [parts [0]]

        if prefix is not None:
          category ["url"] = prefix + parts [1]
    
    dest [dest_name] = category
            
  return category



def AddOntologyLinks (src, src_name, dest, dest_name):
  values = []

  if src_name in src:
    for i in src [src_name]:
      obj = {}

      if "so:name" in i:
        obj ["name"] = i ["so:name"]
      
      if "so:description" in i:
        obj ["description"] = i ["so:description"]

      if "so:sameAs" in i:
        parts = i ["so:sameAs"].split (":")
        
        if len (parts) == 2:
          prefix = ontologies [parts [0]]

          if prefix is not None:
            obj ["url"] = prefix + parts [1]
        
      values.append (obj)
  
  if (len (values) > 0):
    dest [dest_name] = values

  return values

'''
Private services index page
'''
def old_private_index(request):
  services = []
  service_list_json = get_all_services('private')

  services_list = None

  if service_list_json != None:
    services_json = service_list_json ["services"]  
  
    for i in services_json:
      s = services_json [i] 
      t = s ["@type"]

      if (t != None):
        services.append (t)

      
  return render(request, 'index.html', {'private': 'private/', 'services': services})
'''
Queen services index page
'''
def old_queen_index(request):
    return render(request, 'index.html', {'private': 'queen/'})

'''
Get all public services as a json array
'''
def index_ajax(request):
    service_list_json = get_all_services('public')
    return HttpResponse(service_list_json)

'''
Get all private services as a json array
'''
def private_index_ajax(request):
    service_list_json = get_all_services('private')
    return HttpResponse(service_list_json)


'''
Get all private services as a html table
'''
def private_index_ajax_table(request):
    service_list_json = get_all_services('private')
    return HttpResponse(service_list_json)

'''
Get all queen services as a json array
'''
def queen_index_ajax(request):
    service_list_json = get_all_services('queen')
    return HttpResponse(service_list_json)

'''
Get one named service
'''
def single_service(request, service_alt_name):
    return render(request, 'service.html', {'service_alt_name': service_alt_name, 'private': ''})

'''
Get one named private service
'''
def private_single_service(request, service_alt_name):
    return render(request, 'service.html', {'service_alt_name': service_alt_name, 'private': 'private/'})

'''
Get one named queen service
'''
def queen_single_service(request, service_alt_name):
    return render(request, 'service.html', {'service_alt_name': service_alt_name, 'private': 'queen/'})

'''
Get one named service with payload
'''
def single_service_with_payload(request, payload):
    return render(request, 'service_payload.html', {'payload': payload})

'''
Get search grassroots service with a query
'''
def single_service_search_q(request, search_q):
    return render(request, 'service_search_q.html', {'q': search_q})

'''
Get one public grassroots service with a service name
'''
def single_service_ajax(request):
    service_name = request.POST['service_name']
    service_json = get_service (request, service_name, 'public')
    return HttpResponse(service_json)

'''
Get one private grassroots service with a service name
'''
def private_single_service_ajax(request):
    service_name = request.POST['service_name']
    service_json = get_service (request, service_name, 'private')
    return HttpResponse(service_json)

'''
Get one queen grassroots service with a service name
'''
def queen_single_service_ajax(request):
    service_name = request.POST['service_name']
    service_json = get_service (request, service_name, 'queen')
    return HttpResponse(service_json)


'''
Post request from front-end to the public backend
'''
def interact_with_apache(request):
    data = request.body
    response_json = interact_backend(data, 'public')
    return HttpResponse(response_json)

'''
Post request from front-end to the private backend
'''
def private_interact_with_apache(request):
    data = request.body
    response_json = interact_backend(data, 'private')
    return HttpResponse(response_json)

'''
Post request from front-end to the queen backend
'''
def queen_interact_with_apache(request):
    data = request.body
    response_json = interact_backend(data, 'queen')
    return HttpResponse(response_json)


'''
GET request for ontology look up service for COPO
'''
def crop_ontology_search(request):
    search_string = request.GET['q']
    response_json = search_treatment_return_ols(search_string)
    return HttpResponse(response_json, content_type='application/json')

'''def get_service_metadata(request,service_alt_name):     #can reduce the functions passing in the service_alt_name?
    metadata = get_service(request,service_alt_name, 'private')
    #print(metadata["services"][0])
    return metadata["services"][0]


def get_parameters(service_metadata):
    return service_metadata["operation"]["parameter_set"]["parameters"]


def get_groups(service_metadata):
    return service_metadata["operation"]["parameter_set"].get("groups", [])


def field_name(param):
    """
    Converts Grassroots param names into safe Django field names.
    Example: "PR Name" -> "PR_Name"
    """
    return param.replace(" ", "_").replace("-", "_")


def build_field(parameter):
    label = parameter.get("so:name") or parameter["param"]
    description = parameter.get("so:description", "")
    required = parameter.get("required", False)
    readonly = parameter.get("read_only", False)
    grassroots_type = parameter.get("grassroots_type", "xsd:string")
    param_type = parameter.get("type", "string")

    value = parameter.get("current_value")
    if value in (None, "<empty>"):
        value = parameter.get("default_value")
    if value == "<empty>": #may not be neccessary
        value = ""

    attrs = {
        "class": "form-control dynamic-input",
        "title": description,
        "data-param": parameter["param"],   #remove from here
    }

    if parameter.get("refresh"):
        attrs["data-refresh"] = "true"
        #print parameter.get("refresh") and parameter.get("param")
        # get the param id for the service in data-param attrs
        # this gets sent to the frontend, then use js to get the value
        # "data-param": parameter["param"],   # include in attrs


    if readonly:
        attrs["readonly"] = "readonly"

    enum = parameter.get("enum")

    if enum:
        choices = [
            (item["value"], item.get("so:description") or item["value"])
            for item in enum
        ]

        if param_type == "string_array" or grassroots_type == "params:string_array":
            return forms.MultipleChoiceField(
                label=label,
                choices=choices,
                required=required,
                initial=value or [],
                widget=forms.SelectMultiple(attrs=attrs),
            )

        return forms.ChoiceField(
            label=label,
            choices=choices,
            required=required,
            initial=value,
            widget=forms.Select(attrs=attrs)
        )

    if grassroots_type == "xsd:boolean" or param_type == "boolean":
        return forms.BooleanField(
            label=label,
            required=False,
            initial=bool(value),
            widget=forms.CheckboxInput(attrs={
                "class": "form-check-input dynamic-input",
                "data-param": parameter["param"],
            }),  # why not (attrs=attrs)?
        )

    if param_type == "integer" or grassroots_type in {
        "params:signed_integer",
        "params:unsigned_integer",
        "params:negative_integer",
    }:
        return forms.IntegerField(
            label=label,
            required=required,
            initial=value,
            widget=forms.NumberInput(attrs=attrs),
        )

    if param_type == "number" or grassroots_type in {
        "xsd:double",
        "params:unsigned_number",
    }:
        return forms.FloatField(
            label=label,
            required=required,
            initial=value,
            widget=forms.NumberInput(attrs=attrs),
        )

    if grassroots_type == "xsd:date":
        return forms.DateField(
            label=label,
            required=required,
            initial=value,
            widget=forms.DateInput(attrs={**attrs, "type": "date"}),
        )

    if grassroots_type in {"params:large_string", "params:fasta"}:
        return forms.CharField(
            label=label,
            required=required,
            initial=value or "",
            widget=forms.Textarea(attrs={**attrs, "rows": 5}),
        )

    if grassroots_type in {"params:json", "params:json_array", "params:tabular"}:
        initial = json.dumps(value or {}, indent=2)
        return forms.CharField(
            label=label,
            required=required,
            initial=initial,
            widget=forms.Textarea(attrs={**attrs, "rows": 6}),
        )

    return forms.CharField(
        label=label,
        required=required,
        initial=value or "",
        widget=forms.TextInput(attrs=attrs),
    )


def repeatable_group_details(service_metadata):
    """Return repeatable groups and their parameters in metadata order."""
    parameters = get_parameters(service_metadata)
    details = []

    for group_index, group in enumerate(get_groups(service_metadata)):
        if not group.get("repeatable", False):
            continue

        group_name = group.get("so:name", "")
        group_parameters = [
            parameter for parameter in parameters
            if parameter.get("group") == group_name
        ]
        if group_parameters:
            details.append((group_index, group, group_parameters))

    return details


def repeated_field_name(group_index, repeat_index, parameter):
    return "group_{}_{}_{}".format(
        group_index,
        repeat_index,
        field_name(parameter["param"]),
    )


def repeated_parameter(parameter, repeat_index):
    """Make one scalar parameter definition from a repeated backend value."""
    repeated = parameter.copy()

    for value_key in ("current_value", "default_value"):
        value = parameter.get(value_key)
        if isinstance(value, list):
            repeated[value_key] = value[repeat_index] if repeat_index < len(value) else None

    # Grassroots uses string_array for repeated string parameters.  Each form
    # row is one string; build_submission_payload combines the rows again.
    if repeated.get("grassroots_type") == "params:string_array":
        repeated["grassroots_type"] = "xsd:string"
        repeated["type"] = "string"

    return repeated


def repeat_counts(service_metadata, data=None):
    counts = {}

    for group_index, group, parameters in repeatable_group_details(service_metadata):
        count_key = "group_{}_count".format(group_index)
        if data is not None:
            try:
                # Limit the number of dynamically-created fields from a POST.
                count = min(max(int(data.get(count_key, 1)), 1), 100)
            except (TypeError, ValueError):
                count = 1
        else:
            lengths = [
                len(parameter.get("current_value"))
                for parameter in parameters
                if isinstance(parameter.get("current_value"), list)
            ]
            count = max(lengths or [1])
        counts[group_index] = count

    return counts


def build_dynamic_form(service_metadata, data=None, initial_values=None):  #remove initial_values later
    fields = {}
    parameters = get_parameters(service_metadata)
    repeatable_details = repeatable_group_details(service_metadata)
    repeated_parameters = {
        id(parameter)
        for _, _, group_parameters in repeatable_details
        for parameter in group_parameters
    }
    counts = repeat_counts(service_metadata, data)

    for parameter in parameters:
        if id(parameter) not in repeated_parameters:
            fields[field_name(parameter["param"])] = build_field(parameter)

    for group_index, group, group_parameters in repeatable_details:
        for repeat_index in range(counts[group_index]):
            for parameter in group_parameters:
                fields[repeated_field_name(group_index, repeat_index, parameter)] = build_field(
                    repeated_parameter(parameter, repeat_index)
                )

    DynamicServiceForm = type(
        "DynamicProgrammeForm",
        (forms.Form,),
        fields,
    )

    form = DynamicServiceForm(data=data)
    form.repeat_counts = counts
    form.parameter_layout = build_parameter_layout(service_metadata, form, counts)
    return form


def build_parameter_layout(service_metadata, form, counts):
    """Build template-friendly groups containing bound Django fields."""
    parameters = get_parameters(service_metadata)
    grouped_parameter_ids = set()
    groups = []

    for group_index, group in enumerate(get_groups(service_metadata)):
        group_name = group.get("so:name", "")
        group_parameters = [
            parameter for parameter in parameters
            if parameter.get("group") == group_name
        ]
        if not group_parameters:
            continue

        grouped_parameter_ids.update(id(parameter) for parameter in group_parameters)
        is_repeatable = group.get("repeatable", False)
        entries = []
        entry_count = counts.get(group_index, 1) if is_repeatable else 1

        for repeat_index in range(entry_count):
            if is_repeatable:
                names = [
                    repeated_field_name(group_index, repeat_index, parameter)
                    for parameter in group_parameters
                ]
            else:
                names = [field_name(parameter["param"]) for parameter in group_parameters]
            entries.append({"index": repeat_index, "fields": [form[name] for name in names]})

        groups.append({
            "index": group_index,
            "name": group_name,
            "repeatable": is_repeatable,
            "count": entry_count,
            "entries": entries,
        })

    ungrouped = [
        form[field_name(parameter["param"])]
        for parameter in parameters
        if id(parameter) not in grouped_parameter_ids
    ]
    return {"groups": groups, "ungrouped": ungrouped}


def cast_value(value, parameter):
    grassroots_type = parameter.get("grassroots_type", "xsd:string")
    param_type = parameter.get("type", "string")

    if value in ("", None):
        return None

    if param_type == "integer":
        return int(value)

    if param_type == "number":
        return float(value)

    if param_type == "boolean":
        return bool(value)

    if grassroots_type in {"params:json", "params:json_array", "params:tabular"}:
        if isinstance(value, str):
            return json.loads(value)
        return value

    if hasattr(value, "isoformat"):
        return value.isoformat()

    return value


def build_submission_payload(service_metadata, cleaned_data, counts=None):
    parameters = []
    repeated = {
        id(parameter): (group_index, group_parameters)
        for group_index, group, group_parameters in repeatable_group_details(service_metadata)
        for parameter in group_parameters
    }
    counts = counts or repeat_counts(service_metadata)

    for parameter in get_parameters(service_metadata):
        param = parameter["param"]
        repeated_detail = repeated.get(id(parameter))

        if repeated_detail:
            group_index, _ = repeated_detail
            current_value = [
                cast_value(
                    cleaned_data.get(repeated_field_name(group_index, repeat_index, parameter)),
                    repeated_parameter(parameter, repeat_index),
                )
                for repeat_index in range(counts[group_index])
            ]
        else:
            current_value = cast_value(
                cleaned_data.get(field_name(param)),
                parameter,
            )

        parameters.append({
            "param": param,
            "current_value": current_value,
        })

    return {
        "services": [
            {
                "start_service": True,
                "so:alternateName": service_metadata["so:alternateName"],
                "parameter_set": {
                    "level": "all",
                    "parameters": parameters,
                },
            }
        ]
    }


def submit_to_backend(payload):
    response = requests.post(
        settings.PRIVATE_SERVER_URL,
        data=json.dumps(payload),
        headers={"Content-Type": "application/json"},
        timeout=60,
    )
    response.raise_for_status()
    return response.json()

    

def service_form_view(request,service_alt_name):
    service_metadata = get_service_metadata(request,service_alt_name)

    service_metadata["service_name"] = service_metadata.get("so:name", "")
    service_metadata["description"] = service_metadata.get("so:description", "")
    service_metadata["service_alt_name"] = service_alt_name;
    print('Service Metadata')

    if request.method == "POST":
        form = build_dynamic_form(service_metadata, data=request.POST) #do we need data?

        if form.is_valid():
            payload = build_submission_payload(
                service_metadata,
                form.cleaned_data,  #object with fields and values to be submitted
                form.repeat_counts,
            )
            result = submit_to_backend(payload)

            #renders the response on the same POST request. It does not cause the browser to make a new GET request.
            #So Django is returning service_form.html, but the browser URL/request remains the POST request.
            return render(
                request,
                "service_form.html",
                {
                    "form": form,
                    "service": service_metadata,
                    "payload": json.dumps(payload, indent=2),
                    "result": result,
                },
            )

            #return redirect("service_form_success")
    else:
        form = build_dynamic_form(service_metadata) #form initial load

    return render(
        request,
        "service_form.html",
        {
            "form": form,
            "service": service_metadata,
        },
    )


def service_autopopulate_view(request):
    """
    Called when the Param Id / Load Service field changes.

    It sends a refresh request to the backend and returns the updated
    parameter values so the browser can fill the rest of the form.
    """
    paramID = request.GET.get("paramID")
    service_alt_name = request.GET['service_alt_name']
    paramName = request.GET.get("paramName")
    #print("service_alt_name "+str(service_alt_name))


    if not paramID or paramID == "<empty>":
        return JsonResponse({"values": {}})

    service_metadata = get_service_metadata(request,service_alt_name) #get service name

    refresh_payload = {
        "services": [
            {
                "refresh_service": True,
                "so:alternateName": service_metadata["so:alternateName"],
                "parameter_set": {
                    "level": "all",
                    "parameters": [
                        {
                            "param": paramName,
                            "current_value": paramID,
                        }
                    ],
                },
            }
        ]
    }

    refreshed = submit_to_backend(refresh_payload)

    refreshed_service = refreshed["services"][0]
    refreshed_parameters = refreshed_service["operation"]["parameter_set"]["parameters"]

    values = {}

    for parameter in refreshed_parameters:
        param = parameter["param"]
        value = parameter.get("current_value")

        if value in (None, "<empty>"):
            value = parameter.get("default_value")

        if value != "<empty>":
            values[field_name(param)] = value

    return JsonResponse({"values": values})
'''
