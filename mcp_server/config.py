"""Configurazione del MCP Server, interamente da variabili d'ambiente."""
import os

DATABASE_URL = os.environ["DATABASE_URL"]
MCP_AUTH_TOKEN = os.environ["MCP_AUTH_TOKEN"]
FRONTEND_ORIGIN = os.getenv("FRONTEND_ORIGIN", "http://localhost:3000")

# Mapping tempo: a velocità ×1, 1 giorno simulato dura SIM_DAY_REAL_MINUTES minuti
# reali. Il tick avanza SIM_HOURS_PER_TICK ore simulate per campo (granularità);
# l'intervallo reale fra i tick è derivato perché 24h coprano un giorno reale.
SIM_DAY_REAL_MINUTES = float(os.getenv("SIM_DAY_REAL_MINUTES", "5"))
SIM_HOURS_PER_TICK = int(os.getenv("SIM_HOURS_PER_TICK", "1"))
TICK_INTERVAL_SECONDS = SIM_DAY_REAL_MINUTES * 60 * SIM_HOURS_PER_TICK / 24

# Nastro meteo reale. Conegliano (TV): Prosecco DOCG, coerente con un vigneto
# e con la peronospora. La stessa localita' del modello di previsione.
WEATHER_LAT = float(os.getenv("WEATHER_LAT", "45.89"))
WEATHER_LON = float(os.getenv("WEATHER_LON", "12.30"))
WEATHER_TIMEZONE = os.getenv("WEATHER_TIMEZONE", "Europe/Rome")
WEATHER_FETCH_TIMEOUT_S = float(os.getenv("WEATHER_FETCH_TIMEOUT_S", "30"))
WEATHER_TAPE_FALLBACK_CSV = os.getenv(
    "WEATHER_TAPE_FALLBACK_CSV", "/app/data/weather/veneto_tape_fallback.csv"
)
WEATHER_HISTORY_DAYS = int(os.getenv("WEATHER_HISTORY_DAYS", "7"))
RAIN_MODEL_PATH = os.getenv("RAIN_MODEL_PATH", "/app/artifacts/rain_forecast_lr.json")

DEFAULT_FIELD_ROWS = int(os.getenv("DEFAULT_FIELD_ROWS", "10"))
DEFAULT_FIELD_COLS = int(os.getenv("DEFAULT_FIELD_COLS", "10"))
IMAGE_BASE_PATH = os.getenv("IMAGE_BASE_PATH", "/app/data/images")
# Foto reali caricate dal contadino: storage scrivibile e DURATURO (bind su host)
UPLOAD_BASE_PATH = os.getenv("UPLOAD_BASE_PATH", "/app/uploads")
