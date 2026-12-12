'''
Provider-neutral tool definitions for the field trial chatbot.

Each tool has a name, a description, a JSON Schema for its arguments, a handler
and a short progress label shown to the user while it runs. The LLM backends in
chatbot.py convert these into whichever tool format their API expects.
'''

import json
import logging

from . import chat_data
from .chat_backend import ReadOnlyViolation
from .chat_data import ChatDataError

logger = logging.getLogger(__name__)

STUDY_PARAM = {
    "type": "string",
    "description": ("The study id from a tool result, or the study's full name "
                    "as a tool result or the user gave it. Never guess a study the user did not mention."),
}


def _quoted(value, limit=60):
    text = str(value or "").strip()
    return f"“{text[:limit]}{'…' if len(text) > limit else ''}”"


TOOLS = [
    {
        "name": "search_studies",
        "description": (
            "Find field trial studies by keyword and/or by crop, location and harvest year. A study "
            "matches the keywords if it contains ANY of them (not all), so results are ranked best match "
            "first and can include loosely related studies; check each study's description. For questions "
            "about where, when or what crop, use the filters (with or without keywords): e.g. location "
            '"Rothamsted" and harvest_year 2020 with no keywords lists exactly the studies harvested there '
            "that year. Returns id, name, crop, harvest year, location, a short description and a Markdown "
            "link for each study; get_study_overview gives a study's programme, PI and other details."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "keywords": {
                    "type": "string",
                    "description": 'Free-text search terms, e.g. "nitrogen" or "Watkins". Leave empty to filter all studies.',
                },
                "crop": {
                    "type": "string",
                    "description": 'Only studies whose crop contains this text, e.g. "wheat".',
                },
                "location": {
                    "type": "string",
                    "description": ('Only studies whose site name, locality, region or country contains this '
                                    'text, e.g. "Rothamsted", "Norfolk" or "Church Farm".'),
                },
                "harvest_year": {
                    "type": "integer",
                    "description": "Only studies harvested in this year.",
                },
                "max_results": {
                    "type": "integer",
                    "description": "Maximum number of studies to return (1-100, default 10).",
                },
            },
            "required": [],
            "additionalProperties": False,
        },
        "handler": lambda args: chat_data.search_studies(
            args.get("keywords") or "", args.get("max_results") or 10,
            args.get("crop"), args.get("location"), args.get("harvest_year")),
        "progress": lambda args: "Searching studies" + "".join([
            f" for {_quoted(args['keywords'])}" if args.get("keywords") else "",
            f" of {args['crop']}" if args.get("crop") else "",
            f" at {args['location']}" if args.get("location") else "",
            f", harvested {args['harvest_year']}" if args.get("harvest_year") else "",
        ]),
    },
    {
        "name": "find_studies",
        "description": (
            "Find studies that grew particular accessions (varieties/lines) and/or measured particular "
            "phenotypes (measured variables), optionally only where all of a study's values for a variable lie within a "
            "min/max range. Every criterion must match. Returns each study with its statistics "
            "(n, min, max, mean, sd) for the requested variables. A phenotype can be an exact variable "
            "name (e.g. GrnYld85_Fh_tha) or a trait name (e.g. \"harvest index\", \"grain yield\"), which "
            "matches any of that trait's variables. Use this for questions like 'which studies "
            "grew Paragon', 'which studies measured harvest index', or 'studies where grain yield "
            "stayed above 8 t/ha'."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "accessions": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": 'Accession names, e.g. ["Paragon"]. Studies must contain all of them.',
                },
                "phenotypes": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "name": {"type": "string", "description": 'Variable name (e.g. "GrnYld85_Fh_tha") or trait name (e.g. "grain yield").'},
                            "min": {"type": "number", "description": "Only studies whose lowest value is at least this."},
                            "max": {"type": "number", "description": "Only studies whose highest value is at most this."},
                        },
                        "required": ["name"],
                        "additionalProperties": False,
                    },
                    "description": "Measured variables the studies must include, each with an optional range.",
                },
                "max_results": {
                    "type": "integer",
                    "description": "Maximum number of studies to return (1-100, default 20).",
                },
            },
            "required": [],
            "additionalProperties": False,
        },
        "handler": lambda args: chat_data.find_studies(
            args.get("accessions"), args.get("phenotypes"), args.get("max_results") or 20),
        "progress": lambda args: "Finding studies" + "".join([
            f" with {', '.join(args['accessions'])}" if args.get("accessions") else "",
            (" that measured " + ", ".join(p.get("name", "?") for p in args["phenotypes"] if isinstance(p, dict)))
            if args.get("phenotypes") else "",
        ]),
    },
    {
        "name": "list_measured_variables",
        "description": (
            "List the measured variables (phenotypes) used across all studies, with each one's trait name, unit and "
            "how many studies measured it, optionally filtered by text in the variable or trait name "
            "(e.g. \"yield\" or \"protein\"). It does NOT return studies: only use it when asked which "
            "phenotypes, traits or variables exist. To find studies that measured a trait, call find_studies with "
            "the trait name directly."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "contains": {
                    "type": "string",
                    "description": 'Only variables whose name or trait matches this text, e.g. "yield".',
                },
                "max_results": {
                    "type": "integer",
                    "description": "Maximum number of variables to return (default 60).",
                },
            },
            "required": [],
            "additionalProperties": False,
        },
        "handler": lambda args: chat_data.list_measured_variables(
            args.get("contains"), args.get("max_results") or 60),
        "progress": lambda args: "Looking up measured variables"
            + (f" matching {_quoted(args['contains'])}" if args.get("contains") else ""),
    },
    {
        "name": "get_study_overview",
        "description": (
            "Get the details of one study: site and soil, design and layout, curator/contact, "
            "treatment factors and their levels, accessions grown, and every phenotype (measured variable) "
            "with its trait description, unit and summary statistics (n, min, max, mean, sd). "
            "Not needed before get_phenotype_summary or get_plot_data."
        ),
        "parameters": {
            "type": "object",
            "properties": {"study": STUDY_PARAM},
            "required": ["study"],
            "additionalProperties": False,
        },
        "handler": lambda args: chat_data.study_overview(args["study"]),
        "progress": lambda args: f"Reading study {_quoted(args.get('study'))}",
    },
    {
        "name": "get_phenotype_summary",
        "description": (
            "Summarise a measured trait in a study across plots: n, mean, min, max and sd per group, "
            "sorted by mean, highest first (or lowest first). Returns the top `limit` groups (default 10) "
            "and the total number of groups. Use this for rankings, best/worst, averages and comparisons "
            "of accessions or treatments. Accepts plain trait names; if a trait matches several variables "
            "(e.g. yield at 85% and 100% dry matter) the one with the most values is summarised and the "
            "others are listed."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "study": STUDY_PARAM,
                "phenotype": {
                    "type": "string",
                    "description": ('Trait or variable name, e.g. "grain yield", "harvest index" or '
                                    '"GrnYld85_Fh_tha".'),
                },
                "group_by": {
                    "type": "string",
                    "enum": ["accession", "treatment", "accession_and_treatment", "none"],
                    "description": 'How to group plots (default "accession").',
                },
                "treatment": {
                    "type": "string",
                    "description": ('Only include plots with this treatment level, as a label or value, '
                                    'e.g. "N200" or "200kg N/ha".'),
                },
                "limit": {
                    "type": "integer",
                    "description": "How many groups to return (1-150, default 10). Use more only when asked for a full list.",
                },
                "order": {
                    "type": "string",
                    "enum": ["highest", "lowest"],
                    "description": 'Return the highest means first (default) or the lowest, e.g. for "worst" or "least".',
                },
                "all_variables": {
                    "type": "boolean",
                    "description": "Summarise every variable the trait matches, not just the most recorded one (default false).",
                },
            },
            "required": ["study", "phenotype"],
            "additionalProperties": False,
        },
        "handler": lambda args: chat_data.phenotype_summary(
            args["study"], args["phenotype"], args.get("group_by") or "accession", args.get("treatment"),
            args.get("limit") or 10, args.get("order") or "highest", bool(args.get("all_variables"))),
        "progress": lambda args: (
            f"Summarising {_quoted(args.get('phenotype'))}"
            + (f" at {args['treatment']}" if args.get("treatment") else "")),
    },
    {
        "name": "get_plot_data",
        "description": (
            "Get individual plot records for a study: position (row/column), replicate, accession, "
            "treatment labels, dates and observed values. Discarded plots are excluded. Only for when "
            "individual plot values are asked for; for rankings or averages use get_phenotype_summary."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "study": STUDY_PARAM,
                "phenotypes": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Only include these traits or variables (default: all).",
                },
                "accession": {
                    "type": "string",
                    "description": "Only plots of this accession (case-insensitive exact match).",
                },
                "treatment": {
                    "type": "string",
                    "description": 'Only plots with this treatment level, e.g. "N200".',
                },
                "limit": {
                    "type": "integer",
                    "description": "Maximum number of plots to return (1-300, default 50). Large results are cut short.",
                },
            },
            "required": ["study"],
            "additionalProperties": False,
        },
        "handler": lambda args: chat_data.plot_data(
            args["study"], args.get("phenotypes"), args.get("accession"),
            args.get("treatment"), args.get("limit") or 50),
        "progress": lambda args: "Fetching plot data"
            + (f" for {args['accession']}" if args.get("accession") else ""),
    },
]

