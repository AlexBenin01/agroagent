#!/usr/bin/env python3
"""Rigenera il nastro meteo di riserva da Open-Meteo Archive (ERA5).

365 giorni che finiscono a oggi-LAG, salvati in data/weather. Serve a far
girare la demo senza rete: alla creazione di un campo il nastro si scarica
dal vivo, e questo CSV e' il ripiego.

Le modalita' 'training' e 'test' non esistono piu'. Il modello di previsione
viene addestrato e verificato in rain-tomorrow, che possiede la propria
pipeline di scarico: tenerne due significava vederle divergere.

Gira FUORI dai container, con la sola libreria standard piu' mcp_server/
intraday.py, condiviso col server perche' le feature siano calcolate una
volta sola.

I controlli sui dati vengono eseguiti PRIMA di scrivere: lo script fallisce
rumorosamente invece di produrre un CSV silenziosamente rotto.

    python scripts/fetch_weather_data.py
    python scripts/fetch_weather_data.py --lat 45.89 --lon 12.30
"""
import argparse
import csv
import json
import sys
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "mcp_server"))
from intraday import HOURLY_VARS, INTRADAY_FIELDS, intraday_features  # noqa: E402

ARCHIVE_URL = "https://archive-api.open-meteo.com/v1/archive"

# --- Invariante del progetto ------------------------------------------------
# Il modello montato e' addestrato fino a questa data compresa (rain-tomorrow,
# src/config.py TRAIN_END_DATE). Nessun giorno di gioco puo' caderci dentro, o
# la partita si svolgerebbe su giorni che il modello ha gia' visto.
TRAIN_END_DATE = date(2024, 12, 31)
# L'archivio pubblica fino a oggi, ma gli ultimi giorni sono ERA5T preliminare.
ARCHIVE_LAG_DAYS = 7
TAPE_DAYS = 365

DEFAULT_LAT, DEFAULT_LON = 45.89, 12.30  # Conegliano (Prosecco DOCG)
TIMEZONE = "Europe/Rome"

# Soglie: 1 mm distingue un evento agronomico da una traccia; la bagnatura
# fogliare usa il proxy standard in viticoltura (RH alta OPPURE pioggia).
RAIN_THRESHOLD_MM = 1.0
LEAF_WETNESS_RH_PCT = 90.0
LEAF_WETNESS_RAIN_MM = 0.2

# Le prime quattro alimentano la simulazione; le altre servono solo al modello.
# La pressione e la sua tendenza sono il predittore sinottico classico del
# passaggio frontale, la direzione del vento cattura l'avvezione pre-frontale.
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
FIELDNAMES = [
    "date",
    "rainfall_mm",
    "temp_min",
    "temp_max",
    "humidity_pct",
    "leaf_wetness_h",
    "pressure_hpa",
    "wind_speed_kmh",
    "wind_dir_deg",
    "cloud_pct",
    *INTRADAY_FIELDS,
]

# nome nel CSV -> nome nella risposta Open-Meteo
DAILY_COLUMN_MAP = {
    "rainfall_mm": "precipitation_sum",
    "temp_min": "temperature_2m_min",
    "temp_max": "temperature_2m_max",
    "humidity_pct": "relative_humidity_2m_mean",
    "pressure_hpa": "pressure_msl_mean",
    "wind_speed_kmh": "wind_speed_10m_mean",
    "wind_dir_deg": "wind_direction_10m_dominant",
    "cloud_pct": "cloud_cover_mean",
}


class DataQualityError(RuntimeError):
    """Un controllo sui dati e' fallito: non si scrive nulla."""


def fetch(lat: float, lon: float, start: date, end: date) -> dict:
    """Una sola chiamata per daily e hourly: l'archivio regge 29 anni insieme."""
    query = urllib.parse.urlencode(
        {
            "latitude": lat,
            "longitude": lon,
            "start_date": start.isoformat(),
            "end_date": end.isoformat(),
            "daily": ",".join(DAILY_VARS),
            "hourly": ",".join(HOURLY_VARS),
            "timezone": TIMEZONE,
        }
    )
    url = f"{ARCHIVE_URL}?{query}"
    print(f"  GET {start} -> {end} ({(end - start).days + 1} giorni)")
    try:
        with urllib.request.urlopen(url, timeout=300) as resp:
            payload = json.load(resp)
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:300]
        raise DataQualityError(f"HTTP {exc.code} da Open-Meteo: {detail}") from exc
    except urllib.error.URLError as exc:
        raise DataQualityError(f"rete non raggiungibile: {exc.reason}") from exc
    if "error" in payload:
        raise DataQualityError(f"Open-Meteo: {payload.get('reason', payload['error'])}")
    return payload


