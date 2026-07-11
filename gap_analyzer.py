from collections import defaultdict
from typing import Any

import database as db


def analyze_gaps(topic: str, outcome_granularity: str) -> int:
    db.clear_pico_groups(topic, outcome_granularity)

    papers = [dict(row) for row in db.get_papers(topic) if row["processed"] == 1]

    groups = _group_papers(papers, outcome_granularity)
    results = []

    for group_key, group_papers in groups.items():
        result = _analyze_group(group_key, group_papers, groups)
        result["outcome_granularity"] = outcome_granularity
        results.append(result)

    db.store_pico_groups(topic, results, outcome_granularity)
    return len([r for r in results if r["gap_type"] != "NONE"])


def _group_papers(papers: list[dict[str, Any]], granularity: str) -> dict[tuple[str, ...], list[dict[str, Any]]]:
    groups: dict[tuple[str, ...], list[dict[str, Any]]] = defaultdict(list)
    for paper in papers:
        key = _group_key(paper, granularity)
        if key is not None:
            groups[key].append(paper)
    return groups


def _group_key(paper: dict[str, Any], granularity: str) -> tuple[str, ...] | None:
    intervention = _norm(paper.get("intervention_class"))
    comparison = _norm(paper.get("comparison_class"))
    population = _norm(paper.get("population_normalized"))

    if granularity == "broad":
        outcome = _norm(paper.get("outcome_domain"))
        return (intervention, comparison, population, outcome)
    elif granularity == "medium":
        outcome_domain = _norm(paper.get("outcome_domain"))
        outcome_specific = _norm(paper.get("outcome_specific"))
        return (intervention, comparison, population, outcome_domain, outcome_specific)
    else:
        outcome = (paper.get("outcome") or "").strip().lower()
        return (intervention, comparison, population, outcome)


def _norm(value: Any) -> str:
    if value is None:
        return "not_specified"
    s = str(value).strip().lower()
    return s if s else "not_specified"


def _analyze_group(
    group_key: tuple[str, ...],
    group_papers: list[dict[str, Any]],
    all_groups: dict[tuple[str, ...], list[dict[str, Any]]],
) -> dict[str, Any]:
    rct_count = sum(1 for p in group_papers if p.get("study_type") == "RCT")
    cohort_count = sum(1 for p in group_papers if p.get("study_type") == "Cohort")
    ma_count = sum(1 for p in group_papers if p.get("study_type") == "Meta-Analysis")
    primary_count = rct_count + cohort_count

    primary_years = [p["year"] for p in group_papers if p.get("study_type") in ("RCT", "Cohort") and p.get("year")]
    ma_years = [p["year"] for p in group_papers if p.get("study_type") == "Meta-Analysis" and p.get("year")]

    newest_study_year = max(primary_years) if primary_years else None
    newest_ma_year = max(ma_years) if ma_years else None

    sample = group_papers[0]
    population = sample.get("population_normalized") or "not_specified"
    intervention = sample.get("intervention_class") or "not_specified"
    comparison = sample.get("comparison_class") or "not_specified"
    outcome_domain = sample.get("outcome_domain") or "not_specified"
    outcome_specific = sample.get("outcome_specific") or "not_specified"
    raw_outcome = sample.get("outcome") or "not_specified"

    gap_type = "NONE"
    rationale = "No clear meta-analysis opportunity detected."
    new_studies_after_ma = 0

    if primary_count >= 3 and ma_count == 0:
        gap_type = "NEW_MA"
        rationale = f"{primary_count} primary studies ({rct_count} RCTs, {cohort_count} cohorts) exist with no meta-analysis."
    elif ma_count >= 1 and newest_ma_year is not None and newest_study_year is not None:
        new_studies_after_ma = sum(
            1 for p in group_papers
            if p.get("study_type") in ("RCT", "Cohort") and p.get("year") and p["year"] > newest_ma_year
        )
        if newest_study_year - newest_ma_year >= 2 and new_studies_after_ma >= 2:
            gap_type = "UPDATE_MA"
            rationale = f"Most recent meta-analysis is from {newest_ma_year}, but {new_studies_after_ma} new primary studies have been published since."

    if gap_type == "NONE" and primary_count >= 3:
        related_ma = _find_related_ma(group_key, all_groups)
        if related_ma:
            related_pop = related_ma[0].get("population_normalized") or "not_specified"
            if related_pop != population and related_pop != "not_specified":
                gap_type = "SUBGROUP_MA"
                rationale = f"Existing meta-analysis focuses on {related_pop}; this subgroup ({population}) has {primary_count} primary studies but no dedicated synthesis."
            elif related_pop == "not_specified":
                gap_type = "SUBGROUP_MA"
                rationale = f"Existing meta-analysis pools a broad population; this distinct subgroup ({population}) has {primary_count} primary studies without focused synthesis."

    priority = _compute_priority(gap_type, primary_count, new_studies_after_ma)

    return {
        "population_normalized": population,
        "intervention_class": intervention,
        "comparison_class": comparison,
        "outcome_domain": outcome_domain,
        "outcome_specific": raw_outcome if len(group_key) == 4 else outcome_specific,
        "rct_count": rct_count,
        "cohort_count": cohort_count,
        "ma_count": ma_count,
        "newest_study_year": newest_study_year,
        "newest_ma_year": newest_ma_year,
        "gap_type": gap_type,
        "priority": priority,
        "rationale": rationale,
    }


def _find_related_ma(
    group_key: tuple[str, ...],
    all_groups: dict[tuple[str, ...], list[dict[str, Any]]],
) -> list[dict[str, Any]] | None:
    intervention = group_key[0]
    comparison = group_key[1]
    outcome_domain = group_key[3] if len(group_key) >= 4 else None
    outcome_specific = group_key[4] if len(group_key) >= 5 else None

    for key, papers in all_groups.items():
        if len(key) < 4:
            continue
        if key[0] != intervention or key[1] != comparison:
            continue
        if outcome_domain is not None and key[3] != outcome_domain:
            continue
        if len(key) >= 5 and outcome_specific is not None and key[4] != outcome_specific:
            continue
        ma_papers = [p for p in papers if p.get("study_type") == "Meta-Analysis"]
        if ma_papers:
            return ma_papers
    return None


def _compute_priority(gap_type: str, primary_count: int, new_studies_after_ma: int) -> str:
    if gap_type == "NEW_MA":
        if primary_count >= 5:
            return "HIGH"
        if 3 <= primary_count <= 4:
            return "MEDIUM"
    elif gap_type == "UPDATE_MA":
        if new_studies_after_ma >= 4:
            return "HIGH"
        if 2 <= new_studies_after_ma <= 3:
            return "MEDIUM"
    elif gap_type == "SUBGROUP_MA":
        if primary_count >= 5:
            return "HIGH"
        if 3 <= primary_count <= 4:
            return "MEDIUM"
    return "LOW"
