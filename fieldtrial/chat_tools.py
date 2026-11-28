'''
Provider-neutral tool definitions for the field trial chatbot.

Each tool has a name, a description, a JSON Schema for its arguments and a
handler. The LLM backends in chatbot.py convert these into whichever tool
format their API expects.
'''

import json
import logging

from . import chat_data
from .chat_data import ChatDataError

logger = logging.getLogger(__name__)


TOOLS = [
    {
        "name": "search_studies",
        "description": (
            "Keyword search for field trial studies. Returns id, name, crop, years, location, "
            "field trial, programme, PI, number of plots and a page link for each matching study."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "keywords": {
                    "type": "string",
                    "description": 'Free-text search terms, e.g. "wheat nitrogen Rothamsted 2020".',
                },
                "max_results": {
                    "type": "integer",
                    "description": "Maximum number of studies to return (1-100, default 10).",
                },
            },
            "required": ["keywords"],
            "additionalProperties": False,
        },
        "handler": lambda args: chat_data.search_studies(
            args["keywords"], args.get("max_results") or 10),
    },
    {
        "name": "get_study_overview",
        "description": (
            "Get the details of one study: site and soil, design and layout, curator/contact, "
            "treatment factors and their levels, accessions grown, and every measured phenotype "
            "with its trait description, unit and summary statistics (n, min, max, mean, sd)."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "study_id": {"type": "string", "description": "The study id, as returned by search_studies."},
            },
            "required": ["study_id"],
            "additionalProperties": False,
        },
        "handler": lambda args: chat_data.study_overview(args["study_id"]),
    },
    {
        "name": "get_phenotype_summary",
        "description": (
            "Summarise one phenotype in a study across plots, grouped and sorted by mean "
            "(highest first). Use this to compare accessions or treatments."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "study_id": {"type": "string", "description": "The study id."},
                "phenotype": {
                    "type": "string",
                    "description": (
                        'Phenotype variable name from get_study_overview (e.g. "GrnYld85_Fh_tha"), '
                        'or a trait name such as "harvest index" if it is unambiguous.'
                    ),
                },
                "group_by": {
                    "type": "string",
                    "enum": ["accession", "treatment", "accession_and_treatment", "none"],
                    "description": 'How to group plots (default "accession").',
                },
            },
            "required": ["study_id", "phenotype"],
            "additionalProperties": False,
        },
        "handler": lambda args: chat_data.phenotype_summary(
            args["study_id"], args["phenotype"], args.get("group_by") or "accession"),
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
                "study_id": {"type": "string", "description": "The study id."},
                "phenotypes": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Only include these phenotype variables (default: all).",
                },
                "accession": {
                    "type": "string",
                    "description": "Only plots of this accession (case-insensitive exact match).",
                },
                "treatment": {
                    "type": "string",
                    "description": 'Only plots with this treatment label, e.g. "N200".',
                },
                "limit": {
                    "type": "integer",
                    "description": "Maximum number of plots to return (1-300, default 50). Large results are cut short.",
                },
            },
            "required": ["study_id"],
            "additionalProperties": False,
        },
        "handler": lambda args: chat_data.plot_data(
            args["study_id"], args.get("phenotypes"), args.get("accession"),
            args.get("treatment"), args.get("limit") or 50),
    },
]

_BY_NAME = {t["name"]: t for t in TOOLS}


def run_tool(name, args):
    '''Run a tool and return (result_json_string, is_error).'''
    tool = _BY_NAME.get(name)
    if tool is None:
        return json.dumps({"error": f"Unknown tool '{name}'"}), True
    if not isinstance(args, dict):
        return json.dumps({"error": "Tool arguments must be a JSON object"}), True
    try:
        return json.dumps(tool["handler"](args), default=str), False
    except ChatDataError as e:
        return json.dumps({"error": str(e)}), True
    except (KeyError, TypeError, ValueError) as e:
        return json.dumps({"error": f"Invalid arguments for {name}: {e}"}), True
    except Exception as e:  # backend down, timeouts, unexpected data shapes
        logger.exception("chatbot tool %s failed", name)
        return json.dumps({"error": f"The Grassroots backend request failed: {e}"}), True