def leaf_wetness_by_day(hourly: dict) -> dict[str, int]:
    """Ore di bagnatura fogliare per giorno: RH >= 90% OPPURE pioggia > 0.2 mm."""
    counts: dict[str, int] = {}
    times = hourly["time"]
    rh_series = hourly["relative_humidity_2m"]
    rain_series = hourly["precipitation"]
    for stamp, rh, rain in zip(times, rh_series, rain_series):
        day = stamp[:10]
        counts.setdefault(day, 0)
        wet = (rh is not None and rh >= LEAF_WETNESS_RH_PCT) or (
            rain is not None and rain > LEAF_WETNESS_RAIN_MM
        )
        if wet:
            counts[day] += 1
    return counts


def build_rows(payload: dict) -> list[dict]:
    daily = payload["daily"]
    wetness = leaf_wetness_by_day(payload["hourly"])
    shape = intraday_features(payload["hourly"])
    rows = []
    for i, day in enumerate(daily["time"]):
        row = {"date": day, "leaf_wetness_h": wetness.get(day, 0)}
        for csv_name, api_name in DAILY_COLUMN_MAP.items():
            row[csv_name] = daily[api_name][i]
        derived = shape.get(day, {})
        for name in INTRADAY_FIELDS:
            row[name] = derived.get(name, 0.0)
        rows.append(row)
    return rows


def validate(rows: list[dict], start: date, end: date) -> None:
    """Controlli tecnici e FISICI. Falliscono rumorosamente, prima della scrittura."""
    expected = (end - start).days + 1
    if len(rows) != expected:
        raise DataQualityError(f"attese {expected} righe, ricevute {len(rows)}")

    # 1. nessun mancante dichiarato
    for row in rows:
        for key in FIELDNAMES:
            if row[key] is None:
                raise DataQualityError(f"valore mancante in '{key}' il {row['date']}")

    # 2. il mancante si nasconde nei numeri validi: pioggia negativa = sensore rotto
    negatives = [r["date"] for r in rows if r["rainfall_mm"] < 0]
    if negatives:
        raise DataQualityError(
            f"{len(negatives)} giorni con precipitazione negativa, dal {negatives[0]}"
        )

    # 3. continuita' delle date, nessun buco silenzioso
    for i, row in enumerate(rows):
        want = start + timedelta(days=i)
        if row["date"] != want.isoformat():
            raise DataQualityError(f"buco nella serie: atteso {want}, trovato {row['date']}")

    # 4. plausibilita' dei range
    for row in rows:
        if not -40 <= row["temp_min"] <= 50 or not -40 <= row["temp_max"] <= 55:
            raise DataQualityError(f"temperatura implausibile il {row['date']}")
        if row["temp_max"] < row["temp_min"]:
            raise DataQualityError(f"temp_max < temp_min il {row['date']}")
        if not 0 <= row["humidity_pct"] <= 100:
            raise DataQualityError(f"umidita' fuori scala il {row['date']}")
        if not 0 <= row["leaf_wetness_h"] <= 24:
            raise DataQualityError(f"bagnatura fogliare fuori scala il {row['date']}")
        if not 900 <= row["pressure_hpa"] <= 1100:
            raise DataQualityError(f"pressione implausibile il {row['date']}")
        if not 0 <= row["wind_dir_deg"] <= 360:
            raise DataQualityError(f"direzione del vento fuori scala il {row['date']}")
        if not 0 <= row["cloud_pct"] <= 100:
            raise DataQualityError(f"copertura nuvolosa fuori scala il {row['date']}")
        # le derivate: fuori da questi limiti non sono rumore, sono un errore
        # di calcolo, e finirebbero dritte dentro le feature del modello
        if not 0 <= row["cloud_evening"] <= 100:
            raise DataQualityError(f"nuvolosita' serale fuori scala il {row['date']}")
        if not -100 <= row["cloud_trend"] <= 100:
            raise DataQualityError(f"tendenza nuvolosa fuori scala il {row['date']}")
        if not -180 <= row["wind_veer"] <= 180:
            raise DataQualityError(f"rotazione del vento fuori scala il {row['date']}")
        if not 0 <= row["precip_hours_today"] <= 24:
            raise DataQualityError(f"ore di pioggia fuori scala il {row['date']}")
        if row["pressure_drop_today"] < 0:
            raise DataQualityError(f"calo di pressione negativo il {row['date']}")

    # 5. verifica FISICA: su almeno un anno il caldo sta in estate e il freddo in inverno
    if len(rows) >= 365:
        hottest = max(rows, key=lambda r: r["temp_max"])
        coldest = min(rows, key=lambda r: r["temp_min"])
        if int(hottest["date"][5:7]) not in (6, 7, 8, 9):
            raise DataQualityError(
                f"il giorno piu' caldo cade il {hottest['date']}: la serie non e' fisica"
            )
        if int(coldest["date"][5:7]) not in (11, 12, 1, 2, 3):
            raise DataQualityError(
                f"il giorno piu' freddo cade il {coldest['date']}: la serie non e' fisica"
            )


