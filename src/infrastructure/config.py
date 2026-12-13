from pydantic import AliasChoices, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from functools import lru_cache
from sqlalchemy.engine import URL, make_url

class AppConfig(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", str_strip_whitespace=True)

class FrontendSettings(AppConfig):
    API_BASE_URL: str = "http://127.0.0.1:8000"
    API_USERNAME: str
    API_PASSWORD: str

class BackendSettings(AppConfig):
    PROJECT_NAME: str = "Enterprise SQL Agent"
    CUBE_API_URL: str = ""
    GEMINI_API_KEY: SecretStr = Field(validation_alias=AliasChoices("GEMINI_API_KEY", "GOOGLE_API_KEY"))
    GEMINI_MODEL: str = "gemini-3.5-flash-lite"

    # API Security
    JWT_SECRET_KEY: str = "fallback_secret"
    JWT_ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 30
    API_USERNAME: str
    API_PASSWORD: str

    # LangSmith Observability
    LANGCHAIN_TRACING_V2: str = "true"
    LANGCHAIN_ENDPOINT: str = "https://api.smith.langchain.com"
    LANGCHAIN_API_KEY: str | None = None
    LANGCHAIN_PROJECT: str = "sql-analyst-agent-prod"

    # Database components
    POSTGRES_USER: str
    POSTGRES_PASSWORD: str
    POSTGRES_DB: str
    POSTGRES_HOST: str = "localhost"
    POSTGRES_PORT: int = 5432
    DATABASE_URL: str
    
    @property
    def ASYNC_DATABASE_URL(self) -> URL:
        url = make_url(self.DATABASE_URL)
        if url.drivername in {"postgres", "postgresql", "postgresql+asyncpg"}:
            url = url.set(drivername="postgresql+psycopg")
            if "ssl" in url.query:
                sslmode = url.query.get("sslmode", url.query["ssl"])
                url = url.difference_update_query(["ssl"]).update_query_dict({"sslmode": sslmode})
        return url

@lru_cache()
def get_frontend_settings() -> FrontendSettings:
    return FrontendSettings()

@lru_cache()
def get_backend_settings() -> BackendSettings:
    return BackendSettings()
