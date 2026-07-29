#!/usr/bin/env python3
"""
Formula-it JSON -> OntoLex-Lemon Core + Decomp + FrAC.


Dipendenze:
    pip install rdflib



from __future__ import annotations
"""

import argparse
import csv
import hashlib
import json
import logging
import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping, Sequence
from urllib.parse import quote

from rdflib import BNode, Graph, Literal, Namespace, RDF, RDFS, URIRef
from rdflib.namespace import DCTERMS, DCMITYPE, OWL, SKOS, XSD

ONTOLEX = Namespace("http://www.w3.org/ns/lemon/ontolex#")
DECOMP = Namespace("http://www.w3.org/ns/lemon/decomp#")
FRAC = Namespace("http://www.w3.org/ns/lemon/frac#")
LIME = Namespace("http://www.w3.org/ns/lemon/lime#")
LEXINFO = Namespace("http://www.lexinfo.net/ontology/3.0/lexinfo#")
VS = Namespace("http://www.w3.org/2003/06/sw-vocab-status/ns#")
DCMITYPE = Namespace("http://purl.org/dc/dcmitype/")



# Mapping POS


UPOS_TO_LEXINFO: dict[str, URIRef | None] = {
    "ADJ": LEXINFO.adjective,
    "ADP": LEXINFO.adposition,
    "ADV": LEXINFO.adverb,
    "AUX": LEXINFO.auxiliary,
    "CCONJ": LEXINFO.coordinatingConjunction,
    "DET": LEXINFO.determiner,
    "INTJ": LEXINFO.interjection,
    "NOUN": LEXINFO.noun,
    "NUM": LEXINFO.numeral,
    "PART": LEXINFO.particle,
    "PRON": LEXINFO.pronoun,
    "PROPN": LEXINFO.properNoun,
    "PUNCT": LEXINFO.punctuation,
    "SCONJ": LEXINFO.subordinatingConjunction,
    "SYM": LEXINFO.symbol,
    "VERB": LEXINFO.verb,
    "X": None,
}

COMBINET_TO_LEXINFO: dict[str, URIRef | None] = {
    "A": LEXINFO.adjective,
    "AP": LEXINFO.possessiveAdjective,
    "B": LEXINFO.adverb,
    "BN": LEXINFO.negativeAdverb,
    "C": LEXINFO.conjunction,
    "CC": LEXINFO.coordinatingConjunction,
    "CS": LEXINFO.subordinatingConjunction,
    "D": LEXINFO.determiner,
    "DI": LEXINFO.indefiniteDeterminer,
    "E": LEXINFO.preposition,
    "EA": LEXINFO.fusedPreposition,
    "N": LEXINFO.cardinalNumeral,
    "NO": LEXINFO.ordinalAdjective,
    "R": LEXINFO.article,
    "RD": LEXINFO.definiteArticle,
    "RI": LEXINFO.indefiniteArticle,
    "S": LEXINFO.commonNoun,
    "V": LEXINFO.verb,
}

MGLF_TO_LEXINFO: dict[str, URIRef | None] = {
    "adj": LEXINFO.adjective,
    "adv": LEXINFO.adverb,
    "conj": LEXINFO.conjunction,
    "conj_c": LEXINFO.coordinatingConjunction,
    "det": LEXINFO.determiner,
    "int": LEXINFO.interjection,
    "nn": LEXINFO.noun,
    "nn_p": LEXINFO.properNoun,
    "pron": LEXINFO.pronoun,
    "prep": LEXINFO.preposition,
    "prep_a": LEXINFO.fusedPreposition,
}

ICW_TO_LEXINFO: dict[str, URIRef | None] = {
    "NOUN-COMMON": LEXINFO.commonNoun,
    "ADJ-QUALIF": LEXINFO.qualifierAdjective,
    "ADV": LEXINFO.adverb,
}

MWE_ANNOTATION_ITA_TO_LEXINFO: dict[str, URIRef | None] = {
    "ADJ": LEXINFO.adjective,
    "ADV": LEXINFO.adverb,
    "ART": LEXINFO.article,
    "ARTPRE": LEXINFO.fusedPreposition,
    "NOUN": LEXINFO.noun,
    "PRE": LEXINFO.preposition,
    "PUN": LEXINFO.punctuation,
    "VER": LEXINFO.verb,
    "VER:fin": LEXINFO.verb,
}

POS_MAPPINGS: dict[str, dict[str, URIRef | None]] = {
    "PARSEME": UPOS_TO_LEXINFO,
    "UPOS": UPOS_TO_LEXINFO,
    "COMBINET": COMBINET_TO_LEXINFO,
    "MGLF": MGLF_TO_LEXINFO,
    "M-GLF": MGLF_TO_LEXINFO,
    "ICW": ICW_TO_LEXINFO,
    "MWE_ANNOTATION_ITA": MWE_ANNOTATION_ITA_TO_LEXINFO,
}

# POS dell'intera MWE, non dei componenti.
ENTRY_TYPE_TO_LEXINFO: dict[tuple[str, str], URIRef] = {
    ("MGLF", "ADV"): LEXINFO.adverb,
    ("MGLF", "CONJ"): LEXINFO.conjunction,
    ("M-GLF", "ADV"): LEXINFO.adverb,
    ("M-GLF", "CONJ"): LEXINFO.conjunction,
    ("PARSEME", "VID"): LEXINFO.verb,
    ("PARSEME", "LVC.FULL"): LEXINFO.verb,
    ("PARSEME", "LVC.CAUSE"): LEXINFO.verb,
    ("PARSEME", "IRV"): LEXINFO.verb,
    ("PARSEME", "IAV"): LEXINFO.verb,
    ("PARSEME", "MVC"): LEXINFO.verb,
    ("PARSEME", "VPC.FULL"): LEXINFO.verb,
    ("PARSEME", "VPC.SEMI"): LEXINFO.verb,
}


POS_COMPATIBILITY: dict[URIRef, set[URIRef]] = {
    LEXINFO.commonNoun: {LEXINFO.commonNoun, LEXINFO.noun},
    LEXINFO.properNoun: {LEXINFO.properNoun, LEXINFO.noun},
    LEXINFO.qualifierAdjective: {
        LEXINFO.qualifierAdjective, LEXINFO.adjective
    },
    LEXINFO.possessiveAdjective: {
        LEXINFO.possessiveAdjective, LEXINFO.adjective
    },
    LEXINFO.negativeAdverb: {LEXINFO.negativeAdverb, LEXINFO.adverb},
    LEXINFO.indefiniteDeterminer: {
        LEXINFO.indefiniteDeterminer, LEXINFO.determiner
    },
    LEXINFO.definiteArticle: {
        LEXINFO.definiteArticle, LEXINFO.article, LEXINFO.determiner
    },
    LEXINFO.indefiniteArticle: {
        LEXINFO.indefiniteArticle, LEXINFO.article, LEXINFO.determiner
    },
    LEXINFO.fusedPreposition: {
        LEXINFO.fusedPreposition, LEXINFO.preposition, LEXINFO.adposition
    },
    LEXINFO.preposition: {LEXINFO.preposition, LEXINFO.adposition},
    LEXINFO.adposition: {LEXINFO.adposition, LEXINFO.preposition},
    LEXINFO.noun: {LEXINFO.noun, LEXINFO.commonNoun},
    LEXINFO.adjective: {
        LEXINFO.adjective,
        LEXINFO.qualifierAdjective,
        LEXINFO.possessiveAdjective,
    },
}