# Tools that act on the web page the user is looking at, offered only on that kind of page.
# page_handler(study_id, args) returns (result, page_action or None); the page action is sent
# to the browser, which carries it out (see chat.js).
PAGE_TOOLS = {
    "plots": [
        {
            "name": "highlight_plots",
            "description": (
                "Highlight plots in the plot layout on the page the user is looking at, exactly as if "
                "they had typed the accessions into the page's plot search box: every plot whose accession "
                "contains any of the given texts (case-insensitive) is highlighted. Use it when the user asks "
                "to show, find, highlight or locate plots of one or more accessions, e.g. 'show me the plots "
                "with Champion' or 'highlight RIL116 and Garcia'. When several accessions are asked for, pass "
                "them all in one call: each call replaces the previous highlighting. Returns how many plots "
                "were highlighted and which accessions matched. Call it with no accessions to clear the "
                "highlighting."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "accessions": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": 'Accession names or parts of them, e.g. ["RIL116", "Garcia"]. '
                                       "Leave out to clear.",
                    },
                },
                "required": [],
                "additionalProperties": False,
            },
            "page_handler": lambda study_id, args: _highlight_plots(study_id, _accessions(args)),
            "progress": lambda args: (f"Highlighting plots with {', '.join(_quoted(a) for a in _accessions(args))}"
                                      if _accessions(args) else "Clearing the highlighted plots"),
        },
    ],
}


