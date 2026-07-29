"""

Estrazione delle Verbal Multiword Expressions (VMWE)
dal corpus PARSEME 1.3 in formato .cupt (CoNLL-U+).

"""

import json
import csv
import re
import sys
from pathlib import Path
from collections import defaultdict
from dataclasses import dataclass, field, asdict
from typing import Optional


# strutture dati

@dataclass
class Token:
    """Rappresenta un singolo token CoNLL-U."""
    token_id: str           # ID originale (può essere 'N-M' per multiword token)
    form: str
    lemma: str
    upos: str
    xpos: str
    feats: str
    head: str
    deprel: str
    deps: str
    misc: str
    parseme_mwe: str        # colonna 11
    is_range: bool = False  # True se è un token range (es. "17-18")

    @property
    def int_id(self) -> Optional[int]:
        """ID intero (None per token range)."""
        try:
            return int(self.token_id)
        except ValueError:
            return None

    @property
    def space_after(self) -> bool:
        """True se c'è spazio dopo il token."""
        return "SpaceAfter=No" not in self.misc


@dataclass
class MWEInstance:

    mwe_uid: str                        # Identificatore univoco globale
    mwe_local_id: int                   # ID della MWE nella frase (1, 2, ...)
    mwe_type: str                       # IRV, VID, LVC.full, LVC.cause, ...
    sent_id: str                        # ID della frase sorgente
    sent_text: str                      # Testo completo della frase
    split: str                          # train / dev / test
    source_file: str                    # Nome del file .cupt
    components: list = field(default_factory=list)   # lista di dict per ogni token-componente
    is_continuous: bool = True          # False se la MWE è discontinua
    span_start: Optional[int] = None   # Posizione del primo componente
    span_end: Optional[int] = None     # Posizione dell'ultimo componente

    def add_component(self, token: Token, role: str = "component"):
        """Aggiunge un token come componente della MWE."""
        self.components.append({
            "position":   token.int_id,
            "form":       token.form,
            "lemma":      token.lemma,
            "upos":       token.upos,
            "xpos":       token.xpos,
            "feats":      token.feats,
            "head":       token.head,
            "deprel":     token.deprel,
            "misc":       token.misc,
            "role":       role,          # "head" / "component" (espandibile)
        })
        pos = token.int_id
        if pos is not None:
            if self.span_start is None or pos < self.span_start:
                self.span_start = pos
            if self.span_end is None or pos > self.span_end:
                self.span_end = pos

    def finalize(self):
        """Calcola proprietà derivate dopo aver aggiunto tutti i componenti."""
        positions = [c["position"] for c in self.components if c["position"] is not None]
        if len(positions) >= 2:
            positions_sorted = sorted(positions)
            expected = list(range(positions_sorted[0], positions_sorted[-1] + 1))
            self.is_continuous = (positions_sorted == expected)
        # Forma superficiale della MWE (rispettando SpaceAfter)
        # (calcolata a posteriori in reconstruct_surface_form)

    def reconstruct_surface_form(self, all_tokens: list[Token]) -> str:

        positions = sorted(
            component["position"]
            for component in self.components
            if component["position"] is not None
        )

        if not positions:
            return ""

        span_start = positions[0]
        span_end = positions[-1]


        token_map = {
            token.int_id: token
            for token in all_tokens
            if not token.is_range and token.int_id is not None
        }


        range_map = {}

        for token in all_tokens:
            if not token.is_range:
                continue

            try:
                start_string, end_string = token.token_id.split("-", 1)
                start = int(start_string)
                end = int(end_string)
            except (ValueError, AttributeError):
                continue

            range_map[start] = {
                "start": start,
                "end": end,
                "form": token.form,
                "space_after": token.space_after,
            }

        output_units = []
        position = span_start

        while position <= span_end:
            multiword_token = range_map.get(position)

            if (
                    multiword_token is not None
                    and multiword_token["end"] <= span_end
            ):
                output_units.append(
                    (
                        multiword_token["form"],
                        multiword_token["space_after"],
                    )
                )

                position = multiword_token["end"] + 1
                continue

            token = token_map.get(position)

            if token is not None:
                output_units.append(
                    (
                        token.form,
                        token.space_after,
                    )
                )

            position += 1

        surface_form = ""

        for index, (text, space_after) in enumerate(output_units):
            surface_form += text

            if index < len(output_units) - 1 and space_after:
                surface_form += " "

        return surface_form