UD_FEATURE_TO_LEXINFO: dict[tuple[str, str], tuple[URIRef, URIRef]] = {
    ("Gender", "Masc"): (LEXINFO.gender, LEXINFO.masculine),
    ("Gender", "Fem"): (LEXINFO.gender, LEXINFO.feminine),
    ("Gender", "Neut"): (LEXINFO.gender, LEXINFO.neuter),
    ("Number", "Sing"): (LEXINFO.number, LEXINFO.singular),
    ("Number", "Plur"): (LEXINFO.number, LEXINFO.plural),
    ("Person", "1"): (LEXINFO.person, LEXINFO.firstPerson),
    ("Person", "2"): (LEXINFO.person, LEXINFO.secondPerson),
    ("Person", "3"): (LEXINFO.person, LEXINFO.thirdPerson),
    ("Mood", "Ind"): (LEXINFO.mood, LEXINFO.indicative),
    ("Mood", "Imp"): (LEXINFO.mood, LEXINFO.imperative),
    ("Mood", "Sub"): (LEXINFO.mood, LEXINFO.subjunctive),
    ("Mood", "Cnd"): (LEXINFO.mood, LEXINFO.conditional),
    ("Tense", "Pres"): (LEXINFO.tense, LEXINFO.present),
    ("Tense", "Past"): (LEXINFO.tense, LEXINFO.past),
    ("Tense", "Fut"): (LEXINFO.tense, LEXINFO.future),
    ("VerbForm", "Inf"): (LEXINFO.verbFormMood, LEXINFO.infinitive),
    ("VerbForm", "Part"): (LEXINFO.verbFormMood, LEXINFO.participle),
    # LexInfo installations may differ on the preferred gerund URI.
    # "gerund" is used here and can be changed through this table.
    ("VerbForm", "Ger"): (LEXINFO.verbFormMood, LEXINFO.gerund),
}


# Dati

@dataclass(frozen=True)
class ComponentData:
    position: int
    form: str
    lemma: str
    source_pos: str | None
    source_tagset: str | None
    source_token_position: int | None = None
    xpos: str | None = None
    feats: str | None = None
    head: int | None = None
    deprel: str | None = None
    misc: str | None = None


@dataclass(frozen=True)
class ComplitCandidate:
    entry: URIRef
    pos: URIRef | None
    form: URIRef | None
    written_rep: str
    form_type: str  # canonical | other | label


@dataclass
class LinkingResult:
    status: str
    selected: URIRef | None
    score: int
    candidates: list[tuple[ComplitCandidate, int]]
    matched_value: str | None = None


# Servizio

