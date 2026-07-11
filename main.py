import csv
import datetime
import io
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, PlainTextResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import backup
import database as db
import gap_analyzer
import ollama_client
import pico_extractor
import pubmed_client

STATIC_DIR = os.path.join(os.path.dirname(__file__), "static")

_progress_store: dict[str, dict[str, Any]] = {}
_progress_lock = threading.Lock()

_shutdown_requested = False
_active_extraction_thread: threading.Thread | None = None
_active_extraction_lock = threading.Lock()
_active_search_thread: threading.Thread | None = None
_active_search_lock = threading.Lock()
_uvicorn_server: Any = None


def _set_progress(topic: str, data: dict[str, Any]) -> None:
    with _progress_lock:
        existing = _progress_store.get(topic, {})
        if "started_at" in existing and "started_at" not in data:
            data = {**data, "started_at": existing["started_at"]}
        _progress_store[topic] = data


def _get_progress(topic: str) -> dict[str, Any]:
    with _progress_lock:
        return _progress_store.get(topic, {
            "topic": topic,
            "processed": db.get_processed_count(topic),
            "total": db.get_paper_count(topic),
            "current_pmid": None,
            "status": "idle",
        })


def _set_extraction_thread(thread: threading.Thread | None) -> None:
    global _active_extraction_thread
    with _active_extraction_lock:
        _active_extraction_thread = thread


def _get_extraction_thread() -> threading.Thread | None:
    with _active_extraction_lock:
        return _active_extraction_thread


def _set_search_thread(thread: threading.Thread | None) -> None:
    global _active_search_thread
    with _active_search_lock:
        _active_search_thread = thread


def _get_search_thread() -> threading.Thread | None:
    with _active_search_lock:
        return _active_search_thread


@asynccontextmanager
async def lifespan(app: FastAPI):
    os.makedirs(STATIC_DIR, exist_ok=True)
    yield
    _progress_store.clear()


