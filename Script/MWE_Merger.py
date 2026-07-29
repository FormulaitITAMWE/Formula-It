"""

Unifica le risorse MWE provenienti da fonti eterogenee in un unico
dataset Json.


"""

import json
import csv
import sys
from pathlib import Path
from collections import defaultdict
from itertools import combinations


# Cartelle
BASE_DIR     = Path(__file__).parent
PARSEME_JSON = "percorso/PARSEME"
BIO_JSON     = "percorso/mwe_only1.json"
OUTPUT_DIR   = BASE_DIR / "merged_output"


CORPUS_FIELDS = [
    "mwe_uid", "corpus_source", "mwe_type", "source_file",
    "sent_id", "sent_text",
    "surface_form",
    "lemma_sequence",
    "source_lemma_sequence",
    "form_sequence",
    "upos_sequence",
    "num_components",
    "is_continuous",
    "span_start",
    "span_end",
    "components",
]

CSV_FIELDS = [f for f in CORPUS_FIELDS if f != "components"]



# 1. CORPUS_SOURCE DAL RECORD

def infer_bio_source(record: dict) -> str:

    sf  = str(record.get("source_file", "")).strip()
    uid = str(record.get("mwe_uid", "")).strip()

    if sf == "ICW"  or uid.startswith("ICW_"):
        return "ICW"
    if sf == "MGLF" or uid.startswith("MGLF_"):
        return "MGLF"
    if record.get("mwe_type") == "MWE" or uid.startswith("Combinet_"):
        return "CombiNet"
    # file .tsv → corpus parlato
    if sf.endswith(".tsv"):
        return "MWE_Annotation_ITA"
    return "OTHER"



# NORMALIZZAZIONE

def normalize_surface(text: str) -> str:

    return " ".join(str(text).lower().split())


def lemma_key(record: dict) -> str:

    lseq = str(record.get("lemma_sequence", "")).strip()
    if not lseq or "<unknown>" in lseq or lseq == "_":
        return normalize_surface(record.get("surface_form", ""))
    return normalize_surface(lseq)


def mwe_type_norm(mwe_type: str) -> str:

    t = str(mwe_type).strip().upper()
    # PARSEME subtypes: LVC.full, LVC.cause → LVC
    if t.startswith("LVC"):
        return t        # mantieni subtype
    return t

LEXICAL_SOURCES = {
    "MGLF",
    "ICW",
    "CombiNet",
    "PARSEME",
    "MWW_Annotation_ITA",
}

CANONICAL_FORM_SOURCE_PRIORITY = {
    "CombiNet": 2,
    "MGLF": 0,
    "ICW": 1,
    "PARSEME": 3,
    "MWW_Annotation_ITA": 4,
}


def is_missing_sequence(value: str) -> bool:

    text = str(value or "").strip()

    return (
        not text
        or text == "_"
        or "<unknown>" in text.lower()
    )


def get_canonical_warning(value: str) -> str | None:

    text = normalize_surface(value)

    if is_missing_sequence(text):
        return "missing_canonical_form"

    tokens = text.split()

    if any(
        tokens[index] == tokens[index - 1]
        for index in range(1, len(tokens))
    ):
        return "repeated_adjacent_lemma"

    if tokens and tokens[0] in {
        "il", "lo", "la", "i", "gli", "le",
        "un", "uno", "una",
    }:
        return "starts_with_determiner"

    return None


def load_canonical_overrides(path: Path) -> dict[str, str]:

    if not path.exists():
        return {}

    overrides = {}

    with open(path, encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)

        for row in reader:
            merge_key = normalize_surface(
                row.get("merge_key", "")
            )
            canonical_form = str(
                row.get("canonical_form", "")
            ).strip()

            if merge_key and canonical_form:
                overrides[merge_key] = canonical_form

    return overrides

