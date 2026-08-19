"""Motore di simulazione del campo.

run_field_tick avanza l'orologio simulato di N ore dentro una transazione
protetta da advisory lock Postgres per field_id: il tick di background e
advance_simulation_time non possono mai sovrapporsi sullo stesso campo.

Tutti i timestamp dei task sono in tempo simulato: un task si chiude quando
sim_time >= ends_at_sim, mai con timer reali.
"""
import logging
import random
import uuid
from datetime import date, timedelta

from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession

import queries
import weather_model
import weather_tape
from db.session import SessionLocal
from models import (
    AgentTask,
    DiseaseCatalog,
    Field,
    FieldCell,
    FieldEvent,
    FieldInventory,
    ForecastLog,
    ProductCatalog,
    ProductOrder,
    WeatherDaily,
)
from sse import broker

logger = logging.getLogger("field_engine")

# Il modello prevede a +1 giorno soltanto: non si riempiono 7 giorni di finzione.
FORECAST_DAYS = 1
HEAVY_RAIN_MM = 10.0
RISK_ACTIVATION_THRESHOLD = 0.85
AT_RISK_THRESHOLD = 0.6
# Ore di bagnatura fogliare che aprono l'infezione (letteratura viticola).
LEAF_WETNESS_LOW_H = 6.0
LEAF_WETNESS_HIGH_H = 10.0
# L'infezione e' stocastica e ha DUE processi distinti, come in epidemiologia
# vegetale. Un solo parametro non basta: governerebbe insieme quanti focolai
# nascono e quanto velocemente dilagano, e l'esito risulta bimodale (o campo
# sano, o campo perso).
#
#   primaria    da oospore svernanti nel terreno: rara, apre il focolaio
#   secondaria  da cella vicina gia' infetta: molto piu' probabile
#
# Entrambe sono condizionate al meteo: senza bagnatura fogliare le spore non
# germinano, quindi in giornate asciutte la diffusione si ferma. Valori tarati
# con scripts/calibrate_disease.py sul bersaglio 15-35% in 'normal'.
PRIMARY_INFECTION_RATE = 0.002
SECONDARY_INFECTION_RATE = 0.08
# Sotto questo rischio meteorologico non avviene alcuna infezione, nemmeno
# accanto a una cella malata.
WEATHER_RISK_FLOOR = 0.6
# perdita di salute per ora simulata, per velocità di diffusione della malattia
SPREAD_DECAY_PER_H = {"slow": 0.002, "medium": 0.004, "fast": 0.007}
RECOVERY_PER_H = 0.003  # recupero celle 'treated'
MOISTURE_PER_MM_RAIN = 0.015
EVAPORATION_PER_H = 0.005

# Profili di difficoltà: scalano diffusione, recupero, rischio di base, dimensione
# del focolaio iniziale e tempi di consegna dei prodotti.
DIFFICULTY_PROFILES = {
    "normal": {
        "spread_mult": 1.0,
        "recovery_mult": 1.0,
        "risk_base": 0.05,
        "outbreak_cells": 2,
        "delivery_mult": 1.0,
    },
    "hard": {
        "spread_mult": 1.5,
        "recovery_mult": 0.7,
        "risk_base": 0.12,
        "outbreak_cells": 4,
        "delivery_mult": 1.5,
    },
    "apocalypse": {
        "spread_mult": 2.5,
        "recovery_mult": 0.4,
        "risk_base": 0.20,
        "outbreak_cells": 8,
        "delivery_mult": 2.5,
    },
}


def difficulty_profile(difficulty: str | None) -> dict:
    return DIFFICULTY_PROFILES.get(difficulty or "normal", DIFFICULTY_PROFILES["normal"])


def _neighbors(x: int, y: int, cols: int, rows: int) -> list[tuple[int, int]]:
    out = []
    for dx in (-1, 0, 1):
        for dy in (-1, 0, 1):
            if dx == 0 and dy == 0:
                continue
            nx, ny = x + dx, y + dy
            if 0 <= nx < cols and 0 <= ny < rows:
                out.append((nx, ny))
    return out


