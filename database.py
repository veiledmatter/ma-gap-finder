import os
import re
import sqlite3
import shutil
from pathlib import Path
from typing import Any

DATA_ROOT = Path(__file__).parent / "data"


def sanitize_topic_name(name: str) -> str:
    """Convert a free-text topic into a safe folder name."""
    safe = name.lower().strip()
    safe = re.sub(r"[^a-z0-9]+", "_", safe)
    safe = re.sub(r"_+", "_", safe)
    safe = safe.strip("_")
    safe = safe[:50]
    if not safe:
        safe = "untitled_topic"
    return safe


def get_topic_path(topic: str) -> Path:
    safe = sanitize_topic_name(topic)
    return DATA_ROOT / safe


def get_db_path(topic: str) -> Path:
    return get_topic_path(topic) / "papers.db"


def _ensure_topic_dir(topic: str) -> Path:
    path = get_topic_path(topic)
    path.mkdir(parents=True, exist_ok=True)
    return path


def _get_connection(topic: str) -> sqlite3.Connection:
    _ensure_topic_dir(topic)
    db_path = get_db_path(topic)
    conn = sqlite3.connect(str(db_path), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


_INIT_SQL = """
CREATE TABLE IF NOT EXISTS papers (
    id INTEGER PRIMARY KEY,
    pmid TEXT UNIQUE,
    title TEXT,
    abstract TEXT,
    year INTEGER,
    journal TEXT,
    publication_type TEXT,
    study_type TEXT,
    pico_json TEXT,
    population TEXT,
    population_normalized TEXT,
    intervention TEXT,
    intervention_class TEXT,
    comparison TEXT,
    comparison_class TEXT,
    outcome TEXT,
    outcome_domain TEXT,
    outcome_specific TEXT,
    time TEXT,
    processed INTEGER DEFAULT 0,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS pico_groups (
    id INTEGER PRIMARY KEY,
    population_normalized TEXT,
    intervention_class TEXT,
    comparison_class TEXT,
    outcome_domain TEXT,
    outcome_specific TEXT,
    rct_count INTEGER DEFAULT 0,
    cohort_count INTEGER DEFAULT 0,
    ma_count INTEGER DEFAULT 0,
    newest_study_year INTEGER,
    newest_ma_year INTEGER,
    gap_type TEXT,
    priority TEXT,
    rationale TEXT,
    outcome_granularity TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_papers_processed ON papers(processed);
CREATE INDEX IF NOT EXISTS idx_papers_pmid ON papers(pmid);
CREATE INDEX IF NOT EXISTS idx_pico_groups_granularity ON pico_groups(outcome_granularity);
CREATE INDEX IF NOT EXISTS idx_pico_groups_gap ON pico_groups(gap_type);
"""


def init_db(topic: str) -> None:
    conn = _get_connection(topic)
    try:
        conn.executescript(_INIT_SQL)
        conn.commit()
    finally:
        conn.close()


def insert_papers(topic: str, papers: list[dict[str, Any]]) -> int:
    init_db(topic)
    conn = _get_connection(topic)
    try:
        before = conn.execute("SELECT COUNT(*) FROM papers").fetchone()[0]
        values = [
            (
                paper.get("pmid"),
                paper.get("title"),
                paper.get("abstract"),
                paper.get("year"),
                paper.get("journal"),
                paper.get("publication_type"),
                paper.get("study_type"),
            )
            for paper in papers
        ]
        conn.executemany(
            """
            INSERT OR IGNORE INTO papers
            (pmid, title, abstract, year, journal, publication_type, study_type, processed)
            VALUES (?, ?, ?, ?, ?, ?, ?, 0)
            """,
            values,
        )
        conn.commit()
        after = conn.execute("SELECT COUNT(*) FROM papers").fetchone()[0]
        return after - before
    except sqlite3.Error as e:
        print(f"DB insert error: {e}")
        conn.rollback()
        return 0
    finally:
        conn.close()


def get_unprocessed_papers(topic: str, limit: int | None = None) -> list[sqlite3.Row]:
    init_db(topic)
    conn = _get_connection(topic)
    try:
        sql = "SELECT * FROM papers WHERE processed = 0 ORDER BY id"
        params: tuple[Any, ...] = ()
        if limit is not None:
            sql += " LIMIT ?"
            params = (limit,)
        rows = conn.execute(sql, params).fetchall()
        return rows
    finally:
        conn.close()


def get_paper_count(topic: str) -> int:
    init_db(topic)
    conn = _get_connection(topic)
    try:
        row = conn.execute("SELECT COUNT(*) FROM papers").fetchone()
        return row[0] if row else 0
    finally:
        conn.close()


def get_processed_count(topic: str) -> int:
    init_db(topic)
    conn = _get_connection(topic)
    try:
        row = conn.execute("SELECT COUNT(*) FROM papers WHERE processed = 1").fetchone()
        return row[0] if row else 0
    finally:
        conn.close()


def update_paper_with_pico(topic: str, pmid: str, pico: dict[str, Any], raw_json: str) -> None:
    init_db(topic)
    conn = _get_connection(topic)
    try:
        conn.execute(
            """
            UPDATE papers SET
                pico_json = ?,
                population = ?,
                population_normalized = ?,
                intervention = ?,
                intervention_class = ?,
                comparison = ?,
                comparison_class = ?,
                outcome = ?,
                outcome_domain = ?,
                outcome_specific = ?,
                time = ?,
                processed = 1
            WHERE pmid = ?
            """,
            (
                raw_json,
                _str(pico.get("Population")),
                _str(pico.get("Population_Normalized")),
                _str(pico.get("Intervention")),
                _str(pico.get("Intervention_Class")),
                _str(pico.get("Comparison")),
                _str(pico.get("Comparison_Class")),
                _str(pico.get("Outcome")),
                _str(pico.get("Outcome_Domain")),
                _str(pico.get("Outcome_Specific")),
                _str(pico.get("Time")),
                pmid,
            ),
        )
        conn.commit()
    finally:
        conn.close()


def mark_paper_processed(topic: str, pmid: str) -> None:
    init_db(topic)
    conn = _get_connection(topic)
    try:
        conn.execute(
            "UPDATE papers SET processed = 1 WHERE pmid = ?",
            (pmid,),
        )
        conn.commit()
    finally:
        conn.close()


def _str(value: Any) -> str:
    if value is None:
        return "not_specified"
    s = str(value).strip()
    return s if s else "not_specified"


def clear_pico_groups(topic: str, granularity: str | None = None) -> None:
    init_db(topic)
    conn = _get_connection(topic)
    try:
        if granularity:
            conn.execute("DELETE FROM pico_groups WHERE outcome_granularity = ?", (granularity,))
        else:
            conn.execute("DELETE FROM pico_groups")
        conn.commit()
    finally:
        conn.close()


def store_pico_groups(topic: str, groups: list[dict[str, Any]], granularity: str) -> None:
    init_db(topic)
    conn = _get_connection(topic)
    try:
        for group in groups:
            conn.execute(
                """
                INSERT INTO pico_groups
                (population_normalized, intervention_class, comparison_class, outcome_domain,
                 outcome_specific, rct_count, cohort_count, ma_count, newest_study_year,
                 newest_ma_year, gap_type, priority, rationale, outcome_granularity)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    group.get("population_normalized"),
                    group.get("intervention_class"),
                    group.get("comparison_class"),
                    group.get("outcome_domain"),
                    group.get("outcome_specific"),
                    group.get("rct_count", 0),
                    group.get("cohort_count", 0),
                    group.get("ma_count", 0),
                    group.get("newest_study_year"),
                    group.get("newest_ma_year"),
                    group.get("gap_type"),
                    group.get("priority"),
                    group.get("rationale"),
                    granularity,
                ),
            )
        conn.commit()
    finally:
        conn.close()


def get_pico_groups(topic: str, granularity: str | None = None, gap_type: str | None = None,
                    priority: str | None = None) -> list[sqlite3.Row]:
    init_db(topic)
    conn = _get_connection(topic)
    try:
        sql = "SELECT * FROM pico_groups WHERE 1=1"
        params: list[Any] = []
        if granularity:
            sql += " AND outcome_granularity = ?"
            params.append(granularity)
        if gap_type:
            sql += " AND gap_type = ?"
            params.append(gap_type)
        if priority:
            sql += " AND priority = ?"
            params.append(priority)
        sql += " ORDER BY CASE priority WHEN 'HIGH' THEN 1 WHEN 'MEDIUM' THEN 2 WHEN 'LOW' THEN 3 ELSE 4 END, id"
        rows = conn.execute(sql, params).fetchall()
        return rows
    finally:
        conn.close()


def get_papers_in_group(topic: str, group: dict[str, Any], granularity: str) -> list[sqlite3.Row]:
    init_db(topic)
    conn = _get_connection(topic)
    try:
        base_sql = """
            SELECT * FROM papers
            WHERE processed = 1
              AND intervention_class = ?
              AND comparison_class = ?
              AND population_normalized = ?
        """
        params = [
            group.get("intervention_class"),
            group.get("comparison_class"),
            group.get("population_normalized"),
        ]

        if granularity == "broad":
            base_sql += " AND outcome_domain = ?"
            params.append(group.get("outcome_domain"))
        elif granularity == "medium":
            base_sql += " AND outcome_domain = ? AND outcome_specific = ?"
            params.extend([group.get("outcome_domain"), group.get("outcome_specific")])
        else:
            base_sql += " AND LOWER(TRIM(outcome)) = LOWER(TRIM(?))"
            params.append(group.get("outcome_specific") or group.get("outcome_domain") or "")

        rows = conn.execute(base_sql, params).fetchall()
        return rows
    finally:
        conn.close()


def get_papers(topic: str) -> list[sqlite3.Row]:
    init_db(topic)
    conn = _get_connection(topic)
    try:
        return conn.execute("SELECT * FROM papers ORDER BY year DESC, id DESC").fetchall()
    finally:
        conn.close()


def get_topics() -> list[str]:
    if not DATA_ROOT.exists():
        return []
    topics = []
    for item in sorted(DATA_ROOT.iterdir()):
        if item.is_dir() and (item / "papers.db").exists():
            topics.append(item.name)
    return topics


def clear_topic(topic: str) -> None:
    path = get_topic_path(topic)
    if path.exists():
        shutil.rmtree(path)


def clear_all_topics() -> None:
    if DATA_ROOT.exists():
        shutil.rmtree(DATA_ROOT)
