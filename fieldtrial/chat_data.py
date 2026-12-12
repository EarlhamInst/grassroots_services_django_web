'''
Compact, LLM-friendly views of Grassroots field trial data.

The backend returns very large JSON documents (a single study with its plots
can be several MB). These functions fetch the data with the existing request
helpers and reduce it to the fields needed to answer questions, so they can be
handed to a language model as tool results.

Nothing in here depends on the Claude API, so the same functions can be reused
by other front ends (e.g. an MCP server).
'''

import difflib
import json
import re
import statistics
import time
from functools import lru_cache

from . import chat_backend as grassroots   # read-only: the chatbot's only route to Grassroots


# STATO ontology codes used by the backend for phenotype statistics
STATO_KEYS = {
    "stato:0000088": "n",
    "stato:0000150": "min",
    "stato:0000151": "max",
    "stato:0000401": "mean",
    "stato:0000237": "sd",
}


# Key of the ready-made Markdown tables in a tool result; the chatbot swaps them for placeholders
DISPLAY_TABLES_KEY = "_display_tables"


class ChatDataError(Exception):
    pass


def study_path(study_id):
    return f"/fieldtrial/study/{study_id}"


def study_plots_path(study_id):
    '''The page showing a study's plot layout.'''
    return f"/fieldtrial/plots/{study_id}"


def plot_path(study_id, plot_id):
    '''The page for one plot (its details and images).'''
    return f"/fieldtrial/plots/{study_id}/{plot_id}/images"


def _oid(obj):
    if isinstance(obj, dict):
        _id = obj.get("_id")
        if isinstance(_id, dict):
            return _id.get("$oid")
        return _id
    return None


def _name(obj):
    if isinstance(obj, dict):
        return obj.get("so:name") or obj.get("name")
    return obj


def _person(obj):
    if not isinstance(obj, dict):
        return None
    name = obj.get("so:name")
    affiliation = obj.get("so:affiliation")
    if name and affiliation:
        return f"{name} ({affiliation})"
    return name


def _location(address):
    if not isinstance(address, dict):
        return None
    inner = address.get("address") or {}
    postal = inner.get("Address") or {}
    centre = (inner.get("location") or {}).get("centre") or {}
    out = {
        "name": address.get("name") or postal.get("name"),
        "locality": postal.get("addressLocality"),
        "region": postal.get("addressRegion"),
        "country": postal.get("addressCountry"),
        "latitude": centre.get("latitude"),
        "longitude": centre.get("longitude"),
        "soil": address.get("soil"),
    }
    return {k: v for k, v in out.items() if v not in (None, "")}


def _drop_empty(d):
    return {k: v for k, v in d.items() if v not in (None, "", [], {})}


def _short(text, limit=200):
    if isinstance(text, str) and len(text) > limit:
        return text[:limit].rstrip() + "…"
    return text


def _service_results(raw_json):
    '''Pull the list of result entries out of a backend response.'''
    try:
        data = json.loads(raw_json)
        job = data["results"][0]
    except (ValueError, KeyError, IndexError, TypeError) as e:
        raise ChatDataError(f"Unexpected response from the Grassroots backend: {e}")
    status = job.get("status")
    if isinstance(status, int) and status < 0:
        # Negative statuses are failures (e.g. -2 "Failed to start"), not empty results
        raise ChatDataError(
            f"The Grassroots field trial search service failed ({job.get('status_text') or status}). "
            "This is a problem with the Grassroots server, not the question.")
    return job.get("results", []) or []


def _study_brief(study):
    trial = study.get("parent_field_trial") or {}
    programme = study.get("parent_program") or trial.get("parent_program") or {}
    pi = programme.get("principal_investigator")
    return _drop_empty({
        "study_id": _oid(study),
        "name": study.get("so:name"),
        "description": _short(study.get("so:description")),
        "crop": _name(study.get("current_crop")),
        "sowing_year": study.get("sowing_year"),
        "harvest_year": study.get("harvest_year"),
        "location": (_location(study.get("address")) or {}).get("name"),
        "locality": (_location(study.get("address")) or {}).get("locality"),
        "field_trial": trial.get("so:name"),
        "programme": programme.get("so:name"),
        "principal_investigator": _person(pi),
        "number_of_plots": study.get("number_of_plots"),
        "link": f"[{study.get('so:name')}]({study_path(_oid(study))})",
    })


# Search results list only what is needed to pick studies and list them in an answer: the
# model tends to repeat every field it is given, and each extra token is slow on a local
# model. get_study_overview gives the rest (programme, PI, field trial, plots).
_SEARCH_BRIEF_KEYS = ("study_id", "name", "crop", "harvest_year", "location", "link")
SEARCH_DESCRIPTION_CHARS = 100


def _search_brief(study):
    brief = {k: v for k, v in _study_brief(study).items() if k in _SEARCH_BRIEF_KEYS}
    description = _short(study.get("so:description"), SEARCH_DESCRIPTION_CHARS)
    if description:
        brief["description"] = description
    return brief


# Keep tool results well inside a small model's context window (16K tokens is ~50K chars
# for the whole conversation)
MAX_LIST_CHARS = 16000


def _fit(items, max_chars):
    """Return the longest prefix of items whose JSON fits in max_chars (at least one item)."""
    out, size = [], 0
    for item in items:
        size += len(json.dumps(item, default=str)) + 2
        if out and size > max_chars:
            break
        out.append(item)
    return out


def _location_text(study):
    return _norm(" ".join(str(v) for k, v in (_location(study.get("address")) or {}).items()
                          if k in ("name", "locality", "region", "country")))