async def _advance_weather(
    session: AsyncSession,
    field: Field,
    start_date: date,
    end_date: date,
    events: list[FieldEvent],
    sim_time,
) -> None:
    """Legge dal nastro i giorni attraversati ed emette la previsione a +1.

    Le previsioni NON vengono mai promosse a dati effettivi: il meteo vero
    arriva dal nastro, quindi una previsione sbagliata resta sbagliata ed e'
    misurabile. Era esattamente il contrario prima di questa versione, e
    rendeva l'agente onnisciente.
    """
    existing = (
        await session.execute(
            select(WeatherDaily.sim_date).where(
                WeatherDaily.field_id == field.id,
                WeatherDaily.is_forecast.is_(False),
            )
        )
    ).scalars().all()
    known = set(existing)

    crossed = []
    day = start_date + timedelta(days=1)
    while day <= end_date:
        if day not in known:
            crossed.append(day)
        day += timedelta(days=1)

    if crossed:
        tape = await weather_tape.tape_days(session, field, crossed)
        rewound_announced = False
        for day in crossed:
            values = tape.get(day)
            if values is None:  # non deve accadere: il nastro copre ogni giorno
                logger.error("nastro senza il giorno %s per il campo %s", day, field.id)
                continue
            # Previsione per QUESTO giorno prima di scriverne il meteo effettivo:
            # cosi' usa esclusivamente i giorni precedenti, esattamente come se
            # l'orologio si fosse fermato li'. Per il primo giorno attraversato
            # la previsione esiste gia' (emessa al tick precedente) e non viene
            # rifatta. Senza questo, un salto di 30 giorni ne produrrebbe una
            # sola e il pannello di verifica resterebbe vuoto.
            await _emit_forecast(session, field, day - timedelta(days=1), sim_time)
            session.add(
                WeatherDaily(field_id=field.id, sim_date=day, is_forecast=False, **values)
            )
            # rende visibile la riga alle query dei giorni successivi del ciclo
            await session.flush()
            if values["rainfall_mm"] >= HEAVY_RAIN_MM:
                events.append(
                    FieldEvent(
                        field_id=field.id,
                        event_type="rain",
                        description=(
                            f"Pioggia abbondante: {values['rainfall_mm']:.0f} mm "
                            f"il {day.isoformat()}"
                        ),
                        sim_time=sim_time,
                    )
                )
            if not rewound_announced and weather_tape.is_rewound(field, day):
                rewound_announced = True
                events.append(
                    FieldEvent(
                        field_id=field.id,
                        event_type="weather_tape",
                        description=(
                            "Nastro meteo esaurito: si riparte dal primo giorno "
                            "della registrazione"
                        ),
                        sim_time=sim_time,
                    )
                )

        await _close_forecast_log(session, field, crossed)

    # le previsioni ormai nel passato non servono piu'
    await session.execute(
        delete(WeatherDaily).where(
            WeatherDaily.field_id == field.id,
            WeatherDaily.is_forecast.is_(True),
            WeatherDaily.sim_date <= end_date,
        )
    )
    await _emit_forecast(session, field, end_date, sim_time)


async def _close_forecast_log(
    session: AsyncSession, field: Field, crossed: list[date]
) -> None:
    """Scrive l'esito osservato sulle previsioni dei giorni appena attraversati."""
    pending = (
        await session.execute(
            select(ForecastLog).where(
                ForecastLog.field_id == field.id,
                ForecastLog.target_date.in_(crossed),
                ForecastLog.observed_rain.is_(None),
            )
        )
    ).scalars().all()
    if not pending:
        return
    observed = {
        w.sim_date: w.rainfall_mm
        for w in (
            await session.execute(
                select(WeatherDaily).where(
                    WeatherDaily.field_id == field.id,
                    WeatherDaily.is_forecast.is_(False),
                    WeatherDaily.sim_date.in_([f.target_date for f in pending]),
                )
            )
        ).scalars()
    }
    threshold = weather_model.rain_threshold_mm()
    for entry in pending:
        rainfall = observed.get(entry.target_date)
        if rainfall is None:
            continue
        entry.observed_mm = rainfall
        entry.observed_rain = rainfall >= threshold


