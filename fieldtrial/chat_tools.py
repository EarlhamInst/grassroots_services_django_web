'''
Provider-neutral tool definitions for the field trial chatbot.

Each tool has a name, a description, a JSON Schema for its arguments, a handler
and a short progress label shown to the user while it runs. The LLM backends in
chatbot.py convert these into whichever tool format their API expects.
'''

import json
import logging

from . import chat_data
from .chat_data import ChatDataError

logger = logging.getLogger(__name__)

STUDY_PARAM = {
    "type": "string",
    "description": ("The study id from a tool result, or the study's full name "
                    '(e.g. "WGIN Diversity Rothamsted Harvest 2020").'),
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
            "that year. Returns id, name, crop, years, location, field trial, programme, PI, number of "
            "plots and a Markdown link for each study."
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
        "name": "get_study_overview",
        "description": (
            "Get the details of one study: site and soil, design and layout, curator/contact, "
            "treatment factors and their levels, accessions grown, and every measured phenotype "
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
            "sorted by mean (highest first). Use this for rankings, best/worst, averages and comparisons "
            "of accessions or treatments. Accepts plain trait names; if a trait matches a few variables "
            "(e.g. yield at 85% and 100% dry matter) each one is summarised."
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
            },
            "required": ["study", "phenotype"],
            "additionalProperties": False,
        },
        "handler": lambda args: chat_data.phenotype_summary(
            args["study"], args["phenotype"], args.get("group_by") or "accession", args.get("treatment")),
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

_BY_NAME = {t["name"]: t for t in TOOLS}

# Hard limit on any single tool result sent to the model (~7K tokens)
MAX_RESULT_CHARS = 24000

_JSON_TYPES = {"string": str, "integer": int, "array": list, "object": dict}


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
        if value is not None and expected and not (isinstance(value, expected) and not isinstance(value, bool)):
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
    except (KeyError, TypeError, ValueError) as e:
        return json.dumps({"error": f"Invalid arguments for {name}: {e}"}), True
    except Exception as e:  # backend down, timeouts, unexpected data shapes
        logger.exception("chatbot tool %s failed", name)
        return json.dumps({"error": f"The Grassroots backend request failed: {e}"}), True
