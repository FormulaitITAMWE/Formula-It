#!/usr/bin/env python3
"""
Campione per la validazione umana del giudice LLM (FormulaIT).

1. Legge judge_evaluation.csv (1.000 righe: 125 voci x 8 candidate).
2. Divide le voci in tre strati in base a ciò che ha fatto il giudice:
     tutte_ge10     : tutte e 8 le candidate con totale >= 10
     nessuna_N      : nessuna candidata N, ma almeno una con totale 8-9
     almeno_una_N   : almeno una candidata con etichetta N
3. Estrae N voci (default 20) con allocazione proporzionale ai tre strati
   (metodo del resto più grande) e campionamento casuale riproducibile (--seed).
   Poiché l'allocazione è proporzionale, le stime di accordo sul campione sono
   non distorte per l'insieme delle 125 voci.
4. Scrive:
     human_sample_entries.txt        elenco dei lex_id (utilizzabile con --entry-file)
     human_sample_selection.csv      lex_id, forma, strato (NON darlo agli annotatori)
     human_annotation_sheet.xlsx     foglio in cieco: forma, attestazioni, candidata A-H,
                                     definizione; nessun punteggio del giudice, nessun
                                     modello, nessuna condizione.
"""
from __future__ import annotations

import argparse
import csv
import random
import re
import statistics
import sys
from collections import defaultdict
from pathlib import Path

STRATA = ("tutte_ge10", "nessuna_N", "almeno_una_N")

INSTRUCTIONS = """ISTRUZIONI PER L'ANNOTAZIONE

Per ogni riga valuti UNA definizione di un'espressione polirematica italiana, confrontandola con la forma e con le attestazioni riportate. Le definizioni sono anonime (lettere A-H): non cercare di capire come sono state prodotte. Valuta ogni riga in modo indipendente dalle altre.

Assegna un intero da 0 a 3 a ciascun criterio.

SEMANTIC - correttezza semantica
  0 = errata   1 = parzialmente corretta   2 = sostanzialmente corretta   3 = corretta

ATTESTATION - coerenza con le attestazioni
  0 = contraddice i contesti   1 = aderenza debole   2 = coerente   3 = pienamente coerente con tutti i contesti

LEXICOGRAPHIC - qualità lessicografica
  0 = inutilizzabile   1 = debole   2 = adeguata   3 = chiara, autonoma e non circolare
  Una definizione circolare (spiega l'espressione ripetendone la parola principale o il lemma) riceve al massimo 1.

SUPPORTED - assenza di informazioni non supportate
  0 = aggiunte gravi   1 = aggiunte problematiche   2 = aggiunte minime   3 = nessuna informazione non supportata dalle attestazioni

OPERATIONAL - giudizio d'uso complessivo (scelto da te, non calcolato)
  A = utilizzabile senza modifiche
  R = utilizzabile dopo revisione
  N = non utilizzabile

Usa tutta la scala: il 3 è per definizioni senza difetti rilevabili; nel dubbio assegna 2.
Non consultare il file dei punteggi del giudice finché non hai finito.
"""