async def _emit_forecast(
    session: AsyncSession, field: Field, current_day: date, sim_time
) -> None:
    """Emette la previsione probabilistica per il giorno successivo.

    Orizzonte 1 giorno soltanto: e' quello che il modello sa fare, e dichiararlo
    e' piu' onesto che riempire una settimana di finzione.
    """
    target = current_day + timedelta(days=1)
    already = (
        await session.execute(
            select(WeatherDaily.id).where(
                WeatherDaily.field_id == field.id,
                WeatherDaily.is_forecast.is_(True),
                WeatherDaily.sim_date == target,
            )
        )
    ).first()
    if already:
        return

    history = (
        await session.execute(
            select(WeatherDaily)
            .where(
                WeatherDaily.field_id == field.id,
                WeatherDaily.is_forecast.is_(False),
                WeatherDaily.sim_date <= current_day,
            )
            .order_by(WeatherDaily.sim_date.desc())
            .limit(10)
        )
    ).scalars().all()
    history = list(reversed(history))

    result = weather_model.forecast(history, target)
    probability = result["rain_probability"]

    # La riga di previsione porta la probabilita'; i valori meteo restano quelli
    # dell'ultimo giorno noto, perche' il modello prevede la PIOGGIA, non il resto.
    last = history[-1] if history else None
    session.add(
        WeatherDaily(
            field_id=field.id,
            sim_date=target,
            is_forecast=True,
            rain_probability=probability,
            rainfall_mm=0.0,
            humidity_pct=last.humidity_pct if last else 60.0,
            temp_min=last.temp_min if last else 12.0,
            temp_max=last.temp_max if last else 22.0,
            leaf_wetness_h=0.0,
            pressure_hpa=last.pressure_hpa if last else 1013.25,
            cloud_pct=last.cloud_pct if last else 50.0,
            wind_dir_deg=last.wind_dir_deg if last else 0.0,
            wind_speed_kmh=last.wind_speed_kmh if last else 0.0,
        )
    )

    existing_log = (
        await session.execute(
            select(ForecastLog.id).where(
                ForecastLog.field_id == field.id, ForecastLog.target_date == target
            )
        )
    ).first()
    if not existing_log:
        session.add(
            ForecastLog(
                field_id=field.id,
                target_date=target,
                issued_at_sim=sim_time,
                rain_probability=probability,
                predicted_rain=probability >= result["decision_threshold"],
                climatology_prob=result["climatology_prob"],
                model_version=result["model_version"],
            )
        )


def _weather_risk(
    cell: FieldCell,
    disease: DiseaseCatalog,
    leaf_wetness_h: float,
    avg_temp: float,
    risk_base: float = 0.05,
) -> float:
    """Quanto le condizioni ambientali favoriscono l'infezione, senza contagio.

    La bagnatura fogliare ha sostituito l'umidita' media dell'aria: per la
    peronospora e' la DURATA del velo d'acqua sulla foglia a governare la
    germinazione delle spore. Le soglie a 6 e 10 ore seguono la letteratura
    viticola.
    """
    risk = risk_base
    if cell.soil_moisture > 0.7:
        risk += 0.3
    if leaf_wetness_h >= LEAF_WETNESS_HIGH_H:
        risk += 0.3
    elif leaf_wetness_h >= LEAF_WETNESS_LOW_H:
        risk += 0.2
    if disease.favorable_temp_min <= avg_temp <= disease.favorable_temp_max:
        risk += 0.3
    return min(1.0, risk)


def _disease_risk(
    cell: FieldCell,
    disease: DiseaseCatalog,
    leaf_wetness_h: float,
    avg_temp: float,
    diseased_neighbor: bool,
    risk_base: float = 0.05,
) -> float:
    """Rischio complessivo mostrato all'agente: ambiente piu' inoculo vicino."""
    risk = _weather_risk(cell, disease, leaf_wetness_h, avg_temp, risk_base)
    if diseased_neighbor:
        risk += 0.4
    return min(1.0, risk)