# The backend passes keywords to its search engine unescaped: these characters, a leading
# + - or !, the upper-case operators AND/OR/NOT and queries of more than 16 words make the
# search fail.
_SEARCH_BREAKING_CHARS = re.compile(r'[()"^/\[\]{}\\&|]')
_SEARCH_OPERATORS = {"AND", "OR", "NOT"}
_SEARCH_MAX_WORDS = 16
_SEARCH_FILLER_WORDS = {"a", "an", "and", "at", "by", "for", "from", "in", "of", "on", "or", "the", "to", "with"}


def clean_keywords(keywords):
    """Make free text safe for the Grassroots keyword search."""
    words = _SEARCH_BREAKING_CHARS.sub(" ", keywords or "").split()
    words = [w.lstrip("+-!") for w in words]   # a leading + - ! is read as an operator
    words = [w.lower() if w in _SEARCH_OPERATORS else w for w in words if w]
    if len(words) > _SEARCH_MAX_WORDS:
        words = [w for w in words if w.strip(",.;").lower() not in _SEARCH_FILLER_WORDS] or words
    return " ".join(words[:_SEARCH_MAX_WORDS])


def search_studies(keywords="", max_results=10, crop=None, location=None, harvest_year=None):
    """Keyword search, optionally filtered by crop, location and harvest year.

    With empty keywords every study is considered, so the filters alone can answer
    questions such as "which studies were harvested at Rothamsted in 2020".
    """
    results = _service_results(grassroots.search_studies(clean_keywords(keywords)))
    studies = [r["data"] for r in results
               if isinstance(r.get("data"), dict) and r["data"].get("@type") == "Grassroots:Study"]
    if crop:
        studies = [st for st in studies if _norm(crop) in _norm(_name(st.get("current_crop")))]
    if location:
        studies = [st for st in studies if _norm(location) in _location_text(st)]
    if harvest_year:
        studies = [st for st in studies if str(st.get("harvest_year")) == str(harvest_year).strip()]

    # Studies whose name contains every keyword come first, shortest name first, so a main
    # study ranks above its sub-studies; otherwise keep the backend's relevance order.
    wanted = set(_words(clean_keywords(keywords)))
    if wanted:
        def name_rank(st):
            name_words = _words(st.get("so:name"))
            return (0, len(name_words)) if wanted <= set(name_words) else (1, 0)
        studies = sorted(studies, key=name_rank)   # stable: ties keep backend order

    max_results = max(1, min(int(max_results), 100))
    briefs = _fit([_search_brief(st) for st in studies[:max_results]], MAX_LIST_CHARS)
    filters = _drop_empty({"crop": crop, "location": location, "harvest_year": harvest_year})
    result = {
        "query": keywords,
        "matching": ("studies containing any of the keywords, best match first" if keywords
                     else "all studies") + (", then filtered" if filters else ""),
        "total_matches": len(studies),
        "returned": len(briefs),
        "studies": briefs,
    }
    if filters:
        result["filters"] = filters
    return result


@lru_cache(maxsize=4)
def _get_full_study(study_id):
    results = _service_results(grassroots.get_study(study_id))
    if not results or not isinstance(results[0].get("data"), dict):
        raise ChatDataError(f"No study found with id {study_id}")
    return results[0]["data"]


_STUDY_ID_RE = re.compile(r"^[0-9a-fA-F]{24}$")


def _norm(text):
    return " ".join(str(text or "").casefold().split())


def _words(text):
    return re.findall(r"\w+", _norm(text))


def resolve_study(study):
    """Accept a study id or a study name and return (study_id, note).

    Names are looked up with the keyword search. An exact (case-insensitive) name match or a
    single result is used directly. Otherwise, if exactly one of the studies whose name contains
    every word of the query is shorter than the rest (e.g. a main study rather than its
    per-population sub-studies), it is used and the note names the alternatives. Anything
    more ambiguous raises an error listing the candidates.
    """
    study = (study or "").strip()
    if _STUDY_ID_RE.match(study):
        return study.lower(), None
    if not study:
        raise ChatDataError("No study given. Pass a study id or study name.")

    # An exact name is found in the cached list of all studies, without a keyword search
    exact_ids = {_oid(s) for s in _all_studies_metadata() if _norm(s.get("so:name")) == _norm(study)}
    exact_ids.discard(None)
    if len(exact_ids) == 1:
        return exact_ids.pop(), None

    results = search_studies(study, 25)["studies"]
    exact = [s for s in results if _norm(s.get("name")) == _norm(study)]
    if len(exact) == 1:
        return exact[0]["study_id"], None
    if len(results) == 1:
        return results[0]["study_id"], None
    if not results:
        raise ChatDataError(f"No study matches '{study}'. Try searching for studies with other keywords.")

    wanted = set(_words(study))
    containing = sorted((s for s in results if wanted <= set(_words(s.get("name")))),
                        key=lambda s: len(_words(s.get("name"))))
    if containing and (len(containing) == 1
                       or len(_words(containing[0]["name"])) < len(_words(containing[1]["name"]))):
        chosen, others = containing[0], containing[1:6]
        note = f"'{study}' was taken to mean '{chosen['name']}'."
        if others:
            note += " Other studies with similar names: " + "; ".join(
                f"{s['name']} (id {s['study_id']})" for s in others)
        return chosen["study_id"], note

    candidates = "; ".join(f"{s.get('name')} (id {s['study_id']})" for s in (exact or containing or results)[:8])
    raise ChatDataError(f"Several studies match '{study}'. Call again with one of these ids: {candidates}")


