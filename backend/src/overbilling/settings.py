from pathlib import Path

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[3]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT / ".env", extra="ignore")

    openai_api_key: SecretStr | None = None
    llm_cheap_model: str = "gpt-6-luna"
    llm_strong_model: str = "gpt-6.2-sol"
    embedding_model: str = "text-embedding-3-small"
    api_token: SecretStr | None = None
    database_url: str = "postgresql://overbilling:overbilling@127.0.0.1:5541/overbilling"
    database_ro_url: str = "postgresql://overbilling_ro:overbilling_ro@127.0.0.1:5541/overbilling"
    data_dir: Path = ROOT / "data" / "v1"
    evals_dir: Path = ROOT / "evals"
    # uploaded invoices and test copies each keep a file on disk
    max_stored_copies: int = 500

    @property
    def provider(self) -> str:
        return "openai" if self.openai_api_key else "scripted"