def normalize_record(raw: dict, corpus_source: str, uid_override: str | None = None) -> dict:

    r: dict = {}

    r["mwe_uid"]       = uid_override or raw.get("mwe_uid", "")
    r["corpus_source"] = corpus_source
    r["mwe_type"]      = str(raw.get("mwe_type", "UNKNOWN")).strip()
    r["source_file"]   = str(raw.get("source_file", "_")).strip()
    r["corpus"] = str(raw.get("corpus", "_")).strip()

    r["sent_id"]       = str(raw.get("sent_id",   "_")).strip()
    r["sent_text"]     = str(raw.get("sent_text", "_")).strip()

    r["surface_form"] = str(
        raw.get("surface_form", "")
    ).strip()

    r["lemma_sequence"] = str(
        raw.get("lemma_sequence", "")
    ).strip()

    r["source_lemma_sequence"] = str(
        raw.get(
            "source_lemma_sequence",
            raw.get("lemma_sequence", ""),
        )
    ).strip()

    r["form_sequence"] = str(
        raw.get("form_sequence", "")
    ).strip()

    r["upos_sequence"] = str(
        raw.get("upos_sequence", "")
    ).strip()

    r["num_components"]= int(raw.get("num_components", 0))
    r["is_continuous"] = bool(raw.get("is_continuous", True))
    r["span_start"]    = raw.get("span_start", "_")
    r["span_end"]      = raw.get("span_end",   "_")

    r["components"]    = raw.get("components", [])

    # Campi facoltativi COLLOCATION: preserva se presenti
    for extra in ("corpus", "ll_rep", "fq_rep", "ll_pa", "freq_pa"):
        if extra in raw:
            r[extra] = raw[extra]

    return r



# CARICAMENTO

def load_parseme(filepath: Path) -> list[dict]:

    if not filepath.exists():
        print(f"  [WARN] File PARSEME non trovato: {filepath}", file=sys.stderr)
        return []
    with open(filepath, encoding="utf-8") as fh:
        raw_list = json.load(fh)
    records = [normalize_record(r, "PARSEME") for r in raw_list]
    print(f"  ✓ PARSEME:  {len(records)} record caricati")
    return records


def load_bio(filepath: Path) -> list[dict]:

    if not filepath.exists():
        print(f"  [WARN] File BIO non trovato: {filepath}", file=sys.stderr)
        return []
    with open(filepath, encoding="utf-8") as fh:
        raw_list = json.load(fh)
    records = []
    for r in raw_list:
        src = infer_bio_source(r)

        uid = f"{src}__{r.get('mwe_uid', '')}"
        records.append(normalize_record(r, src, uid_override=uid))
    print(f"  ✓ BIO:      {len(records)} record caricati")
    return records


# id duplicati


def dedup_by_uid(records: list[dict]) -> tuple[list[dict], list[dict]]:

    seen: dict[str, dict] = {}
    kept:     list[dict] = []
    discarded: list[dict] = []

    for rec in records:
        uid = rec["mwe_uid"]
        if uid not in seen:
            seen[uid] = rec
            kept.append(rec)
        else:
            discarded.append({
                "discarded_uid":  uid,
                "reason":         "duplicate_uid",
                "kept_source":    seen[uid]["corpus_source"],
                "dupl_source":    rec["corpus_source"],
                "surface_form":   rec["surface_form"],
            })

    if discarded:
        print(f"  [DEDUP-UID] {len(discarded)} record scartati per UID duplicato")

    return kept, discarded



# LESSICO


