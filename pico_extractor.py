import json
import time
from typing import Any, Callable

import database as db
import ollama_client

MAX_RETRIES = 3


def extract_pico_for_topic(
    topic: str,
    model: str,
    progress_callback: Callable[[dict[str, Any]], None] | None = None,
    should_stop: Callable[[], bool] | None = None,
) -> None:
    total_papers = db.get_paper_count(topic)
    already_processed = db.get_processed_count(topic)
    unprocessed = db.get_unprocessed_papers(topic)
    remaining = len(unprocessed)

    if remaining == 0:
        print(f"No unprocessed papers for topic '{topic}'. Already processed {already_processed}/{total_papers}.")
        if progress_callback:
            progress_callback({
                "topic": topic,
                "processed": already_processed,
                "total": total_papers,
                "current_pmid": None,
                "status": "idle",
            })
        return

    print(f"Resuming PICO extraction for '{topic}': {already_processed}/{total_papers} already processed, {remaining} remaining.")

    if progress_callback:
        progress_callback({
            "topic": topic,
            "processed": already_processed,
            "total": total_papers,
            "current_pmid": None,
            "status": "extracting",
        })

    for index, row in enumerate(unprocessed, start=1):
        pmid = row["pmid"]
        abstract = row["abstract"] or ""
        overall_processed = already_processed + index - 1

        print(f"Processing {index}/{remaining} (overall {overall_processed}/{total_papers})... (PMID: {pmid})")

        if progress_callback:
            progress_callback({
                "topic": topic,
                "processed": overall_processed,
                "total": total_papers,
                "current_pmid": pmid,
                "status": "extracting",
            })

        pico = None
        raw_json = ""
        for attempt in range(MAX_RETRIES):
            try:
                pico = ollama_client.extract_pico(model, abstract)
                raw_json = json.dumps(pico)
                break
            except Exception as e:
                print(f"  Attempt {attempt + 1}/{MAX_RETRIES} failed for PMID {pmid}: {e}")
                if attempt < MAX_RETRIES - 1:
                    time.sleep(1)
                else:
                    print(f"  Giving up on PMID {pmid}, marking as processed with not_specified")

        if pico is None:
            pico = {key: "not_specified" for key in ollama_client.DEFAULT_KEYS}
            raw_json = json.dumps(pico)

        db.update_paper_with_pico(topic, pmid, pico, raw_json)

        if should_stop is not None and should_stop():
            print(f"Shutdown requested; stopping PICO extraction for '{topic}' after finishing the current paper.")
            break

    if progress_callback:
        progress_callback({
            "topic": topic,
            "processed": db.get_processed_count(topic),
            "total": total_papers,
            "current_pmid": None,
            "status": "idle",
        })