def load_json(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as stream:
        return json.load(stream)


def ensure_records(data: Any, candidate_keys: Sequence[str]) -> list[dict[str, Any]]:
    if isinstance(data, list):
        return [record for record in data if isinstance(record, dict)]
    if isinstance(data, dict):
        for key in candidate_keys:
            value = data.get(key)
            if isinstance(value, list):
                return [record for record in value if isinstance(record, dict)]
    raise ValueError(
        "JSON non riconosciuto: attesa una lista o una proprietà tra "
        + ", ".join(candidate_keys)
    )


def normalize_text(value: str | None) -> str:
    if value is None:
        return ""
    value = unicodedata.normalize("NFC", str(value))
    value = value.casefold().strip()
    value = re.sub(r"\s+", " ", value)
    return value

# preprocessing
APOSTROPHE_ACCENT_MAP: dict[str, str] = {
    "e'": "è",
    "E'": "È",
    "perche'": "perché",
    "Perche'": "Perché",
    "poiche'": "poiché",
    "Poiche'": "Poiché",
    "affinche'": "affinché",
    "Affinche'": "Affinché",
    "benche'": "benché",
    "Benche'": "Benché",
    "finche'": "finché",
    "Finche'": "Finché",
    "purche'": "purché",
    "Purche'": "Purché",
    "cosi'": "così",
    "Cosi'": "Così",
    "piu'": "più",
    "Piu'": "Più",
    "gia'": "già",
    "Gia'": "Già",
    "pero'": "però",
    "Pero'": "Però",
    "cioe'": "cioè",
    "Cioe'": "Cioè",
    "puo'": "può",
    "Puo'": "Può",
}


def normalize_italian_text(value: Any) -> str:

    if value is None:
        return ""

    text = unicodedata.normalize("NFC", str(value))
    for source, target in APOSTROPHE_ACCENT_MAP.items():
        text = re.sub(
            rf"(?<!\w){re.escape(source)}(?!\w)",
            target,
            text,
        )
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def is_missing(value: Any) -> bool:
    return value is None or str(value).strip() in {"", "_", "<unknown>", "unknown"}


def safe_local_name(value: str) -> str:
    value = unicodedata.normalize("NFKD", str(value))
    value = "".join(ch for ch in value if not unicodedata.combining(ch))
    value = re.sub(r"[^A-Za-z0-9._~-]+", "-", value)
    value = value.strip("-")
    if not value:
        return "resource-" + hashlib.sha1(str(value).encode()).hexdigest()[:10]
    if value[0].isdigit():
        value = "r-" + value
    return value


def bool_literal(value: Any) -> Literal:
    return Literal(bool(value), datatype=XSD.boolean)


def int_or_none(value: Any) -> int | None:
    if is_missing(value):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def decimal_or_none(value: Any) -> Decimal | None:
    if is_missing(value):
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def real_attestation_text(value: Any) -> bool:
    return value is not None and str(value).strip() not in {"", "_"}


def language_literal(value: str, lang: str | None = "it") -> Literal:
    return Literal(value, lang=lang) if lang else Literal(value)


def parse_feats(feats: str | None) -> list[tuple[str, str]]:
    if is_missing(feats):
        return []
    result: list[tuple[str, str]] = []
    for chunk in str(feats).split("|"):
        if "=" not in chunk:
            continue
        key, values = chunk.split("=", 1)
        for value in values.split(","):
            result.append((key.strip(), value.strip()))
    return result


def parse_pos_pattern(pattern: str, tagset: str) -> list[str]:
    pattern = str(pattern or "").strip()
    if pattern.casefold() in {"", "unknown", "_"}:
        return []
    if tagset == "COMBINET":
        return [part.upper() for part in pattern.split("-") if part]
    return pattern.split()


def detect_pattern_tagset(entry: Mapping[str, Any]) -> str | None:
    pattern = str(entry.get("upos_pattern", "")).strip()
    if pattern.casefold() in {"", "unknown", "_"}:
        return None

    sources = {str(x).upper() for x in entry.get("corpus_sources", [])}

    if "COMBINET" in sources and "-" in pattern:
        return "COMBINET"
    if "PARSEME" in sources:
        return "PARSEME"
    if "MWE_ANNOTATION_ITA" in sources:
        return "MWE_ANNOTATION_ITA"

    # Fallback sintattico prudente.
    if "-" in pattern and all(
        re.fullmatch(r"[A-Za-z]+", p or "") for p in pattern.split("-")
    ):
        return "COMBINET"
    return None


def source_scheme_key(source: str) -> str:
    source = source.upper()
    aliases = {
        "M-GLF": "MGLF",
        "MWE_ANNOTATION_ITA": "MWEITA",
    }
    return aliases.get(source, source)


def resolve_pos(tagset: str | None, tag: str | None) -> URIRef | None:
    if not tagset or not tag:
        return None
    mapping = POS_MAPPINGS.get(tagset.upper(), {})
    if tagset.upper() == "COMBINET":
        tag = tag.upper()
    return mapping.get(tag)


def first_primary_source(entry: Mapping[str, Any]) -> str | None:
    sources = [str(s) for s in entry.get("corpus_sources", [])]
    preferred = ["PARSEME", "CombiNet", "MWE_Annotation_ITA", "MGLF", "ICW"]
    for item in preferred:
        if item in sources:
            return item
    return sources[0] if sources else None


def reconstruct_attested_surface(components: Sequence[Mapping[str, Any]]) -> str:
    ordered = sorted(
        (c for c in components if int_or_none(c.get("position")) is not None),
        key=lambda c: int(c["position"]),
    )
    output: list[str] = []
    for index, component in enumerate(ordered):
        if index:
            previous_position = int(ordered[index - 1]["position"])
            current_position = int(component["position"])
            if current_position - previous_position > 1:
                output.append("…")
        output.append(str(component.get("form", "")))
    return " ".join(part for part in output if part)


# Components

def components_from_explicit(entry: Mapping[str, Any]) -> list[ComponentData]:
    source = first_primary_source(entry)
    tagset = source.upper() if source else None
    if tagset == "M-GLF":
        tagset = "MGLF"

    result: list[ComponentData] = []
    for idx, comp in enumerate(entry.get("canonical_components", []), start=1):
        result.append(
            ComponentData(
                position=idx,
                form=normalize_italian_text(comp.get("form") or comp.get("lemma") or ""),
                lemma=normalize_italian_text(comp.get("lemma") or comp.get("form") or ""),
                source_pos=(
                    None if is_missing(comp.get("upos")) else str(comp.get("upos"))
                ),
                source_tagset=tagset,
                source_token_position=int_or_none(comp.get("position")),
                xpos=None if is_missing(comp.get("xpos")) else str(comp.get("xpos")),
                feats=None if is_missing(comp.get("feats")) else str(comp.get("feats")),
                head=int_or_none(comp.get("head")),
                deprel=None if is_missing(comp.get("deprel")) else str(comp.get("deprel")),
                misc=None if is_missing(comp.get("misc")) else str(comp.get("misc")),
            )
        )
    return result


def reconstruct_components(entry: Mapping[str, Any]) -> tuple[list[ComponentData], str]:
    explicit = entry.get("canonical_components") or []
    if explicit:
        return components_from_explicit(entry), "explicit"

    # Per le IRV il lemma lessicografico (es. "dotarsi") non coincide
    # necessariamente con la sequenza dei componenti sorgente
    # (es. "si dotare"). Senza componenti espliciti non tentiamo quindi
    # una decomposizione automatica potenzialmente errata.
    mwe_type = str(
        entry.get("mwe_type_norm")
        or entry.get("mwe_type")
        or ""
    ).upper()
    if mwe_type == "IRV":
        return [], "failed_irv_without_explicit_components"

    lemma_seq = normalize_italian_text(entry.get("canonical_lemma_sequence") or "")
    surface_seq = normalize_italian_text(
        entry.get("canonical_surface_form")
        or entry.get("canonical_form_sequence")
        or lemma_seq
    )

    lemmas = lemma_seq.split()
    forms = surface_seq.split()
    expected = int_or_none(entry.get("num_components")) or max(len(lemmas), len(forms))

    tagset = detect_pattern_tagset(entry)
    if tagset:
        tags = parse_pos_pattern(str(entry.get("upos_pattern", "")), tagset)
        if len(lemmas) == len(forms) == len(tags) == expected:
            return [
                ComponentData(
                    position=i,
                    form=form,
                    lemma=lemma,
                    source_pos=tag,
                    source_tagset=tagset,
                )
                for i, (form, lemma, tag) in enumerate(
                    zip(forms, lemmas, tags), start=1
                )
            ], "reconstructed_pattern"

    if len(lemmas) == len(forms) == expected and expected > 0:
        source = first_primary_source(entry)
        return [
            ComponentData(
                position=i,
                form=form,
                lemma=lemma,
                source_pos=None,
                source_tagset=source.upper() if source else None,
            )
            for i, (form, lemma) in enumerate(zip(forms, lemmas), start=1)
        ], "reconstructed_strings_only"

    return [], "failed"


# Linking with Complit

class ComplitIndex:
    def __init__(self) -> None:
        self.by_form: dict[str, list[ComplitCandidate]] = defaultdict(list)

    def add(self, candidate: ComplitCandidate) -> None:
        key = normalize_text(candidate.written_rep)
        if key:
            self.by_form[key].append(candidate)

    def candidates(self, value: str) -> list[ComplitCandidate]:
        return list(self.by_form.get(normalize_text(value), []))


def build_complit_index(graph: Graph) -> ComplitIndex:
    index = ComplitIndex()


    for entry, form_type_pred, form_type in (
        (None, ONTOLEX.canonicalForm, "canonical"),
        (None, ONTOLEX.otherForm, "other"),
    ):
        for lexical_entry, _, form in graph.triples((None, form_type_pred, None)):
            pos_values = list(graph.objects(lexical_entry, LEXINFO.partOfSpeech))
            pos = pos_values[0] if pos_values else None
            for written in graph.objects(form, ONTOLEX.writtenRep):
                if isinstance(written, Literal):
                    index.add(
                        ComplitCandidate(
                            entry=URIRef(lexical_entry),
                            pos=URIRef(pos) if isinstance(pos, URIRef) else None,
                            form=URIRef(form) if isinstance(form, URIRef) else None,
                            written_rep=str(written),
                            form_type=form_type,
                        )
                    )


    for lexical_entry, _, label in graph.triples((None, RDFS.label, None)):
        if not isinstance(label, Literal):
            continue
        if not (
            (lexical_entry, RDF.type, ONTOLEX.Word) in graph
            or (lexical_entry, RDF.type, ONTOLEX.LexicalEntry) in graph
            or (lexical_entry, RDF.type, ONTOLEX.MultiwordExpression) in graph
            or any(graph.objects(lexical_entry, ONTOLEX.canonicalForm))
        ):
            continue
        pos_values = list(graph.objects(lexical_entry, LEXINFO.partOfSpeech))
        pos = pos_values[0] if pos_values else None
        index.add(
            ComplitCandidate(
                entry=URIRef(lexical_entry),
                pos=URIRef(pos) if isinstance(pos, URIRef) else None,
                form=None,
                written_rep=str(label),
                form_type="label",
            )
        )

    return index


def pos_compatible(source_pos: URIRef | None, candidate_pos: URIRef | None) -> bool:
    if source_pos is None or candidate_pos is None:
        return False
    if source_pos == candidate_pos:
        return True
    return candidate_pos in POS_COMPATIBILITY.get(source_pos, {source_pos})


def score_candidate(
    candidate: ComplitCandidate,
    source_pos: URIRef | None,
    lookup_kind: str,
) -> int:
    if candidate.pos == source_pos and source_pos is not None:
        pos_score = 30
    elif pos_compatible(source_pos, candidate.pos):
        pos_score = 20
    elif source_pos is None:
        pos_score = 5
    else:
        return 0

    form_base = {
        "lemma": {"canonical": 70, "label": 60, "other": 50},
        "surface": {"canonical": 50, "label": 40, "other": 30},
    }[lookup_kind][candidate.form_type]
    return form_base + pos_score


def link_to_complit(
    component: ComponentData,
    index: ComplitIndex,
    min_score: int = 70,
) -> LinkingResult:
    if is_missing(component.lemma):
        return LinkingResult(
            status="unmatched_unknown_lemma",
            selected=None,
            score=0,
            candidates=[],
        )

    source_pos = resolve_pos(component.source_tagset, component.source_pos)
    scored: dict[URIRef, tuple[ComplitCandidate, int, str]] = {}

    for lookup_value, lookup_kind in (
        (component.lemma, "lemma"),
        (component.form, "surface"),
    ):
        if is_missing(lookup_value):
            continue
        for candidate in index.candidates(lookup_value):
            score = score_candidate(candidate, source_pos, lookup_kind)
            current = scored.get(candidate.entry)
            if score > 0 and (current is None or score > current[1]):
                scored[candidate.entry] = (candidate, score, lookup_value)

    ordered = sorted(scored.values(), key=lambda item: (-item[1], str(item[0].entry)))
    if not ordered:
        return LinkingResult("unmatched", None, 0, [])

    best_score = ordered[0][1]
    best = [item for item in ordered if item[1] == best_score]
    candidates = [(item[0], item[1]) for item in ordered]

    if best_score < min_score:
        return LinkingResult("below_threshold", None, best_score, candidates)

    if len(best) > 1:
        return LinkingResult("ambiguous", None, best_score, candidates)

    return LinkingResult(
        status="exact" if best_score >= 100 else "compatible",
        selected=best[0][0].entry,
        score=best_score,
        candidates=candidates,
        matched_value=best[0][2],
    )


# Conversione

class FormulaItConverter:
    def __init__(
        self,
        resource_base: str,
        ontology_base: str,
        complit_index: ComplitIndex | None,
        min_link_score: int = 70,
    ) -> None:
        self.RES = Namespace(resource_base)
        self.FO = Namespace(ontology_base)
        scheme_root = ontology_base.rstrip("/") + "/scheme/"
        self.SCHEMES = {
            "PARSEME": Namespace(scheme_root + "parseme/"),
            "UPOS": Namespace(scheme_root + "ud-pos/"),
            "UD": Namespace(scheme_root + "ud/"),
            "COMBINET": Namespace(scheme_root + "combinet/"),
            "MGLF": Namespace(scheme_root + "mglf/"),
            "ICW": Namespace(scheme_root + "icw/"),
            "MWEITA": Namespace(scheme_root + "mwe-annotation-ita/"),
        }
        self.graph = Graph()
        self.vocab = Graph()
        self.complit_index = complit_index
        self.min_link_score = min_link_score
        self.linking_rows: list[dict[str, Any]] = []
        self.warning_rows: list[dict[str, Any]] = []
        self._bind(self.graph)
        self._bind(self.vocab)
        self._declare_custom_vocabulary()

    def _bind(self, graph: Graph) -> None:
        for prefix, namespace in (
            ("formulait", self.RES),
            ("formulait-ont", self.FO),
            ("ontolex", ONTOLEX),
            ("decomp", DECOMP),
            ("frac", FRAC),
            ("lime", LIME),
            ("lexinfo", LEXINFO),
            ("dcterms", DCTERMS),
            ("dcmitype", DCMITYPE),
            ("rdf", RDF),
            ("rdfs", RDFS),
            ("skos", SKOS),
            ("xsd", XSD),
            ("owl", OWL),
            ("parseme", self.SCHEMES["PARSEME"]),
            ("udpos", self.SCHEMES["UPOS"]),
            ("ud", self.SCHEMES["UD"]),
            ("combinet", self.SCHEMES["COMBINET"]),
            ("mglf", self.SCHEMES["MGLF"]),
            ("icw", self.SCHEMES["ICW"]),
            ("mweita", self.SCHEMES["MWEITA"]),
        ):
            graph.bind(prefix, namespace)

    def _declare_property(
        self, uri: URIRef, label: str, range_uri: URIRef | None = None
    ) -> None:
        self.vocab.add((uri, RDF.type, RDF.Property))
        self.vocab.add((uri, RDFS.label, Literal(label, lang="en")))
        if range_uri:
            self.vocab.add((uri, RDFS.range, range_uri))

    def _declare_custom_vocabulary(self) -> None:
        self.vocab.add((self.FO.ComponentOccurrence, RDF.type, OWL.Class))
        self.vocab.add((
            self.FO.ComponentOccurrence,
            RDFS.label,
            Literal("component occurrence", lang="en"),
        ))
        self.vocab.add((self.FO.AssociationMeasure, RDF.type, OWL.Class))

        for local, label, range_uri in (
            ("componentPosition", "component position", XSD.positiveInteger),
            ("sourceTokenPosition", "source token position", XSD.positiveInteger),
            ("tokenPosition", "token position", XSD.positiveInteger),
            ("tokenSpanStart", "token span start", XSD.positiveInteger),
            ("tokenSpanEnd", "token span end", XSD.positiveInteger),
            ("dependencyHeadToken", "dependency head token", XSD.integer),
            ("sourcePos", "source part-of-speech tag", SKOS.Concept),
            ("mweType", "multiword-expression type", SKOS.Concept),
            ("componentOccurrence", "component occurrence", self.FO.ComponentOccurrence),
            ("realizesComponent", "realizes component", DECOMP.Component),
            ("surfaceForm", "surface form", RDFS.Literal),
            ("sourceSurfaceForm", "source surface form", RDFS.Literal),
            ("reconstructedSurfaceForm", "reconstructed surface form", RDFS.Literal),
            ("lemma", "lemma", RDFS.Literal),
            ("lemmaSequence", "lemma sequence", RDFS.Literal),
            ("sourceLemmaSequence", "source lemma sequence", RDFS.Literal),
            ("formSequence", "form sequence", RDFS.Literal),
            ("sourcePosPattern", "source POS pattern", RDFS.Literal),
            ("mweUid", "MWE identifier", RDFS.Literal),
            ("sentenceId", "sentence identifier", RDFS.Literal),
            ("sourceFile", "source file", RDFS.Literal),
            ("isContinuous", "is continuous", XSD.boolean),
            ("dependencyRelation", "dependency relation", SKOS.Concept),
            ("originalFeatures", "original morphological features", RDFS.Literal),
            ("sourceFeature", "source morphological feature", SKOS.Concept),
            ("originalMisc", "original miscellaneous annotation", RDFS.Literal),
            ("xposTag", "source XPOS tag", RDFS.Literal),
            ("spaceAfter", "space after token", XSD.boolean),
            ("associationMeasure", "association measure", self.FO.AssociationMeasure),
            ("measure", "measure type", SKOS.Concept),
        ):
            self._declare_property(self.FO[local], label, range_uri)

        self.vocab.add((self.FO.logLikelihood, RDF.type, SKOS.Concept))
        self.vocab.add((
            self.FO.logLikelihood,
            SKOS.prefLabel,
            Literal("log-likelihood", lang="en"),
        ))

    def source_pos_uri(self, tagset: str, tag: str) -> URIRef:
        key = source_scheme_key(tagset)
        namespace = self.SCHEMES.get(key, self.SCHEMES["UD"])
        return namespace[safe_local_name(tag)]

    def add_source_pos_concept(
        self, tagset: str, tag: str, lexinfo_pos: URIRef | None
    ) -> URIRef:
        uri = self.source_pos_uri(tagset, tag)
        scheme = URIRef(str(uri).rsplit("/", 1)[0] + "/scheme")
        self.vocab.add((scheme, RDF.type, SKOS.ConceptScheme))
        self.vocab.add((uri, RDF.type, SKOS.Concept))
        self.vocab.add((uri, SKOS.inScheme, scheme))
        self.vocab.add((uri, SKOS.notation, Literal(tag)))
        if lexinfo_pos:
            self.vocab.add((uri, SKOS.exactMatch, lexinfo_pos))
        return uri

    def add_mwe_type_concept(self, source: str, mwe_type: str) -> URIRef:
        key = "PARSEME" if source.upper() == "PARSEME" else source_scheme_key(source)
        namespace = self.SCHEMES.get(key, self.SCHEMES["UD"])
        uri = namespace["mwe-" + safe_local_name(mwe_type)]
        scheme = namespace["mwe-type-scheme"]
        self.vocab.add((scheme, RDF.type, SKOS.ConceptScheme))
        self.vocab.add((uri, RDF.type, SKOS.Concept))
        self.vocab.add((uri, SKOS.inScheme, scheme))
        self.vocab.add((uri, SKOS.notation, Literal(mwe_type)))
        return uri

    def add_dependency_concept(self, relation: str) -> URIRef:
        uri = self.SCHEMES["UD"]["deprel-" + safe_local_name(relation)]
        scheme = self.SCHEMES["UD"]["dependency-relation-scheme"]
        self.vocab.add((scheme, RDF.type, SKOS.ConceptScheme))
        self.vocab.add((uri, RDF.type, SKOS.Concept))
        self.vocab.add((uri, SKOS.inScheme, scheme))
        self.vocab.add((uri, SKOS.notation, Literal(relation)))
        return uri

    def add_feature_concept(self, key: str, value: str) -> URIRef:
        uri = self.SCHEMES["UD"][
            "feature-" + safe_local_name(key) + "-" + safe_local_name(value)
        ]
        scheme = self.SCHEMES["UD"]["feature-value-scheme"]
        self.vocab.add((scheme, RDF.type, SKOS.ConceptScheme))
        self.vocab.add((uri, RDF.type, SKOS.Concept))
        self.vocab.add((uri, SKOS.inScheme, scheme))
        self.vocab.add((uri, SKOS.notation, Literal(f"{key}={value}")))
        return uri

    def add_lexicon_header(self) -> URIRef:
        lexicon = self.RES.lexicon
        self.graph.add((lexicon, RDF.type, LIME.Lexicon))
        self.graph.add((lexicon, LIME.language, Literal("it")))
        self.graph.add((
            lexicon,
            DCTERMS.title,
            Literal("Formula-it multiword expression lexicon", lang="en"),
        ))
        return lexicon

    def entry_label(self, entry_uri: URIRef) -> str:
        label = self.graph.value(entry_uri, RDFS.label)
        return str(label) if isinstance(label, Literal) else str(entry_uri)

    def add_entry_sources(
            self,
            entry_uri: URIRef,
            entry: Mapping[str, Any],
    ) -> None:


        sources = sorted({
            str(source).strip()
            for source in entry.get("corpus_sources", [])
            if str(source).strip()
        })

        for source in sources:
            source_uri = self.RES[
                f"source_{safe_local_name(source).lower()}"
            ]

            self.graph.add((
                entry_uri,
                DCTERMS.source,
                source_uri,
            ))

            self.graph.add((
                source_uri,
                RDF.type,
                DCMITYPE.Collection,
            ))

            self.graph.add((
                source_uri,
                RDFS.label,
                Literal(source),
            ))

    def add_entry_pos(self, entry_uri: URIRef, entry: Mapping[str, Any]) -> None:
        mwe_type = str(
            entry.get("mwe_type_norm") or entry.get("mwe_type") or ""
        ).upper()
        sources = [str(s) for s in entry.get("corpus_sources", [])]
        for source in sources:
            mapped = ENTRY_TYPE_TO_LEXINFO.get((source.upper(), mwe_type))
            if mapped:
                self.graph.add((entry_uri, LEXINFO.partOfSpeech, mapped))
                return

    def add_component(
        self,
        entry_uri: URIRef,
        lex_id: str,
        mwe_form: str,
        component: ComponentData,
    ) -> URIRef:
        component_uri = self.RES[f"{lex_id}_C{component.position}"]
        self.graph.add((entry_uri, DECOMP.constituent, component_uri))
        self.graph.add((
            entry_uri,
            URIRef(str(RDF) + f"_{component.position}"),
            component_uri,
        ))
        self.graph.add((component_uri, RDF.type, DECOMP.Component))
        self.graph.add((
            component_uri,
            RDFS.label,
            language_literal(component.form),
        ))
        self.graph.add((
            component_uri,
            self.FO.lemma,
            language_literal(component.lemma),
        ))
        self.graph.add((
            component_uri,
            self.FO.componentPosition,
            Literal(component.position, datatype=XSD.positiveInteger),
        ))

        if component.source_token_position is not None:
            self.graph.add((
                component_uri,
                self.FO.sourceTokenPosition,
                Literal(component.source_token_position, datatype=XSD.positiveInteger),
            ))

        lexinfo_pos = resolve_pos(component.source_tagset, component.source_pos)
        if component.source_tagset and component.source_pos:
            tag_uri = self.add_source_pos_concept(
                component.source_tagset, component.source_pos, lexinfo_pos
            )
            self.graph.add((component_uri, self.FO.sourcePos, tag_uri))
        if lexinfo_pos:
            self.graph.add((component_uri, LEXINFO.partOfSpeech, lexinfo_pos))

        if component.xpos:
            self.graph.add((component_uri, self.FO.xposTag, Literal(component.xpos)))

        self.add_complit_link(component_uri, lex_id, mwe_form, component)
        return component_uri

    def add_complit_link(
        self,
        component_uri: URIRef,
        lex_id: str,
        mwe_form: str,
        component: ComponentData,
    ) -> None:
        if self.complit_index is None:
            result = LinkingResult("not_attempted", None, 0, [])
        else:
            result = link_to_complit(
                component, self.complit_index, self.min_link_score
            )


        if result.selected:
            self.graph.add((component_uri, DECOMP.correspondsTo, result.selected))

        self.linking_rows.append({
            "lex_id": lex_id,
            "mwe_form": mwe_form,
            "component_position": component.position,
            "form": component.form,
            "lemma": component.lemma,
            "source_tagset": component.source_tagset or "",
            "source_pos": component.source_pos or "",
            "lexinfo_pos": str(resolve_pos(component.source_tagset, component.source_pos) or ""),
            "status": result.status,
            "selected_uri": str(result.selected or ""),
            "score": result.score,
            "candidate_count": len(result.candidates),
            "candidates": " | ".join(
                f"{candidate.entry} [{score}]" for candidate, score in result.candidates[:10]
            ),
        })

    def add_entry(
        self,
        lexicon_uri: URIRef,
        entry: Mapping[str, Any],
    ) -> tuple[URIRef, list[ComponentData]]:
        lex_id = safe_local_name(str(entry["lex_id"]))
        entry_uri = self.RES[lex_id]
        form_uri = self.RES[f"{lex_id}_canonicalForm"]
        sense_uri = self.RES[f"{lex_id}_sense"]

        canonical_lemma = normalize_italian_text(
            entry.get("canonical_lemma_sequence") or ""
        )
        if not canonical_lemma:
            raise ValueError(
                f"{entry.get('lex_id')}: missing canonical_lemma_sequence"
            )

        canonical_surface = normalize_italian_text(
            entry.get("canonical_form")
            or entry.get("canonical_surface_form")
            or entry.get("canonical_form_sequence")
            or canonical_lemma
        )

        self.graph.add((lexicon_uri, ONTOLEX.entry, entry_uri))
        self.graph.add((entry_uri, RDF.type, ONTOLEX.LexicalEntry))
        self.graph.add((entry_uri, RDF.type, ONTOLEX.MultiwordExpression))
        self.graph.add((
            entry_uri,
            RDFS.label,
            language_literal(canonical_surface),
        ))
        self.graph.add((entry_uri, ONTOLEX.canonicalForm, form_uri))
        self.graph.add((form_uri, RDF.type, ONTOLEX.Form))
        self.graph.add((
            form_uri,
            ONTOLEX.writtenRep,
            language_literal(canonical_surface),
        ))

        self.graph.add((entry_uri, ONTOLEX.sense, sense_uri))
        self.graph.add((sense_uri, RDF.type, ONTOLEX.LexicalSense))
        self.graph.add((sense_uri, SKOS.definition, Literal("", lang="it")))

        self.add_entry_pos(entry_uri, entry)
        self.add_entry_sources(entry_uri, entry)

        source = first_primary_source(entry)
        mwe_type = str(entry.get("mwe_type_norm") or entry.get("mwe_type") or "")
        if source and not is_missing(mwe_type):
            type_uri = self.add_mwe_type_concept(source, mwe_type)
            self.graph.add((entry_uri, self.FO.mweType, type_uri))

        pattern = entry.get("upos_pattern")
        if not is_missing(pattern):
            self.graph.add((
                entry_uri,
                self.FO.sourcePosPattern,
                Literal(str(pattern)),
            ))

        if entry.get("is_continuous") is not None:
            self.graph.add((
                entry_uri,
                self.FO.isContinuous,
                bool_literal(entry.get("is_continuous")),
            ))

        components, method = reconstruct_components(entry)
        if not components:
            self.warning_rows.append({
                "lex_id": lex_id,
                "mwe_form": canonical_lemma,
                "record_type": "lexical_entry",
                "code": "component_reconstruction_failed",
                "message": (
                    f"Impossibile ricostruire {entry.get('num_components')} componenti "
                    f"da lemma='{canonical_lemma}', superficie='{canonical_surface}', "
                    f"pattern='{entry.get('upos_pattern')}'."
                ),
            })
        elif method == "reconstructed_strings_only":
            self.warning_rows.append({
                "lex_id": lex_id,
                "mwe_form": canonical_lemma,
                "record_type": "lexical_entry",
                "code": "components_without_pos",
                "message": "Componenti segmentati, ma POS non disponibile nel record.",
            })

        for component in components:
            self.add_component(entry_uri, lex_id, canonical_lemma, component)

        self.add_combinet_statistics(entry_uri, lex_id, entry)
        return entry_uri, components

    def add_combinet_statistics(
        self, entry_uri: URIRef, lex_id: str, entry: Mapping[str, Any]
    ) -> None:
        # Frequenze vere.
        for field, corpus_name in (
            ("fq_rep", "REP"),
            ("freq_pa", "PAISA"),
        ):
            value = int_or_none(entry.get(field))
            if value is None:
                continue
            freq_uri = self.RES[f"{lex_id}_frequency_{corpus_name}"]
            corpus_uri = self.RES[f"corpus_{corpus_name}"]
            self.graph.add((entry_uri, FRAC.frequency, freq_uri))
            self.graph.add((freq_uri, RDF.type, FRAC.Frequency))
            self.graph.add((freq_uri, RDF.value, Literal(value, datatype=XSD.integer)))
            self.graph.add((freq_uri, FRAC.observedIn, corpus_uri))
            # "tokens" è mantenuto come unità locale esplicita.
            self.graph.add((freq_uri, FRAC.unit, self.FO.tokens))
            self.graph.add((corpus_uri, RDF.type, DCMITYPE.Collection))
            self.graph.add((corpus_uri, RDFS.label, Literal(corpus_name)))


        for field, corpus_name in (
            ("ll_rep", "REP"),
            ("ll_pa", "PAISA"),
        ):
            value = decimal_or_none(entry.get(field))
            if value is None:
                continue
            measure_uri = self.RES[f"{lex_id}_logLikelihood_{corpus_name}"]
            corpus_uri = self.RES[f"corpus_{corpus_name}"]
            self.graph.add((entry_uri, self.FO.associationMeasure, measure_uri))
            self.graph.add((measure_uri, RDF.type, self.FO.AssociationMeasure))
            self.graph.add((measure_uri, self.FO.measure, self.FO.logLikelihood))
            self.graph.add((
                measure_uri,
                RDF.value,
                Literal(str(value), datatype=XSD.decimal),
            ))
            self.graph.add((measure_uri, FRAC.observedIn, corpus_uri))
            self.graph.add((corpus_uri, RDF.type, DCMITYPE.Collection))

    def add_attestation_component(
        self,
        att_uri: URIRef,
        component_uri: URIRef | None,
        mwe_uid: str,
        index: int,
        component: Mapping[str, Any],
        source: str,
    ) -> URIRef:
        occ_uri = self.RES[
            f"attestation_{safe_local_name(mwe_uid)}_C{index}"
        ]
        self.graph.add((att_uri, self.FO.componentOccurrence, occ_uri))
        self.graph.add((occ_uri, RDF.type, self.FO.ComponentOccurrence))
        self.graph.add((
            occ_uri,
            self.FO.componentPosition,
            Literal(index, datatype=XSD.positiveInteger),
        ))
        if component_uri:
            self.graph.add((occ_uri, self.FO.realizesComponent, component_uri))

        token_position = int_or_none(component.get("position"))
        if token_position is not None:
            self.graph.add((
                occ_uri,
                self.FO.tokenPosition,
                Literal(token_position, datatype=XSD.positiveInteger),
            ))

        form = normalize_italian_text(component.get("form") or "")
        lemma = normalize_italian_text(component.get("lemma") or "")
        if form:
            self.graph.add((occ_uri, self.FO.surfaceForm, language_literal(form)))
        if lemma:
            self.graph.add((occ_uri, self.FO.lemma, language_literal(lemma)))

        upos = None if is_missing(component.get("upos")) else str(component.get("upos"))
        tagset = source.upper()
        lexinfo_pos = resolve_pos(tagset, upos)
        if upos:
            tag_uri = self.add_source_pos_concept(tagset, upos, lexinfo_pos)
            self.graph.add((occ_uri, self.FO.sourcePos, tag_uri))
        if lexinfo_pos:
            self.graph.add((occ_uri, LEXINFO.partOfSpeech, lexinfo_pos))

        xpos = component.get("xpos")
        if not is_missing(xpos):
            self.graph.add((occ_uri, self.FO.xposTag, Literal(str(xpos))))

        feats = component.get("feats")
        if not is_missing(feats):
            self.graph.add((occ_uri, self.FO.originalFeatures, Literal(str(feats))))
            for key, value in parse_feats(str(feats)):
                mapped = UD_FEATURE_TO_LEXINFO.get((key, value))
                if mapped:
                    predicate, obj = mapped
                    self.graph.add((occ_uri, predicate, obj))
                else:
                    feature_uri = self.add_feature_concept(key, value)
                    self.graph.add((occ_uri, self.FO.sourceFeature, feature_uri))

        head = int_or_none(component.get("head"))
        if head is not None:
            self.graph.add((
                occ_uri,
                self.FO.dependencyHeadToken,
                Literal(head, datatype=XSD.integer),
            ))

        deprel = component.get("deprel")
        if not is_missing(deprel):
            dep_uri = self.add_dependency_concept(str(deprel))
            self.graph.add((occ_uri, self.FO.dependencyRelation, dep_uri))

        misc = component.get("misc")
        if not is_missing(misc):
            self.graph.add((occ_uri, self.FO.originalMisc, Literal(str(misc))))
            if "SpaceAfter=No" in str(misc).split("|"):
                self.graph.add((occ_uri, self.FO.spaceAfter, bool_literal(False)))

        return occ_uri

    def add_attestation(
        self,
        entry_uri: URIRef,
        lexical_components: Sequence[ComponentData],
        att: Mapping[str, Any],
    ) -> None:
        sent_text = att.get("sent_text")
        if not real_attestation_text(sent_text):
            return

        mwe_uid = str(att.get("mwe_uid") or "")
        if not mwe_uid:
            self.warning_rows.append({
                "lex_id": safe_local_name(str(entry_uri).rsplit("/", 1)[-1]),
                "mwe_form": self.entry_label(entry_uri),
                "record_type": "attestation",
                "code": "missing_mwe_uid",
                "message": "Attestazione con testo reale ma senza mwe_uid.",
            })
            return

        source = str(att.get("corpus_source") or "UNKNOWN")
        source_file = str(att.get("source_file") or "unknown")
        sent_id = str(att.get("sent_id") or mwe_uid)

        att_uri = self.RES[f"attestation_{safe_local_name(mwe_uid)}"]
        document_uri = self.RES[
            "document_"
            + safe_local_name(source)
            + "_"
            + safe_local_name(source_file)
        ]
        source_uri = self.RES[
            f"source_{safe_local_name(source).lower()}"
        ]

        self.graph.add((entry_uri, FRAC.attestation, att_uri))
        self.graph.add((att_uri, RDF.type, FRAC.Attestation))
        self.graph.add((
            att_uri,
            FRAC.quotedText,
            language_literal(normalize_italian_text(sent_text)),
        ))
        self.graph.add((att_uri, FRAC.observedIn, document_uri))
        self.graph.add((att_uri, self.FO.mweUid, Literal(mwe_uid)))
        self.graph.add((att_uri, self.FO.sentenceId, Literal(sent_id)))

        for key, predicate, use_lang, normalize_linguistic in (
            # sourceSurfaceForm conserva la forma ricevuta dalla risorsa sorgente.
            ("surface_form", self.FO.sourceSurfaceForm, True, False),
            ("lemma_sequence", self.FO.lemmaSequence, True, True),
            (
                "source_lemma_sequence",
                self.FO.sourceLemmaSequence,
                True,
                True,
            ),
            ("form_sequence", self.FO.formSequence, True, True),
            ("upos_sequence", self.FO.sourcePosPattern, False, False),
        ):
            value = att.get(key)
            if not is_missing(value):
                serialized = (
                    normalize_italian_text(value)
                    if normalize_linguistic
                    else unicodedata.normalize("NFC", str(value)).strip()
                )
                literal = language_literal(serialized) if use_lang else Literal(serialized)
                self.graph.add((att_uri, predicate, literal))

        reconstructed = reconstruct_attested_surface(att.get("components", []))
        if reconstructed:
            self.graph.add((
                att_uri,
                self.FO.reconstructedSurfaceForm,
                language_literal(normalize_italian_text(reconstructed)),
            ))

        start = int_or_none(att.get("span_start"))
        end = int_or_none(att.get("span_end"))
        if start is not None:
            self.graph.add((
                att_uri,
                self.FO.tokenSpanStart,
                Literal(start, datatype=XSD.positiveInteger),
            ))
        if end is not None:
            self.graph.add((
                att_uri,
                self.FO.tokenSpanEnd,
                Literal(end, datatype=XSD.positiveInteger),
            ))

        if att.get("is_continuous") is not None:
            self.graph.add((
                att_uri,
                self.FO.isContinuous,
                bool_literal(att.get("is_continuous")),
            ))

        self.graph.add((document_uri, RDF.type, DCMITYPE.Text))
        self.graph.add((document_uri, DCTERMS.isPartOf, source_uri))
        self.graph.add((document_uri, self.FO.sourceFile, Literal(source_file)))
        self.graph.add((source_uri, RDF.type, DCMITYPE.Collection))
        self.graph.add((source_uri, RDFS.label, Literal(source)))

        lexical_uris = [
            self.RES[
                f"{safe_local_name(str(entry_uri).rsplit('/', 1)[-1])}_C{i}"
            ]
            for i in range(1, len(lexical_components) + 1)
        ]

        lex_local = str(entry_uri).rstrip("/").split("/")[-1]
        lexical_uris = [
            self.RES[f"{lex_local}_C{i}"]
            for i in range(1, len(lexical_components) + 1)
        ]

        for i, component in enumerate(att.get("components", []), start=1):
            component_uri = lexical_uris[i - 1] if i <= len(lexical_uris) else None
            self.add_attestation_component(
                att_uri, component_uri, mwe_uid, i, component, source
            )

        if len(att.get("components", [])) != len(lexical_components):
            self.warning_rows.append({
                "lex_id": lex_local,
                "mwe_form": self.entry_label(entry_uri),
                "record_type": "attestation",
                "code": "component_count_mismatch",
                "message": (
                    f"{mwe_uid}: {len(att.get('components', []))} componenti "
                    f"nell'attestazione, {len(lexical_components)} nell'entrata."
                ),
            })

    def convert(
        self,
        lexicon_records: Sequence[Mapping[str, Any]],
        attestation_records: Sequence[Mapping[str, Any]],
    ) -> None:
        lexicon_uri = self.add_lexicon_header()

        att_by_uid: dict[str, Mapping[str, Any]] = {
            str(att["mwe_uid"]): att
            for att in attestation_records
            if att.get("mwe_uid")
        }

        for entry in lexicon_records:
            entry_uri, components = self.add_entry(lexicon_uri, entry)
            seen: set[str] = set()

            for compact in entry.get("attestations", []):
                uid = str(compact.get("mwe_uid") or "")
                if not uid or uid in seen:
                    continue
                seen.add(uid)
                full = att_by_uid.get(uid, compact)
                self.add_attestation(entry_uri, components, full)

            # Se l'entrata non contiene la lista compatta, fallback mediante
            # lemma_sequence e fonte; viene usato solo per attestazioni non già viste.
            if not entry.get("attestations"):
                lemma_key = normalize_text(entry.get("canonical_lemma_sequence"))
                sources = {str(s) for s in entry.get("corpus_sources", [])}
                for att in attestation_records:
                    uid = str(att.get("mwe_uid") or "")
                    if uid in seen:
                        continue
                    if (
                        normalize_text(att.get("lemma_sequence")) == lemma_key
                        and str(att.get("corpus_source")) in sources
                    ):
                        seen.add(uid)
                        self.add_attestation(entry_uri, components, att)

    def serialize(self, output_dir: Path) -> None:
        output_dir.mkdir(parents=True, exist_ok=True)
        self.graph.serialize(
            destination=output_dir / "formulait.ttl",
            format="turtle",
            encoding="utf-8",
        )
        self.vocab.serialize(
            destination=output_dir / "mapping-vocabularies.ttl",
            format="turtle",
            encoding="utf-8",
        )
        write_csv(
            output_dir / "linking-report.csv",
            self.linking_rows,
            [
                "lex_id",
                "mwe_form",
                "component_position",
                "form",
                "lemma",
                "source_tagset",
                "source_pos",
                "lexinfo_pos",
                "status",
                "selected_uri",
                "score",
                "candidate_count",
                "candidates",
            ],
        )
        write_csv(
            output_dir / "conversion-warnings.csv",
            self.warning_rows,
            ["lex_id", "mwe_form", "record_type", "code", "message"],
        )


def write_csv(path: Path, rows: Sequence[Mapping[str, Any]], fields: Sequence[str]) -> None:
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(fields))
        writer.writeheader()
        for row in rows:
            writer.writerow({field: row.get(field, "") for field in fields})


