'''
The chatbot's only connection to Grassroots, and it is read-only.

Every request the chatbot makes is built here and checked by _send() before it leaves
Django. A request is refused unless:

  - it goes to the chatbot's configured backend (CHATBOT["GRASSROOTS_URL"], default
    SERVER_URL), which must not be the private or queen (submission/admin) backend,
  - it runs only the search services listed in READ_ONLY_SERVICES,
  - every parameter is one of that service's search parameters, with a value of the
    expected type, and
  - it has no other keys (no "operations", user details, configuration, etc.).

No credentials, cookies or user details are ever sent, and redirects are not followed.
So even a misbehaving model (or a prompt injection in the data) can at most read
public field trial data: the tools only pass the model's text as search values, and
anything else is stopped here.

Never call the Grassroots backend from the other chat modules (directly, or through
grassroots_fieldtrial_requests or service.grassroots_requests): use
the functions below, so this stays the single, checked route to the backend.
'''

import json
import logging

import requests
from django.conf import settings

logger = logging.getLogger(__name__)


class ReadOnlyViolation(Exception):
    '''A request that is not a known read-only search was about to be sent.'''


TIMEOUT = 120   # seconds

_ANY_TEXT = str
_FLAG = bool
_NUMBER = int

# Service name -> {parameter name: allowed value type, or a set of allowed values}
READ_ONLY_SERVICES = {
    "Search Field Trials": {
        "FT Keyword Search": _ANY_TEXT,
        "FT Study Facet": _FLAG,
        "FT Results Page Number": _NUMBER,
        "FT Results Page Size": _NUMBER,
        "ST Search Studies": _FLAG,
        "Get all studies": _FLAG,
        "ST Id": _ANY_TEXT,
        "The level of data to get for matching Studies": {"Metadata", "Full", "IDs"},
        "ST Search Study Accessions": _ANY_TEXT,
        "ST Search Study Phenotypes": list,
    },
    "Search Grassroots": {
        "SS Keyword Search": _ANY_TEXT,
        "SS Facet": {"Measured Variable"},
        "SS Results Page Number": _NUMBER,
        "SS Results Page Size": _NUMBER,
    },
}
_LEVELS = {"simple", "advanced", "wizard"}
_PARAM_KEYS = {"param", "current_value", "group"}
_PHENOTYPE_KEYS = {"name", "min", "max"}


def backend_url():
    '''The backend the chatbot reads from; never the private or queen backend.'''
    url = (getattr(settings, "CHATBOT", None) or {}).get("GRASSROOTS_URL") or settings.SERVER_URL
    blocked = {getattr(settings, name, None) for name in ("PRIVATE_SERVER_URL", "QUEEN_SERVER_URL")} - {None, ""}
    normalised = url.rstrip("/").lower()
    if normalised in {b.rstrip("/").lower() for b in blocked} or "private_backend" in normalised or "queen" in normalised:
        raise ReadOnlyViolation(f"The chatbot may only use a public, read-only backend, not {url}")
    return url


def _check_value(service, name, value):
    allowed = READ_ONLY_SERVICES[service][name]
    if isinstance(allowed, set):
        ok = value in allowed
    elif allowed is _NUMBER:
        ok = isinstance(value, int) and not isinstance(value, bool)
    elif allowed is list:   # phenotype criteria: [{"name": str, "min": number, "max": number}]
        ok = all(isinstance(p, dict) and set(p) <= _PHENOTYPE_KEYS and isinstance(p.get("name"), str)
                 and all(isinstance(p[k], (int, float)) and not isinstance(p[k], bool)
                         for k in ("min", "max") if k in p)
                 for p in value) if isinstance(value, list) else False
    else:
        ok = isinstance(value, allowed)
    if not ok:
        raise ReadOnlyViolation(f"Value not allowed for '{name}' in {service}: {value!r}")


