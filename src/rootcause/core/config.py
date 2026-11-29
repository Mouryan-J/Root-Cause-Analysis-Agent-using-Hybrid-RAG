from functools import lru_cache
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # LLM API keys
    openai_api_key: str = Field(default="", description="OpenAI API key")
    anthropic_api_key: str = Field(default="", description="Anthropic API key")
    cohere_api_key: str = Field(default="", description="Cohere API key for reranking")

    # PostgreSQL
    database_url: str = Field(
        default="postgresql+asyncpg://postgres:password@localhost:5432/rootcause"
    )

    @field_validator("database_url", mode="before")
    @classmethod
    def ensure_asyncpg_scheme(cls, v: str) -> str:
        """Render injects postgresql:// URLs — rewrite to asyncpg scheme."""
        if isinstance(v, str) and v.startswith("postgresql://"):
            return v.replace("postgresql://", "postgresql+asyncpg://", 1)
        return v


    # Qdrant Cloud
    qdrant_url: str = Field(default="", description="Qdrant Cloud URL, e.g. https://xxx.qdrant.io:6333")
    qdrant_api_key: str = Field(default="", description="Qdrant Cloud API key")
    qdrant_collection: str = Field(default="rootcause_runbooks")
    # Where retrieval keeps its vectors: "pgvector" (tables in DATABASE_URL's
    # Postgres, which needs the pgvector extension) or "qdrant" (QDRANT_URL).
    vector_store: Literal["pgvector", "qdrant"] = Field(default="pgvector")

    # Neo4j
    neo4j_uri: str = Field(default="bolt://localhost:7687")
    neo4j_user: str = Field(default="neo4j")
    neo4j_password: str = Field(default="password")

    # Langfuse observability
    langfuse_public_key: str = Field(default="")
    langfuse_secret_key: str = Field(default="")
    langfuse_host: str = Field(default="https://cloud.langfuse.com")

    # Model routing
    model_triage: str = Field(default="gpt-4o-mini")
    model_agents: str = Field(default="gpt-4o-mini")
    # The remediation step's model; empty means MODEL_AGENTS. Lets the
    # remediation model change without moving triage (docs/evaluation-remediation.md).
    model_remediation: str = Field(default="")
    # Claude Haiku 5.5 replaced Haiku 4.5 after the Phase 2 comparison
    # (docs/evaluation-phase2.md): as good or better at 30% of the cost.
    model_rca: str = Field(default="claude-haiku-5-5")

    # CORS: comma-separated browser origins allowed to call the API.
    # "*" is only accepted when APP_ENV=development.
    cors_origins: str = Field(
        default="http://localhost:3000,http://127.0.0.1:3000",
        description="Comma-separated allowed browser origins",
    )

    # Authentication: may be empty only when APP_ENV=development.
    api_secret_key: str = Field(default="", description="Bearer token required on /incidents/* and /graph/* routes")

    # Application
    app_env: str = Field(default="development")
    log_level: str = Field(default="INFO")

    @property
    def is_local_dev(self) -> bool:
        """Only local development may run without auth or with a wildcard CORS origin."""
        return self.app_env.strip().lower() == "development"

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip().rstrip("/") for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