# Parser

def parse_mwe_column(value: str) -> list[tuple[int, Optional[str]]]:

    if value == "*":
        return []
    entries = []
    for part in value.split(";"):
        part = part.strip()
        if ":" in part:
            idx_str, mtype = part.split(":", 1)
            entries.append((int(idx_str), mtype))
        else:
            entries.append((int(part), None))
    return entries


def parse_cupt_sentence(comment_lines: list[str], token_lines: list[str],
                         split: str, source_file: str) -> tuple[str, str, list[Token]]:

    sent_id = ""
    sent_text = ""
    for line in comment_lines:
        if line.startswith("# source_sent_id"):
            # formato: # source_sent_id = . . CODICE
            parts = line.split("=", 1)
            if len(parts) == 2:
                sent_id = parts[1].strip().split()[-1]
        elif line.startswith("# sent_id"):
            parts = line.split("=", 1)
            if len(parts) == 2:
                sent_id = parts[1].strip()
        elif line.startswith("# text"):
            parts = line.split("=", 1)
            if len(parts) == 2:
                sent_text = parts[1].strip()

    tokens = []
    for line in token_lines:
        fields = line.split("\t")
        if len(fields) < 11:
            continue   # riga malformata, salta
        is_range = "-" in fields[0] and not fields[0].startswith("-")
        tok = Token(
            token_id=fields[0],
            form=fields[1],
            lemma=fields[2],
            upos=fields[3],
            xpos=fields[4],
            feats=fields[5],
            head=fields[6],
            deprel=fields[7],
            deps=fields[8],
            misc=fields[9],
            parseme_mwe=fields[10].strip(),
            is_range=is_range,
        )
        tokens.append(tok)
    return sent_id, sent_text, tokens


def extract_mwes_from_sentence(
    sent_id: str,
    sent_text: str,
    tokens: list[Token],
    split: str,
    source_file: str,
    global_counter: dict,
) -> list[MWEInstance]:

    active: dict[int, MWEInstance] = {}

    for tok in tokens:
        if tok.is_range:
            continue
        entries = parse_mwe_column(tok.parseme_mwe)
        for (local_id, mtype) in entries:
            if mtype is not None:

                global_counter["total"] += 1
                uid = f"{sent_id}_MWE{local_id}"
                instance = MWEInstance(
                    mwe_uid=uid,
                    mwe_local_id=local_id,
                    mwe_type=mtype,
                    sent_id=sent_id,
                    sent_text=sent_text,
                    split=split,
                    source_file=source_file,
                )
                instance.add_component(tok)
                active[local_id] = instance
            else:
                # Token di continuazione
                if local_id in active:
                    active[local_id].add_component(tok)
                else:
                    # Caso anomalo: continuazione senza testa (segnala ma procedi)
                    print(f"  [WARN] Token di continuazione senza testa: "
                          f"sent={sent_id}, tok={tok.token_id}, mwe={local_id}",
                          file=sys.stderr)


    completed = []
    for instance in active.values():
        instance.finalize()
        # Aggiungi forma superficiale ricostruita
        surface = instance.reconstruct_surface_form(tokens)
        instance.components  # già popolato
        # Salva la forma superficiale come campo extra
        instance_dict_extra = {"surface_form": surface}
        # Patch: aggiungiamo surface_form come attributo dinamico
        object.__setattr__(instance, "_surface_form", surface) \
            if hasattr(instance, "__dataclass_fields__") else None
        completed.append((instance, surface))

    return completed


# Lettura file

