"""Creazione di un campo: celle, nastro meteo reale, storico iniziale, demo infetta."""
import logging
import random
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

import config
import weather_tape
from field_engine import difficulty_profile
from models import DiseaseCatalog, Field, FieldCell, FieldEvent, WeatherDaily

logger = logging.getLogger("field_factory")

VALID_DIFFICULTIES = ("normal", "hard", "apocalypse")


async def create_field(
    session: AsyncSession,
    name: str,
    rows: int | None = None,
    cols: int | None = None,
    seed_demo_state: bool = True,
    difficulty: str = "normal",
) -> Field:
    """Crea campo + celle + meteo. Con seed_demo_state aggiunge un focolaio
    iniziale dimensionato dalla difficoltà e qualche cella a rischio."""
    rows = rows or config.DEFAULT_FIELD_ROWS
    cols = cols or config.DEFAULT_FIELD_COLS
    if difficulty not in VALID_DIFFICULTIES:
        difficulty = "normal"
    profile = difficulty_profile(difficulty)
    rng = random.Random()

    sim_time = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    today = sim_time.date()
    # L'ancoraggio si calcola prima di costruire il campo: e' NOT NULL e serve
    # gia' al flush che assegna field.id.
    weather_tape.check_invariant(date.today())
    field = Field(
        name=name, rows=rows, cols=cols, crop_type="vite",
        simulation_time=sim_time, difficulty=difficulty,
        weather_anchor_date=weather_tape.anchor_for(date.today()),
        sim_start_date=today,
    )
    session.add(field)
    await session.flush()

    # Il nastro: una chiamata HTTP, poi la partita e' offline e deterministica.
    source = await weather_tape.build_tape(session, field, date.today())
    await session.flush()

    # Storico: i 7 giorni che precedono l'inizio, letti dal nastro. Nessuna riga
    # di previsione viene creata qui: la emette il modello al primo tick.
    history_days = [
        today + timedelta(days=offset) for offset in range(-(config.WEATHER_HISTORY_DAYS - 1), 1)
    ]
    tape = await weather_tape.tape_days(session, field, history_days)
    for day in history_days:
        values = tape.get(day)
        if values is None:
            raise RuntimeError(f"nastro incompleto: manca il giorno {day}")
        session.add(
            WeatherDaily(field_id=field.id, sim_date=day, is_forecast=False, **values)
        )
    weather_today = tape[today]

    avg_temp = (weather_today["temp_min"] + weather_today["temp_max"]) / 2

    cells: dict[tuple[int, int], FieldCell] = {}
    for y in range(rows):
        for x in range(cols):
            cell = FieldCell(
                field_id=field.id,
                x=x,
                y=y,
                soil_moisture=round(rng.uniform(0.35, 0.65), 2),
                soil_temperature=round(avg_temp + rng.uniform(-1.5, 1.5), 1),
                nutrient_index=round(rng.uniform(0.5, 0.9), 2),
                health_score=round(rng.uniform(0.9, 1.0), 2),
                disease_risk_score=round(rng.uniform(0.05, 0.3), 2),
                status="healthy",
            )
            cells[(x, y)] = cell
            session.add(cell)

    if seed_demo_state:
        catalog = list(
            (await session.execute(select(DiseaseCatalog))).scalars()
        )
        if catalog:
            # focolaio iniziale dimensionato dalla difficoltà; alle difficoltà
            # più alte salute più bassa e maggiore varietà di malattie
            outbreak = min(profile["outbreak_cells"], rows * cols // 4)
            # in normal un'unica malattia (più leggibile), altrimenti assortite
            default_disease = next(
                (d for d in catalog if d.name.startswith("Marciume nero")), catalog[0]
            )
            health_floor = {"normal": 0.55, "hard": 0.4, "apocalypse": 0.25}.get(
                difficulty, 0.55
            )
            placed = 0
            attempts = 0
            while placed < outbreak and attempts < outbreak * 10:
                attempts += 1
                x, y = rng.randint(0, cols - 1), rng.randint(0, rows - 1)
                cell = cells[(x, y)]
                if cell.status != "healthy":
                    continue
                disease = default_disease if difficulty == "normal" else rng.choice(catalog)
                cell.active_disease_id = disease.id
                cell.status = "diseased"
                cell.health_score = round(rng.uniform(health_floor, health_floor + 0.15), 2)
                cell.disease_risk_score = 0.95
                cell.soil_moisture = round(rng.uniform(0.7, 0.85), 2)
                session.add(
                    FieldEvent(
                        field_id=field.id,
                        event_type="disease_detected",
                        cell_x=x,
                        cell_y=y,
                        description=f"Focolaio di {disease.name} rilevato nella cella ({x},{y})",
                        sim_time=sim_time,
                    )
                )
                placed += 1

            for _ in range(outbreak + 1):
                x, y = rng.randint(0, cols - 1), rng.randint(0, rows - 1)
                cell = cells[(x, y)]
                if cell.status == "healthy":
                    cell.status = "at_risk"
                    cell.disease_risk_score = round(rng.uniform(0.6, 0.8), 2)
                    cell.soil_moisture = round(rng.uniform(0.65, 0.8), 2)

    session.add(
        FieldEvent(
            field_id=field.id,
            event_type="field_created",
            description=f"Campo '{name}' creato ({rows}x{cols} celle, coltura: vite)",
            sim_time=sim_time,
        )
    )
    # La provenienza del meteo non si nasconde: se la rete e' mancata e si sta
    # giocando sul nastro di riserva, deve risultare dalla cronologia.
    start, end = weather_tape.tape_bounds(field)
    session.add(
        FieldEvent(
            field_id=field.id,
            event_type="weather_tape",
            description=(
                f"Meteo reale dal {start.isoformat()} al {end.isoformat()} "
                f"(sorgente: {source})"
            ),
            sim_time=sim_time,
        )
    )
    return field