app = FastAPI(title="MA Gap Finder", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


class SearchRequest(BaseModel):
    topic: str
    query: str
    year_from: int | None = None
    year_to: int | None = None


class ExtractRequest(BaseModel):
    topic: str
    model: str


class AnalyzeRequest(BaseModel):
    topic: str
    granularity: str


class ClearRequest(BaseModel):
    topic: str


def _row_to_dict(row: Any) -> dict[str, Any]:
    return {key: row[key] for key in row.keys()}


@app.get("/")
async def root():
    return FileResponse(os.path.join(STATIC_DIR, "index.html"))


@app.post("/api/search")
async def search(request: SearchRequest):
    if not request.topic.strip():
        raise HTTPException(status_code=400, detail="Topic name is required.")

    existing_search = _get_search_thread()
    if existing_search is not None and existing_search.is_alive():
        raise HTTPException(status_code=409, detail="A search is already running. Please wait for it to finish.")

    query = request.query.strip() or request.topic.strip()

    _set_progress(request.topic, {
        "topic": request.topic,
        "processed": 0,
        "total": 0,
        "current_pmid": None,
        "status": "searching",
        "stage": "searching_pubmed",
        "total_found": 0,
        "fetched_count": 0,
        "stored_count": 0,
        "message": "Starting PubMed search...",
    })

    def search_progress(data: dict[str, Any]) -> None:
        _set_progress(request.topic, {**data, "topic": request.topic})

    def run_search():
        _set_search_thread(threading.current_thread())
        try:
            result = pubmed_client.search_and_fetch(
                query,
                year_from=request.year_from,
                year_to=request.year_to,
                progress_callback=search_progress,
            )
            total_found = result["total_found"]
            papers = result["papers"]

            if total_found == 0 or not papers:
                _set_progress(request.topic, {
                    "topic": request.topic,
                    "status": "idle",
                    "stage": "done",
                    "total_found": 0,
                    "fetched_count": 0,
                    "stored_count": 0,
                    "message": "No papers found.",
                })
                return

            _set_progress(request.topic, {
                "topic": request.topic,
                "status": "searching",
                "stage": "storing_papers",
                "total_found": total_found,
                "fetched_count": len(papers),
                "stored_count": 0,
                "message": f"Scraped {len(papers)} abstracts. Storing in database...",
            })

            stored = db.insert_papers(request.topic, papers)

            _set_progress(request.topic, {
                "topic": request.topic,
                "status": "idle",
                "stage": "done",
                "total_found": total_found,
                "fetched_count": len(papers),
                "stored_count": stored,
                "message": f"Search complete. Found {total_found} papers, stored {stored} with abstracts.",
            })

            backup.backup_data()
        except Exception as e:
            print(f"Search thread error: {e}")
            _set_progress(request.topic, {
                "topic": request.topic,
                "status": "error",
                "stage": "error",
                "message": f"PubMed search failed: {e}",
            })
        finally:
            _set_search_thread(None)

    thread = threading.Thread(target=run_search, daemon=True)
    thread.start()

    return {
        "topic": request.topic,
        "message": "Search started. Watch progress below.",
    }


@app.post("/api/extract")
async def extract(request: ExtractRequest):
    if not request.topic.strip():
        raise HTTPException(status_code=400, detail="Topic name is required.")

    if not ollama_client.check_ollama():
        raise HTTPException(
            status_code=503,
            detail="Ollama is not running at localhost:11434. Please start Ollama and pull your chosen model.",
        )

    models = ollama_client.get_available_models()
    if request.model not in models and not any(m.startswith(request.model + ":") for m in models):
        raise HTTPException(
            status_code=400,
            detail=f"Model {request.model} not found. Run: ollama pull {request.model}",
        )

    unprocessed = db.get_unprocessed_papers(request.topic)
    if not unprocessed:
        return {"message": "No unprocessed papers to extract.", "topic": request.topic}

    def run_extraction():
        _set_extraction_thread(threading.current_thread())
        try:
            pico_extractor.extract_pico_for_topic(
                request.topic,
                request.model,
                progress_callback=lambda data: _set_progress(request.topic, data),
                should_stop=lambda: _shutdown_requested,
            )
        except Exception as e:
            print(f"Extraction thread error: {e}")
            _set_progress(request.topic, {
                "topic": request.topic,
                "status": "error",
                "error": str(e),
            })
        finally:
            backup.backup_data()
            _set_extraction_thread(None)

    _set_progress(request.topic, {
        "topic": request.topic,
        "processed": 0,
        "total": len(unprocessed),
        "current_pmid": None,
        "status": "extracting",
        "started_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
    })

    thread = threading.Thread(target=run_extraction, daemon=True)
    thread.start()

    return {"message": "Extraction started", "topic": request.topic}


@app.get("/api/progress")
async def progress(topic: str = Query(...)):
    return _get_progress(topic)


@app.get("/api/stats")
async def stats(topic: str = Query(...), granularity: str = Query("medium")):
    total = db.get_paper_count(topic)
    processed = db.get_processed_count(topic)
    groups = db.get_pico_groups(topic, granularity=granularity)
    non_none = [g for g in groups if g["gap_type"] != "NONE"]
    opportunities = len(non_none)

    pmids: set[str] = set()
    for group in non_none:
        group_dict = _row_to_dict(group)
        papers = db.get_papers_in_group(topic, group_dict, granularity)
        for paper in papers:
            if paper["pmid"]:
                pmids.add(paper["pmid"])

    return {
        "topic": topic,
        "granularity": granularity,
        "total_papers": total,
        "processed_papers": processed,
        "analyzed_papers": len(pmids),
        "opportunities": opportunities,
    }


@app.post("/api/analyze")
async def analyze(request: AnalyzeRequest):
    if not request.topic.strip():
        raise HTTPException(status_code=400, detail="Topic name is required.")
    if request.granularity not in ("broad", "medium", "narrow"):
        raise HTTPException(status_code=400, detail="Granularity must be broad, medium, or narrow.")

    _set_progress(request.topic, {
        "topic": request.topic,
        "processed": db.get_processed_count(request.topic),
        "total": db.get_paper_count(request.topic),
        "current_pmid": None,
        "status": "analyzing",
    })

    try:
        opportunities_found = gap_analyzer.analyze_gaps(request.topic, request.granularity)
    except Exception as e:
        _set_progress(request.topic, {"status": "idle"})
        raise HTTPException(status_code=500, detail=f"Gap analysis failed: {e}") from e

    _set_progress(request.topic, {
        "topic": request.topic,
        "processed": db.get_processed_count(request.topic),
        "total": db.get_paper_count(request.topic),
        "current_pmid": None,
        "status": "idle",
    })

    backup.backup_data()

    return {
        "topic": request.topic,
        "opportunities_found": opportunities_found,
        "granularity": request.granularity,
        "message": f"Analysis complete. {opportunities_found} opportunities found.",
    }


@app.get("/api/opportunities")
async def opportunities(
    topic: str = Query(...),
    granularity: str = Query("medium"),
    gap_type: str | None = Query(None),
    priority: str | None = Query(None),
):
    rows = db.get_pico_groups(topic, granularity=granularity, gap_type=gap_type, priority=priority)
    rows = [r for r in rows if r["gap_type"] != "NONE"]
    return {"topic": topic, "granularity": granularity, "opportunities": [_row_to_dict(r) for r in rows]}


@app.get("/api/opportunities/{group_id}/papers")
async def opportunity_papers(group_id: int, topic: str = Query(...), granularity: str = Query("medium")):
    groups = db.get_pico_groups(topic, granularity=granularity)
    group = next((g for g in groups if g["id"] == group_id), None)
    if not group:
        raise HTTPException(status_code=404, detail="Group not found.")

    group_dict = _row_to_dict(group)
    papers = db.get_papers_in_group(topic, group_dict, granularity)
    return {"topic": topic, "group": group_dict, "papers": [_row_to_dict(p) for p in papers]}


@app.get("/api/topics")
async def topics():
    return {"topics": db.get_topics()}


@app.delete("/api/clear")
async def clear_topic(request: ClearRequest):
    backup.backup_data()
    db.clear_topic(request.topic)
    with _progress_lock:
        _progress_store.pop(request.topic, None)
    return {"message": f"Cleared topic data for {request.topic}."}


@app.delete("/api/clear-all")
async def clear_all():
    backup.backup_data()
    db.clear_all_topics()
    with _progress_lock:
        _progress_store.clear()
    return {"message": "Cleared all topic data."}


@app.get("/api/models")
async def models():
    try:
        models_list = ollama_client.get_available_models()
        if not models_list:
            models_list = ["qwen2.5:7b", "llama3.1:8b"]
        return {"models": models_list}
    except Exception:
        return {"models": ["qwen2.5:7b", "llama3.1:8b"]}


@app.get("/api/download/opportunities")
async def download_opportunities(
    topic: str = Query(...),
    granularity: str = Query("medium"),
    format: str = Query("csv"),
):
    rows = db.get_pico_groups(topic, granularity=granularity)
    rows = [r for r in rows if r["gap_type"] != "NONE"]
    if format.lower() != "csv":
        raise HTTPException(status_code=400, detail="Only CSV format is supported.")

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([
        "Priority", "Gap Type", "Population", "Intervention Class", "Comparator Class",
        "Outcome Domain", "Outcome Specific", "RCTs", "Cohorts", "MAs",
        "Newest Study Year", "Newest MA Year", "Rationale",
    ])
    for r in rows:
        writer.writerow([
            r["priority"], r["gap_type"], r["population_normalized"],
            r["intervention_class"], r["comparison_class"], r["outcome_domain"],
            r["outcome_specific"], r["rct_count"], r["cohort_count"], r["ma_count"],
            r["newest_study_year"], r["newest_ma_year"], r["rationale"],
        ])

    output.seek(0)
    safe_topic = db.sanitize_topic_name(topic)
    filename = f"{safe_topic}_{granularity}_opportunities.csv"
    return StreamingResponse(
        io.BytesIO(output.getvalue().encode("utf-8-sig")),
        media_type="text/csv",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


@app.get("/api/download/papers")
async def download_papers(topic: str = Query(...), format: str = Query("csv")):
    rows = db.get_papers(topic)
    if format.lower() != "csv":
        raise HTTPException(status_code=400, detail="Only CSV format is supported.")

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([
        "PMID", "Title", "Year", "Journal", "Publication Type", "Study Type",
        "Population", "Population Normalized", "Intervention", "Intervention Class",
        "Comparison", "Comparison Class", "Outcome", "Outcome Domain", "Outcome Specific",
        "Time", "Processed",
    ])
    for r in rows:
        writer.writerow([
            r["pmid"], r["title"], r["year"], r["journal"], r["publication_type"], r["study_type"],
            r["population"], r["population_normalized"], r["intervention"], r["intervention_class"],
            r["comparison"], r["comparison_class"], r["outcome"], r["outcome_domain"], r["outcome_specific"],
            r["time"], r["processed"],
        ])

    output.seek(0)
    safe_topic = db.sanitize_topic_name(topic)
    filename = f"{safe_topic}_papers.csv"
    return StreamingResponse(
        io.BytesIO(output.getvalue().encode("utf-8-sig")),
        media_type="text/csv",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


@app.get("/api/download/report")
async def download_report(topic: str = Query(...), granularity: str = Query("medium")):
    rows = db.get_pico_groups(topic, granularity=granularity)
    opportunities = [r for r in rows if r["gap_type"] != "NONE"]
    papers = db.get_papers(topic)
    total_papers = len(papers)
    processed_papers = sum(1 for p in papers if p["processed"] == 1)

    lines = [
        f"# MA Gap Finder Report: {topic}",
        "",
        f"**Outcome granularity:** {granularity}",
        f"**Total papers:** {total_papers}",
        f"**Processed papers:** {processed_papers}",
        f"**Opportunities found:** {len(opportunities)}",
        "",
        "## Opportunities",
        "",
    ]

    for r in opportunities:
        lines.append(f"### {r['priority']} | {r['gap_type']}")
        lines.append("")
        lines.append(f"- **Population:** {r['population_normalized']}")
        lines.append(f"- **Intervention class:** {r['intervention_class']}")
        lines.append(f"- **Comparator class:** {r['comparison_class']}")
        lines.append(f"- **Outcome domain:** {r['outcome_domain']}")
        lines.append(f"- **Outcome specific:** {r['outcome_specific']}")
        lines.append(f"- **Primary studies:** {r['rct_count']} RCTs, {r['cohort_count']} cohorts")
        lines.append(f"- **Meta-analyses:** {r['ma_count']}")
        lines.append(f"- **Newest study year:** {r['newest_study_year']}")
        lines.append(f"- **Newest MA year:** {r['newest_ma_year']}")
        lines.append(f"- **Rationale:** {r['rationale']}")
        lines.append("")

    if not opportunities:
        lines.append("No meta-analysis opportunities detected at this granularity.")
        lines.append("")

    content = "\n".join(lines)
    safe_topic = db.sanitize_topic_name(topic)
    filename = f"{safe_topic}_{granularity}_report.md"
    return PlainTextResponse(
        content,
        media_type="text/markdown",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


def _cleanup_port(port: int) -> None:
    """On Windows, kill any non-current process listening on the given port."""
    try:
        result = subprocess.run(
            f"netstat -ano | findstr :{port}",
            shell=True,
            capture_output=True,
            text=True,
            check=False,
        )
        if not result.stdout.strip():
            return

        current_pid = os.getpid()
        pids_to_kill: set[int] = set()
        for line in result.stdout.strip().splitlines():
            parts = line.split()
            if len(parts) < 5:
                continue
            local_address = parts[1]
            if not local_address.endswith(f":{port}"):
                continue
            try:
                pid = int(parts[-1])
            except ValueError:
                continue
            if pid != current_pid:
                pids_to_kill.add(pid)

        for pid in pids_to_kill:
            print(f"Killing existing process {pid} using port {port}...")
            subprocess.run(
                f"taskkill /PID {pid} /F",
                shell=True,
                capture_output=True,
                check=False,
            )
            time.sleep(0.5)
    except Exception as e:
        print(f"Warning: could not clean up port {port}: {e}")


def _find_free_port(start_port: int = 8000, max_attempts: int = 10) -> int:
    """Return the first available port, starting at start_port."""
    for offset in range(max_attempts):
        port = start_port + offset
        _cleanup_port(port)
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            try:
                sock.bind(("0.0.0.0", port))
                return port
            except OSError:
                continue
    raise RuntimeError(
        f"Could not find a free port in range {start_port}-{start_port + max_attempts - 1}"
    )


def _wait_for_background_tasks() -> None:
    """Wait for any active background tasks to finish gracefully."""
    search_thread = _get_search_thread()
    if search_thread is not None and search_thread.is_alive():
        print("Waiting for active PubMed search to finish...")
        search_thread.join(timeout=300)
        if search_thread.is_alive():
            print("Warning: PubMed search thread did not stop in time.")
        else:
            print("PubMed search stopped gracefully.")

    extraction_thread = _get_extraction_thread()
    if extraction_thread is not None and extraction_thread.is_alive():
        print("Waiting for active PICO extraction to finish the current paper...")
        extraction_thread.join(timeout=300)
        if extraction_thread.is_alive():
            print("Warning: PICO extraction thread did not stop in time.")
        else:
            print("PICO extraction stopped gracefully.")


def _shutdown_handler(signum: int | None, frame: Any | None) -> None:
    """Signal handler for SIGINT/SIGTERM."""
    global _shutdown_requested
    _shutdown_requested = True
    print("\nShutting down gracefully...")
    if _uvicorn_server is not None:
        _uvicorn_server.should_exit = True


if __name__ == "__main__":
    import uvicorn

    signal.signal(signal.SIGINT, _shutdown_handler)
    signal.signal(signal.SIGTERM, _shutdown_handler)

    try:
        port = _find_free_port(8000)
    except RuntimeError as e:
        print(f"ERROR: {e}")
        sys.exit(1)

    print(f"Starting MA Gap Finder server on http://0.0.0.0:{port}")

    class _CustomServer(uvicorn.Server):
        def install_signal_handlers(self) -> None:
            # Signal handlers are registered manually so the application can
            # coordinate graceful shutdown with the active PICO extraction thread.
            pass

    config = uvicorn.Config(app, host="0.0.0.0", port=port, log_level="info")
    _uvicorn_server = _CustomServer(config=config)

    try:
        _uvicorn_server.run()
    except KeyboardInterrupt:
        _shutdown_handler(None, None)
    finally:
        _wait_for_background_tasks()