def _load_study(study):
    study_id, note = resolve_study(study)
    return study_id, _get_full_study(study_id), note


def _phenotype_info(name, entry):
    definition = (entry or {}).get("definition") or {}
    trait = definition.get("trait") or {}
    measurement = definition.get("measurement") or {}
    unit = definition.get("unit") or {}
    stats = {
        label: round(v, 4) if isinstance(v, float) else v
        for code, label in STATO_KEYS.items()
        if (v := ((entry or {}).get("statistics") or {}).get(code)) is not None
    }
    return _drop_empty({
        "variable": name,
        "trait": trait.get("so:name"),
        "trait_description": trait.get("so:description"),
        "method": measurement.get("so:name"),
        "unit": unit.get("so:name"),
        "statistics": stats,
    })


def _treatment_factors(study):
    factors = []
    for tf in study.get("treatment_factors") or []:
        treatment = tf.get("treatment") or {}
        factors.append(_drop_empty({
            "factor": treatment.get("so:name"),
            "ontology_id": treatment.get("so:sameAs"),
            "levels": [
                _drop_empty({"label": v.get("Label"), "value": v.get("Value")})
                for v in tf.get("values") or []
            ],
        }))
    return factors


# Studies with more accessions than this (e.g. mapping populations) list only a sample
MAX_OVERVIEW_ACCESSIONS = 40
# Studies with more phenotypes than this list them without statistics or descriptions
MAX_DETAILED_PHENOTYPES = 30