def summarize(rows: list[dict]) -> None:
    n = len(rows)
    wet = sum(1 for r in rows if r["rainfall_mm"] >= RAIN_THRESHOLD_MM)
    total = sum(r["rainfall_mm"] for r in rows)
    hottest = max(rows, key=lambda r: r["temp_max"])
    coldest = min(rows, key=lambda r: r["temp_min"])
    print(f"  righe                  : {n}  ({rows[0]['date']} -> {rows[-1]['date']})")
    print(f"  giorni piovosi >= 1 mm : {wet}  ({100 * wet / n:.1f}%)")
    print(f"  pioggia totale         : {total:.0f} mm  ({total / (n / 365.25):.0f} mm/anno)")
    print(f"  bagnatura fogliare     : {sum(r['leaf_wetness_h'] for r in rows) / n:.1f} h/giorno")
    print(f"  piu' caldo / piu' freddo: {hottest['date']} {hottest['temp_max']}C"
          f" / {coldest['date']} {coldest['temp_min']}C")


def write_csv(rows: list[dict], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=FIELDNAMES)
        writer.writeheader()
        writer.writerows(rows)
    print(f"  scritto {path}  ({path.stat().st_size / 1024:.0f} KB)")


def tape_window(today: date) -> tuple[date, date]:
    """365 giorni INCLUSIVI che finiscono a oggi-LAG.

    L'inizio sta a -371, non a -365: contare 365 giorni inclusivi da un
    estremo significa sottrarne 364, non 365. Stessa aritmetica di
    mcp_server/weather_tape.py, che deve restituire la stessa finestra.
    """
    last_available = today - timedelta(days=ARCHIVE_LAG_DAYS)
    return last_available - timedelta(days=TAPE_DAYS - 1), last_available


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--lat", type=float, default=DEFAULT_LAT)
    parser.add_argument("--lon", type=float, default=DEFAULT_LON)
    parser.add_argument("--out", type=Path, default=None)
    parser.add_argument("--today", type=str, default=None,
                        help="sovrascrive la data odierna (YYYY-MM-DD), per test riproducibili")
    args = parser.parse_args()

    today = datetime.strptime(args.today, "%Y-%m-%d").date() if args.today else date.today()
    start, end = tape_window(today)

    if start > end:
        raise DataQualityError(f"finestra invertita: {start} -> {end}, con --today {today}")
    if start <= TRAIN_END_DATE:
        raise DataQualityError(
            f"INVARIANTE VIOLATA: il nastro inizia il {start}, dentro il periodo di "
            f"addestramento del modello (fino al {TRAIN_END_DATE} compreso)"
        )

    out = args.out or Path("data/weather/veneto_tape_fallback.csv")

    print(f"[nastro] Conegliano ({args.lat}, {args.lon})")
    payload = fetch(args.lat, args.lon, start, end)
    grid = f"{payload['latitude']}, {payload['longitude']} @ {payload['elevation']} m"
    print(f"  nodo ERA5              : {grid}")

    rows = build_rows(payload)
    validate(rows, start, end)
    summarize(rows)
    write_csv(rows, out)
    print("  tutti i controlli superati")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except DataQualityError as exc:
        print(f"\nFALLITO: {exc}", file=sys.stderr)
        sys.exit(1)
