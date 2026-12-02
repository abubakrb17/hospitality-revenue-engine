from __future__ import annotations
import os
import re
import time
from typing import Type
from dotenv import load_dotenv
from google import genai
from google.genai import errors, types
from pydantic import BaseModel
from rev_intel.config import PROJECT_ROOT

_RETRY_DELAY_RE = re.compile(r"retry in (\d+(?:\.\d+)?)s", re.IGNORECASE)


def call_gemini_structured(
    system_prompt: str,
    user_prompt: str,
    model_id: str,
    response_schema: Type[BaseModel],
    max_rate_limit_retries: int = 4,
) -> tuple[str, int, int]:
    """Call Gemini with strict JSON schema output and automatic 429 rate-limit backoff."""
    load_dotenv(PROJECT_ROOT / ".env", override=True)
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError(
            "GEMINI_API_KEY is missing. Add GEMINI_API_KEY=... to ~/projects/hospitality-revenue-engine/.env"
        )

    client = genai.Client(api_key=api_key)
    for attempt in range(max_rate_limit_retries + 1):
        try:
            response = client.models.generate_content(
                model=model_id,
                contents=user_prompt,
                config=types.GenerateContentConfig(
                    system_instruction=system_prompt,
                    temperature=0.0,
                    response_mime_type="application/json",
                    response_schema=response_schema,
                ),
            )
            raw_text = (response.text or "").strip()
            if not raw_text:
                raise ValueError(f"Model {model_id} returned an empty response.")
            usage = getattr(response, "usage_metadata", None)
            in_tok = int(getattr(usage, "prompt_token_count", 0) or 0)
            out_tok = int(getattr(usage, "candidates_token_count", 0) or 0)
            return raw_text, in_tok, out_tok
        except errors.ClientError as exc:
            err_text = str(exc)
            is_rate_limit = ("429" in err_text) or ("RESOURCE_EXHAUSTED" in err_text)
            if not is_rate_limit or attempt >= max_rate_limit_retries:
                raise
            m = _RETRY_DELAY_RE.search(err_text)
            wait_sec = (float(m.group(1)) + 2.0) if m else (15.0 * (attempt + 1))
            print(f"  [rate-limit 429] backing off {wait_sec:.1f}s (retry {attempt + 1}/{max_rate_limit_retries})...", flush=True)
            time.sleep(wait_sec)

    raise RuntimeError("Exceeded maximum rate-limit retries.")
