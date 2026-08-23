"""Il nastro meteo: la registrazione reale che il gioco riproduce.

Il gioco non inventa piu' il meteo. Alla creazione del campo si scarica una
volta sola la finestra [oggi-371, oggi-7] da Open-Meteo Archive (ERA5) e la si
salva in `weather_tape`. Da li' in avanti la simulazione legge, non genera.

Due invarianti, entrambe fatte rispettare dal codice:

1.  Il nastro vive interamente DOPO la fine del periodo di addestramento del
    modello di previsione (TAPE_MIN_DATE). Non c'e' modo di giocare su giorni
    che il modello ha gia' visto.

2.  `weather_tape` contiene il futuro, `weather_daily` solo i giorni gia'
    attraversati. Tutte le query di gioco leggono `weather_daily`: l'agente non
    puo' sbirciare il futuro per costruzione, non per disciplina.

Le variabili richieste e la loro derivazione stanno in rain-tomorrow,
src/config.py e src/sources.py: e' li' che il modello viene addestrato.
"""
import csv
import logging
from datetime import date, timedelta
from pathlib import Path

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

import config
from intraday import HOURLY_VARS, INTRADAY_FIELDS, intraday_features
from models import Field, WeatherTape

logger = logging.getLogger("weather_tape")

ARCHIVE_URL = "https://archive-api.open-meteo.com/v1/archive"

# Il modello e' addestrato fino al 2024-12-31 compreso: nessun giorno di gioco
# puo' cadere dentro quella finestra. Cfr. scripts/fetch_weather_data.py.
TAPE_MIN_DATE = date(2025, 1, 1)
TAPE_DAYS = 365
ARCHIVE_LAG_DAYS = 7  # gli ultimi giorni dell'archivio sono ERA5T preliminare

LEAF_WETNESS_RH_PCT = 90.0
LEAF_WETNESS_RAIN_MM = 0.2

DAILY_VARS = [
    "precipitation_sum",
    "temperature_2m_min",
    "temperature_2m_max",
    "relative_humidity_2m_mean",
    "pressure_msl_mean",
    "wind_speed_10m_mean",
    "wind_direction_10m_dominant",
    "cloud_cover_mean",
]
# nome della colonna -> nome nella risposta Open-Meteo
COLUMN_MAP = {
    "rainfall_mm": "precipitation_sum",
    "temp_min": "temperature_2m_min",
    "temp_max": "temperature_2m_max",
    "humidity_pct": "relative_humidity_2m_mean",
    "pressure_hpa": "pressure_msl_mean",
    "wind_speed_kmh": "wind_speed_10m_mean",
    "wind_dir_deg": "wind_direction_10m_dominant",
    "cloud_pct": "cloud_cover_mean",
}

# le colonne meteo che viaggiano dal nastro a weather_daily
WEATHER_FIELDS = (
    "rainfall_mm", "humidity_pct", "temp_min", "temp_max",
    "leaf_wetness_h", "pressure_hpa", "cloud_pct", "wind_dir_deg", "wind_speed_kmh",
    *INTRADAY_FIELDS,
)


class TapeError(RuntimeError):
    """Il nastro non e' costruibile: meglio fallire che inventare dati."""


def tape_window(today: date) -> tuple[date, date]:
    """365 giorni INCLUSIVI che finiscono a oggi-LAG.

    L'inizio e' a -(TAPE_DAYS - 1 + LAG), non a -TAPE_DAYS: [oggi-365, oggi-7]
    conterrebbe 359 giorni.
    """
    end = today - timedelta(days=ARCHIVE_LAG_DAYS)
    return end - timedelta(days=TAPE_DAYS - 1), end


def _leaf_wetness_by_day(hourly: dict) -> dict[str, int]:
    """Ore di bagnatura fogliare: RH >= 90% OPPURE pioggia > 0.2 mm."""
    counts: dict[str, int] = {}
    for stamp, rh, rain in zip(
        hourly["time"], hourly["relative_humidity_2m"], hourly["precipitation"]
    ):
        day = stamp[:10]
        counts.setdefault(day, 0)
        if (rh is not None and rh >= LEAF_WETNESS_RH_PCT) or (
            rain is not None and rain > LEAF_WETNESS_RAIN_MM
        ):
            counts[day] += 1
    return counts


async def _fetch_from_archive(start: date, end: date) -> list[dict]:
    params = {
        "latitude": config.WEATHER_LAT,
        "longitude": config.WEATHER_LON,
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
        "daily": ",".join(DAILY_VARS),
        "hourly": ",".join(HOURLY_VARS),
        "timezone": config.WEATHER_TIMEZONE,
    }
    async with httpx.AsyncClient(timeout=config.WEATHER_FETCH_TIMEOUT_S) as client:
        response = await client.get(ARCHIVE_URL, params=params)
        response.raise_for_status()
        payload = response.json()

    daily = payload["daily"]
    wetness = _leaf_wetness_by_day(payload["hourly"])
    shape = intraday_features(payload["hourly"])
    rows = []
    for i, day in enumerate(daily["time"]):
        row = {
            "real_date": date.fromisoformat(day),
            "leaf_wetness_h": float(wetness.get(day, 0)),
        }
        # intraday_features degrada da sola sulle ore mancanti; se il giorno
        # manca del tutto restano gli zeri, che sono il suo stesso ripiego.
        derived = shape.get(day, {})
        for name in INTRADAY_FIELDS:
            row[name] = float(derived.get(name, 0.0))
        for column, api_name in COLUMN_MAP.items():
            value = daily[api_name][i]
            if value is None:
                raise TapeError(f"Open-Meteo ha restituito un valore nullo per {column} il {day}")
            row[column] = float(value)
        rows.append(row)
    return rows


