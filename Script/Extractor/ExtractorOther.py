#!/usr/bin/env python3
"""Estrae MWE da MWE_Annotation_ITA, ICW, MGLF e CombiNet.


"""

from __future__ import annotations

import argparse
import csv
import json
import re
from collections import Counter
from pathlib import Path
from typing import Any, Iterable

from openpyxl import load_workbook


CSV_FIELDS = [
    "mwe_uid",
    "corpus_source",
    "mwe_type",
    "surface_form",
    "lemma_sequence",
    "source_lemma_sequence",
    "form_sequence",
    "upos_sequence",
    "num_components",
    "is_continuous",
    "annotation_level",
    "sent_id",
    "sent_text",
    "source_file",
]


class Extractor:
    def __init__(self, verbose: bool = False) -> None:
        self.records: list[dict[str, Any]] = []
        self.csv_records: list[dict[str, Any]] = []
        self.counters: Counter[str] = Counter()
        self.verbose = verbose

    def _next_uid(self, source: str, prefix: str | None = None) -> str:
        self.counters[source] += 1
        label = prefix or source
        return f"{label}_MWE{self.counters[source]}"

    def _append(self, record: dict[str, Any]) -> None:
        self.records.append(record)
        self.csv_records.append({field: record.get(field, "") for field in CSV_FIELDS})

    def save_bio_mwe(
        self,
        current_mwe: list[dict[str, Any]],
        sentence_tokens: list[dict[str, Any]],
        filepath: Path,
        sentence_id: int,
        sentence_text: str,
        annotation_level: str,
        sentence_mwe_number: int,
    ) -> int:
        """contatore locale aggiornato."""
        if len(current_mwe) < 2:
            return sentence_mwe_number

        current_mwe = sorted(current_mwe, key=lambda component: component["position"])
        positions = [component["position"] for component in current_mwe]
        span_start, span_end = positions[0], positions[-1]

        span_tokens = [
            token
            for token in sentence_tokens
            if span_start <= token["position"] <= span_end
        ]

        surface_form = " ".join(token["form"] for token in span_tokens)
        form_sequence = " ".join(component["form"] for component in current_mwe)
        source_lemma_sequence = " ".join(component["lemma"] for component in current_mwe)
        upos_sequence = " ".join(component["pos"] for component in current_mwe)
        is_continuous = all(
            current == previous + 1
            for previous, current in zip(positions, positions[1:])
        )

        sentence_mwe_number += 1
        mwe_uid = f"{filepath.stem}_{sentence_id}_MWE{sentence_mwe_number}"

        components = [
            {
                "position": component["position"],
                "form": component["form"],
                "lemma": component["lemma"],
                "upos": component["pos"],
                "xpos": component["pos"],
                "feats": "_",
                "head": "_",
                "deprel": "_",
                "misc": "_",
                "role": "component",
                "bio_tag": component["bio"],
            }
            for component in current_mwe
        ]

        record = {
            "mwe_uid": mwe_uid,
            "corpus_source": "MWE_Annotation_ITA",
            "mwe_type": "UNKNOWN",
            "source_file": filepath.name,
            "corpus": "_",
            "sent_id": f"{filepath.stem}_{sentence_id}",
            "sent_text": sentence_text or " ".join(t["form"] for t in sentence_tokens),
            "surface_form": surface_form,
            # Per questa fonte il lemma prodotto dal corpus resta il lemma sorgente.
            "lemma_sequence": source_lemma_sequence,
            "source_lemma_sequence": source_lemma_sequence,
            "form_sequence": form_sequence,
            "upos_sequence": upos_sequence,
            "num_components": len(current_mwe),
            "is_continuous": is_continuous,
            "span_start": span_start,
            "span_end": span_end,
            "annotation_level": annotation_level,
            "components": components,
        }
        self._append(record)
        self.counters["MWE_Annotation_ITA"] += 1

        if self.verbose:
            print(f"  {mwe_uid} [{annotation_level}]: {form_sequence}")

        return sentence_mwe_number

    def process_bio_sentence(
        self,
        sentence_tokens: list[dict[str, Any]],
        filepath: Path,
        sentence_id: int,
        sentence_text: str,
    ) -> None:
        """frase TSV."""
        upper: list[dict[str, Any]] = []
        lower: list[dict[str, Any]] = []
        sentence_mwe_number = 0

        for token in sentence_tokens:
            tag = str(token.get("bio", "")).strip()

            if tag == "B":
                sentence_mwe_number = self.save_bio_mwe(
                    upper, sentence_tokens, filepath, sentence_id,
                    sentence_text, "upper", sentence_mwe_number,
                )
                upper = [token]

            elif tag == "I":
                sentence_mwe_number = self.save_bio_mwe(
                    lower, sentence_tokens, filepath, sentence_id,
                    sentence_text, "lower", sentence_mwe_number,
                )
                lower = []
                if upper:
                    upper.append(token)

            elif tag == "b":
                sentence_mwe_number = self.save_bio_mwe(
                    lower, sentence_tokens, filepath, sentence_id,
                    sentence_text, "lower", sentence_mwe_number,
                )
                lower = [token]

            elif tag == "i":
                if lower:
                    lower.append(token)

            elif tag == "o":
                # Gap della MWE principale; chiude soltanto l'eventuale MWE annidata.
                sentence_mwe_number = self.save_bio_mwe(
                    lower, sentence_tokens, filepath, sentence_id,
                    sentence_text, "lower", sentence_mwe_number,
                )
                lower = []

            elif tag == "O" or tag == "":
                sentence_mwe_number = self.save_bio_mwe(
                    lower, sentence_tokens, filepath, sentence_id,
                    sentence_text, "lower", sentence_mwe_number,
                )
                sentence_mwe_number = self.save_bio_mwe(
                    upper, sentence_tokens, filepath, sentence_id,
                    sentence_text, "upper", sentence_mwe_number,
                )
                lower = []
                upper = []

            else:
                print(
                    f"[WARN] Tag BIO-bio sconosciuto {tag!r}: "
                    f"{filepath.name}, frase {sentence_id}, token {token['position']}"
                )
                sentence_mwe_number = self.save_bio_mwe(
                    lower, sentence_tokens, filepath, sentence_id,
                    sentence_text, "lower", sentence_mwe_number,
                )
                sentence_mwe_number = self.save_bio_mwe(
                    upper, sentence_tokens, filepath, sentence_id,
                    sentence_text, "upper", sentence_mwe_number,
                )
                lower = []
                upper = []

        self.save_bio_mwe(
            lower, sentence_tokens, filepath, sentence_id,
            sentence_text, "lower", sentence_mwe_number,
        )

        self.save_bio_mwe(
            upper, sentence_tokens, filepath, sentence_id,
            sentence_text, "upper", sentence_mwe_number + (1 if len(lower) >= 2 else 0),
        )

    def extract_annotation_ita(self, corpus_dir: Path) -> None:
        tsv_files = sorted(corpus_dir.glob("*.tsv"))
        print(f"MWE_Annotation_ITA: {len(tsv_files)} file TSV")

        for filepath in tsv_files:
            before = self.counters["MWE_Annotation_ITA"]
            sentence_tokens: list[dict[str, Any]] = []
            sentence_text = ""
            sentence_id = 1

            def flush_sentence() -> None:
                nonlocal sentence_tokens, sentence_text, sentence_id
                if not sentence_tokens:
                    return
                self.process_bio_sentence(
                    sentence_tokens, filepath, sentence_id, sentence_text
                )
                sentence_tokens = []
                sentence_text = ""
                sentence_id += 1

            with filepath.open(encoding="utf-8") as source:
                for raw_line in source:
                    line = raw_line.rstrip("\r\n")


                    if not line.strip():
                        flush_sentence()
                        continue

                    stripped = line.strip()
                    text_match = re.match(r"^#\s*Text\s*=\s*(.*)$", stripped, flags=re.I)
                    if text_match:
                        sentence_text = text_match.group(1).strip()
                        continue

                    if stripped.startswith("#"):
                        continue

                    parts = [part.strip() for part in line.split("\t")]
                    if len(parts) < 4:
                        print(
                            f"[WARN] Riga TSV ignorata ({filepath.name}, "
                            f"frase {sentence_id}): {line!r}"
                        )
                        continue

                    form, pos, lemma, bio = parts[:4]
                    sentence_tokens.append(
                        {
                            "position": len(sentence_tokens) + 1,
                            "form": form,
                            "pos": pos or "unknown",
                            "lemma": lemma or form,
                            "bio": bio or "O",
                        }
                    )


            flush_sentence()
            extracted = self.counters["MWE_Annotation_ITA"] - before
            print(f"  {filepath.name}: {extracted} MWE")

    def extract_filtered(self, filtered_file: Path) -> None:
        print(f"ICW/MGLF: {filtered_file}")
        with filtered_file.open(encoding="utf-8") as source:
            lines = [line.strip() for line in source]

        index = 0
        while index < len(lines):
            line = lines[index]

            if not line or line.startswith("canc"):
                index += 1
                continue

            if line.startswith("{"):
                try:
                    data = json.loads(line)
                except json.JSONDecodeError:
                    index += 1
                    continue

                if "form" in data and data.get("morpho"):
                    try:
                        form = str(data["form"])
                        morpho = data["morpho"][0]
                        lemma = str(morpho.get("lemma", form))
                        pos = str(morpho.get("type", "unknown"))
                        surface = form.replace("_", " ")
                        source_lemma = lemma.replace("_", " ")
                        uid = self._next_uid("ICW", "ICW")
                        self._append(
                            {
                                "mwe_uid": uid,
                                "corpus_source": "ICW",
                                "mwe_type": "UNKNOWN",
                                "source_file": "ICW",
                                "corpus": "_",
                                "sent_id": "_",
                                "sent_text": "_",
                                "surface_form": surface,
                                "lemma_sequence": source_lemma,
                                "source_lemma_sequence": source_lemma,
                                "form_sequence": surface,
                                "upos_sequence": pos,
                                "num_components": len([p for p in form.split("_") if p]),
                                "is_continuous": True,
                                "span_start": "_",
                                "span_end": "_",
                                "annotation_level": "_",
                                "components": [],
                            }
                        )
                    except (IndexError, KeyError, TypeError) as exc:
                        print(f"[WARN] Record ICW ignorato: {exc}: {line[:120]}")

            elif line.startswith("->"):
                encoded_form = line[2:].strip()
                if "_" in encoded_form:
                    surface = encoded_form.replace("_", " ")
                    pos = "_"
                    if index + 1 < len(lines):
                        match = re.search(
                            r"MACRO:word\[[^,]+,[^,]+,([^,\]]+)",
                            lines[index + 1],
                        )
                        if match:
                            pos = match.group(1).strip()

                    uid = self._next_uid("MGLF", "MGLF")
                    self._append(
                        {
                            "mwe_uid": uid,
                            "corpus_source": "MGLF",
                            "mwe_type": pos,
                            "source_file": "MGLF",
                            "split": "corpus",
                            "corpus": "_",
                            "sent_id": "_",
                            "sent_text": "_",
                            "surface_form": surface,
                            "lemma_sequence": surface,
                            "source_lemma_sequence": surface,
                            "form_sequence": surface,
                            "upos_sequence": "unknown",
                            "num_components": len([p for p in encoded_form.split("_") if p]),
                            "is_continuous": True,
                            "span_start": "_",
                            "span_end": "_",
                            "annotation_level": "_",
                            "components": [],
                        }
                    )

            index += 1

    def extract_combinet(self, workbook_path: Path) -> None:
        print(f"CombiNet: {workbook_path}")
        workbook = load_workbook(workbook_path, read_only=True, data_only=True)
        worksheet = workbook.active

        try:
            for row_number, row in enumerate(
                worksheet.iter_rows(min_row=2, values_only=True), start=2
            ):
                if not row or all(value is None for value in row):
                    continue

                values = ["" if value is None else str(value).strip() for value in row]
                if len(values) < 8 or not values[0]:
                    print(f"[WARN] Riga CombiNet {row_number} ignorata")
                    continue

                complete_form = values[0]
                lemmas = [value for value in values[1:6] if value]
                pos_pattern = values[6] or "unknown"
                corpus_name = values[7] or "_"

                if not lemmas:
                    print(f"[WARN] Riga CombiNet {row_number}: nessun lemma")
                    continue

                def value_or_default(position: int) -> str:
                    return values[position] if len(values) > position and values[position] else "_"

                uid = self._next_uid("CombiNet", "combinet")
                source_lemma = " ".join(lemmas)
                self._append(
                    {
                        "mwe_uid": uid,
                        "corpus_source": "CombiNet",
                        "mwe_type": "MWE",
                        "split": "corpus_file",
                        "corpus": corpus_name,
                        "source_file": "combinet",
                        "sent_id": "_",
                        "sent_text": "_",
                        "surface_form": complete_form,
                        "lemma_sequence": source_lemma,
                        "source_lemma_sequence": source_lemma,
                        "form_sequence": complete_form,
                        "upos_sequence": pos_pattern,
                        "num_components": len(lemmas),
                        "is_continuous": True,
                        "span_start": "_",
                        "span_end": "_",
                        "annotation_level": "_",
                        "components": [],
                        "ll_rep": value_or_default(8),
                        "fq_rep": value_or_default(9),
                        "ll_pa": value_or_default(10),
                        "freq_pa": value_or_default(11),
                    }
                )
        finally:
            workbook.close()

    def save(self, output_json: Path, output_csv: Path) -> None:
        output_json.parent.mkdir(parents=True, exist_ok=True)
        output_csv.parent.mkdir(parents=True, exist_ok=True)

        with output_json.open("w", encoding="utf-8") as target:
            json.dump(self.records, target, ensure_ascii=False, indent=2)

        with output_csv.open("w", encoding="utf-8", newline="") as target:
            writer = csv.DictWriter(target, fieldnames=CSV_FIELDS, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(self.csv_records)

        print("\n============================")
        print("FINE")
        print("============================")
        print(f"MWE estratte: {len(self.records):,}")
        for source, count in sorted(self.counters.items()):
            print(f"  {source}: {count:,}")
        print(f"JSON: {output_json}")
        print(f"CSV:  {output_csv}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus-dir", type=Path, default=Path("FONTI"))
    parser.add_argument(
        "--filtered-file",
        type=Path,
        default=Path("FONTI/mwe_estrattefiltered.txt"),
    )
    parser.add_argument(
        "--combinet-file",
        type=Path,
        default=Path("FONTI/MWE_combinet_release_1.0_submission.xlsx"),
    )
    parser.add_argument("--output-json", type=Path, default=Path("mwe_only1.json"))
    parser.add_argument("--output-csv", type=Path, default=Path("mwe_only1.csv"))
    parser.add_argument("--verbose", action="store_true")
    return parser


def main() -> None:
    args = build_parser().parse_args()
    extractor = Extractor(verbose=args.verbose)

    extractor.extract_annotation_ita(args.corpus_dir)
    extractor.extract_filtered(args.filtered_file)
    extractor.extract_combinet(args.combinet_file)
    extractor.save(args.output_json, args.output_csv)


if __name__ == "__main__":
    main()
