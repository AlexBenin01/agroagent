#!/usr/bin/env python3
"""Verifica a runtime che la previsione sia una previsione, non un oracolo.

Fa girare una stagione completa e controlla tre cose che nessun test unitario
puo' dimostrare:

  1. il modello SBAGLIA, a volte. Se azzeccasse sempre, il leakage sarebbe
     rientrato da qualche parte;
  2. lo skill in partita e' compatibile con quello misurato offline sul test
     post-2024. Uno scarto sistematico grande e' il sintomo di un bias;
  3. la calibrazione tiene: la probabilita' media prevista deve somigliare
     alla frequenza osservata.

Da eseguire dentro il container:
    docker compose cp scripts/verify_forecast_skill.py mcp_server:/app/v.py
    docker compose exec mcp_server python /app/v.py
"""
import argparse
import asyncio
import sys

from sqlalchemy import delete, select

import config
import field_engine
import queries
import weather_model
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

# Tolleranze dichiarate prima di misurare.
MAX_BSS_GAP = 0.15          # scarto ammesso fra skill in partita e skill offline
MAX_CALIBRATION_GAP = 0.12  # scarto ammesso fra probabilita' media e frequenza


async def _drop(field_id) -> None:
    async with SessionLocal() as session:
        for model in (ForecastLog, WeatherDaily, WeatherTape, FieldEvent, AgentTask, FieldCell):
            await session.execute(delete(model).where(model.field_id == field_id))
        await session.execute(delete(Field).where(Field.id == field_id))
        await session.commit()


def offline_bss() -> float | None:
    """Lo skill misurato sul test post-2024, dichiarato dentro l'artefatto.

    Passa da weather_model invece di rileggere il JSON: nello schema 2 la
    metrica ha cambiato chiave e nome, e un lettore separato tornerebbe None
    senza dirlo, facendo sembrare assente un confronto che invece esiste.
    """
    return weather_model.offline_bss()

async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--days", type=int, default=120)
    args = parser.parse_args()

    async with SessionLocal() as session:
        field = await create_field(session, "verifica-previsioni", seed_demo_state=False)
        field.time_speed = 0  # il tick di background non deve interferire
        await session.commit()
        field_id = field.id

    try:
        for _ in range(args.days):
            async with SessionLocal() as session:
                await field_engine.run_field_tick(session, field_id, 24)
                await session.commit()

        async with SessionLocal() as session:
            field = await session.get(Field, field_id)
            skill = await queries.forecast_skill(session, field)
    finally:
        await _drop(field_id)

    print(f"stagione di {args.days} giorni\n")
    for key in ("issued", "verified", "azzeccate", "sbagliate", "hit_rate",
                "brier_score", "brier_climatologia", "brier_skill_score",
                "POD", "FAR", "CSI", "prob_media_prevista", "freq_osservata"):
        print(f"  {key:22s} {skill.get(key)}")
    print("\n  affidabilita':")
    for b in skill.get("reliability", []):
        print(f"    {b['range']:>9s}  previsto {b['predicted']:.2f}  "
              f"osservato {b['observed']:.2f}  (n={b['n']})")

    problemi = []

    # 1. il modello deve sbagliare
    if skill["sbagliate"] == 0:
        problemi.append(
            "ZERO previsioni sbagliate su "
            f"{skill['verified']}: il leakage e' rientrato da qualche parte"
        )
    else:
        print(f"\n[ok] il modello sbaglia {skill['sbagliate']} volte su "
              f"{skill['verified']}: non e' un oracolo")

    # 2. skill compatibile con l'offline
    atteso = offline_bss()
    ottenuto = skill["brier_skill_score"]
    if atteso is None:
        print("[--] artefatto assente: confronto con l'offline saltato")
    elif ottenuto is None:
        problemi.append("BSS non calcolabile")
    else:
        gap = abs(ottenuto - atteso)
        if gap > MAX_BSS_GAP:
            problemi.append(
                f"BSS in partita {ottenuto:+.3f} contro {atteso:+.3f} offline: "
                f"scarto {gap:.3f} oltre la tolleranza {MAX_BSS_GAP}"
            )
        else:
            print(f"[ok] BSS {ottenuto:+.3f} contro {atteso:+.3f} offline "
                  f"(scarto {gap:.3f}): compatibile")

    # 3. calibrazione
    gap_cal = abs(skill["prob_media_prevista"] - skill["freq_osservata"])
    if gap_cal > MAX_CALIBRATION_GAP:
        problemi.append(
            f"probabilita' media {skill['prob_media_prevista']:.3f} contro "
            f"frequenza osservata {skill['freq_osservata']:.3f}: bias di {gap_cal:.3f}"
        )
    else:
        print(f"[ok] calibrazione: prevista {skill['prob_media_prevista']:.3f} "
              f"contro osservata {skill['freq_osservata']:.3f} (scarto {gap_cal:.3f})")

    if problemi:
        print("\nFALLITO:")
        for p in problemi:
            print(f"  - {p}")
        return 1
    print("\nVerifica previsioni: TUTTO OK")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