def _accessions(args):
    """The accessions to highlight: a list, or a comma-separated string, without blanks or repeats."""
    value = args.get("accessions")
    if isinstance(value, str):
        value = value.split(",")
    terms, seen = [], set()
    for a in value or []:
        a = str(a).replace(",", " ").strip()
        if a and a.lower() not in seen:
            seen.add(a.lower())
            terms.append(a)
    return terms


def _highlight_plots(study_id, accessions):
    # the page's search box treats commas as "or"
    text = ", ".join(accessions)
    action = {"type": "page_action", "action": "search_plots", "text": text}
    if not text:
        return {"highlighting": "cleared"}, action
    result = chat_data.match_plots(study_id, text)
    return result, (action if result["highlighted_plots"] else None)


def tools_for(page_view=None):
    '''The tools the model can use, including those for the page the user is on.'''
    return TOOLS + PAGE_TOOLS.get(page_view, [])


_BY_NAME = {t["name"]: t for t in TOOLS + [t for tools in PAGE_TOOLS.values() for t in tools]}

# Hard limit on any single tool result sent to the model (~7K tokens)
MAX_RESULT_CHARS = 24000

_JSON_TYPES = {"string": str, "integer": int, "number": (int, float), "array": list, "object": dict,
               "boolean": bool}