def _infection_probability(
    weather_risk: float,
    leaf_wetness_h: float,
    diseased_neighbor: bool,
    profile: dict,
    delta_hours: int,
) -> float:
    """Probabilita' che la cella si infetti in questo tick.

    La bagnatura fogliare e' condizione NECESSARIA: senza velo d'acqua sulla
    foglia le spore non germinano, quindi in giornata asciutta non c'e'
    infezione nemmeno con suolo saturo, temperatura ideale e una cella malata
    accanto. Senza questo vincolo il suolo bagnato da solo bastava a superare
    la soglia, il che e' agronomicamente falso.

    Sopra quella condizione il tasso dipende da quale processo e' in gioco
    (primario o secondario) e l'intensita' meteorologica lo modula da 0 a 1.
    E' proporzionale alla durata del tick, cosi' avanzare 24 ore in un colpo o
    in quattro da 6 da' lo stesso risultato atteso.
    """
    if leaf_wetness_h < LEAF_WETNESS_LOW_H or weather_risk < WEATHER_RISK_FLOOR:
        return 0.0
    span = 1.0 - WEATHER_RISK_FLOOR
    intensity = (weather_risk - WEATHER_RISK_FLOOR) / span if span > 0 else 1.0
    rate = SECONDARY_INFECTION_RATE if diseased_neighbor else PRIMARY_INFECTION_RATE
    daily = rate * profile["spread_mult"] * max(0.0, min(1.0, intensity))
    return daily * (delta_hours / 24.0)


