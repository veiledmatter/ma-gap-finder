import json
import re
import requests
from typing import Any

OLLAMA_BASE_URL = "http://localhost:11434"

SYSTEM_PROMPT = (
    "You are a medical literature analyst. Extract PICO from the abstract and normalize interventions, "
    "comparators, populations, and outcomes into standardized medical taxonomy categories. Return ONLY valid JSON. "
    "No markdown, no explanations, no code blocks. Use exactly these keys: Population, Population_Normalized, "
    "Intervention, Intervention_Class, Comparison, Comparison_Class, Outcome, Outcome_Domain, Outcome_Specific, "
    "Time, StudyType. For missing fields use 'not_specified'. Normalize as follows: Intervention_Class should be "
    "the drug class or treatment category (e.g., 'corticosteroids', 'gene_therapy', 'antibodies', 'NSAIDs', "
    "'standard_care'). Comparison_Class should be the comparator category (e.g., 'placebo_sham', "
    "'standard_of_care', 'active_comparator'). Population_Normalized should be the specific patient subgroup "
    "(e.g., 'SMA_Type_I', 'SMA_Type_II_III', 'pre_symptomatic_SMA', 'adult_als'). Outcome_Domain should be the "
    "broad outcome category (e.g., 'motor_function', 'survival', 'respiratory', 'adverse_events', "
    "'quality_of_life', 'biomarker'). Outcome_Specific should be the exact scale or measurement name, normalized "
    "(e.g., 'HFMSE', 'CHOP-INTEND', '6MWT', 'MFM32', 'ALSFRS-R', 'FVC'). Be concise and consistent."
)

DEFAULT_KEYS = [
    "Population", "Population_Normalized", "Intervention", "Intervention_Class",
    "Comparison", "Comparison_Class", "Outcome", "Outcome_Domain", "Outcome_Specific",
    "Time", "StudyType",
]


def check_ollama() -> bool:
    try:
        response = requests.get(f"{OLLAMA_BASE_URL}/api/tags", timeout=5)
        return response.status_code == 200
    except requests.RequestException:
        return False


def get_available_models() -> list[str]:
    try:
        response = requests.get(f"{OLLAMA_BASE_URL}/api/tags", timeout=5)
        response.raise_for_status()
        data = response.json()
        models = [m.get("name") or m.get("model") for m in data.get("models", [])]
        return [m for m in models if m]
    except requests.RequestException:
        return ["qwen2.5:7b", "llama3.1:8b"]


def verify_model_exists(model: str) -> bool:
    models = get_available_models()
    return any(m == model or m.startswith(model + ":") for m in models)


def _build_payload(model: str, prompt: str, system: str) -> dict[str, Any]:
    return {
        "model": model,
        "prompt": prompt,
        "system": system,
        "stream": False,
        "options": {
            "temperature": 0.2,
            "num_predict": 512,
        },
    }


def _clean_json_response(text: str) -> str:
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?", "", text)
        text = re.sub(r"```$", "", text)
        text = text.strip()
    return text


def _parse_json(text: str) -> dict[str, Any]:
    cleaned = _clean_json_response(text)
    parsed = json.loads(cleaned)
    if not isinstance(parsed, dict):
        raise ValueError("Parsed JSON is not an object")
    return parsed


def _fallback_pico() -> dict[str, str]:
    return {key: "not_specified" for key in DEFAULT_KEYS}


def extract_pico(model: str, abstract: str) -> dict[str, Any]:
    if not check_ollama():
        raise ConnectionError(f"Ollama is not running at {OLLAMA_BASE_URL}. Please start Ollama and pull your chosen model.")

    base_prompt = f"Abstract: {abstract.strip()}"
    prompts = [
        base_prompt,
        "Return only a JSON object for this abstract. " + base_prompt,
        "Strict JSON only, no prose. " + base_prompt,
    ]

    last_error: Exception | None = None
    for attempt, prompt in enumerate(prompts):
        try:
            payload = _build_payload(model, prompt, SYSTEM_PROMPT)
            response = requests.post(
                f"{OLLAMA_BASE_URL}/api/generate",
                json=payload,
                timeout=60,
            )
            response.raise_for_status()
            data = response.json()
            raw_text = data.get("response", "")
            parsed = _parse_json(raw_text)
            for key in DEFAULT_KEYS:
                if key not in parsed:
                    parsed[key] = "not_specified"
                elif parsed[key] is None:
                    parsed[key] = "not_specified"
                elif not isinstance(parsed[key], str):
                    parsed[key] = str(parsed[key])
            return parsed
        except (json.JSONDecodeError, ValueError, KeyError) as e:
            last_error = e
            print(f"Ollama JSON parse attempt {attempt + 1} failed: {e}")
        except requests.RequestException as e:
            raise ConnectionError(f"Ollama request failed: {e}") from e

    print(f"Ollama failed to return valid JSON after retries: {last_error}")
    return _fallback_pico()