def check_read_only(request):
    '''Raise ReadOnlyViolation unless request only runs allowed search services.'''
    if not isinstance(request, dict) or set(request) != {"services"}:
        raise ReadOnlyViolation("A request may only contain 'services'")
    services = request["services"]
    if not isinstance(services, list) or len(services) != 1:
        raise ReadOnlyViolation("A request must run exactly one service")
    for service in services:
        if not isinstance(service, dict) or not set(service) <= {"so:name", "start_service", "parameter_set"}:
            raise ReadOnlyViolation("Unexpected keys in service request")
        name = service.get("so:name")
        if name not in READ_ONLY_SERVICES:
            raise ReadOnlyViolation(f"Service '{name}' is not a read-only search service")
        if service.get("start_service") is not True:
            raise ReadOnlyViolation("Only starting a search service is allowed")
        pset = service.get("parameter_set")
        if not isinstance(pset, dict) or not set(pset) <= {"level", "parameters"} or pset.get("level") not in _LEVELS:
            raise ReadOnlyViolation("Unexpected parameter set")
        params = pset.get("parameters")
        if not isinstance(params, list) or not params:
            raise ReadOnlyViolation("Missing parameters")
        for p in params:
            if not isinstance(p, dict) or not set(p) <= _PARAM_KEYS or "param" not in p:
                raise ReadOnlyViolation("Unexpected parameter format")
            if p["param"] not in READ_ONLY_SERVICES[name]:
                raise ReadOnlyViolation(f"Parameter '{p['param']}' is not allowed for {name}")
            _check_value(name, p["param"], p.get("current_value"))


def _send(request):
    '''Check that request is a read-only search, then send it. Returns the JSON text.'''
    try:
        check_read_only(request)
    except ReadOnlyViolation:
        logger.error("chatbot blocked a Grassroots request that is not read-only: %s",
                     json.dumps(request)[:2000])
        raise
    res = requests.post(backend_url(), data=json.dumps(request), timeout=TIMEOUT,
                        allow_redirects=False, headers={"Content-Type": "application/json"})
    res.raise_for_status()
    return json.dumps(res.json())


def _search_field_trials(level, parameters):
    return _send({"services": [{
        "so:name": "Search Field Trials",
        "start_service": True,
        "parameter_set": {"level": level, "parameters": parameters},
    }]})


# --- The read-only requests the chatbot uses ---------------------------------------------

def all_studies_metadata():
    '''Every study at Metadata level.'''
    return _search_field_trials("advanced", [
        {"param": "ST Search Studies", "current_value": True, "group": "Studies"},
        {"param": "Get all studies", "current_value": True, "group": "Studies"},
        {"param": "The level of data to get for matching Studies", "current_value": "Metadata", "group": "Studies"},
        {"param": "FT Results Page Number", "current_value": 0},
        {"param": "FT Results Page Size", "current_value": 500},
    ])


def search_studies(keywords):
    '''Keyword search over studies.'''
    return _search_field_trials("simple", [
        {"param": "FT Keyword Search", "current_value": keywords},
        {"param": "FT Study Facet", "current_value": True},
        {"param": "FT Results Page Number", "current_value": 0},
        {"param": "FT Results Page Size", "current_value": 500},
    ])


def get_study(study_id):
    '''One study with all its data (plots, phenotype definitions).'''
    return _search_field_trials("advanced", [
        {"param": "ST Id", "current_value": study_id},
        {"param": "The level of data to get for matching Studies", "current_value": "Full"},
        {"param": "ST Search Studies", "current_value": True},
    ])


def search_studies_wizard(accession=None, phenotypes=None):
    '''Studies by accession and/or measured phenotypes, as the study search wizard does.
    accession: a single accession name (matched exactly, case-insensitively)
    phenotypes: [{"name": variable_name, "min": number, "max": number}], min and max optional;
        a study matches if it has ANY of them (min/max compare with the study's min and max)
    Both given: a study must match the accession and the phenotypes.'''
    parameters = []
    if accession:
        parameters.append({"param": "ST Search Study Accessions", "current_value": accession})
    if phenotypes:
        parameters.append({"param": "ST Search Study Phenotypes", "current_value": phenotypes})
    parameters.append({"param": "The level of data to get for matching Studies", "current_value": "Metadata"})
    return _search_field_trials("wizard", parameters)


def search_measured_variables(keyword="", page_size=5000):
    '''Measured variables (trait, measurement, unit) from the "Search Grassroots" service.
    An empty keyword returns every variable in the ontologies.'''
    return _send({"services": [{
        "so:name": "Search Grassroots",
        "start_service": True,
        "parameter_set": {"level": "simple", "parameters": [
            {"param": "SS Keyword Search", "current_value": keyword},
            {"param": "SS Facet", "current_value": "Measured Variable"},
            {"param": "SS Results Page Number", "current_value": 0},
            {"param": "SS Results Page Size", "current_value": page_size},
        ]},
    }]})