async def run_field_tick(session: AsyncSession, field_id: uuid.UUID, delta_hours: int) -> dict:
    """Avanza la simulazione. Da chiamare dentro una sessione; il chiamante
    committa e poi pubblica gli eventi SSE (mai prima del commit)."""
    # 0. advisory lock transazionale sul campo
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtext(:fid))"), {"fid": str(field_id)}
    )
    field = await session.get(Field, field_id)
    if field is None:
        raise ValueError(f"Campo {field_id} inesistente")

    # Seme derivato da campo e istante simulato: il meteo arriva dal nastro ed
    # e' gia' deterministico, e cosi' lo diventa anche l'infezione. Stessa
    # partita, stesso esito — indispensabile per riprodurre un bug o un test.
    # random.Random(str) deriva il seme dallo sha512 della stringa, quindi e'
    # stabile fra processi (a differenza di hash()).
    rng = random.Random(f"{field_id}:{field.simulation_time.isoformat()}")
    profile = difficulty_profile(field.difficulty)
    old_sim = field.simulation_time
    new_sim = old_sim + timedelta(hours=delta_hours)
    field.simulation_time = new_sim
    events: list[FieldEvent] = []
    delivered_orders: list[ProductOrder] = []

    # 1. meteo: letto dal nastro reale, mai generato
    await _advance_weather(session, field, old_sim.date(), new_sim.date(), events, new_sim)

    # dati meteo del giorno corrente + pioggia caduta nel periodo
    weather_rows = (
        await session.execute(
            select(WeatherDaily).where(
                WeatherDaily.field_id == field.id,
                WeatherDaily.is_forecast.is_(False),
                WeatherDaily.sim_date >= old_sim.date(),
                WeatherDaily.sim_date <= new_sim.date(),
            )
        )
    ).scalars().all()
    today = next((w for w in weather_rows if w.sim_date == new_sim.date()), None)
    leaf_wetness_h = today.leaf_wetness_h if today else 0.0
    avg_temp = (today.temp_min + today.temp_max) / 2 if today else 20.0
    day_fraction = min(1.0, delta_hours / 24.0)
    rain_mm = sum(w.rainfall_mm for w in weather_rows) * day_fraction

    diseases = (await session.execute(select(DiseaseCatalog))).scalars().all()
    disease_by_id = {d.id: d for d in diseases}

    # 2. chiusura task scaduti
    expired = (
        await session.execute(
            select(AgentTask).where(
                AgentTask.field_id == field.id,
                AgentTask.status == "in_progress",
                AgentTask.ends_at_sim <= new_sim,
            )
        )
    ).scalars().all()

    cells = (
        await session.execute(select(FieldCell).where(FieldCell.field_id == field.id))
    ).scalars().all()
    cell_at = {(c.x, c.y): c for c in cells}

    completed_tasks = []
    for task in expired:
        task.status = "completed"
        task.completed_at_sim = task.ends_at_sim
        cell = cell_at.get((task.cell_x, task.cell_y))
        if cell is not None:
            if task.task_type == "irrigation":
                cell.soil_moisture = min(0.85, cell.soil_moisture + 0.35)
                task.result_note = "Irrigazione completata"
            else:
                disease = disease_by_id.get(cell.active_disease_id)
                cell.active_disease_id = None
                cell.health_score = max(cell.health_score, 0.7)
                cell.status = "treated"
                task.result_note = (
                    f"Trattamento completato"
                    + (f" contro {disease.name}" if disease else "")
                )
        events.append(
            FieldEvent(
                field_id=field.id,
                event_type="treatment_completed",
                cell_x=task.cell_x,
                cell_y=task.cell_y,
                description=task.result_note or "Task completato",
                sim_time=new_sim,
            )
        )
        completed_tasks.append(task)

    # 2b. consegne prodotti arrivate: aggiorna lo stock e notifica
    arrived = (
        await session.execute(
            select(ProductOrder).where(
                ProductOrder.field_id == field.id,
                ProductOrder.status == "in_transit",
                ProductOrder.arrives_at_sim <= new_sim,
            )
        )
    ).scalars().all()
    for order in arrived:
        order.status = "delivered"
        stock = (
            await session.execute(
                select(FieldInventory).where(
                    FieldInventory.field_id == field.id,
                    FieldInventory.product_id == order.product_id,
                )
            )
        ).scalar_one_or_none()
        if stock is None:
            stock = FieldInventory(
                field_id=field.id, product_id=order.product_id, quantity=0
            )
            session.add(stock)
        stock.quantity += order.quantity
        product = await session.get(ProductCatalog, order.product_id)
        events.append(
            FieldEvent(
                field_id=field.id,
                event_type="product_delivered",
                description=(
                    f"Consegna ricevuta: {order.quantity}x "
                    f"{product.name if product else 'prodotto'}"
                ),
                sim_time=new_sim,
            )
        )
        delivered_orders.append(order)

    # celle con un task di cura ancora in corso (non subiscono decadimento)
    in_progress = (
        await session.execute(
            select(AgentTask).where(
                AgentTask.field_id == field.id, AgentTask.status == "in_progress"
            )
        )
    ).scalars().all()
    under_care = {(t.cell_x, t.cell_y) for t in in_progress if t.task_type != "irrigation"}

    diseased_coords = {
        (c.x, c.y): c.active_disease_id for c in cells if c.active_disease_id is not None
    }
    # celle il cui trattamento si è chiuso in QUESTO tick: il recupero
    # graduale inizia dal tick successivo
    just_treated = {
        (t.cell_x, t.cell_y) for t in completed_tasks if t.task_type != "irrigation"
    }

    # 3. aggiornamento celle
    for cell in cells:
        # a. moisture: pioggia assorbita - evaporazione (dipendente dalla temperatura)
        evap = EVAPORATION_PER_H * delta_hours * max(0.3, avg_temp / 20.0)
        cell.soil_moisture = round(
            min(0.95, max(0.05, cell.soil_moisture + rain_mm * MOISTURE_PER_MM_RAIN - evap)),
            3,
        )
        # b. temperatura suolo verso la media aria del giorno
        approach = min(1.0, delta_hours / 24.0) * 0.5
        cell.soil_temperature = round(
            cell.soil_temperature + (avg_temp - cell.soil_temperature) * approach
            + rng.uniform(-0.3, 0.3),
            1,
        )

        # c. rischio malattia (max sulle malattie compatibili)
        neighbor_diseases = {
            diseased_coords[(nx, ny)]
            for nx, ny in _neighbors(cell.x, cell.y, field.cols, field.rows)
            if (nx, ny) in diseased_coords
        }
        best_risk, best_disease, best_weather_risk, best_has_neighbor = 0.0, None, 0.0, False
        for disease in diseases:
            has_neighbor = disease.id in neighbor_diseases
            weather_risk = _weather_risk(
                cell, disease, leaf_wetness_h, avg_temp, profile["risk_base"]
            )
            risk = min(1.0, weather_risk + (0.4 if has_neighbor else 0.0))
            if risk > best_risk:
                best_risk, best_disease = risk, disease
                best_weather_risk, best_has_neighbor = weather_risk, has_neighbor
        cell.disease_risk_score = round(best_risk, 3)

        if cell.active_disease_id is None and cell.status not in ("under_treatment",):
            # le celle trattate hanno un periodo di grazia: recuperano e non
            # vengono re-infettate finché non tornano "healthy"
            if cell.status == "treated":
                if (cell.x, cell.y) not in just_treated:
                    cell.health_score = round(
                        min(0.95, cell.health_score
                            + RECOVERY_PER_H * profile["recovery_mult"] * delta_hours),
                        3,
                    )
                    if cell.health_score >= 0.9:
                        cell.status = "healthy"
            elif best_disease is not None and rng.random() < _infection_probability(
                best_weather_risk, leaf_wetness_h, best_has_neighbor, profile, delta_hours
            ):
                cell.active_disease_id = best_disease.id
                cell.status = "diseased"
                events.append(
                    FieldEvent(
                        field_id=field.id,
                        event_type="disease_detected",
                        cell_x=cell.x,
                        cell_y=cell.y,
                        description=(
                            f"{best_disease.name} rilevata nella cella ({cell.x},{cell.y})"
                        ),
                        sim_time=new_sim,
                    )
                )
            elif cell.status in ("healthy", "at_risk"):
                cell.status = "at_risk" if best_risk >= AT_RISK_THRESHOLD else "healthy"

        # d. decadimento salute se malata e senza cura in corso
        if cell.active_disease_id is not None and (cell.x, cell.y) not in under_care:
            disease = disease_by_id.get(cell.active_disease_id)
            base_decay = SPREAD_DECAY_PER_H.get(disease.spread_speed, 0.004) if disease else 0.004
            decay = base_decay * profile["spread_mult"]
            before = cell.health_score
            cell.health_score = round(max(0.05, cell.health_score - decay * delta_hours), 3)
            if before >= 0.25 > cell.health_score:
                events.append(
                    FieldEvent(
                        field_id=field.id,
                        event_type="disease_detected",
                        cell_x=cell.x,
                        cell_y=cell.y,
                        description=(
                            f"Salute critica nella cella ({cell.x},{cell.y}): "
                            f"{cell.health_score:.2f}"
                        ),
                        sim_time=new_sim,
                    )
                )

    # 4. evento di avanzamento tempo
    events.append(
        FieldEvent(
            field_id=field.id,
            event_type="time_advance",
            description=f"Tempo simulato avanzato di {delta_hours}h",
            sim_time=new_sim,
        )
    )
    for event in events:
        session.add(event)

    return {
        "new_sim_time": new_sim,
        "delta_hours": delta_hours,
        "events": [queries.serialize_event(e) for e in events],
        "completed_tasks": [queries.serialize_task(t) for t in completed_tasks],
        "delivered_orders": [
            {"order_id": str(o.id), "product_id": str(o.product_id), "quantity": o.quantity}
            for o in delivered_orders
        ],
    }


async def advance_field_and_publish(field_id: str, hours: int) -> dict:
    """Esegue il tick, committa e solo dopo pubblica gli eventi SSE."""
    async with SessionLocal() as session:
        field = await queries.get_field_or_error(session, field_id)
        result = await run_field_tick(session, field.id, hours)
        state = await queries.field_state(session, field)
        await session.commit()

    fid = str(field.id)
    for task in result["completed_tasks"]:
        broker.publish(fid, "task_completed", {"task_id": task["id"], "x": task["x"], "y": task["y"]})
    for order in result["delivered_orders"]:
        broker.publish(fid, "product_delivered", order)
    broker.publish(
        fid,
        "time_advanced",
        {
            "delta_hours": result["delta_hours"],
            "new_sim_time": queries.iso(result["new_sim_time"]),
            "events_generated": result["events"],
        },
    )
    broker.publish(
        fid, "field_update", {"cells": state["cells"], "sim_time": queries.iso(result["new_sim_time"])}
    )
    return {
        "new_sim_time": queries.iso(result["new_sim_time"]),
        "delta_hours": result["delta_hours"],
        "events_generated": result["events"],
        "completed_tasks": result["completed_tasks"],
        "weather": state["weather"],
    }
