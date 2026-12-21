import os
from functools import lru_cache
from typing import Any

from dotenv import load_dotenv
from groq import Groq

MODEL = "openai/gpt-oss-20b"


@lru_cache(maxsize=1)
def get_groq_client() -> Any:
    load_dotenv(override=True)
    api_key = os.getenv("GROQ_API_KEY")
    if not api_key:
        raise RuntimeError("GROQ_API_KEY is not configured in the environment or .env")
    return Groq(api_key=api_key)
