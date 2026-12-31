import os

def normalize_database_url(value: str) -> str:
    # Railway exposes PostgreSQL URLs without SQLAlchemy's explicit driver
    # name. This project installs psycopg v3, not psycopg2.
    if value.startswith("postgres://"):
        return "postgresql+psycopg://" + value.removeprefix("postgres://")
    if value.startswith("postgresql://"):
        return "postgresql+psycopg://" + value.removeprefix("postgresql://")
    return value


DATABASE_URL = normalize_database_url(os.getenv("DATABASE_URL", "postgresql+psycopg://fixwell:fixwell@db:5432/fixwell"))
LLM_PROVIDER = os.getenv("LLM_PROVIDER", "openrouter").strip().lower()
GROQ_API_KEY = os.getenv("GROQ_API_KEY", "")
GROQ_MODEL = os.getenv("GROQ_MODEL", "")
if LLM_PROVIDER == "groq":
    LLM_API_KEY = GROQ_API_KEY or os.getenv("LLM_API_KEY", "")
    LLM_BASE_URL = "https://api.groq.com/openai/v1"
    LLM_MODEL = GROQ_MODEL or os.getenv("LLM_MODEL", "")
else:
    LLM_API_KEY = os.getenv("LLM_API_KEY", "")
    LLM_BASE_URL = os.getenv("LLM_BASE_URL", "https://openrouter.ai/api/v1")
    LLM_MODEL = os.getenv("LLM_MODEL", "")
LLM_FALLBACK = os.getenv("LLM_FALLBACK", "")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "")
OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY", "")
OPENROUTER_MODEL = os.getenv("OPENROUTER_MODEL", "")
OPENROUTER_BASE_URL = os.getenv("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1")
LLM_FALLBACK_PROVIDERS = tuple(name.strip().casefold() for name in LLM_FALLBACK.split(",") if name.strip())


def fallback_providers_configured() -> bool:
    if not LLM_FALLBACK_PROVIDERS:
        return False
    for name in LLM_FALLBACK_PROVIDERS:
        if name == "gemini" and not (GEMINI_API_KEY and GEMINI_MODEL):
            return False
        if name == "openrouter" and not (OPENROUTER_API_KEY and OPENROUTER_MODEL):
            return False
        if name not in {"gemini", "openrouter"}:
            return False
    return True
LLM_INPUT_PER_MILLION = float(os.getenv("LLM_INPUT_PER_MILLION", "0.1"))
LLM_OUTPUT_PER_MILLION = float(os.getenv("LLM_OUTPUT_PER_MILLION", "0.4"))
GITHUB_APP_SLUG = os.getenv("GITHUB_APP_SLUG", "")
GITHUB_APP_CLIENT_ID = os.getenv("GITHUB_APP_CLIENT_ID", "")
GITHUB_APP_CLIENT_SECRET = os.getenv("GITHUB_APP_CLIENT_SECRET", "")
GITHUB_APP_PRIVATE_KEY = os.getenv("GITHUB_APP_PRIVATE_KEY", "").replace("\\n", "\n")
GITHUB_APP_ID = os.getenv("GITHUB_APP_ID", "")
FRONTEND_URL = os.getenv("FRONTEND_URL", "")
GITHUB_CALLBACK_URL = os.getenv("GITHUB_CALLBACK_URL", "")
GITHUB_SETUP_URL = os.getenv("GITHUB_SETUP_URL", "")
GITHUB_WEBHOOK_SECRET = os.getenv("GITHUB_WEBHOOK_SECRET", "")
_app_environment = os.getenv("APP_ENV", os.getenv("ENVIRONMENT", "")).strip().lower()
_production = (_app_environment in {"prod", "production"}
               or os.getenv("RENDER", "").strip().lower() == "true"
               or bool(os.getenv("RAILWAY_ENVIRONMENT", "").strip())
               or FRONTEND_URL.lower().startswith("https://"))
COOKIE_SECURE = _production or os.getenv("COOKIE_SECURE", "false").lower() == "true"
COOKIE_SAMESITE = "lax"
SESSION_DAYS = int(os.getenv("SESSION_DAYS", "14"))
JWT_SECRET = os.getenv("JWT_SECRET", "")
if not JWT_SECRET and not COOKIE_SECURE:
    JWT_SECRET = "local-development-only-change-this-secret"
JWT_ISSUER = os.getenv("JWT_ISSUER", "fixwell")
AUTH_RATE_LIMIT_PER_MINUTE = int(os.getenv("AUTH_RATE_LIMIT_PER_MINUTE", "12"))
SANDBOX_PROVIDER = os.getenv("SANDBOX_PROVIDER", "docker")
RAILWAY_TOKEN = os.getenv("RAILWAY_TOKEN", "")
VERCEL_TOKEN = os.getenv("VERCEL_TOKEN", "")
VERCEL_TEAM_ID = os.getenv("VERCEL_TEAM_ID", "")
VERCEL_PROJECT_ID = os.getenv("VERCEL_PROJECT_ID", "")
RUN_WORKER = os.getenv("RUN_WORKER", "true").lower() == "true"
MAX_FIX_ATTEMPTS = 3
UPSTASH_REDIS_REST_URL = os.getenv("UPSTASH_REDIS_REST_URL", "").strip()
UPSTASH_REDIS_REST_TOKEN = os.getenv("UPSTASH_REDIS_REST_TOKEN", "").strip()
UPSTASH_REDIS_TTL_SECONDS = max(1, int(os.getenv("UPSTASH_REDIS_TTL_SECONDS", "1800")))
UPSTASH_REDIS_COOLDOWN_SECONDS = max(1, int(os.getenv("UPSTASH_REDIS_COOLDOWN_SECONDS", "60")))
