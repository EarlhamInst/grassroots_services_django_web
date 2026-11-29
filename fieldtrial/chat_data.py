'''
Compact, LLM-friendly views of Grassroots field trial data.

The backend returns very large JSON documents (a single study with its plots
can be several MB). These functions fetch the data with the existing request
helpers and reduce it to the fields needed to answer questions, so they can be
handed to a language model as tool results.

Nothing in here depends on the Claude API, so the same functions can be reused
by other front ends (e.g. an MCP server).
'''

import json
import re
import statistics
from functools import lru_cache

from . import grassroots_fieldtrial_requests as gr


# STATO ontology codes used by the backend for phenotype statistics
STATO_KEYS = {
    "stato:0000088": "n",
    "stato:0000150": "min",
    "stato:0000151": "max",
    "stato:0000401": "mean",
    "stato:0000237": "sd",
}


class ChatDataError(Exception):
    pass


def study_path(study_id):
    return f"/fieldtrial/study/{study_id}"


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
    results = _service_results(gr.search_fieldtrial(clean_keywords(keywords)))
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
    briefs = _fit([_study_brief(st) for st in studies[:max_results]], MAX_LIST_CHARS)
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
    results = _service_results(gr.get_study(study_id))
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

    results = search_studies(study, 25)["studies"]
    exact = [s for s in results if _norm(s.get("name")) == _norm(study)]
    if len(exact) == 1:
        return exact[0]["study_id"], None
    if len(results) == 1:
        return results[0]["study_id"], None
    if not results:
        raise ChatDataError(f"No study matches '{study}'. Try search_studies with other keywords.")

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
        phenotypes.append(info)
    listed = _fit(phenotypes, MAX_LIST_CHARS // 2)

    accessions = [
        {"accession": a.get("so:name"), "plots": a.get("count")}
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
    if compact or len(listed) < len(phenotypes):
        overview["phenotypes_note"] = (
            f"{len(phenotypes)} phenotypes; " + (f"only {len(listed)} are listed, " if len(listed) < len(phenotypes) else "")
            + "statistics and descriptions omitted to save space. get_phenotype_summary gives full details for any trait.")
    if len(accessions) > MAX_OVERVIEW_ACCESSIONS:
        overview["accessions_note"] = (
            f"Only the first 15 of {len(accessions)} accessions are listed. get_phenotype_summary "
            "(group_by accession) and get_plot_data (accession filter) cover all of them.")
    if note:
        overview["note_about_study"] = note
    return overview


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


def _group_rows(study, variable, group_by, labels, limit):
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

    rows.sort(key=lambda r: r.get("mean", float("-inf")), reverse=True)
    info = _phenotype_info(variable, (study.get("phenotypes") or {}).get(variable))
    info.pop("statistics", None)   # study-wide statistics would be misleading next to filtered groups
    result = {"phenotype": info, "group_count": len(rows), "groups": rows[:limit]}
    if len(rows) > limit:
        result["groups_truncated"] = True
    return result


def phenotype_summary(study, phenotype, group_by="accession", treatment=None):
    study_id, study, note = _load_study(study)
    variables = _resolve_phenotypes(study, phenotype)
    labels = _resolve_treatment(study, treatment)
    limit = 150 if len(variables) == 1 else 60
    return _drop_empty({
        "study_id": study_id,
        "study_name": study.get("so:name"),
        "link": f"[{study.get('so:name')}]({study_path(study_id)})",
        "treatment_filter": treatment,
        "group_by": group_by,
        "note_about_study": note,
        "summaries": [_group_rows(study, v, group_by, labels, limit) for v in variables],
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
    if len(plots) < len(matched):
        result["note"] = ("Only some matching plots were returned. Narrow the request with the phenotypes, "
                          "accession or treatment filters, or use get_phenotype_summary for aggregates.")
    return result