def build_lexicon(
    records: list[dict],
    canonical_overrides: dict[str, str] | None = None,
) -> tuple[list[dict], list[dict]]:

    SOURCE_PRIORITY = {
        "PARSEME": 0,
        "CombiNet": 1,
        "MWE_Annotation_ITA": 2,
        "MGLF": 3,
        "ICW": 4,
        "OTHER": 5,
    }
    canonical_overrides = canonical_overrides or {}
    groups: dict[tuple, list[dict]] = defaultdict(list)
    merge_log = []

    for rec in records:
        key = lemma_key(rec)
        groups[key].append(rec)

    lexicon = []
    for lex_idx, (lkey, instances) in enumerate(
            sorted(groups.items(), key=lambda x: x[0]),
            start=1,
    ):

        canonical = min(
            instances,
            key=lambda r: (
                SOURCE_PRIORITY.get(r["corpus_source"], 99),
                -len(r.get("components") or []),
            ),
        )
        canonical_mwe_type = canonical["mwe_type"]
        canonical_mwe_type_norm = mwe_type_norm(canonical_mwe_type)
        # Raccogli le fonti presenti
        sources = sorted({r["corpus_source"] for r in instances})
        merge_key = normalize_surface(lkey)

        manual_form = canonical_overrides.get(merge_key)


        lexical_instances = [
            r for r in instances
            if r["corpus_source"] in LEXICAL_SOURCES
            and not is_missing_sequence(r.get("surface_form", ""))
        ]

        lexical_forms = sorted({
            normalize_surface(r["surface_form"])
            for r in lexical_instances
        })

        canonical_form = None
        canonical_form_source = None
        canonical_form_status = "review_required"
        canonical_form_warning = None

        if manual_form:
            canonical_form = manual_form
            canonical_form_source = "manual"
            canonical_form_status = "approved"

        elif lexical_instances:
            lexical_canonical = min(
                lexical_instances,
                key=lambda r: CANONICAL_FORM_SOURCE_PRIORITY.get(
                    r["corpus_source"],
                    99,
                ),
            )

            canonical_form = lexical_canonical["surface_form"]
            canonical_form_source = lexical_canonical["corpus_source"]

            if len(lexical_forms) == 1:
                canonical_form_status = "automatic"
            else:
                canonical_form_status = "review_required"
                canonical_form_warning = "conflicting_lexical_forms"


        else:

            candidate = canonical.get(

                "form_sequence",

                canonical.get("surface_form", ""),

            )

            canonical_form = candidate


            canonical_form_source = canonical["corpus_source"]

            lemma_candidate = canonical.get(

                "source_lemma_sequence",

                canonical.get("lemma_sequence", ""),

            )

            canonical_form_warning = get_canonical_warning(lemma_candidate)

            if canonical_form_warning is None:
                canonical_form_status = "automatic"
            else:
                canonical_form_status = "review_required"

        # Se la voce deriva dalla fusione di più record, registrala
        if len(instances) > 1:
            merge_log.append({

                "canonical_lemma_sequence":
                    canonical["lemma_sequence"],

                "canonical_surface_form":
                    canonical["surface_form"],

                "corpus_sources":
                    sources,

                "source_count":
                    len(sources),

                "attestation_count":
                    len(instances),

                "uids":
                    [r["mwe_uid"] for r in instances],

                "mwe_types":
                    sorted(set(r["mwe_type"] for r in instances))
            })



        attestations = [
            {
                "mwe_uid": r["mwe_uid"],
                "corpus_source": r["corpus_source"],
                "surface_form": r["surface_form"],
                "lemma_sequence": r["lemma_sequence"],
                "source_lemma_sequence":
                    r["source_lemma_sequence"],
                "form_sequence": r["form_sequence"],
                "sent_text": r["sent_text"],
            }
            for r in instances
        ]
        source_lemma_sequences = sorted({
            r["source_lemma_sequence"]
            for r in instances
            if r.get("source_lemma_sequence")
               and r["source_lemma_sequence"] not in {"_", "<unknown>"}
        })
        source_mwe_types = {}

        for instance in instances:
            source = instance["corpus_source"]
            mwe_type = instance.get("mwe_type", "UNKNOWN")

            source_mwe_types.setdefault(source, [])

            if mwe_type not in source_mwe_types[source]:
                source_mwe_types[source].append(mwe_type)

        lemmas = str(canonical.get("lemma_sequence", "")).split()

        if canonical_form_warning is None:
            if "<unknown>" in lemmas:
                canonical_form_warning = "missing_lemma"

            elif any(a == b for a, b in zip(lemmas, lemmas[1:])):
                canonical_form_warning = "duplicated_lemma"

            elif lemmas and lemmas[0].lower() in {
                "mi", "ti", "ci", "vi", "si",
                "me", "te", "ce", "ve", "se",
            }:
                canonical_form_warning = "leading_clitic"
        entry = {

            "lex_id":                  f"LEX_{lex_idx:05d}",
            "mwe_type": canonical_mwe_type,
            "mwe_type_norm": canonical_mwe_type_norm,


            "merge_key": merge_key,
            "canonical_form": canonical_form,
            "canonical_form_source": canonical_form_source,
            "canonical_form_status": canonical_form_status,
            "canonical_form_warning": canonical_form_warning,


            "lexical_forms_by_source": [
                {
                    "corpus_source": r["corpus_source"],
                    "value": r["surface_form"],
                }
                for r in lexical_instances
            ],


            "canonical_lemma_sequence":  canonical["lemma_sequence"],
            "canonical_source_lemma_sequence":
                canonical["source_lemma_sequence"],

            "source_lemma_sequences":
                source_lemma_sequences,
            "canonical_surface_form":    canonical["surface_form"],
            "canonical_form_sequence":   canonical["form_sequence"],
            "upos_pattern":              canonical["upos_sequence"],
            "num_components":            canonical["num_components"],
            "is_continuous":             canonical["is_continuous"],


            "canonical_components":    canonical.get("components", []),


            "attestation_count":       len(instances),
            "corpus_sources":          sources,
            "source_mwe_types": source_mwe_types,
            # Tutte le attestazioni
            "attestations":            attestations,
        }


        for extra in ("corpus","ll_rep", "fq_rep", "ll_pa", "freq_pa"):
            if extra in canonical:
                entry[extra] = canonical[extra]

        lexicon.append(entry)

    return lexicon, merge_log



 OUTPUT