def parse_graph(path: Path, rdf_format: str | None) -> Graph:
    graph = Graph()
    graph.parse(path, format=rdf_format)
    return graph


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Formula-it JSON -> OntoLex-Lemon Core, Decomp e FrAC."
    )
    parser.add_argument("--lexicon", required=True, type=Path)
    parser.add_argument("--attestations", required=True, type=Path)
    parser.add_argument("--complit", type=Path, default=None)
    parser.add_argument(
        "--complit-format",
        default=None,
        help="Formato rdflib: turtle, xml, n3, nt, trig, json-ld. "
             "Se omesso, rdflib tenta di dedurlo dall'estensione.",
    )
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument(
        "--resource-base",
        default="https://w3id.org/formulait/resource/",
    )
    parser.add_argument(
        "--ontology-base",
        default="https://w3id.org/formulait/ontology/",
    )
    parser.add_argument("--min-link-score", type=int, default=70)
    parser.add_argument("--log-level", default="INFO")
    return parser


def main() -> None:
    args = build_arg_parser().parse_args()
    logging.basicConfig(
        level=getattr(logging, args.log_level.upper(), logging.INFO),
        format="%(levelname)s: %(message)s",
    )

    lexicon_records = ensure_records(
        load_json(args.lexicon),
        ("entries", "lexicon", "data"),
    )
    attestation_records = ensure_records(
        load_json(args.attestations),
        ("attestations", "data"),
    )

    complit_index: ComplitIndex | None = None
    if args.complit:
        logging.info("Caricamento ComPL-it: %s", args.complit)
        complit_graph = parse_graph(args.complit, args.complit_format)
        complit_index = build_complit_index(complit_graph)
        logging.info(
            "Indice ComPL-it: %d forme normalizzate.",
            len(complit_index.by_form),
        )

    converter = FormulaItConverter(
        resource_base=args.resource_base,
        ontology_base=args.ontology_base,
        complit_index=complit_index,
        min_link_score=args.min_link_score,
    )
    converter.convert(lexicon_records, attestation_records)
    converter.serialize(args.output_dir)

    logging.info("Triple lessico: %d", len(converter.graph))
    logging.info("Triple vocabolari: %d", len(converter.vocab))
    logging.info("Output: %s", args.output_dir.resolve())


if __name__ == "__main__":
    main()
