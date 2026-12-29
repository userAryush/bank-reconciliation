from pathlib import Path
import os

from dotenv import load_dotenv
from google import genai
from pydantic import BaseModel


class Ping(BaseModel):
    ok: bool
    message: str


def main() -> None:
    env_path = Path(__file__).resolve().parents[1] / "bank_erp" / ".env"
    load_dotenv(env_path)

    api_key = os.getenv("GEMINI_API_KEY")
    model = os.getenv("GEMINI_MODEL")
    missing = [
        name
        for name, value in (
            ("GEMINI_API_KEY", api_key),
            ("GEMINI_MODEL", model),
        )
        if not value
    ]
    if missing:
        print(f"Missing required environment variable(s): {', '.join(missing)}")
        return

    client = genai.Client()
    response = client.models.generate_content(
        model=model,
        contents="Reply with a short ping status in JSON with ok=true and a message.",
        config={
            "response_mime_type": "application/json",
            "response_json_schema": Ping.model_json_schema(),
        },
    )

    ping = Ping.model_validate_json(response.text)
    print(ping)


if __name__ == "__main__":
    main()