def save_json(data: list[dict], path: Path, label: str):
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
    print(f"  → {label:<30} {path.name}  ({len(data)} record)")


def save_csv(records: list[dict], path: Path):
    # Raccogli tutti i campi extra (es. ll_rep) che possono comparire
    extra_fields = []
    for r in records:
        for k in r:
            if k not in CSV_FIELDS and k != "components" and k not in extra_fields:
                extra_fields.append(k)

    fieldnames = CSV_FIELDS + extra_fields

    with open(path, "w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(records)
    print(f"  → {'CSV corpus':<30} {path.name}  ({len(records)} righe)")

    def save_canonical_review_csv(
            lexicon: list[dict],
            path: Path,
    ) -> None:

        rows = []

        for entry in lexicon:
            if entry.get("canonical_form_status") != "review_required":
                continue

            first_attestation = (
                entry.get("attestations", [{}])[0]
                if entry.get("attestations")
                else {}
            )

            rows.append({
                "lex_id": entry["lex_id"],
                "merge_key": entry["merge_key"],
                "canonical_form_candidate":
                    entry.get("canonical_form", ""),
                "canonical_form_source":
                    entry.get("canonical_form_source", ""),
                "canonical_form": "",
                "warning":
                    entry.get("canonical_form_warning", ""),
                "corpus_sources":
                    " | ".join(entry.get("corpus_sources", [])),
                "form_sequences":
                    " | ".join(sorted({
                        str(a.get("form_sequence", ""))
                        for a in entry.get("attestations", [])
                        if a.get("form_sequence")
                    })),
                "lemma_sequences":
                    " | ".join(sorted({
                        str(a.get("source_lemma_sequence", ""))
                        for a in entry.get("attestations", [])
                        if a.get("source_lemma_sequence")
                    })),
                "example_attestation":
                    first_attestation.get("sent_text", ""),
            })

        fieldnames = [
            "lex_id",
            "merge_key",
            "canonical_form_candidate",
            "canonical_form_source",
            "canonical_form",
            "warning",
            "corpus_sources",
            "form_sequences",
            "lemma_sequences",
            "example_attestation",
        ]

        with open(path, "w", encoding="utf-8", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(rows)

        print(
            f"  → {'Canonical form da rivedere':<30} "
            f"{path.name}  ({len(rows)} righe)"
        )

def build_source_intersection_table(
    lexicon: list[dict],
) -> list[dict]:

    combination_counts: dict[tuple[str, ...], int] = defaultdict(int)

    for entry in lexicon:
        sources = tuple(sorted(set(entry.get("corpus_sources", []))))

        if not sources:
            sources = ("UNKNOWN",)

        combination_counts[sources] += 1

    total_entries = len(lexicon)

    rows = []

    for sources, count in sorted(
        combination_counts.items(),
        key=lambda item: (-item[1], len(item[0]), item[0]),
    ):
        rows.append({
            "source_combination": " + ".join(sources),
            "source_count": len(sources),
            "lexical_entries": count,
            "percentage_of_lexicon": (
                round(count / total_entries * 100, 2)
                if total_entries
                else 0.0
            ),
        })

    return rows

def save_source_intersection_table(
    lexicon: list[dict],
    path: Path,
) -> list[dict]:

    rows = build_source_intersection_table(lexicon)

    fieldnames = [
        "source_combination",
        "source_count",
        "lexical_entries",
        "percentage_of_lexicon",
    ]

    with open(path, "w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)

    print(
        f"  → {'Intersezioni fonti (CSV)':<30} "
        f"{path.name}  ({len(rows)} combinazioni)"
    )

    return rows

def build_pairwise_intersection_matrix(
    lexicon: list[dict],
) -> tuple[list[str], dict[str, dict[str, int]]]:

    sources = sorted({
        source
        for entry in lexicon
        for source in entry.get("corpus_sources", [])
    })

    source_sets: dict[str, set[str]] = {
        source: set()
        for source in sources
    }

    for entry in lexicon:
        lex_id = entry["lex_id"]

        for source in entry.get("corpus_sources", []):
            source_sets[source].add(lex_id)

    matrix: dict[str, dict[str, int]] = {}

    for row_source in sources:
        matrix[row_source] = {}

        for column_source in sources:
            matrix[row_source][column_source] = len(
                source_sets[row_source]
                & source_sets[column_source]
            )

    return sources, matrix




def save_pairwise_intersection_matrix(
    lexicon: list[dict],
    path: Path,
) -> None:

    sources, matrix = build_pairwise_intersection_matrix(lexicon)

    fieldnames = ["corpus_source"] + sources

    with open(path, "w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()

        for source in sources:
            row = {"corpus_source": source}
            row.update(matrix[source])
            writer.writerow(row)

    print(
        f"  → {'Matrice intersezioni (CSV)':<30} "
        f"{path.name}"
    )


def save_upset_plot(
    lexicon: list[dict],
    output_path: Path,
    max_combinations: int = 20,
) -> None:

    import matplotlib.pyplot as plt
    from matplotlib.gridspec import GridSpec

    combination_counts: dict[tuple[str, ...], int] = defaultdict(int)

    for entry in lexicon:
        sources = tuple(
            sorted(set(entry.get("corpus_sources", [])))
        )

        if sources:
            combination_counts[sources] += 1

    if not combination_counts:
        print(
            "  [WARN] UpSet plot non creato: "
            "nessuna combinazione di fonti disponibile."
        )
        return


    combinations_sorted = sorted(
        combination_counts.items(),
        key=lambda item: (-item[1], len(item[0]), item[0]),
    )


    combinations_sorted = combinations_sorted[:max_combinations]

    all_sources = sorted({
        source
        for combination, _ in combinations_sorted
        for source in combination
    })

    combinations = [
        combination
        for combination, _ in combinations_sorted
    ]

    counts = [
        count
        for _, count in combinations_sorted
    ]

    x_positions = list(range(len(combinations)))

    figure = plt.figure(
        figsize=(max(12, len(combinations) * 0.65), 8)
    )

    grid = GridSpec(
        2,
        1,
        height_ratios=[3, 2],
        hspace=0.08,
        figure=figure,
    )

    bar_ax = figure.add_subplot(grid[0])
    matrix_ax = figure.add_subplot(grid[1], sharex=bar_ax)

    # ── Barre delle intersezioni ─────────────────────────────
    bars = bar_ax.bar(
        x_positions,
        counts,
    )

    bar_ax.set_ylabel("Numero di voci lessicali")
    bar_ax.set_title(
        "Distribuzione delle combinazioni esatte di fonti"
    )

    bar_ax.tick_params(
        axis="x",
        bottom=False,
        labelbottom=False,
    )

    bar_ax.spines["top"].set_visible(False)
    bar_ax.spines["right"].set_visible(False)

    # Valore sopra ogni barra.
    for bar, count in zip(bars, counts):
        bar_ax.text(
            bar.get_x() + bar.get_width() / 2,
            bar.get_height(),
            str(count),
            ha="center",
            va="bottom",
            fontsize=8,
        )

    source_to_y = {
        source: index
        for index, source in enumerate(all_sources)
    }

    for x, combination in enumerate(combinations):
        active_positions = sorted(
            source_to_y[source]
            for source in combination
        )


        for source, y in source_to_y.items():
            matrix_ax.scatter(
                x,
                y,
                s=35,
                alpha=0.25,
            )


        for y in active_positions:
            matrix_ax.scatter(
                x,
                y,
                s=55,
            )


        if len(active_positions) > 1:
            matrix_ax.plot(
                [x, x],
                [
                    min(active_positions),
                    max(active_positions),
                ],
                linewidth=1.5,
            )

    matrix_ax.set_yticks(
        list(range(len(all_sources)))
    )

    matrix_ax.set_yticklabels(
        all_sources
    )

    matrix_ax.set_xticks(
        x_positions
    )

    matrix_ax.set_xticklabels(
        [
            " + ".join(combination)
            for combination in combinations
        ],
        rotation=60,
        ha="right",
        fontsize=8,
    )

    matrix_ax.set_xlabel("Combinazioni esatte di fonti")

    matrix_ax.set_ylim(
        -0.7,
        len(all_sources) - 0.3,
    )

    matrix_ax.spines["top"].set_visible(False)
    matrix_ax.spines["right"].set_visible(False)
    matrix_ax.spines["bottom"].set_visible(False)

    figure.savefig(
        output_path,
        dpi=300,
        bbox_inches="tight",
    )

    plt.close(figure)

    print(
        f"  → {'UpSet plot':<30} {output_path.name}"
    )
def save_report(
    parseme_records: list[dict],
    bio_records: list[dict],
    merged: list[dict],
    discarded: list[dict],
    lexicon: list[dict],
    merge_log: list[dict],
    path: Path,
):
    raw_counts = defaultdict(int)

    for r in parseme_records:
        raw_counts[r["corpus_source"]] += 1

    for r in bio_records:
        raw_counts[r["corpus_source"]] += 1

    lines = [
        "PARSEME-IT + BIO — Report di merge MWE",
        "=" * 55,
        "",
        "FONTI DI INPUT",
    ]

    for src in sorted(raw_counts):
        lines.append(f"  {src:<25} {raw_counts[src]:>6}")

    lines.extend([
        "",
        f"  Totale record            {len(merged):>6}",
        "",
        "DEDUPLICAZIONE",
        f"  Duplicati UID            {len(discarded):>6}",
        f"  Fusioni lessicali        {len(merge_log):>6}",
        f"  Voci lessicali finali    {len(lexicon):>6}",
        "",
    ])
    # Per corpus_source
    lines.append("CORPUS MERGED — per corpus_source")
    src_counts: dict[str, int] = defaultdict(int)
    for r in merged:
        src_counts[r["corpus_source"]] += 1
    for src, cnt in sorted(src_counts.items(), key=lambda x: -x[1]):
        lines.append(f"  {src:<25} {cnt:>6}")
    lines.append("")

    # Per mwe_type
    lines.append("CORPUS MERGED — per mwe_type")
    type_counts: dict[str, int] = defaultdict(int)
    for r in merged:
        type_counts[r["mwe_type"]] += 1
    for mtype, cnt in sorted(type_counts.items(), key=lambda x: -x[1]):
        lines.append(f"  {mtype:<25} {cnt:>6}")
    lines.append("")

    # Lessico
    lines.append("LESSICO — distribuzione attestazioni per voce")
    att_counts: dict[int, int] = defaultdict(int)
    for entry in lexicon:
        att_counts[entry["attestation_count"]] += 1
    for n, cnt in sorted(att_counts.items()):
        lines.append(f"  {n:>3} attestazioni:  {cnt:>5} voci")
    lines.append("")

    lines.append("")

    lines.append("FUSIONI LESSICALI — numero di fonti")

    source_distribution = defaultdict(int)

    for merge in merge_log:
        n_sources = len(merge["corpus_sources"])
        source_distribution[n_sources] += 1

    for n in sorted(source_distribution):
        lines.append(
            f"  {n} fonti : {source_distribution[n]}"
        )

    lines.append("")


    # Cross-source (voci attestate in più fonti)
    multi = [e for e in lexicon if len(e["corpus_sources"]) > 1]
    lines.append(f"Voci attestate in >1 fonte: {len(multi)}")
    if multi:
        lines.append("(prime 10)")
        for e in multi[:10]:
            lines.append(
                f"  {e['lex_id']}  {e['mwe_type']:<15}  "
                f"{e['canonical_lemma_sequence'][:35]:<35}  "
                f"fonti: {', '.join(e['corpus_sources'])}"
            )
    lines.append("")

    single = len(lexicon) - len(multi)

    lines.append(f"Voci monofonte : {single}")
    lines.append(f"Voci multifonte: {len(multi)}")

    lines.append(
        f"Percentuale multifonte: "
        f"{100 * len(multi) / len(lexicon):.2f}%"
    )

    lines.append("")

    for merge in merge_log[:20]:
        lines.append(
            f"{merge['canonical_lemma_sequence']}"
        )

        lines.append(
            f"    fonti : {', '.join(merge['corpus_sources'])}"
        )

        lines.append(
            f"    tipi  : {', '.join(merge['mwe_types'])}"
        )

        lines.append("")

    lines.append("DISTRIBUZIONE PER COMBINAZIONE ESATTA DI FONTI")
    lines.append("")

    intersection_rows = build_source_intersection_table(lexicon)

    for row in intersection_rows:
        lines.append(
            f"  {row['source_combination']:<65} "
            f"{row['lexical_entries']:>6}  "
            f"({row['percentage_of_lexicon']:>6.2f}%)"
        )

    lines.append("")

    report_text = "\n".join(lines)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(report_text)
    print(f"  → {'Report':<30} {path.name}")
    print()
    print(report_text)

def save_canonical_review_csv(
    lexicon: list[dict],
    path: Path,
) -> None:
    rows = []

    for entry in lexicon:
        if entry.get("canonical_form_status") != "review_required":
            continue

        attestations = entry.get("attestations", [])
        first_attestation = attestations[0] if attestations else {}

        rows.append({
            "lex_id": entry["lex_id"],
            "merge_key": entry.get("merge_key", ""),
            "canonical_form_candidate":
                entry.get("canonical_form", ""),
            "canonical_form_source":
                entry.get("canonical_form_source", ""),
            "canonical_form": "",
            "warning":
                entry.get("canonical_form_warning", ""),
            "corpus_sources":
                " | ".join(entry.get("corpus_sources", [])),
            "form_sequences":
                " | ".join(sorted({
                    str(a.get("form_sequence", ""))
                    for a in attestations
                    if a.get("form_sequence")
                })),
            "lemma_sequences":
                " | ".join(sorted({
                    str(a.get("source_lemma_sequence", ""))
                    for a in attestations
                    if a.get("source_lemma_sequence")
                })),
            "example_attestation":
                first_attestation.get("sent_text", ""),
        })

    fieldnames = [
        "lex_id",
        "merge_key",
        "canonical_form_candidate",
        "canonical_form_source",
        "canonical_form",
        "warning",
        "corpus_sources",
        "form_sequences",
        "lemma_sequences",
        "example_attestation",
    ]

    with open(path, "w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)

    print(
        f"  → {'Canonical form da rivedere':<30} "
        f"{path.name} ({len(rows)} righe)"
    )

# Flusso principale

def run_merge(
    parseme_json: Path = PARSEME_JSON,
    bio_json: Path = BIO_JSON,
    output_dir: Path = OUTPUT_DIR,
    overrides_csv: Path | None = None,
):
    output_dir.mkdir(parents=True, exist_ok=True)
    if overrides_csv is None:
        overrides_csv = output_dir / "canonical_form_overrides.csv"

    canonical_overrides = load_canonical_overrides(
        overrides_csv
    )

    print("\n" + "=" * 55)
    print("  MWE Merger — PARSEME-IT + BIO")
    print("=" * 55 + "\n")

    # ── Caricamento
    print("Caricamento fonti...")
    parseme_records = load_parseme(parseme_json)
    bio_records     = load_bio(bio_json)

    all_records = parseme_records + bio_records
    print(f"  Totale grezzo: {len(all_records)}\n")


    print("Deduplicazione livello 1 (UID)...")
    merged, discarded_uid = dedup_by_uid(all_records)
    print(f"  Record dopo dedup: {len(merged)}\n")


    print("Costruzione lessico (raggruppamento lessicale)...")
    lexicon, merge_log = build_lexicon(
        merged,
        canonical_overrides=canonical_overrides,
    )
    print(f"  Voci lessicali uniche: {len(lexicon)}\n")


    print("Salvataggio output...")
    save_json(merged,       output_dir / "attestazioni.json",   "Corpus merged (JSON)")
    save_csv(merged,        output_dir / "merged_corpus.csv")
    save_json(
        lexicon,
        output_dir / "lessico.json",
        "Lessico unificato (JSON)"

    )
    save_canonical_review_csv(
        lexicon,
        output_dir / "canonical_forms_review.csv",
    )

    save_json(
        merge_log,
        output_dir / "lexical_merges.json",
        "Fusioni lessicali"
    )

    save_source_intersection_table(
        lexicon,
        output_dir / "source_intersections_exact.csv",
    )

    save_pairwise_intersection_matrix(
        lexicon,
        output_dir / "source_intersections_matrix.csv",
    )
    save_json(discarded_uid,output_dir / "duplicates_log.json",  "Log duplicati UID")

    save_upset_plot(
        lexicon,
        output_dir / "source_intersections_upset.png",
    )

    save_report(
        parseme_records,
        bio_records,

        merged,

        discarded_uid,

        lexicon,

        merge_log,

        output_dir / "merge_report.txt",
    )

    print("\nMerge completato.")
    return merged, lexicon


# Argomenti

if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(
        description="Unifica risorse MWE da PARSEME-IT e corpus BIO"
    )
    parser.add_argument(
        "--parseme", "-p",
        default=str(PARSEME_JSON),
        help=f"JSON estratto da parseme_mwe_extractor.py (default: {PARSEME_JSON})"
    )
    parser.add_argument(
        "--bio", "-b",
        default=str(BIO_JSON),
        help=f"JSON estratto da estrazionemultiwordBIO.py (default: {BIO_JSON})"
    )
    parser.add_argument(
        "--output-dir", "-o",
        default=str(OUTPUT_DIR),
        help=f"Cartella di output (default: {OUTPUT_DIR})"
    )
    parser.add_argument(
        "--canonical-overrides",
        default=None,
        help=(
            "CSV persistente con le colonne "
            "merge_key e canonical_form"
        ),
    )
    args = parser.parse_args()

    run_merge(
        parseme_json=Path(args.parseme),
        bio_json=Path(args.bio),
        output_dir=Path(args.output_dir),
        overrides_csv=(
            Path(args.canonical_overrides)
            if args.canonical_overrides
            else None
        ),
    )