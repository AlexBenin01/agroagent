"""Rende importabili i moduli di mcp_server dai test.

I test girano dentro il container (`docker compose exec mcp_server pytest /app/tests`)
oppure dall'host, purche' le dipendenze siano installate.
"""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MCP_SERVER = ROOT / "mcp_server"
if str(MCP_SERVER) not in sys.path:
    sys.path.insert(0, str(MCP_SERVER))

# config.py e' volutamente fail-fast sulle variabili obbligatorie: in produzione
# un DATABASE_URL mancante deve far morire il processo. Qui si riempiono con
# valori fittizi, senza sovrascrivere quelli reali del container.
os.environ.setdefault("DATABASE_URL", "postgresql+psycopg://test@localhost/test")
os.environ.setdefault("MCP_AUTH_TOKEN", "test-token")
os.environ.setdefault(
    "RAIN_MODEL_PATH", str(MCP_SERVER / "artifacts" / "rain_forecast_lr.json")
)
os.environ.setdefault(
    "WEATHER_TAPE_FALLBACK_CSV", str(ROOT / "data" / "weather" / "veneto_tape_fallback.csv")
)