def load_rows(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    if not rows:
        raise SystemExit(f"{path} è vuoto.")
    for need in ("lex_id", "candidate", "definition", "total_score_0_12", "operational_A_R_N"):
        if need not in rows[0]:
            raise SystemExit(f"Colonna mancante in {path}: {need}")
    return rows


def assign_strata(rows: list[dict[str, str]]) -> dict[str, str]:
    by_entry: dict[str, list[dict[str, str]]] = defaultdict(list)
    for r in rows:
        by_entry[r["lex_id"]].append(r)

    strata: dict[str, str] = {}
    for lex_id, items in by_entry.items():
        totals = [int(i["total_score_0_12"]) for i in items if i["total_score_0_12"] != ""]
        has_n = any(i["operational_A_R_N"] == "N" for i in items)
        if has_n:
            strata[lex_id] = "almeno_una_N"
        elif totals and min(totals) >= 10:
            strata[lex_id] = "tutte_ge10"
        else:
            strata[lex_id] = "nessuna_N"
    return strata


def allocate(sizes: dict[str, int], n: int) -> dict[str, int]:
    """Allocazione proporzionale con il metodo del resto più grande."""
    total = sum(sizes.values())
    if n > total:
        raise SystemExit(f"Richieste {n} voci ma ce ne sono solo {total}.")
    quotas = {k: n * v / total for k, v in sizes.items()}
    alloc = {k: int(q) for k, q in quotas.items()}
    leftover = n - sum(alloc.values())
    for k in sorted(quotas, key=lambda k: quotas[k] - alloc[k], reverse=True)[:leftover]:
        alloc[k] += 1
    for k in alloc:
        alloc[k] = min(alloc[k], sizes[k])
    return alloc


def select_entries(strata: dict[str, str], n: int, seed: int) -> list[tuple[str, str]]:
    sizes = {s: sum(1 for v in strata.values() if v == s) for s in STRATA}
    alloc = allocate(sizes, n)
    chosen: list[tuple[str, str]] = []
    for s in STRATA:
        ids = sorted(k for k, v in strata.items() if v == s)
        picked = random.Random(f"{seed}:{s}").sample(ids, alloc[s])
        chosen.extend((i, s) for i in picked)
    random.Random(f"{seed}:order").shuffle(chosen)
    print(f"Strati (voci): {sizes}")
    print(f"Allocazione    : {alloc}  -> {sum(alloc.values())} voci")
    return chosen


def extract_attestations(rows_for_entry: list[dict[str, str]], prompts_root: Path | None) -> str:
    pattern = re.compile(r"ATTESTAZIONI:\s*\n(.*?)\n\s*DEFINIZIONE:", re.DOTALL)
    for r in rows_for_entry:
        raw = r.get("prompt_file", "")
        candidates = [Path(raw)] if raw else []
        if prompts_root and raw:
            candidates.append(prompts_root / Path(raw).name)
        for path in candidates:
            if path.exists():
                text = path.read_text(encoding="utf-8")
                text = text.split("USER PROMPT", 1)[-1]
                m = pattern.search(text)
                if m:
                    return m.group(1).strip()
    return ""


def build_workbook(path: Path, sheet_rows: list[dict[str, str]]) -> None:
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Font, PatternFill
        from openpyxl.worksheet.datavalidation import DataValidation
    except ImportError:
        raise SystemExit("Serve openpyxl: pip install openpyxl")

    wb = Workbook()
    ws = wb.active
    ws.title = "Annotazione"
    header = [
        "lex_id", "forma", "attestazioni", "candidata", "definizione",
        "semantic_0_3", "attestation_0_3", "lexicographic_0_3", "supported_0_3",
        "operational_A_R_N", "note",
    ]
    ws.append(header)
    for r in sheet_rows:
        ws.append([r["lex_id"], r["forma"], r["attestazioni"], r["candidata"], r["definizione"],
                   None, None, None, None, None, None])

    bold = Font(bold=True)
    fill = PatternFill("solid", fgColor="DDEBF7")
    for c in ws[1]:
        c.font, c.fill = bold, fill
    for col, w in zip("ABCDEFGHIJK", (11, 26, 70, 9, 60, 11, 11, 13, 11, 13, 30)):
        ws.column_dimensions[col].width = w
    for row in ws.iter_rows(min_row=2):
        for c in row:
            c.alignment = Alignment(wrap_text=True, vertical="top")
    ws.freeze_panes = "F2"

    score_dv = DataValidation(type="whole", operator="between", formula1="0", formula2="3",
                              allow_blank=True, showErrorMessage=True,
                              error="Inserisci un intero da 0 a 3.")
    op_dv = DataValidation(type="list", formula1='"A,R,N"', allow_blank=True,
                           showErrorMessage=True, error="Inserisci A, R oppure N.")
    ws.add_data_validation(score_dv)
    ws.add_data_validation(op_dv)
    last = len(sheet_rows) + 1
    score_dv.add(f"F2:I{last}")
    op_dv.add(f"J2:J{last}")

    guide = wb.create_sheet("Istruzioni")
    for line in INSTRUCTIONS.splitlines():
        guide.append([line])
    guide.column_dimensions["A"].width = 130
    wb.move_sheet("Istruzioni", offset=-1)
    wb.active = 1
    wb.save(path)


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--judge-csv", required=True, type=Path)
    p.add_argument("--out-dir", type=Path, default=Path("human_validation"))
    p.add_argument("--n", type=int, default=20, help="Numero di voci del campione.")
    p.add_argument("--seed", type=int, default=2026)
    p.add_argument("--prompts-root", type=Path, default=None,
                   help="Cartella prompts/ del giudice, se i percorsi in prompt_file non sono validi.")
    p.add_argument("--allow-missing-attestations", action="store_true",
                   help="Genera comunque il foglio anche se non trova le attestazioni (sconsigliato).")
    p.add_argument("--selection-only", action="store_true",
                   help="Scrive solo elenco e selezione, senza foglio xlsx.")
    args = p.parse_args()

    rows = load_rows(args.judge_csv)
    strata = assign_strata(rows)
    chosen = select_entries(strata, args.n, args.seed)

    args.out_dir.mkdir(parents=True, exist_ok=True)
    ids = [i for i, _ in chosen]
    (args.out_dir / "human_sample_entries.txt").write_text("\n".join(sorted(ids)) + "\n", encoding="utf-8")

    by_entry: dict[str, list[dict[str, str]]] = defaultdict(list)
    for r in rows:
        by_entry[r["lex_id"]].append(r)
    for v in by_entry.values():
        v.sort(key=lambda r: r["candidate"])

    with (args.out_dir / "human_sample_selection.csv").open("w", encoding="utf-8", newline="") as s:
        w = csv.writer(s)
        w.writerow(["lex_id", "forma", "strato", "media_totale_giudice"])
        for lex_id, stratum in chosen:
            items = by_entry[lex_id]
            w.writerow([lex_id, items[0]["canonical_form"], stratum,
                        round(statistics.mean(int(i["total_score_0_12"]) for i in items), 2)])
    n_rows = sum(len(by_entry[i]) for i in ids)
    print(f"Campione: {len(ids)} voci, {n_rows} definizioni.")

    if args.selection_only:
        print(f"Scritti elenco e selezione in {args.out_dir}")
        return

    sheet_rows: list[dict[str, str]] = []
    missing: list[str] = []
    for lex_id in ids:
        items = by_entry[lex_id]
        att = extract_attestations(items, args.prompts_root)
        if not att:
            missing.append(lex_id)
        for r in items:
            sheet_rows.append({
                "lex_id": lex_id,
                "forma": r["canonical_form"],
                "attestazioni": att,
                "candidata": r["candidate"],
                "definizione": r["definition"],
            })

    if missing and not args.allow_missing_attestations:
        raise SystemExit(
            f"Attestazioni non trovate per {len(missing)} voci (es. {missing[:3]}). "
            "I file in prompts/ non sono raggiungibili dai percorsi della colonna prompt_file: "
            "lancia lo script dalla stessa cartella da cui hai eseguito il giudice, oppure "
            "indica --prompts-root. Con --allow-missing-attestations il foglio resta senza attestazioni."
        )

    build_workbook(args.out_dir / "human_annotation_sheet.xlsx", sheet_rows)
    print(f"Scritto {args.out_dir / 'human_annotation_sheet.xlsx'} ({len(sheet_rows)} righe).")
    print("Dai agli annotatori SOLO il file xlsx. Non condividere selection.csv né il CSV del giudice.")


if __name__ == "__main__":
    main()