def _validate(tool, args):
    '''Check required arguments and basic types; tool inputs may arrive unvalidated when streamed.'''
    schema = tool["parameters"]
    missing = [k for k in schema.get("required", []) if args.get(k) in (None, "")]
    if missing:
        return f"Missing required argument(s): {', '.join(missing)}"
    for key, value in args.items():
        spec = schema["properties"].get(key)
        if spec is None:
            return f"Unknown argument '{key}'"
        expected = _JSON_TYPES.get(spec.get("type"))
        # bool is a subclass of int: accept it only where the schema asks for a boolean
        is_bool_ok = isinstance(value, bool) == (spec.get("type") == "boolean")
        if value is not None and expected and not (isinstance(value, expected) and is_bool_ok):
            return f"Argument '{key}' must be of type {spec['type']}"
    return None


def describe_call(name, args):
    '''Short, user-facing description of a tool call, e.g. 'Searching studies for "wheat"'.'''
    tool = _BY_NAME.get(name)
    try:
        return tool["progress"](args if isinstance(args, dict) else {})
    except Exception:
        return "Looking up field trial data"


def run_tool(name, args):
    '''Run a tool and return (result_json_string, is_error).'''
    tool = _BY_NAME.get(name)
    if tool is None:
        return json.dumps({"error": f"Unknown tool '{name}'"}), True
    if not isinstance(args, dict):
        return json.dumps({"error": "Tool arguments must be a JSON object"}), True
    problem = _validate(tool, args)
    if problem:
        return json.dumps({"error": f"Invalid arguments for {name}: {problem}"}), True
    try:
        result = json.dumps(tool["handler"](args), default=str)
        if len(result) > MAX_RESULT_CHARS:
            # Should not happen (each tool bounds its own output); never overflow the model's context
            logger.warning("chatbot tool %s returned %d chars; truncating", name, len(result))
            result = result[:MAX_RESULT_CHARS] + ' ... [result truncated: ask for less, e.g. use filters]'
        return result, False
    except ChatDataError as e:
        return json.dumps({"error": str(e)}), True
    except ReadOnlyViolation:
        # chat_backend refused a request that was not a read-only search (already logged)
        return json.dumps({"error": "That request was blocked: the assistant can only read Grassroots data, "
                                    "never change it."}), True
    except (KeyError, TypeError, ValueError) as e:
        return json.dumps({"error": f"Invalid arguments for {name}: {e}"}), True
    except Exception as e:  # backend down, timeouts, unexpected data shapes
        logger.exception("chatbot tool %s failed", name)
        return json.dumps({"error": f"The Grassroots backend request failed: {e}"}), True


def run_page_tool(name, args, study_id, page_view):
    '''Run any tool for a question asked on a page: returns (result_json_string, is_error, page_action).
    Page tools only run on their own kind of page, for the study that page shows.'''
    tool = _BY_NAME.get(name)
    if tool is None or "page_handler" not in tool:
        content, is_error = run_tool(name, args)
        return content, is_error, None
    if not study_id or tool not in PAGE_TOOLS.get(page_view, []):
        return json.dumps({"error": f"'{name}' can only be used on the page it belongs to"}), True, None
    if not isinstance(args, dict):
        return json.dumps({"error": "Tool arguments must be a JSON object"}), True, None
    problem = _validate(tool, args)
    if problem:
        return json.dumps({"error": f"Invalid arguments for {name}: {problem}"}), True, None
    try:
        result, action = tool["page_handler"](study_id, args)
        return json.dumps(result, default=str), False, action
    except ChatDataError as e:
        return json.dumps({"error": str(e)}), True, None
    except Exception as e:
        logger.exception("chatbot page tool %s failed", name)
        return json.dumps({"error": f"The Grassroots backend request failed: {e}"}), True, None