def study_overview(study):
    study_id, study, note = _load_study(study)
    brief = _study_brief(study)

    # A study can define phenotypes that no plot has a value for, so count what was recorded
    recorded = {}
    for rec in _iter_rows(study):
        for variable, values in rec["observations"].items():
            recorded[variable] = recorded.get(variable, 0) + len(values)

    entries = list((study.get("phenotypes") or {}).items())
    compact = len(entries) > MAX_DETAILED_PHENOTYPES
    phenotypes = []
    for name, entry in entries:
        info = _phenotype_info(name, entry)
        if compact:
            # Studies can measure dozens of traits: list just enough to pick one
            info = _drop_empty({k: info.get(k) for k in ("variable", "trait", "unit")})
        elif "trait_description" in info:
            info["trait_description"] = _short(info["trait_description"], 100)
        info["recorded_values"] = recorded.get(name, 0)
        phenotypes.append(info)
    without_values = [p["variable"] for p in phenotypes if not p["recorded_values"]]
    listed = _fit(phenotypes, MAX_LIST_CHARS // 2)

    # Studies list accessions either as {"so:name", "count"} objects or as plain names
    accessions = [
        _drop_empty({"accession": a.get("so:name"), "plots": a.get("count")}) if isinstance(a, dict)
        else {"accession": str(a)}
        for a in study.get("accessions") or []
    ]

    plots = study.get("plots") or []

    overview = dict(brief)
    overview["description"] = study.get("so:description")   # full text here, shortened in search results
    overview.update(_drop_empty({
        "previous_crop": _name(study.get("previous_crop")),
        "location_details": _location(study.get("address")),
        "study_design": study.get("study_design"),
        "growing_conditions": study.get("growing_conditions"),
        "phenotype_gathering_notes": study.get("phenotype_gathering_notes"),
        "weather": study.get("weather"),
        "plan_changes": study.get("plan_changes"),
        "data_not_included": study.get("data_not_included"),
        "curator": _person(study.get("curator")),
        "contact": _person(study.get("contact")),
        "layout": _drop_empty({
            "rows": study.get("num_rows"),
            "columns": study.get("num_columns"),
            "replicates": study.get("num_replicates"),
            "plot_width_m": study.get("plot_width"),
            "plot_length_m": study.get("plot_length"),
        }),
        "plot_count": len(plots),
        "treatment_factors": _treatment_factors(study),
        "phenotype_count": len(phenotypes),
        "phenotypes": listed,
        "accession_count": len(accessions),
        "accessions": accessions if len(accessions) <= MAX_OVERVIEW_ACCESSIONS else accessions[:15],
    }))
    if not recorded:
        overview["observations_note"] = (
            "No phenotype values have been recorded for this study: the phenotypes listed are the variables "
            "it defines, but no plot has any measurements. Describe them as phenotypes the study defines, "
            "not ones it measured. " + NO_NUMBERS)
    elif without_values:
        overview["observations_note"] = (
            f"{len(without_values)} of the {len(phenotypes)} phenotypes have no recorded values "
            f"(recorded_values 0): {', '.join(without_values[:20])}{', …' if len(without_values) > 20 else ''}. "
            "The study defines them but did not record any measurements for them, so describe them as defined "
            "but not measured, and give no values for them.")
    if compact or len(listed) < len(phenotypes):
        overview["phenotypes_note"] = (
            f"{len(phenotypes)} phenotypes; " + (f"only {len(listed)} are listed, " if len(listed) < len(phenotypes) else "")
            + "statistics and descriptions omitted to save space. A phenotype summary of any trait gives its full details.")
    if len(accessions) > MAX_OVERVIEW_ACCESSIONS:
        overview["accessions_note"] = (
            f"Only the first 15 of {len(accessions)} accessions are listed. When telling the user, say how "
            "many there are and that only some are shown. A phenotype summary grouped by accession, or plot "
            "data filtered by accession, covers all of them.")
    if note:
        overview["note_about_study"] = note
    return overview


NO_NUMBERS = ("Tell the user this plainly and do not give any values, ranges, means or other "
              "statistics, because there are none.")
NO_VALUES_NOTE = "No values have been recorded for this in this study, in any plot. " + NO_NUMBERS


def _iter_rows(study):
    """Yield one flat record per non-discarded plot row."""
    for plot in study.get("plots") or []:
        for row in plot.get("rows") or []:
            if row.get("discard"):
                continue
            observations = {}
            for obs in row.get("observations") or []:
                variable = (obs.get("phenotype") or {}).get("variable")
                value = obs.get("raw_value", obs.get("corrected_value"))
                if variable is None or value is None:
                    continue
                observations.setdefault(variable, []).append({
                    "value": value,
                    "date": (obs.get("date") or "").split("T")[0] or None,
                })
            yield {
                "plot_id": _oid(plot),
                "study_index": row.get("study_index"),
                "row": plot.get("row_index"),
                "column": plot.get("column_index"),
                "replicate": row.get("replicate"),
                "accession": (row.get("material") or {}).get("accession"),
                "treatments": [t.get("label") for t in row.get("treatments") or [] if t.get("label")],
                "sowing_date": plot.get("sowing_date"),
                "harvest_date": plot.get("harvest_date"),
                "observations": observations,
            }


# Summarise every matching variable when a trait name matches up to this many
MAX_PHENOTYPE_MATCHES = 3


def _phenotype_choices(study, names):
    available = study.get("phenotypes") or {}
    return "; ".join(
        f"{n} ({', '.join(str(v) for k, v in _phenotype_info(n, available.get(n)).items() if k in ('trait', 'method', 'unit'))})"
        for n in names
    )


def _resolve_phenotypes(study, phenotype):
    """Match a variable or trait name to the study's phenotype variables.

    Returns a list: one variable for an exact match, or every variable whose name or
    trait matches (up to MAX_PHENOTYPE_MATCHES), e.g. "grain yield" can match yields
    at 85% and 100% dry matter.
    """
    available = study.get("phenotypes") or {}
    if phenotype in available:
        return [phenotype]
    wanted = _norm(phenotype)
    for name in available:
        if _norm(name) == wanted:
            return [name]

    words = wanted.split()
    infos = {name: _phenotype_info(name, entry) for name, entry in available.items()}

    def text(name, *keys):
        return _norm(" ".join(str(infos[name].get(k, "")) for k in keys))

    # Most precise first: phrase in the trait name, all words in the trait name,
    # phrase in the variable name, then all words anywhere (trait, variable, method)
    tiers = [
        lambda n: wanted in text(n, "trait"),
        lambda n: all(w in text(n, "trait") for w in words),
        lambda n: wanted in _norm(n),
        lambda n: all(w in text(n, "trait", "variable", "method") for w in words),
    ]
    matches = []
    for tier in tiers:
        matches = [n for n in available if words and tier(n)]
        if matches:
            break
    if 0 < len(matches) <= MAX_PHENOTYPE_MATCHES:
        return matches
    if matches:
        raise ChatDataError(
            f"'{phenotype}' matches {len(matches)} variables; call again with one of: "
            + _phenotype_choices(study, matches))
    raise ChatDataError(
        f"No phenotype '{phenotype}' in this study. Available: " + _phenotype_choices(study, list(available)))


def _resolve_treatment(study, treatment):
    """Map a treatment label or value (e.g. "N200" or "200kg N/ha") to the plot labels it covers."""
    if not treatment:
        return None
    wanted = _norm(treatment).replace(" ", "")
    levels = [lvl for tf in _treatment_factors(study) for lvl in tf.get("levels", [])]
    labels = {
        lvl["label"] for lvl in levels
        if lvl.get("label") and wanted in (_norm(lvl.get("label")).replace(" ", ""),
                                           _norm(lvl.get("value")).replace(" ", ""))
    }
    if labels:
        return {_norm(label) for label in labels}
    available = ", ".join(
        f"{lvl.get('label')} ({lvl.get('value')})" if lvl.get("value") else str(lvl.get("label"))
        for lvl in levels)
    raise ChatDataError(f"No treatment level '{treatment}' in this study. Levels: {available or 'none'}")


def _has_treatment(rec, labels):
    return labels is None or bool(labels & {_norm(t) for t in rec["treatments"]})


def _numeric(values):
    out = []
    for v in values:
        try:
            out.append(float(v))
        except (TypeError, ValueError):
            pass
    return out


def _group_rows(study, variable, group_by, labels, limit, order="highest"):
    groups = {}
    for rec in _iter_rows(study):
        if not _has_treatment(rec, labels):
            continue
        values = [o["value"] for o in rec["observations"].get(variable, [])]
        if not values:
            continue
        if group_by == "accession":
            key = rec["accession"] or "unknown"
        elif group_by == "treatment":
            key = " + ".join(rec["treatments"]) or "none"
        elif group_by == "accession_and_treatment":
            key = f"{rec['accession'] or 'unknown'} | {' + '.join(rec['treatments']) or 'none'}"
        else:
            key = "all plots"
        groups.setdefault(key, []).extend(values)

    rows = []
    for key, values in groups.items():
        nums = _numeric(values)
        if nums:
            rows.append({
                "group": key,
                "n": len(nums),
                "mean": round(statistics.fmean(nums), 4),
                "min": round(min(nums), 4),
                "max": round(max(nums), 4),
                "sd": round(statistics.stdev(nums), 4) if len(nums) > 1 else None,
            })
        else:
            counts = {}
            for v in values:
                counts[str(v)] = counts.get(str(v), 0) + 1
            rows.append({"group": key, "n": len(values), "value_counts": counts})

    # Numeric groups first, by mean in the requested order; non-numeric groups last
    numeric = sorted((r for r in rows if "mean" in r), key=lambda r: r["mean"], reverse=(order != "lowest"))
    rows = numeric + [r for r in rows if "mean" not in r]
    info = _phenotype_info(variable, (study.get("phenotypes") or {}).get(variable))
    info.pop("statistics", None)   # study-wide statistics would be misleading next to filtered groups
    result = {"phenotype": info, "group_count": len(rows),
              "order": "lowest mean first" if order == "lowest" else "highest mean first",
              "groups": rows[:limit]}
    if not rows:
        result["note"] = NO_VALUES_NOTE
    if len(rows) > limit:
        result["groups_shown"] = limit
        result["note"] = (f"Only the {limit} groups with the {'lowest' if order == 'lowest' else 'highest'} "
                          f"means of {len(rows)} are shown.")
    return result


_GROUP_HEADINGS = {"accession": "Accession", "treatment": "Treatment",
                   "accession_and_treatment": "Accession | treatment", "none": "Plots"}


def _fmt(value):
    if not isinstance(value, (int, float)):
        return str(value)
    return f"{value:.2f}" if abs(value) >= 1 else f"{value:.3g}"


def _cell(text):
    return str(text).replace("|", "\\|").replace("\n", " ")


def summary_table(summary, group_by):
    """A ready-made Markdown table of a _group_rows summary, for the chatbot to put in its
    answer as it is, so the model never has to copy the numbers (slow on a local model, and
    a chance to get them wrong)."""
    groups = [g for g in summary.get("groups") or [] if "mean" in g]
    if not groups:
        return None
    info = summary.get("phenotype") or {}
    unit = info.get("unit")
    lines = [f"| {_GROUP_HEADINGS.get(group_by, 'Group')} | Mean{f' ({_cell(unit)})' if unit else ''} | n |",
             "|---|---:|---:|"]
    lines += [f"| {_cell(g['group'])} | {_fmt(g['mean'])} | {g['n']} |" for g in groups]
    what = info.get("trait") or info.get("variable") or "values"
    total = summary.get("group_count", len(groups))
    order = "lowest" if summary.get("order", "").startswith("lowest") else "highest"
    shown = f"top {len(groups)} of {total}" if total > len(groups) else f"all {total}"
    lines.append("")
    lines.append(f"*{_cell(what)}{f' ({_cell(unit)})' if unit else ''}: {shown} groups, {order} mean first. "
                 f"n is the number of recorded values.*")
    return "\n".join(lines)


SUMMARY_DEFAULT_LIMIT = 10
SUMMARY_MAX_LIMIT = 150


def _recorded_counts(study, variables):
    counts = {v: 0 for v in variables}
    for rec in _iter_rows(study):
        for v in variables:
            counts[v] += len(rec["observations"].get(v, []))
    return counts


def phenotype_summary(study, phenotype, group_by="accession", treatment=None,
                      limit=SUMMARY_DEFAULT_LIMIT, order="highest", all_variables=False):
    """Per-group statistics for a phenotype, best first (or worst first with order="lowest").

    Only the top `limit` groups are returned, with the total number of groups. When a trait
    name matches several variables (e.g. yield at 85% and 100% dry matter), only the one with
    the most recorded values is summarised unless all_variables is set; the others are listed
    so the model can ask for one by name.
    """
    study_id, study, note = _load_study(study)
    variables = _resolve_phenotypes(study, phenotype)
    labels = _resolve_treatment(study, treatment)
    limit = max(1, min(int(limit or SUMMARY_DEFAULT_LIMIT), SUMMARY_MAX_LIMIT))
    others = []
    if len(variables) > 1 and not all_variables:
        counts = _recorded_counts(study, variables)
        chosen = max(variables, key=lambda v: counts[v])   # ties keep the study's order
        others = [_drop_empty({k: _phenotype_info(v, (study.get("phenotypes") or {}).get(v)).get(k)
                               for k in ("variable", "trait", "unit")})
                  for v in variables if v != chosen]
        variables = [chosen]
    summaries = [_group_rows(study, v, group_by, labels, limit, order) for v in variables]
    return _drop_empty({
        "study_id": study_id,
        "study_name": study.get("so:name"),
        "link": f"[{study.get('so:name')}]({study_path(study_id)})",
        "treatment_filter": treatment,
        "group_by": group_by,
        "note_about_study": note,
        "summaries": summaries,
        # Taken out by the chatbot before the model sees the result (see chatbot.TableStore)
        DISPLAY_TABLES_KEY: [t for s in summaries if (t := summary_table(s, group_by))],
        "other_matching_variables": others,
        "note_about_variables": (
            "Only the variable with the most recorded values was summarised. The others listed "
            "match the same trait; summarise one by its variable name if the user asks for it."
        ) if others else None,
    })


# Keep plot listings small enough for models with short context windows
PLOT_DATA_MAX_CHARS = 20000


def plot_data(study, phenotypes=None, accession=None, treatment=None, limit=50):
    study_id, study, note = _load_study(study)
    variables = [v for p in phenotypes or [] for v in _resolve_phenotypes(study, p)]
    labels = _resolve_treatment(study, treatment)
    limit = max(1, min(int(limit), 300))

    matched = []
    for rec in _iter_rows(study):
        if accession and _norm(rec["accession"]) != _norm(accession):
            continue
        if not _has_treatment(rec, labels):
            continue
        if variables:
            rec["observations"] = {v: rec["observations"][v] for v in variables if v in rec["observations"]}
        if rec["plot_id"]:
            label = f"Plot {rec['study_index']}" if rec.get("study_index") is not None else "Plot"
            rec["link"] = f"[{label}]({plot_path(study_id, rec['plot_id'])})"
        rec = {k: v for k, v in rec.items() if v not in (None, [], {})}
        matched.append(rec)

    plots, size = [], 0
    for rec in matched[:limit]:
        size += len(json.dumps(rec, default=str))
        if plots and size > PLOT_DATA_MAX_CHARS:
            break
        plots.append(rec)

    # Pre-computed statistics over all matching plots, so the model never has to do arithmetic
    summary = {}
    for variable in variables or sorted({v for rec in matched for v in rec.get("observations", {})}):
        nums = _numeric(o["value"] for rec in matched for o in rec.get("observations", {}).get(variable, []))
        if nums:
            summary[variable] = {
                "n": len(nums),
                "mean": round(statistics.fmean(nums), 4),
                "min": round(min(nums), 4),
                "max": round(max(nums), 4),
            }

    result = {
        "study_id": study_id,
        "study_name": study.get("so:name"),
        "link": f"[{study.get('so:name')}]({study_path(study_id)})",
        "matching_plots": len(matched),
        "returned": len(plots),
        "plots": plots,
        # last, so models read it just before answering
        "summary_of_matching_plots": {
            v: {**stats, "variable": v, "trait": _phenotype_info(v, (study.get("phenotypes") or {}).get(v)).get("trait")}
            for v, stats in summary.items()
        },
    }
    if note:
        result["note_about_study"] = note
    missing = [v for v in variables if v not in summary]
    if not any(rec.get("observations") for rec in matched):
        result["note"] = NO_VALUES_NOTE
    elif missing:
        result["note"] = f"No values are recorded for {', '.join(missing)} in the matching plots. " + NO_NUMBERS
    elif len(plots) < len(matched):
        result["note"] = ("Only some matching plots were returned. Narrow the request with the phenotypes, "
                          "accession or treatment filters, or use a phenotype summary for averages and rankings.")
    return result


def search_terms(text):
    """The search box's terms: text split on commas, trimmed, lower case, without blanks."""
    return [t for t in (part.strip().lower() for part in str(text or "").split(",")) if t]


def match_plots(study, text):
    """Plots whose accession contains any of the comma-separated terms in text (case-insensitive),
    the same rule as the search box on the study's plots page. Discarded plots match the text
    "discard", as they do there."""
    study_id, study, note = _load_study(study)
    terms = search_terms(text)
    accessions, matched = {}, 0
    term_plots = {t: 0 for t in terms}
    for plot in study.get("plots") or []:
        hit_terms = set()
        for row in plot.get("rows") or []:
            accession = "discard" if row.get("discard") else (row.get("material") or {}).get("accession")
            hits = [t for t in terms if accession and t in str(accession).lower()]
            if hits:
                if not hit_terms:
                    matched += 1
                    accessions[accession] = accessions.get(accession, 0) + 1
                hit_terms.update(hits)
        for t in hit_terms:
            term_plots[t] += 1
    result = {
        "study_id": study_id,
        "search_text": text,
        "highlighted_plots": matched,
        "matching_accessions": [{"accession": a, "plots": n}
                                for a, n in sorted(accessions.items(), key=lambda x: (-x[1], x[0]))[:20]],
    }
    if len(terms) > 1:
        result["plots_per_search_term"] = term_plots
    if len(accessions) > 20:
        result["note"] = f"{len(accessions)} accessions match; only the 20 with the most plots are listed."
    unmatched = [t for t in terms if not term_plots[t]]
    if unmatched:
        names = {str((row.get("material") or {}).get("accession"))
                 for plot in study.get("plots") or [] for row in plot.get("rows") or []
                 if (row.get("material") or {}).get("accession")}
        lookup = {n.lower(): n for n in names}
        notes = []
        for t in unmatched:
            close = difflib.get_close_matches(t, lookup, n=8, cutoff=0.6)
            notes.append(f"No plot in this study has an accession containing '{t}'"
                         + (f" (similar accessions: {', '.join(lookup[c] for c in close)})" if close else "") + ".")
        if not matched:
            notes.append("Nothing was highlighted.")
        result["note"] = " ".join(notes) + (" " + result["note"] if "note" in result else "")
    if note:
        result["note_about_study"] = note
    return result


# --- Searching studies by accession and measured variables ------------------------------

_METADATA_TTL = 600   # seconds to reuse the all-studies metadata
_metadata_cache = {"time": 0.0, "studies": None}


def _all_studies_metadata():
    """Every study at Metadata level (about 2-3 MB, well under a second), cached briefly."""
    if _metadata_cache["studies"] is None or time.time() - _metadata_cache["time"] > _METADATA_TTL:
        results = _service_results(grassroots.all_studies_metadata())
        _metadata_cache["studies"] = [
            r["data"] for r in results
            if isinstance(r.get("data"), dict) and r["data"].get("@type") == "Grassroots:Study"
        ]
        _metadata_cache["time"] = time.time()
    return _metadata_cache["studies"]


def _variable_catalogue():
    """{variable name: number of studies measuring it}"""
    counts = {}
    for study in _all_studies_metadata():
        for name in (study.get("phenotypes") or {}):
            counts[name] = counts.get(name, 0) + 1
    return counts


def _stats(entry):
    stats = (entry or {}).get("statistics") or {}
    return {label: round(v, 4) if isinstance(v, float) else v
            for code, label in STATO_KEYS.items() if (v := stats.get(code)) is not None}


_variable_info_cache = {"time": 0.0, "info": None}


def _strip_tags(text):
    # search hits highlight the matched words with <b>...</b>
    return re.sub(r"<[^>]+>", "", text or "").strip()


def _variable_info():
    """{variable name: {trait, method, unit, abbreviation}} for every measured variable in the
    Grassroots ontologies, from the "Search Grassroots" service (an empty query returns them all)."""
    if _variable_info_cache["info"] is None or time.time() - _variable_info_cache["time"] > _METADATA_TTL:
        info = {}
        for r in _service_results(grassroots.search_measured_variables("")):
            d = r.get("data") or {}
            name = (d.get("variable") or {}).get("so:name")
            if name:
                trait, measurement = d.get("trait") or {}, d.get("measurement") or {}
                info[name] = {
                    "trait": _strip_tags(trait.get("so:name")),
                    "method": _strip_tags(measurement.get("so:description") or measurement.get("so:name")),
                    "unit": _strip_tags((d.get("unit") or {}).get("so:name")),
                    "abbreviation": _norm(trait.get("abbreviation") or ""),
                }
        _variable_info_cache.update(time=time.time(), info=info)
    return _variable_info_cache["info"]


_TRAIT_FILLER_WORDS = _SEARCH_FILLER_WORDS | {"per"}


def _trait_words(text):
    return [w for w in re.findall(r"[a-z0-9]+", _norm(text)) if w not in _TRAIT_FILLER_WORDS]


def _word_in(word, words):
    """word is one of words, allowing for plurals/endings ("yields", "lodge" vs "lodging")."""
    return any(w == word or (min(len(w), len(word)) >= 4 and (w.startswith(word) or word.startswith(w)))
               for w in words)


def _core_trait(trait):
    """The trait without qualifiers: "Grain Yield @ 85% Dry Matter" -> "grain yield"."""
    return _norm(re.split(r"[@(]", trait)[0])


def _trait_part(name):
    return re.sub(r"\d+", "", _norm(name).split("_")[0])


def _rank_variables(text, names):
    """{name: tier} for the variables whose trait matches text:
    0 = the trait is text ("grain yield" -> "Grain Yield @ 85% Dry Matter", "GY", "GrnYld"),
    1 = the trait name contains every word, 2 = the trait or method description does."""
    info = _variable_info()
    query = _trait_words(text)
    if not query:
        return {}
    compact = "".join(query)
    tiers = {}
    for n in names:
        v = info.get(n)
        if not v:
            continue
        core = _trait_words(_core_trait(v["trait"]))
        trait = _trait_words(v["trait"])
        if (len(core) == len(query) and all(_word_in(q, core) for q in query)) \
                or compact in (v["abbreviation"], re.sub(r"\d+", "", v["abbreviation"]), _trait_part(n)):
            tiers[n] = 0
        elif all(_word_in(q, trait) for q in query):
            tiers[n] = 1
        elif all(_word_in(q, trait + _trait_words(v["method"])) for q in query):
            tiers[n] = 2
    return tiers


def _describe_variable(name, studies=None):
    v = _variable_info().get(name) or {}
    return _drop_empty({"variable": name, "trait": v.get("trait"), "unit": v.get("unit"),
                        "studies_measuring_it": studies})


# Words that describe variables in general rather than naming any of them
_GENERIC_VARIABLE_WORDS = {
    "phenotype", "phenotypes", "variable", "variables", "measured", "measurement", "measurements",
    "trait", "traits", "observation", "observations", "all", "any", "list", "the", "of",
}


def list_measured_variables(contains=None, max_results=60):
    """Measured variables in use, optionally filtered by name or trait, with their trait, unit
    and how many studies measured each."""
    catalogue = _variable_catalogue()
    names = sorted(catalogue, key=lambda n: (-catalogue[n], n))
    if contains and not (set(re.findall(r"\w+", contains.lower())) - _GENERIC_VARIABLE_WORDS):
        contains = None   # "phenotypes", "measured variables" etc. mean all of them, not a name to match
    if contains:
        tiers = _rank_variables(contains, names)
        best = min(tiers.values(), default=None)
        names = [n for n in names if _norm(contains) in _norm(n) or (best is not None and tiers.get(n, 9) <= max(best, 1))]
    max_results = max(1, min(int(max_results), 300))
    return {
        "filter": contains,
        "total_matches": len(names),
        "variables": _fit([_describe_variable(n, catalogue[n]) for n in names[:max_results]], MAX_LIST_CHARS),
        "note": _variables_note(contains, names),
    }


def _variables_note(contains, names):
    if names or not contains:
        return "These are measured variables, not studies; studies_measuring_it is only a count."
    info = _variable_info()
    unused = [n for n, t in _rank_variables(contains, info).items() if t <= 1]
    if unused:
        traits = list(dict.fromkeys(info[n]["trait"] for n in unused))
        return (f"No study has recorded any variable for '{contains}'. Variables are defined for it "
                f"({'; '.join(traits[:8])}) but none has been measured in a study yet.")
    return f"No measured variable or trait matches '{contains}'."


# A trait name can stand for several variables (e.g. grain yield at 85% and 100% dry matter,
# or measured per plot and per hectare); beyond this many different traits, ask which one
MAX_TRAITS_PER_NAME = 4
MAX_VARIABLES_PER_TRAIT = 12


def _resolve_variable_group(name):
    """An exact variable name gives [name]. A trait name such as "harvest index", "grain yield"
    or "lodging" gives every variable in use for that trait, most studied first. Too many
    different traits, or none, raise an error listing the choices."""
    catalogue = _variable_catalogue()
    for known in catalogue:
        if _norm(known) == _norm(name):
            return [known]
    info = _variable_info()
    tiers = _rank_variables(name, catalogue)
    for tier in (0, 1, 2):
        group = sorted((n for n, t in tiers.items() if t == tier), key=lambda n: -catalogue[n])
        if not group:
            continue
        traits = list(dict.fromkeys(_core_trait(info[n]["trait"]) for n in group))
        if len(traits) > MAX_TRAITS_PER_NAME:
            choices = list(dict.fromkeys(info[n]["trait"] for n in group))
            raise ChatDataError(
                f"'{name}' matches {len(traits)} different traits. Retry with one of these trait names: "
                + "; ".join(choices[:20]) + ("; ..." if len(choices) > 20 else ""))
        return group[:MAX_VARIABLES_PER_TRAIT]
    unused = [n for n, t in _rank_variables(name, info).items() if t <= 1]
    if unused:
        examples = ", ".join("%s (%s)" % (n, info[n]["trait"]) for n in unused[:6])
        raise ChatDataError(
            f"Measured variables for '{name}' exist ({examples}) "
            "but no study in Grassroots has recorded them, so no studies match.")
    return [_resolve_variable(name)]   # raises with suggestions


def _resolve_variable(name):
    """Match a variable name exactly (any case); otherwise suggest close names."""
    catalogue = _variable_catalogue()
    for known in catalogue:
        if _norm(known) == _norm(name):
            return known
    parts = [p for p in re.split(r"[\W_]+", _norm(name)) if len(p) >= 2]
    close = [k for k in catalogue if parts and any(p in _norm(k) for p in parts)]
    close.sort(key=lambda k: (-sum(p in _norm(k) for p in parts), -catalogue[k]))
    raise ChatDataError(
        f"No measured variable or trait called '{name}' (the list of measured variables shows the names that exist)"
        + (f"; similar names: {', '.join(close[:12])}" if close else ""))


def _wizard_studies(accession=None, phenotypes=None):
    results = _service_results(grassroots.search_studies_wizard(accession, phenotypes))
    return {_oid(r["data"]): r["data"] for r in results
            if isinstance(r.get("data"), dict) and r["data"].get("@type") == "Grassroots:Study"}


def find_studies(accessions=None, phenotypes=None, max_results=20):
    """Studies that grew ALL the given accessions and measured ALL the given variables
    (each within its optional min/max range: every plot value inside the range)."""
    accessions = [a.strip() for a in accessions or [] if a and a.strip()]
    if not accessions and not phenotypes:
        raise ChatDataError("Give at least one accession or phenotype.")

    criteria = []
    for accession in accessions:
        criteria.append(("accession", accession, dict(accession=accession)))
    for ph in phenotypes or []:
        if isinstance(ph, str):
            ph = {"name": ph}
        requested = ph.get("name") or ph.get("variable") or ""
        bounds = {b: float(ph[b]) for b in ("min", "max") if ph.get(b) is not None}
        group = _resolve_variable_group(requested)
        note = None
        if bounds:
            # A range only makes sense in one unit: keep the most studied unit (t/ha, not kg/plot)
            info, catalogue = _variable_info(), _variable_catalogue()
            units = {}
            for v in group:
                unit = (info.get(v) or {}).get("unit")
                units[unit] = units.get(unit, 0) + catalogue.get(v, 0)
            if len(units) > 1:
                unit = max(units, key=units.get)
                group = [v for v in group if (info.get(v) or {}).get("unit") == unit]
                note = f"range applied in {unit}; variables in other units were left out"
        description = _drop_empty(dict({
            "requested": requested,
            "variables": [_describe_variable(v) for v in group],
            "note": note,
        }, **bounds))
        # One search with every variable for the trait: the backend matches ANY of them
        criteria.append(("phenotype", description, dict(phenotypes=[dict({"name": v}, **bounds) for v in group])))

    # The backend matches one accession per search and ANY of several phenotypes, so run
    # one search per criterion and keep the studies matching all of them.
    matched = None
    for _, _, kwargs in criteria:
        found = _wizard_studies(**kwargs)
        matched = found if matched is None else {k: v for k, v in matched.items() if k in found}
        if not matched:
            break
    matched = matched or {}

    variables = [v["variable"] for kind, q, _ in criteria if kind == "phenotype" for v in q["variables"]]
    rows = []
    for study in matched.values():
        # Just enough to list the studies; the other tools give details for any one of them
        brief = {k: v for k, v in _study_brief(study).items()
                 if k in ("study_id", "name", "crop", "harvest_year", "location", "number_of_plots", "link")}
        measured = study.get("phenotypes") or {}
        if variables:
            brief["statistics"] = {v: _stats(measured[v]) for v in variables if v in measured}
        rows.append(brief)
    rows.sort(key=lambda r: (-(r.get("harvest_year") or 0), r.get("name") or ""))

    max_results = max(1, min(int(max_results), 100))
    listed = _fit(rows[:max_results], MAX_LIST_CHARS)
    return {
        "criteria": {
            "accessions": accessions or None,
            "phenotypes": [q for kind, q, _ in criteria if kind == "phenotype"] or None,
            "matching": "studies matching all of these",
        },
        "total_matches": len(rows),
        "returned": len(listed),
        "studies": listed,
    }