def read_cupt_file(filepath: Path, split: str) -> list[tuple[MWEInstance, str]]:


    source_file = filepath.name
    all_mwes = []
    global_counter = {"total": 0}

    comment_lines = []
    token_lines = []
    sentences_parsed = 0

    with open(filepath, encoding="utf-8") as fh:
        for raw_line in fh:
            line = raw_line.rstrip("\n")

            if line.startswith("#"):
                comment_lines.append(line)
            elif line.strip() == "":
                # Fine frase
                if token_lines:
                    sent_id, sent_text, tokens = parse_cupt_sentence(
                        comment_lines, token_lines, split, source_file
                    )
                    mwes = extract_mwes_from_sentence(
                        sent_id, sent_text, tokens, split, source_file, global_counter
                    )
                    all_mwes.extend(mwes)
                    sentences_parsed += 1
                comment_lines = []
                token_lines = []
            else:
                token_lines.append(line)

        # Ultima frase (se il file non termina con riga vuota)
        if token_lines:
            sent_id, sent_text, tokens = parse_cupt_sentence(
                comment_lines, token_lines, split, source_file
            )
            mwes = extract_mwes_from_sentence(
                sent_id, sent_text, tokens, split, source_file, global_counter
            )
            all_mwes.extend(mwes)
            sentences_parsed += 1

    print(f"  ✓ {source_file}: {sentences_parsed} frasi, "
          f"{len(all_mwes)} MWE estratte")
    return all_mwes


# output

def build_canonical_lemma(
    mwe_type: str,
    components: list[dict],
) -> str:
    if not components:
        return ""

    result = []

    reflexive_index = next(
        (
            index
            for index, component in enumerate(components)
            if str(component.get("lemma", "")).casefold() == "si"
            and str(component.get("upos", "")).upper() == "PRON"
        ),
        None,
    )

    verb_index = next(
        (
            index
            for index, component in enumerate(components)
            if str(component.get("upos", "")).upper()
            in {"VERB", "AUX"}
        ),
        None,
    )

    use_reflexive_verb = (
        reflexive_index is not None
        and verb_index is not None
    )

    for index, component in enumerate(components):
        form = str(component.get("form", "")).strip()
        lemma = str(component.get("lemma", "")).strip()
        upos = str(component.get("upos", "")).upper()

        if not form and not lemma:
            continue

        if use_reflexive_verb and index == reflexive_index:
            continue

        if use_reflexive_verb and index == verb_index:
            if lemma.casefold().endswith("re"):
                result.append(lemma[:-1] + "si")
            else:
                result.append(lemma + "si")
            continue

        if upos in {"DET", "ADJ"}:
            result.append(form)
        else:
            result.append(lemma or form)

    return " ".join(result)cd

def mwe_to_record(
    instance: MWEInstance,
    surface_form: str,
) -> dict:


    num_components = len(instance.components)

    component_lemmas = [
        str(component.get("lemma", "")).strip()
        for component in instance.components
    ]

    component_forms = [
        str(component.get("form", "")).strip()
        for component in instance.components
    ]

    component_upos = [
        str(component.get("upos", "")).strip()
        for component in instance.components
    ]

    source_lemma_sequence = " ".join(component_lemmas)

    canonical_lemma = build_canonical_lemma(
        instance.mwe_type,
        instance.components,
    )

    return {

        "mwe_uid": instance.mwe_uid,
        "mwe_type": instance.mwe_type,
        "split": instance.split,
        "source_file": instance.source_file,


        "sent_id": instance.sent_id,
        "sent_text": instance.sent_text,


        "surface_form": surface_form,


        "lemma_sequence": canonical_lemma,


        "source_lemma_sequence": source_lemma_sequence,


        "form_sequence": " ".join(component_forms),

        "upos_sequence": " ".join(component_upos),


        "num_components": num_components,
        "is_continuous": instance.is_continuous,
        "span_start": instance.span_start,
        "span_end": instance.span_end,


        "components": instance.components,
    }

def save_json(records: list[dict], output_path: Path):

    with open(output_path, "w", encoding="utf-8") as fh:
        json.dump(records, fh, ensure_ascii=False, indent=2)
    print(f"  → JSON salvato: {output_path} ({len(records)} record)")