def _load_fallback_csv(start: date, end: date) -> list[dict]:
    """Nastro di riserva committato nel repo: la demo gira anche senza rete.

    Le date del CSV non coincidono con la finestra richiesta (e' stato scaricato
    in un altro momento), quindi si riallinea per posizione: conta la sequenza
    meteo, non l'etichetta del giorno.
    """
    path = Path(config.WEATHER_TAPE_FALLBACK_CSV)
    if not path.is_file():
        raise TapeError(f"nastro di riserva assente: {path}")

    with path.open(encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        header = set(reader.fieldnames or ())
        source = list(reader)
    if len(source) < TAPE_DAYS:
        raise TapeError(f"nastro di riserva troppo corto: {len(source)} giorni su {TAPE_DAYS}")
    # Un CSV scaricato prima delle feature infragiornaliere non ha le colonne
    # nuove: meglio dirlo che sollevare un KeyError a meta' del caricamento.
    missing = [c for c in WEATHER_FIELDS if c not in header]
    if missing:
        raise TapeError(
            f"nastro di riserva obsoleto, mancano le colonne {', '.join(missing)}: "
            f"rigeneralo con python scripts/fetch_weather_data.py"
        )

    rows = []
    for offset in range(TAPE_DAYS):
        record = source[offset]
        row = {"real_date": start + timedelta(days=offset)}
        for column in WEATHER_FIELDS:
            row[column] = float(record[column])
        rows.append(row)
    return rows


def anchor_for(today: date) -> date:
    """Data reale del giorno simulato 0.

    Sta al settimo giorno del nastro, non al primo: servono sei giorni alle sue
    spalle perche' il campo nasca con una settimana di meteo passato.
    """
    start, _ = tape_window(today)
    return start + timedelta(days=config.WEATHER_HISTORY_DAYS - 1)


def check_invariant(today: date) -> None:
    """Il nastro non puo' toccare il periodo di addestramento del modello."""
    start, _ = tape_window(today)
    if start < TAPE_MIN_DATE:
        raise TapeError(
            f"INVARIANTE VIOLATA: il nastro inizierebbe il {start}, prima di {TAPE_MIN_DATE}. "
            "Cadrebbe nel periodo di addestramento del modello."
        )


async def build_tape(session: AsyncSession, field: Field, today: date) -> str:
    """Scarica il nastro del campo e lo salva in `weather_tape`.

    Ritorna la sorgente usata ("open-meteo" o "fallback-csv"). Una sola chiamata
    HTTP per partita: il fallimento di rete non impedisce di creare il campo.
    L'ancoraggio e' gia' stato fissato dal chiamante con anchor_for().
    """
    check_invariant(today)
    start, end = tape_window(today)

    try:
        rows = await _fetch_from_archive(start, end)
        source = "open-meteo"
        if len(rows) != TAPE_DAYS:
            raise TapeError(f"attesi {TAPE_DAYS} giorni, ricevuti {len(rows)}")
    except (httpx.HTTPError, KeyError, ValueError, TapeError) as exc:
        logger.warning("nastro da archivio non disponibile (%s), uso il CSV di riserva", exc)
        rows = _load_fallback_csv(start, end)
        source = "fallback-csv"

    for row in rows:
        session.add(WeatherTape(field_id=field.id, source=source, **row))
    return source


def real_date_for(field: Field, sim_day: date) -> date:
    """Data reale corrispondente a un giorno simulato.

    Oltre la fine del nastro si riavvolge all'inizio: mai inventare dati, mai
    fermarsi in silenzio (chi chiama emette un evento di campo).
    """
    start, _ = tape_bounds(field)
    offset = (sim_day - field.sim_start_date).days
    target = field.weather_anchor_date + timedelta(days=offset)
    drift = (target - start).days
    return start + timedelta(days=drift % TAPE_DAYS)


def tape_bounds(field: Field) -> tuple[date, date]:
    """Estremi del nastro, ricavati dall'ancoraggio senza interrogare il DB."""
    start = field.weather_anchor_date - timedelta(days=config.WEATHER_HISTORY_DAYS - 1)
    return start, start + timedelta(days=TAPE_DAYS - 1)


def is_rewound(field: Field, sim_day: date) -> bool:
    """Vero quando il giorno simulato ha superato la fine del nastro."""
    offset = (sim_day - field.sim_start_date).days
    start, _ = tape_bounds(field)
    return (field.weather_anchor_date + timedelta(days=offset) - start).days >= TAPE_DAYS


async def tape_days(
    session: AsyncSession, field: Field, sim_days: list[date]
) -> dict[date, dict]:
    """Meteo del nastro per una lista di giorni simulati, in una sola query."""
    wanted = {real_date_for(field, day): day for day in sim_days}
    if not wanted:
        return {}
    result = await session.execute(
        select(WeatherTape).where(
            WeatherTape.field_id == field.id,
            WeatherTape.real_date.in_(list(wanted)),
        )
    )
    out: dict[date, dict] = {}
    for row in result.scalars():
        sim_day = wanted[row.real_date]
        out[sim_day] = {name: getattr(row, name) for name in WEATHER_FIELDS}
    return out
