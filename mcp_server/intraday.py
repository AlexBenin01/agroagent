"""La forma della giornata, ricavata dalla serie oraria.

Una media giornaliera risponde a "quanto era coperto"; queste rispondono a
"si stava coprendo". La seconda domanda dice qualcosa su domani, ed e' quella
che l'aggregazione butta via.

Codice identico a rain-tomorrow, src/sources.py: e' li' che il modello viene
addestrato, e le feature devono essere calcolate allo stesso modo da entrambe
le parti o l'artefatto montato misura qualcosa di diverso da cio' che ha
imparato.

Solo libreria standard, perche' lo importano sia il server sia lo script di
fetch, che gira fuori dai container.
"""
import math

# Le prime due bastano alla bagnatura fogliare. Le altre cinque alimentano le
# feature qui sotto: arrivano nella stessa risposta, a costo zero.
HOURLY_VARS = [
    "relative_humidity_2m",
    "precipitation",
    "pressure_msl",
    "cloud_cover",
    "wind_direction_10m",
    "temperature_2m",
    "dew_point_2m",
]

# Ricavate dalle ore e conservate come le altre colonne, cosi' il nastro e la
# pipeline di addestramento le leggono allo stesso modo. Due sono SCARTI e non
# livelli: l'umidita' serale in valore assoluto sarebbe quasi collineare con la
# media giornaliera che il modello ha gia'.
INTRADAY_FIELDS = [
    "d_pressure_intraday",     # pressione delle 18 meno quella delle 6
    "pressure_drop_today",     # media giornaliera meno minimo: quanto e' scesa
    "cloud_evening",           # nuvolosita' media 15-21, lo stato in cui chiude
    "cloud_trend",             # nuvolosita' serale meno mattutina
    "dewpoint_depression_pm",  # media (T - Td) 12-18: umidita' nei bassi strati
    "wind_veer",               # rotazione con segno mattina -> sera
    "precip_hours_today",      # ore con pioggia: pioviggine e rovescio differiscono
    "rh_evening_excess",       # umidita' serale meno la media del giorno
]

# Fasce orarie in ora locale: la richiesta porta timezone=Europe/Rome.
MORNING_HOURS = range(6, 13)
AFTERNOON_HOURS = range(12, 19)
EVENING_HOURS = range(15, 22)
LATE_HOURS = range(18, 24)
WET_HOUR_MM = 0.1


def _bucket(day_hours: dict, variable: str, hours) -> list[float]:
    """Values of `variable` for the given local hours of one day, nulls dropped."""
    return [
        v for h, v in day_hours.get(variable, {}).items() if h in hours and v is not None
    ]


def _mean(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


def _mean_direction(degrees: list[float]) -> float | None:
    """Vector mean of wind directions. Averaging 350 and 10 arithmetically gives
    180, which is the exact opposite of the answer."""
    if not degrees:
        return None
    x = sum(math.sin(math.radians(d)) for d in degrees)
    y = sum(math.cos(math.radians(d)) for d in degrees)
    if x == 0 and y == 0:
        return None
    return math.degrees(math.atan2(x, y)) % 360.0


def _signed_turn(start: float, end: float) -> float:
    """Shortest signed rotation from `start` to `end`, in (-180, 180].

    Positive is veering (clockwise), which classically accompanies a frontal
    passage; negative is backing.
    """
    return (end - start + 180.0) % 360.0 - 180.0


def intraday_features(hourly: dict) -> dict[str, dict[str, float]]:
    """Recover the shape of each day from the hourly series.

    A daily mean answers "how cloudy was it"; these answer "was it clouding
    over". The second question is the one that says something about tomorrow,
    and it is thrown away by aggregation.

    Every feature degrades gracefully: if the hours it needs are missing, it
    falls back to whatever the day does have, and to 0.0 only when there is
    nothing at all. A run that crashed on one absent hour would be worse than a
    slightly poorer feature.
    """
    by_day: dict[str, dict[str, dict[int, float]]] = {}
    for i, stamp in enumerate(hourly["time"]):
        day, hour = stamp[:10], int(stamp[11:13])
        slot = by_day.setdefault(day, {})
        for variable in HOURLY_VARS:
            slot.setdefault(variable, {})[hour] = hourly[variable][i]

    out: dict[str, dict[str, float]] = {}
    for day, hours in by_day.items():
        pressure = hours.get("pressure_msl", {})
        p06, p18 = pressure.get(6), pressure.get(18)
        all_pressure = [v for v in pressure.values() if v is not None]

        morning_cloud = _mean(_bucket(hours, "cloud_cover", MORNING_HOURS))
        evening_cloud = _mean(_bucket(hours, "cloud_cover", EVENING_HOURS))

        temps = hours.get("temperature_2m", {})
        dews = hours.get("dew_point_2m", {})
        depressions = [
            temps[h] - dews[h]
            for h in AFTERNOON_HOURS
            if temps.get(h) is not None and dews.get(h) is not None
        ]

        morning_wind = _mean_direction(_bucket(hours, "wind_direction_10m", MORNING_HOURS))
        evening_wind = _mean_direction(_bucket(hours, "wind_direction_10m", EVENING_HOURS))

        rh_all = _mean([v for v in hours.get("relative_humidity_2m", {}).values() if v is not None])
        rh_late = _mean(_bucket(hours, "relative_humidity_2m", LATE_HOURS))

        out[day] = {
            "d_pressure_intraday": (
                p18 - p06 if p06 is not None and p18 is not None else 0.0
            ),
            "pressure_drop_today": (
                _mean(all_pressure) - min(all_pressure) if all_pressure else 0.0
            ),
            "cloud_evening": evening_cloud if evening_cloud is not None else 0.0,
            "cloud_trend": (
                evening_cloud - morning_cloud
                if evening_cloud is not None and morning_cloud is not None
                else 0.0
            ),
            "dewpoint_depression_pm": _mean(depressions) or 0.0,
            "wind_veer": (
                _signed_turn(morning_wind, evening_wind)
                if morning_wind is not None and evening_wind is not None
                else 0.0
            ),
            "precip_hours_today": float(
                sum(
                    1
                    for v in hours.get("precipitation", {}).values()
                    if v is not None and v > WET_HOUR_MM
                )
            ),
            "rh_evening_excess": (
                rh_late - rh_all if rh_late is not None and rh_all is not None else 0.0
            ),
        }
    return out