def save_csv(all_records: list[dict], output_path: Path):

    flat_fields = [
        "mwe_uid", "mwe_type", "split", "source_file",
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
    ]
    with open(output_path, "w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=flat_fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(all_records)
    print(f"  → CSV salvato:  {output_path} ({len(all_records)} righe)")


def save_report(all_records: list[dict], output_path: Path):

    lines = ["PARSEME-IT — Report di estrazione MWE", "=" * 50, ""]

    # Totali per split
    splits = defaultdict(list)
    for r in all_records:
        splits[r["split"]].append(r)

    for split_name, recs in sorted(splits.items()):
        lines.append(f"Split: {split_name}  ({len(recs)} MWE totali)")
        type_counts = defaultdict(int)
        for r in recs:
            type_counts[r["mwe_type"]] += 1
        for mtype, cnt in sorted(type_counts.items(), key=lambda x: -x[1]):
            lines.append(f"    {mtype:<15} {cnt:>5}")
        lines.append("")


    lines.append("TOTALE GLOBALE")
    lines.append("-" * 30)
    all_types = defaultdict(int)
    for r in all_records:
        all_types[r["mwe_type"]] += 1
    for mtype, cnt in sorted(all_types.items(), key=lambda x: -x[1]):
        lines.append(f"    {mtype:<15} {cnt:>6}")
    lines.append(f"    {'TOTALE':<15} {len(all_records):>6}")
    lines.append("")


    cont = sum(1 for r in all_records if r["is_continuous"])
    disc = len(all_records) - cont
    lines.append("CONTINUITÀ")
    lines.append(f"    Continue:    {cont:>6} ({100*cont/len(all_records):.1f}%)")
    lines.append(f"    Discontinue: {disc:>6} ({100*disc/len(all_records):.1f}%)")
    lines.append("")


    lines.append("DISTRIBUZIONE LUNGHEZZA (num. componenti)")
    len_counts = defaultdict(int)
    for r in all_records:
        len_counts[r["num_components"]] += 1
    for length, cnt in sorted(len_counts.items()):
        lines.append(f"    {length} componenti: {cnt:>5}")
    lines.append("")

    report_text = "\n".join(lines)
    with open(output_path, "w", encoding="utf-8") as fh:
        fh.write(report_text)
    print(f"  → Report salvato: {output_path}")
    print()
    print(report_text)


# Ciclo


SPLIT_MAP = {
    "train.cupt": "train",
    "dev.cupt":   "dev",
    "test.cupt":  "test",
}


def run_pipeline(corpus_dir: str, output_dir: str):
    """
    Esegue la pipeline completa.

    Args:
        corpus_dir:  cartella contenente i file .cupt
        output_dir:  cartella in cui salvare gli output
    """
    corpus_path = Path(corpus_dir)
    output_path = Path(output_dir)
    output_path.mkdir(parents=True, exist_ok=True)

    print("\n" + "=" * 55)
    print("  PARSEME-IT MWE Extractor")
    print("=" * 55)


    cupt_files = list(corpus_path.glob("*.cupt"))
    if not cupt_files:
        print(f"[ERRORE] Nessun file .cupt trovato in: {corpus_path}")
        sys.exit(1)

    print(f"\nFile trovati: {[f.name for f in cupt_files]}\n")

    all_records = []
    by_split: dict[str, list[dict]] = defaultdict(list)

    for cupt_file in sorted(cupt_files):
        split = SPLIT_MAP.get(cupt_file.name, "unknown")
        print(f"Elaborazione: {cupt_file.name}  [split={split}]")
        mwes = read_cupt_file(cupt_file, split)

        records = [mwe_to_record(inst, surf) for inst, surf in mwes]
        all_records.extend(records)
        by_split[split].extend(records)

    print(f"\nTotale MWE estratte: {len(all_records)}\n")
    print("Salvataggio output...")

    # JSON per split
    for split_name, records in by_split.items():
        json_path = output_path / f"{split_name}_mwes.json"
        save_json(records, json_path)


    save_json(all_records, output_path / "all_mwes.json")


    save_csv(all_records, output_path / "all_mwes.csv")


    save_report(all_records, output_path / "extraction_report.txt")

    print("\nPipeline completata.")


# Argomenti

if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(
        description="Estrae MWE dal corpus PARSEME-IT (.cupt) e salva in JSON/CSV"
    )
    parser.add_argument(
        "corpus_dir",
        help="Cartella contenente i file .cupt (train.cupt, dev.cupt, test.cupt)"
    )
    parser.add_argument(
        "--output-dir", "-o",
        default="./mwe_output",
        help="Cartella di output (default: ./mwe_output)"
    )
    args = parser.parse_args()

    run_pipeline(args.corpus_dir, args.output_dir)
