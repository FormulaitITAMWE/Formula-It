#!/usr/bin/env python3
"""
FormulaIT — valutazione LLM-as-judge delle definizioni già generate.

Legge i review.csv prodotti da llm_definition_control1.py (4 modelli x 2
condizioni x 125 voci = 1.000 definizioni) e fa valutare a un modello Ollama
indipendente (es. qwen2.5:7b) otto candidate anonime per voce, tutte
confrontate con le stesse attestazioni. Non rigenera nulla e non modifica i
file della generazione: scrive solo nella cartella judge-<modello>/.

Il giudice NON riceve né il modello né la condizione della candidata: la
corrispondenza lettera -> modello/condizione sta solo in blind_key.csv e nelle
colonne source_model / source_condition del CSV finale (usate per l'analisi).

Resume: ogni candidata valutata viene salvata in un checkpoint. Rilanciando lo
stesso comando si riparte da dove ci si era fermati; judge_evaluation.csv viene
riscritto in modo atomico a ogni candidata, quindi non si perde nulla.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import importlib
import json
import logging
import os
import random
import re
import sys
import time
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from statistics import mean
from typing import Any, Mapping, Sequence

sys.path.insert(0, str(Path(__file__).resolve().parent))

CONDITIONS = ("with_attestations", "without_attestations")
CANDIDATE_LABELS = tuple("ABCDEFGH")
MISSING_DEFINITION = "definizione_assente"

EVAL_FIELDS = [
    "lex_id",
    "canonical_form",
    "candidate",
    "definition",
    "semantic_0_3",
    "attestation_0_3",
    "lexicographic_0_3",
    "supported_0_3",
    "total_score_0_12",
    "operational_A_R_N",
    "reason",
    "source_model",
    "source_condition",
    "judge_model",
    "judge_prompt_version",
    "attempts",
    "elapsed_seconds_candidate",
    "prompt_file",
    "response_file",
    "error",
]
SCORE_FIELDS = (
    "semantic_0_3",
    "attestation_0_3",
    "lexicographic_0_3",
    "supported_0_3",
    "total_score_0_12",
)


# --------------------------------------------------------------------------
# Prompt del giudice
# --------------------------------------------------------------------------
JUDGE_SYSTEM_V4 = """Sei un valutatore lessicografico indipendente e severo.

Valuti UNA sola definizione di un'espressione polirematica italiana, confrontandola con la forma e con le attestazioni fornite. Non confrontare altre candidate e non citare fonti esterne.

Assegna un intero da 0 a 3 a ciascun criterio, secondo questa scala.

SEMANTIC (correttezza semantica)
0 = errata; 1 = parzialmente corretta; 2 = sostanzialmente corretta; 3 = corretta.

ATTESTATION (coerenza con le attestazioni)
0 = contraddice i contesti; 1 = aderenza debole; 2 = coerente; 3 = pienamente coerente con tutti i contesti.

LEXICOGRAPHIC (qualità lessicografica)
0 = inutilizzabile; 1 = debole; 2 = adeguata; 3 = chiara, autonoma e non circolare.
Una definizione circolare, che spiega l'espressione ripetendone la parola principale o il lemma (per esempio «mangiare» definito come «azione di mangiare»), riceve al massimo 1.

SUPPORTED (assenza di informazioni non supportate)
0 = aggiunte gravi; 1 = aggiunte problematiche; 2 = aggiunte minime; 3 = nessuna informazione non supportata dalle attestazioni.

Usa tutta la scala. Il punteggio 3 è riservato a definizioni senza difetti rilevabili: nel dubbio assegna 2. Non dare lo stesso punteggio a tutti i criteri per inerzia.

Rispondi soltanto nei cinque campi richiesti."""

JUDGE_PROMPT_V4 = """FORMA: {canonical_form}

ATTESTAZIONI:
{attestations}

DEFINIZIONE:
{definition}

Compila esattamente questi cinque campi:

SEMANTIC:
ATTESTATION:
LEXICOGRAPHIC:
SUPPORTED:
REASON:

Regole:
- I primi quattro campi devono contenere un solo intero da 0 a 3.
- REASON deve indicare il difetto principale (oppure "nessun difetto"), massimo 40 parole.
- Non aggiungere introduzioni, conclusioni, XML, JSON o markdown.
"""
PROMPT_VERSION_V4 = "rubric-v4"

# Regola deterministica per l'etichetta operativa (v4). Modificabile: i punteggi sono
# salvati nel CSV, quindi si può sempre ricalcolare con soglie diverse.
#   N = non utilizzabile: SEMANTIC <= 1 oppure totale <= 6
#   A = utilizzabile senza modifiche: nessun punteggio < 2 e totale >= 10
#   R = tutto il resto (utilizzabile dopo revisione)
OP_N_MAX_SEMANTIC = 1
OP_N_MAX_TOTAL = 6
OP_A_MIN_SCORE = 2
OP_A_MIN_TOTAL = 10


def derive_operational(sem: int, att: int, lex: int, sup: int) -> str:
    total = sem + att + lex + sup
    if sem <= OP_N_MAX_SEMANTIC or total <= OP_N_MAX_TOTAL:
        return "N"
    if min(sem, att, lex, sup) >= OP_A_MIN_SCORE and total >= OP_A_MIN_TOTAL:
        return "A"
    return "R"


def parse_judge_response_v4(response: str) -> dict[str, Any]:
    def score(label: str) -> int:
        m = re.search(rf"(?im)^\s*{label}\s*:\s*([0-3])\b", response)
        if not m:
            raise ValueError(f"Campo {label} assente o non valido.")
        return int(m.group(1))

    sem, att = score("SEMANTIC"), score("ATTESTATION")
    lex, sup = score("LEXICOGRAPHIC"), score("SUPPORTED")
    reason_m = re.search(r"(?im)^\s*REASON\s*:\s*(.+?)\s*$", response)
    return {
        "semantic": sem,
        "attestation": att,
        "lexicographic": lex,
        "supported": sup,
        "operational": derive_operational(sem, att, lex, sup),
        "reason": re.sub(r"\s+", " ", reason_m.group(1)).strip() if reason_m else "",
    }


@dataclass
class PromptSet:
    system: str
    template: str
    version: str
    parse: Any
    render_attestations: Any

    def render(self, package: Mapping[str, Any], definition: str) -> str:
        return self.template.format(
            canonical_form=package["canonical_form"],
            attestations=self.render_attestations(package),
            definition=definition or "[definizione assente]",
        )


def make_prompt_set(gen: Any, legacy: bool) -> PromptSet:
    if legacy:  # prompt originale dello script di generazione (OPERATIONAL scelta dal modello)
        return PromptSet(gen.JUDGE_SYSTEM, gen.JUDGE_PROMPT, gen.JUDGE_PROMPT_VERSION,
                         gen.parse_judge_response, gen.render_attestations)
    return PromptSet(JUDGE_SYSTEM_V4, JUDGE_PROMPT_V4, PROMPT_VERSION_V4,
                     parse_judge_response_v4, gen.render_attestations)


# --------------------------------------------------------------------------
# Utilità
# --------------------------------------------------------------------------
def load_generator_module(name: str):
    try:
        return importlib.import_module(name)
    except ModuleNotFoundError as exc:
        raise SystemExit(
            f"Non trovo il modulo '{name}'. Metti questo script nella stessa cartella "
            f"dello script di generazione oppure indica il nome corretto con "
            f"--generator-module (senza .py). Dettaglio: {exc}"
        )


def atomic_write_csv(path: Path, fields: Sequence[str], rows: Sequence[Mapping[str, Any]]) -> None:
    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(fields), extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    os.replace(tmp, path)


def definition_hash(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()[:16]


def to_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


# --------------------------------------------------------------------------
# Lettura dei risultati della generazione
# --------------------------------------------------------------------------
def load_candidates(
    run_dir: Path, models: Sequence[str], gen: Any
) -> dict[str, dict[str, dict[str, str]]]:
    """combo 'modello::condizione' -> {lex_id: riga di review.csv}."""
    combos: dict[str, dict[str, dict[str, str]]] = {}
    missing: list[str] = []

    for model in models:
        for condition in CONDITIONS:
            path = run_dir / gen.safe_filename(model) / condition / "review.csv"
            if not path.exists():
                missing.append(str(path))
                continue
            with path.open(encoding="utf-8-sig", newline="") as stream:
                combos[f"{model}::{condition}"] = {
                    row["lex_id"]: row for row in csv.DictReader(stream)
                }

    if missing:
        raise SystemExit(
            "review.csv non trovati (la generazione è completa? --run-dir e --models "
            "corretti?):\n  " + "\n  ".join(missing)
        )
    return combos


def make_assignments(
    combos: Mapping[str, Mapping[str, Any]],
    lex_ids: Sequence[str],
    seed: int,
) -> tuple[dict[str, dict[str, tuple[str, str]]], list[dict[str, str]]]:
    """Per ogni voce: ordine casuale (riproducibile) delle 8 combinazioni -> A..H."""
    combo_keys = list(combos)
    if len(combo_keys) != len(CANDIDATE_LABELS):
        raise SystemExit(
            f"Servono esattamente {len(CANDIDATE_LABELS)} combinazioni modello-condizione "
            f"(4 modelli x 2 condizioni); trovate {len(combo_keys)}."
        )

    assignments: dict[str, dict[str, tuple[str, str]]] = {}
    key_rows: list[dict[str, str]] = []

    for lex_id in lex_ids:
        rng = random.Random(f"{seed}:{lex_id}")
        shuffled = combo_keys.copy()
        rng.shuffle(shuffled)

        mapping: dict[str, tuple[str, str]] = {}
        for label, combo in zip(CANDIDATE_LABELS, shuffled):
            model, condition = combo.split("::", 1)
            mapping[label] = (model, condition)
            key_rows.append(
                {"lex_id": lex_id, "candidate": label, "model": model, "condition": condition}
            )
        assignments[lex_id] = mapping

    return assignments, key_rows


# --------------------------------------------------------------------------
# Checkpoint
# --------------------------------------------------------------------------
def load_checkpoint(
    path: Path, model: str, condition: str, def_hash: str, config_hash: str
) -> dict[str, Any] | None:
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None

    row = data.get("row")
    if not isinstance(row, dict):
        return None
    if row.get("error") and row["error"] != MISSING_DEFINITION:
        return None  # le valutazioni fallite vengono ripetute
    if (
        data.get("source_model") != model
        or data.get("source_condition") != condition
        or data.get("definition_hash") != def_hash
        or data.get("config_hash") != config_hash
    ):
        return None  # mappatura cambiata: checkpoint non più valido
    return row


def save_checkpoint(
    path: Path, model: str, condition: str, def_hash: str, config_hash: str,
    row: Mapping[str, Any],
) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(
        json.dumps(
            {
                "source_model": model,
                "source_condition": condition,
                "definition_hash": def_hash,
                "config_hash": config_hash,
                "row": dict(row),
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    os.replace(tmp, path)


# --------------------------------------------------------------------------
# Valutazione di una candidata
# --------------------------------------------------------------------------
def judge_candidate(
    client: Any, ps: PromptSet, package: Mapping[str, Any], definition: str
) -> tuple[str, dict[str, Any] | None, str, str, int]:
    """Ritorna (risposta_grezza, valutazione|None, errore, prompt, tentativi).

    Se la risposta non rispetta il formato, ritenta una volta con un richiamo
    esplicito. Gli errori di rete sono gestiti dentro client.chat_text e, se il
    server è giù, sollevano OllamaUnavailableError (propagata).
    """
    prompt = ps.render(package, definition)
    raw = ""
    error = ""

    for attempt in (1, 2):
        current = prompt
        if attempt == 2:
            current += (
                "\n\nRispondi ora soltanto con i sei campi richiesti. "
                "La prima riga deve iniziare esattamente con SEMANTIC:\n"
            )
        raw = client.chat_text(system=ps.system, prompt=current)
        try:
            return raw, ps.parse(raw), "", prompt, attempt
        except ValueError as exc:
            error = f"risposta non conforme: {exc}"
            logging.warning("Tentativo %d: %s", attempt, error)

    return raw, None, error, prompt, 2


def make_row(
    *,
    prompt_version: str,
    judge_model: str,
    lex_id: str,
    package: Mapping[str, Any],
    label: str,
    model: str,
    condition: str,
    definition: str,
    evaluation: Mapping[str, Any] | None,
    error: str,
    attempts: int,
    elapsed: float,
    prompt_path: Path,
    response_path: Path,
) -> dict[str, Any]:
    ev = evaluation or {}
    scores = [ev.get(k) for k in ("semantic", "attestation", "lexicographic", "supported")]
    total = sum(scores) if all(isinstance(v, int) for v in scores) else None

    return {
        "lex_id": lex_id,
        "canonical_form": package["canonical_form"],
        "candidate": label,
        "definition": definition,
        "semantic_0_3": ev.get("semantic"),
        "attestation_0_3": ev.get("attestation"),
        "lexicographic_0_3": ev.get("lexicographic"),
        "supported_0_3": ev.get("supported"),
        "total_score_0_12": total,
        "operational_A_R_N": ev.get("operational", ""),
        "reason": ev.get("reason", ""),
        "source_model": model,
        "source_condition": condition,
        "judge_model": judge_model,
        "judge_prompt_version": prompt_version,
        "attempts": attempts,
        "elapsed_seconds_candidate": round(elapsed, 4),
        "prompt_file": str(prompt_path),
        "response_file": str(response_path),
        "error": error,
    }


# --------------------------------------------------------------------------
# Riepiloghi
# --------------------------------------------------------------------------
def write_summaries(judge_dir: Path, rows: Sequence[Mapping[str, Any]]) -> None:
    valid = [r for r in rows if isinstance(r.get("total_score_0_12"), int)]

    # 1) per modello x condizione
    groups: dict[tuple[str, str], list[Mapping[str, Any]]] = defaultdict(list)
    for r in valid:
        groups[(r["source_model"], r["source_condition"])].append(r)

    summary_rows = []
    for (model, condition), items in sorted(groups.items()):
        entry: dict[str, Any] = {
            "source_model": model,
            "source_condition": condition,
            "n_valid": len(items),
        }
        for field in SCORE_FIELDS:
            entry[f"mean_{field}"] = round(mean(i[field] for i in items), 3)
        for letter in "ARN":
            entry[f"share_{letter}"] = round(
                sum(i["operational_A_R_N"] == letter for i in items) / len(items), 3
            )
        summary_rows.append(entry)

    if summary_rows:
        atomic_write_csv(judge_dir / "judge_summary.csv", list(summary_rows[0]), summary_rows)

    # 2) confronto appaiato con/senza attestazioni (per voce e per modello)
    by_key: dict[tuple[str, str], dict[str, int]] = defaultdict(dict)
    for r in valid:
        by_key[(r["lex_id"], r["source_model"])][r["source_condition"]] = r["total_score_0_12"]

    pair_rows = []
    for (lex_id, model), cond in sorted(by_key.items()):
        if "with_attestations" in cond and "without_attestations" in cond:
            pair_rows.append({
                "lex_id": lex_id,
                "source_model": model,
                "total_with": cond["with_attestations"],
                "total_without": cond["without_attestations"],
                "delta_with_minus_without": cond["with_attestations"] - cond["without_attestations"],
            })

    if pair_rows:
        atomic_write_csv(judge_dir / "judge_paired_pairs.csv", list(pair_rows[0]), pair_rows)

        per_model: dict[str, list[int]] = defaultdict(list)
        for p in pair_rows:
            per_model[p["source_model"]].append(p["delta_with_minus_without"])

        paired_summary = [
            {
                "source_model": model,
                "n_pairs": len(deltas),
                "mean_delta": round(mean(deltas), 3),
                "with_better": sum(d > 0 for d in deltas),
                "ties": sum(d == 0 for d in deltas),
                "without_better": sum(d < 0 for d in deltas),
            }
            for model, deltas in sorted(per_model.items())
        ]
        atomic_write_csv(
            judge_dir / "judge_paired_summary.csv", list(paired_summary[0]), paired_summary
        )
        for ps in paired_summary:
            logging.info(
                "Appaiato %-16s n=%d  delta medio (con-senza)=%+.3f  con>senza=%d  pari=%d  con<senza=%d",
                ps["source_model"], ps["n_pairs"], ps["mean_delta"],
                ps["with_better"], ps["ties"], ps["without_better"],
            )


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Valuta con un LLM judge le definizioni FormulaIT già generate (8 candidate per voce)."
    )
    p.add_argument("--run-dir", required=True, type=Path,
                   help="Cartella del run di generazione (contiene <modello>/<condizione>/review.csv).")
    p.add_argument("--input-ttl", required=True, type=Path,
                   help="Lo stesso TTL usato per la generazione (serve per le attestazioni).")
    p.add_argument("--models", nargs="+", required=True,
                   help="I quattro modelli generatori, con gli stessi nomi usati nella generazione.")
    p.add_argument("--judge-model", default="qwen2.5:7b")
    p.add_argument("--generator-module", default="llm_definition_control1",
                   help="Nome (senza .py) dello script di generazione da cui riusare client e prompt.")
    p.add_argument("--evaluation-seed", type=int, default=2026,
                   help="Seed per la randomizzazione A-H. Non cambiarlo tra un lancio e l'altro.")
    p.add_argument("--no-resume", action="store_true", help="Ignora i checkpoint e rivaluta tutto.")
    p.add_argument("--legacy-prompt", action="store_true",
                   help="Usa il prompt originale dello script di generazione (senza scala descrittiva) "
                        "e l'etichetta A/R/N scelta dal modello, invece del prompt rubric-v4.")
    p.add_argument("--max-entries", type=int, default=None,
                   help="Solo per prove: valuta soltanto le prime N voci.")
    p.add_argument("--dry-run", action="store_true",
                   help="Prepara assegnazioni, blind_key e prompt senza chiamare Ollama.")

    p.add_argument("--max-attestations", type=int, default=6)
    p.add_argument("--max-attestation-chars", type=int, default=600)

    p.add_argument("--ollama-url", default="http://localhost:11434")
    p.add_argument("--ollama-timeout", type=int, default=900)
    p.add_argument("--ollama-retries", type=int, default=4)
    p.add_argument("--ollama-server-wait", type=int, default=180)
    p.add_argument("--ollama-keep-alive", default="30m")
    p.add_argument("--judge-temperature", type=float, default=0.0)
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--num-ctx", type=int, default=4096)
    p.add_argument("--judge-num-predict", type=int, default=250)

    p.add_argument("--ontology-base", default=None)
    p.add_argument("--resource-base", default=None)
    p.add_argument("--enrichment-base", default=None)
    p.add_argument("--log-level", default="INFO")
    return p


def main() -> None:
    args = build_parser().parse_args()
    logging.basicConfig(
        level=getattr(logging, args.log_level.upper(), logging.INFO),
        format="%(levelname)s: %(message)s",
    )

    gen = load_generator_module(args.generator_module)
    from rdflib import Graph, Namespace, URIRef

    if len(args.models) != 4:
        raise SystemExit("Servono esattamente quattro modelli in --models.")
    if args.judge_model in args.models:
        raise SystemExit("Il modello giudice deve essere esterno ai quattro modelli valutati.")
    if not args.run_dir.is_dir():
        raise SystemExit(f"Cartella del run non trovata: {args.run_dir}")
    if not args.input_ttl.exists():
        raise SystemExit(f"File TTL non trovato: {args.input_ttl}")

    fo = Namespace(args.ontology_base or str(gen.DEFAULT_FO))
    res = Namespace(args.resource_base or str(gen.DEFAULT_RES))
    enrichment_ns = Namespace(args.enrichment_base or str(gen.DEFAULT_ENRICHMENT))
    seed = None if args.seed < 0 else args.seed

    # --- candidate generate -------------------------------------------------
    combos = load_candidates(args.run_dir, args.models, gen)
    common_ids = sorted(set.intersection(*(set(rows) for rows in combos.values())))
    union_ids = set().union(*(set(rows) for rows in combos.values()))
    if len(union_ids) != len(common_ids):
        logging.warning(
            "%d voci non presenti in tutte le 8 combinazioni: vengono escluse.",
            len(union_ids) - len(common_ids),
        )
    if args.max_entries:
        common_ids = common_ids[: args.max_entries]
    if not common_ids:
        raise SystemExit("Nessuna voce comune a tutte le combinazioni modello-condizione.")
    logging.info("Voci da valutare: %d (x 8 candidate = %d valutazioni).",
                 len(common_ids), len(common_ids) * 8)

    # --- attestazioni -------------------------------------------------------
    logging.info("Carico %s ...", args.input_ttl)
    graph = Graph()
    graph.parse(args.input_ttl, format="turtle")
    gen.bind_namespaces(graph, fo, res, enrichment_ns)

    any_combo = next(iter(combos.values()))
    packages: dict[str, dict[str, Any]] = {}
    for lex_id in common_ids:
        entry_uri = any_combo[lex_id]["entry_uri"]
        packages[lex_id] = gen.build_lexical_package(
            graph, URIRef(entry_uri), fo, args.max_attestations, args.max_attestation_chars
        )

    # --- assegnazione cieca -------------------------------------------------
    assignments, key_rows = make_assignments(combos, common_ids, args.evaluation_seed)

    judge_dir = args.run_dir / f"judge-{gen.safe_filename(args.judge_model)}"
    prompts_dir = judge_dir / "prompts"
    responses_dir = judge_dir / "responses"
    checkpoints_dir = judge_dir / "checkpoints"
    for d in (prompts_dir, responses_dir, checkpoints_dir):
        d.mkdir(parents=True, exist_ok=True)

    atomic_write_csv(
        judge_dir / "blind_key.csv", ["lex_id", "candidate", "model", "condition"], key_rows
    )
    logging.info("Chiave di decodifica scritta in %s", judge_dir / "blind_key.csv")

    # --- client -------------------------------------------------------------
    gen.OllamaClient.max_retries = max(1, args.ollama_retries)
    gen.OllamaClient.server_wait = max(5, args.ollama_server_wait)
    gen.OllamaClient.keep_alive = args.ollama_keep_alive

    ps = make_prompt_set(gen, args.legacy_prompt)
    (judge_dir / "judge_system_prompt.txt").write_text(ps.system + "\n", encoding="utf-8")
    (judge_dir / "judge_prompt_template.txt").write_text(ps.template + "\n", encoding="utf-8")
    logging.info("Prompt del giudice: %s", ps.version)

    client = None
    if not args.dry_run:
        client = gen.OllamaClient(
            args.ollama_url, args.judge_model, args.ollama_timeout,
            args.judge_temperature, seed, args.num_ctx, args.judge_num_predict,
        )
        client.healthcheck()

    # Impronta di prompt + modello + parametri del giudice: se cambiano, i checkpoint
    # precedenti non vengono riusati (altrimenti si mescolerebbero valutazioni diverse).
    config_hash = hashlib.sha256(
        "\x00".join([
            ps.system, ps.template, ps.version, args.judge_model,
            str(args.judge_temperature), str(args.judge_num_predict), str(args.num_ctx),
            str(args.max_attestations), str(args.max_attestation_chars),
        ]).encode("utf-8")
    ).hexdigest()[:16]

    output_path = judge_dir / "judge_evaluation.csv"
    rows_by_key: dict[tuple[str, str], dict[str, Any]] = {}

    def flush() -> None:
        ordered = [rows_by_key[k] for k in sorted(rows_by_key)]
        atomic_write_csv(output_path, EVAL_FIELDS, ordered)

    total = len(common_ids) * len(CANDIDATE_LABELS)
    counter = 0
    resumed = 0
    consecutive_errors = 0
    max_consecutive_errors = 5
    started = time.perf_counter()

    try:
        for entry_index, lex_id in enumerate(common_ids, start=1):
            package = packages[lex_id]
            logging.info("[JUDGE %s | voce %d/%d] %s — %s",
                         args.judge_model, entry_index, len(common_ids),
                         lex_id, package["canonical_form"])

            for label in CANDIDATE_LABELS:
                counter += 1
                model, condition = assignments[lex_id][label]
                definition = (combos[f"{model}::{condition}"][lex_id].get("definition") or "").strip()
                d_hash = definition_hash(definition)

                stem = f"{gen.safe_filename(lex_id)}_candidate-{label}"
                prompt_path = prompts_dir / f"{stem}.txt"
                response_path = responses_dir / f"{stem}.txt"
                checkpoint_path = checkpoints_dir / f"{stem}.json"

                if not args.no_resume:
                    cached = load_checkpoint(checkpoint_path, model, condition, d_hash, config_hash)
                    if cached is not None:
                        rows_by_key[(lex_id, label)] = cached
                        resumed += 1
                        continue

                # Definizione assente (errore in generazione): nessuna chiamata al giudice,
                # niente punteggi inventati.
                if not definition:
                    row = make_row(
                        prompt_version=ps.version, judge_model=args.judge_model, lex_id=lex_id, package=package,
                        label=label, model=model, condition=condition,
                        definition="", evaluation=None, error=MISSING_DEFINITION,
                        attempts=0, elapsed=0.0,
                        prompt_path=prompt_path, response_path=response_path,
                    )
                    rows_by_key[(lex_id, label)] = row
                    save_checkpoint(checkpoint_path, model, condition, d_hash, config_hash, row)
                    flush()
                    continue

                prompt_preview = ps.render(package, definition)
                prompt_path.write_text(
                    f"SYSTEM PROMPT\n=============\n{ps.system}\n\n"
                    f"USER PROMPT\n===========\n{prompt_preview}\n",
                    encoding="utf-8",
                )

                if args.dry_run:
                    continue

                logging.info("[JUDGE %s | candidata %d/%d] %s — %s",
                             args.judge_model, counter, total, lex_id, label)

                start = time.perf_counter()
                raw, evaluation, error, attempts = "", None, "", 0
                try:
                    raw, evaluation, error, _, attempts = judge_candidate(
                        client, ps, package, definition
                    )
                except gen.OllamaUnavailableError:
                    logging.error(
                        "Ollama non disponibile alla candidata %s di %s (%d/%d). "
                        "Interrompo: rilancia lo stesso comando per riprendere.",
                        label, lex_id, counter, total,
                    )
                    flush()
                    raise
                except Exception as exc:  # errore su una singola candidata
                    error = str(exc)
                    logging.error("Errore del giudice per %s candidata %s: %s", lex_id, label, exc)

                elapsed = time.perf_counter() - start
                response_path.write_text(raw or f"ERROR: {error}\n", encoding="utf-8")
                logging.debug("Risposta del giudice:\n%s", raw)

                row = make_row(
                    prompt_version=ps.version, judge_model=args.judge_model, lex_id=lex_id, package=package,
                    label=label, model=model, condition=condition, definition=definition,
                    evaluation=evaluation, error=error, attempts=attempts, elapsed=elapsed,
                    prompt_path=prompt_path, response_path=response_path,
                )
                rows_by_key[(lex_id, label)] = row
                save_checkpoint(checkpoint_path, model, condition, d_hash, config_hash, row)
                flush()

                if error:
                    consecutive_errors += 1
                    if consecutive_errors >= max_consecutive_errors:
                        raise gen.OllamaUnavailableError(
                            f"{consecutive_errors} errori consecutivi del giudice: interrompo per non "
                            "produrre errori a raffica. Controlla Ollama e le risposte in "
                            f"{responses_dir}, poi rilancia per riprendere."
                        )
                else:
                    consecutive_errors = 0

    except gen.OllamaUnavailableError as exc:
        flush()
        write_summaries(judge_dir, list(rows_by_key.values()))
        raise SystemExit(f"\nINTERROTTO: {exc}")
    except KeyboardInterrupt:
        flush()
        raise SystemExit("\nInterrotto dall'utente. Rilancia lo stesso comando per riprendere.")

    if args.dry_run:
        logging.info("Dry-run completato: prompt in %s, nessuna chiamata a Ollama.", prompts_dir)
        return

    flush()
    write_summaries(judge_dir, list(rows_by_key.values()))
    gen.unload_model(args.ollama_url, args.judge_model)

    ok = sum(isinstance(r.get("total_score_0_12"), int) for r in rows_by_key.values())
    missing = sum(r.get("error") == MISSING_DEFINITION for r in rows_by_key.values())
    failed = len(rows_by_key) - ok - missing
    logging.info(
        "Valutazione completata in %.0f s: %d valide, %d con definizione assente, %d fallite, "
        "%d riprese da checkpoint. File: %s",
        time.perf_counter() - started, ok, missing, failed, resumed, output_path,
    )
    if failed:
        logging.info("Rilancia lo stesso comando per ritentare le %d valutazioni fallite.", failed)


if __name__ == "__main__":
    main()
