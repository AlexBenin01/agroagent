#!/usr/bin/env python3
"""Misura l'incidenza della malattia su una stagione, senza interventi.

Col meteo reale la dinamica di infezione cambia rispetto al generatore i.i.d.:
la bagnatura fogliare supera le 10 ore in blocchi di giorni consecutivi, quindi
una soglia secca si comporta da interruttore. Questo script fa girare stagioni
complete e riporta la percentuale di celle infettate almeno una volta, che e'
il numero su cui tarare INFECTION_RATE_PER_DAY.

Bersaglio dichiarato prima di misurare: in difficolta' 'normal', su 60 giorni
di stagione vegetativa e senza trattamenti, fra il 15% e il 35% delle celle.

Da eseguire dentro il container:
    docker compose cp scripts/calibrate_disease.py mcp_server:/app/cal.py
    docker compose exec mcp_server python /app/cal.py
"""
import argparse
import asyncio
import sys

from sqlalchemy import delete, func, select

import field_engine
from db.session import SessionLocal
from field_factory import create_field
from models import (
    AgentTask,
    Field,
    FieldCell,
    FieldEvent,
    ForecastLog,
    WeatherDaily,
    WeatherTape,
)

TARGET_LOW, TARGET_HIGH = 0.15, 0.35


async def _drop_field(field_id) -> None:
    async with SessionLocal() as session:
        for model in (
            ForecastLog, WeatherDaily, WeatherTape, FieldEvent, AgentTask, FieldCell
        ):
            await session.execute(delete(model).where(model.field_id == field_id))
        await session.execute(delete(Field).where(Field.id == field_id))
        await session.commit()


async def run_season(difficulty: str, days: int, seed_demo: bool) -> float:
    """Crea un campo, avanza `days` giorni senza intervenire, ritorna l'incidenza."""
    async with SessionLocal() as session:
        field = await create_field(
            session, f"calib-{difficulty}", seed_demo_state=seed_demo, difficulty=difficulty
        )
        # In pausa: il tick di background del server salta i campi con
        # time_speed = 0, altrimenti avanzerebbe questi campi in parallelo allo
        # script e le due transazioni finirebbero in deadlock.
        field.time_speed = 0
        await session.commit()
        field_id = field.id

    try:
        for _ in range(days):
            async with SessionLocal() as session:
                await field_engine.run_field_tick(session, field_id, 24)
                await session.commit()

        async with SessionLocal() as session:
            total = await session.scalar(
                select(func.count()).select_from(FieldCell).where(FieldCell.field_id == field_id)
            )
            # "infettata almeno una volta" = malata ora, oppure trattata/guarita
            # dopo esserlo stata. Senza interventi coincide con lo stato attuale.
            sick = await session.scalar(
                select(func.count()).select_from(FieldCell).where(
                    FieldCell.field_id == field_id,
                    FieldCell.status.in_(("diseased", "treated")),
                )
            )
        return sick / total
    finally:
        await _drop_field(field_id)


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--days", type=int, default=60)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--no-outbreak", dest="seed_outbreak", action="store_false",
                        help="parti da campo sano invece che col focolaio del gioco")
    parser.add_argument("--secondary", type=float, nargs="*", default=None,
                        help="valori di SECONDARY_INFECTION_RATE da provare")
    parser.add_argument("--primary", type=float, default=None,
                        help="valore di PRIMARY_INFECTION_RATE")
    args = parser.parse_args()

    rates = args.secondary or [field_engine.SECONDARY_INFECTION_RATE]
    original = field_engine.SECONDARY_INFECTION_RATE
    if args.primary is not None:
        field_engine.PRIMARY_INFECTION_RATE = args.primary
    print(f"PRIMARY_INFECTION_RATE = {field_engine.PRIMARY_INFECTION_RATE}")

    scenario = "col focolaio iniziale del gioco" if args.seed_outbreak else "da campo sano"
    print(f"stagione di {args.days} giorni, {scenario}, nessun intervento, {args.repeats} ripetizioni")
    print(f"bersaglio in 'normal': {TARGET_LOW:.0%}-{TARGET_HIGH:.0%} di celle infettate\n")

    verdict_rate = None
    for rate in rates:
        field_engine.SECONDARY_INFECTION_RATE = rate
        print(f"SECONDARY_INFECTION_RATE = {rate}")
        for difficulty in ("normal", "hard", "apocalypse"):
            runs = [
                await run_season(difficulty, args.days, seed_demo=args.seed_outbreak)
                for _ in range(args.repeats)
            ]
            avg = sum(runs) / len(runs)
            flag = ""
            if difficulty == "normal":
                inside = TARGET_LOW <= avg <= TARGET_HIGH
                flag = "  <- nel bersaglio" if inside else "  <- FUORI bersaglio"
                if inside and verdict_rate is None:
                    verdict_rate = rate
            print(f"  {difficulty:11s} {avg:6.1%}   "
                  f"({', '.join(f'{r:.0%}' for r in runs)}){flag}")
        print()

    field_engine.SECONDARY_INFECTION_RATE = original
    if verdict_rate is not None:
        print(f"valore da adottare: SECONDARY_INFECTION_RATE = {verdict_rate}")
        return 0
    print("nessun valore centra il bersaglio: allargare la griglia")
    return 2


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
