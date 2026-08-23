#!/usr/bin/env python3
"""Riallinea l'artefatto di previsione a quello pubblicato da rain-tomorrow.

Il modello non viene addestrato qui. Vive in

    https://github.com/AlexBenin01/rain-tomorrow

che lo addestra su Conegliano, lo verifica su 589 giorni mai visti e pubblica
models/conegliano.json. AgroAgent monta quel file verbatim, perche' il campo sta
sullo stesso nodo di griglia ERA5 (45.888, 12.297 contro 45.89, 12.30).

Questo script esiste per rendere l'aggiornamento un comando e la divergenza un
atto deliberato. Il file nuovo viene verificato PRIMA di sostituire quello
vecchio: se non riproduce le proprie probabilita' di riferimento non viene
scritto, e il gioco continua col modello che aveva.

    python scripts/sync_model.py                     # dal repository pubblico
    python scripts/sync_model.py --from ../rain-tomorrow/models/conegliano.json
    python scripts/sync_model.py --check             # dice solo se e' allineato
"""
import argparse
import json
import os
import shutil
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "mcp_server"))

# config.py e' volutamente fail-fast sulle variabili obbligatorie. Qui non
# servono: lo script non tocca ne' database ne' rete autenticata, gli serve solo
# la matematica di weather_model. Si riempiono senza sovrascrivere quelle vere.
os.environ.setdefault("DATABASE_URL", "postgresql+psycopg://unused@localhost/unused")
os.environ.setdefault("MCP_AUTH_TOKEN", "unused")

RAW_URL = (
    "https://raw.githubusercontent.com/AlexBenin01/rain-tomorrow/main/models/conegliano.json"
)
DESTINATION = ROOT / "mcp_server" / "artifacts" / "conegliano.json"


def download(url: str) -> str:
    print(f"  GET {url}")
    try:
        with urllib.request.urlopen(url, timeout=60) as response:
            return response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        raise SystemExit(f"FALLITO: HTTP {exc.code} da GitHub") from exc
    except urllib.error.URLError as exc:
        raise SystemExit(f"FALLITO: rete non raggiungibile ({exc.reason})") from exc


def describe(payload: dict) -> str:
    block = payload["thresholds"]["1"]
    return (
        f"lr-v{payload['schema_version']}@{payload['trained_at'][:10]}  "
        f"{len(payload['feature_names'])} feature, "
        f"{len(payload['thresholds'])} soglie, "
        f"BSS {block['test_metrics']['bss']:+.4f} su {block['test_metrics']['n']} giorni"
    )


def verify(text: str) -> dict:
    """Caricare e autoverificare il candidato prima di toccare il file montato.

    Usa lo stesso codice del server, non una copia: se la verifica passasse qui
    e fallisse all'avvio del container non avrebbe verificato niente.
    """
    payload = json.loads(text)
    with tempfile.NamedTemporaryFile("w", suffix=".json", encoding="utf-8", delete=False) as fh:
        fh.write(text)
        temporary = Path(fh.name)
    try:
        os.environ["RAIN_MODEL_PATH"] = str(temporary)
        import weather_model

        weather_model._model = None
        weather_model._load_attempted = False
        try:
            model = weather_model.get_model()
        except weather_model.ArtifactError as exc:
            raise SystemExit(f"FALLITO: {exc}") from None
        except (KeyError, ValueError) as exc:
            raise SystemExit(f"FALLITO: candidato illeggibile ({exc})") from None
        if model is None:
            raise SystemExit("FALLITO: il candidato non e' caricabile")
        print(f"  autoverifica superata su {len(model.reference_vectors)} vettori di riferimento")
    finally:
        temporary.unlink(missing_ok=True)

    lat, lon = payload["location"]["lat"], payload["location"]["lon"]
    if abs(lat - 45.89) > 0.05 or abs(lon - 12.30) > 0.05:
        raise SystemExit(
            f"FALLITO: l'artefatto e' di ({lat}, {lon}), lontano dal campo. "
            f"Prevederebbe il tempo di un altro posto."
        )
    return payload


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--from", dest="source", default=None,
                        help="percorso locale invece del repository pubblico")
    parser.add_argument("--check", action="store_true",
                        help="confronta e basta, senza scrivere")
    args = parser.parse_args()

    if args.source:
        source = Path(args.source)
        if not source.is_file():
            raise SystemExit(f"FALLITO: {source} non esiste")
        print(f"  leggo {source}")
        candidate_text = source.read_text(encoding="utf-8")
    else:
        candidate_text = download(RAW_URL)

    current_text = DESTINATION.read_text(encoding="utf-8") if DESTINATION.is_file() else None
    if current_text is not None:
        print(f"  montato  : {describe(json.loads(current_text))}")

    candidate = verify(candidate_text)
    print(f"  candidato: {describe(candidate)}")

    if current_text == candidate_text:
        print("\nGia' allineato: i due file sono identici byte per byte.")
        return 0
    if args.check:
        print("\nDIVERSI. Esegui senza --check per aggiornare.")
        return 1

    DESTINATION.parent.mkdir(parents=True, exist_ok=True)
    DESTINATION.write_text(candidate_text, encoding="utf-8", newline="")
    print(f"\n  scritto {DESTINATION}  ({DESTINATION.stat().st_size / 1024:.0f} KB)")
    print("\nAggiornato. Rileggi il diff prima di committare: e' un cambiamento di modello,")
    print("non un aggiornamento di dipendenza.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
