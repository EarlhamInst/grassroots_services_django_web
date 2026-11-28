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


def search_studies(keywords, max_results=10):
    results = _service_results(gr.search_fieldtrial(keywords))
    studies = [
        _study_brief(r["data"]) for r in results
        if isinstance(r.get("data"), dict) and r["data"].get("@type") == "Grassroots:Study"
    ]
    max_results = max(1, min(int(max_results), 100))
    return {
        "query": keywords,
        "total_matches": len(studies),
        "returned": min(len(studies), max_results),
        "studies": studies[:max_results],
    }


@lru_cache(maxsize=4)
def _get_full_study(study_id):
    results = _service_results(gr.get_study(study_id))
    if not results or not isinstance(results[0].get("data"), dict):
        raise ChatDataError(f"No study found with id {study_id}")
    return results[0]["data"]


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


def study_overview(study_id):
    study = _get_full_study(study_id)
    brief = _study_brief(study)

    treatments = []
    for tf in study.get("treatment_factors") or []:
        treatment = tf.get("treatment") or {}
        treatments.append(_drop_empty({
            "factor": treatment.get("so:name"),
            "ontology_id": treatment.get("so:sameAs"),
            "levels": [
                _drop_empty({"label": v.get("Label"), "value": v.get("Value")})
                for v in tf.get("values") or []
            ],
        }))

    phenotypes = [
        _phenotype_info(name, entry)
        for name, entry in (study.get("phenotypes") or {}).items()
    ]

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
        "treatment_factors": treatments,
        "phenotypes": phenotypes,
        "accession_count": len(accessions),
        "accessions": accessions[:200],
    }))
    if len(accessions) > 200:
        overview["accessions_truncated"] = True
    return overview


def _iter_rows(study):
    '''Yield one flat record per non-discarded plot row.'''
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


def _resolve_phenotype(study, phenotype):
    '''Match a user/model supplied phenotype name to the study's variable names.'''
    available = study.get("phenotypes") or {}
    if phenotype in available:
        return phenotype
    wanted = phenotype.strip().lower()
    for name in available:
        if name.lower() == wanted:
            return name
    matches = []
    for name, entry in available.items():
        trait = ((((entry or {}).get("definition") or {}).get("trait") or {}).get("so:name") or "")
        if wanted in name.lower() or (trait and wanted in trait.lower()):
            matches.append(name)
    if len(matches) == 1:
        return matches[0]
    if matches:
        raise ChatDataError(
            f"'{phenotype}' matches several variables, pick one: {', '.join(matches)}")
    raise ChatDataError(
        f"No phenotype '{phenotype}' in this study. Available: {', '.join(available)}")


def _numeric(values):
    out = []
    for v in values:
        try:
            out.append(float(v))
        except (TypeError, ValueError):
            pass
    return out


def phenotype_summary(study_id, phenotype, group_by="accession"):
    study = _get_full_study(study_id)
    variable = _resolve_phenotype(study, phenotype)

    groups = {}
    for rec in _iter_rows(study):
        values = [o["value"] for o in rec["observations"].get(variable, [])]
        if not values:
            continue
        if group_by == "accession":
            keys = [rec["accession"] or "unknown"]
        elif group_by == "treatment":
            keys = [" + ".join(rec["treatments"]) or "none"]
        elif group_by == "accession_and_treatment":
            keys = [f"{rec['accession'] or 'unknown'} | {' + '.join(rec['treatments']) or 'none'}"]
        else:
            keys = ["all plots"]
        for k in keys:
            groups.setdefault(k, []).extend(values)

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
    return {
        "study_id": study_id,
        "study_name": study.get("so:name"),
        "phenotype": info,
        "group_by": group_by,
        "group_count": len(rows),
        "groups": rows[:150],
        "groups_truncated": len(rows) > 150,
        "link": f"[{study.get('so:name')}]({study_path(study_id)})",
    }


# Keep plot listings small enough for models with short context windows
PLOT_DATA_MAX_CHARS = 20000


def plot_data(study_id, phenotypes=None, accession=None, treatment=None, limit=50):
    study = _get_full_study(study_id)
    variables = [_resolve_phenotype(study, p) for p in phenotypes or []]
    limit = max(1, min(int(limit), 300))

    matched = []
    for rec in _iter_rows(study):
        if accession and (rec["accession"] or "").lower() != accession.lower():
            continue
        if treatment and treatment.lower() not in [t.lower() for t in rec["treatments"]]:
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

    result = {
        "study_id": study_id,
        "study_name": study.get("so:name"),
        "matching_plots": len(matched),
        "returned": len(plots),
        "plots": plots,
        "link": f"[{study.get('so:name')}]({study_path(study_id)})",
    }
    if len(plots) < len(matched):
        result["note"] = ("Only some matching plots were returned. Narrow the request with the phenotypes, "
                          "accession or treatment filters, or use get_phenotype_summary for aggregates.")
    return result
