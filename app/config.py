from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT / ".env", extra="ignore")

    database_url: str = "postgresql://docintel@127.0.0.1:5433/docintel"
    test_database_url: str = ""
    api_key: str = ""

    allow_signup: bool = True
    signups_per_hour: int = 50
    login_attempts: int = 8  # wrong passwords per address in 15 minutes
    session_days: int = 14

    # Set both when the website runs on a host that limits uploads (Vercel: 4.5 MB). Browsers then upload straight to PUBLIC_URL.
    public_url: str = ""
    web_origin: str = ""

    data_dir: Path = ROOT / ".data"
    max_upload_mb: int = 500
    max_files_per_upload: int = 50
    max_pages: int = 5000
    max_sheet_rows: int = 200_000

    workers: int = 6
    pages_per_job: int = 10
    job_lease_seconds: int = 300
    job_max_attempts: int = 3

    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.5-flash-lite"
    llm_requests_per_minute: int = 8
    llm_requests_per_day: int = 200
    llm_invoices_per_request: int = 5

    # Takes over when Gemini fails or its quota is used up. Works alone too. The model must accept images.
    groq_api_key: str = ""
    groq_model: str = "qwen/qwen3.8-27b"
    groq_requests_per_minute: int = 1  # the free tier's 8,000 tokens a minute are about one scanned invoice
    groq_requests_per_day: int = 100

    embedding_model: str = "BAAI/bge-small-en-v1.5"
    review_confidence: float = 0.7

    @property
    def files_dir(self) -> Path:
        return self.data_dir / "files"

    @property
    def tessdata_dir(self) -> Path:
        return self.data_dir / "tessdata"

    @property
    def models_dir(self) -> Path:
        return self.data_dir / "models"


settings = Settings()
