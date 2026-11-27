#!/usr/bin/env python3
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import logging
import random
import re
import time
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from statistics import mean
from typing import Any, Mapping, Sequence

import requests
from rdflib import Graph, Literal, Namespace, RDF, RDFS, URIRef
from rdflib.namespace import DCTERMS, PROV, SKOS, XSD

try:
    from openpyxl import Workbook
    from openpyxl.formatting.rule import CellIsRule
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.worksheet.datavalidation import DataValidation
except ImportError as exc:
    raise SystemExit(
        "Dipendenza mancante: openpyxl. Installala con:\n"
        "  python -m pip install openpyxl"
    ) from exc


ONTOLEX = Namespace("http://www.w3.org/ns/lemon/ontolex#")
DECOMP = Namespace("http://www.w3.org/ns/lemon/decomp#")
FRAC = Namespace("http://www.w3.org/ns/lemon/frac#")
LEXINFO = Namespace("http://www.lexinfo.net/ontology/3.0/lexinfo#")

DEFAULT_FO = Namespace("https://w3id.org/formulait/ontology/")
DEFAULT_RES = Namespace("https://w3id.org/formulait/resource/")
DEFAULT_ENRICHMENT = Namespace("https://w3id.org/formulait/enrichment/")

PROMPT_VERSION = "plain-definition-v3"
JUDGE_PROMPT_VERSION = "single-candidate-plain-v3"


DEFINITION_SYSTEM = """Sei un lessicografo esperto di lingua italiana e di espressioni polirematiche.

Formula una definizione lessicografica breve e accurata usando soltanto:
1. le attestazioni fornite;
2. le informazioni linguistiche presenti nell'input;
3. la tua conoscenza linguistica interna.

Non consultare o citare fonti esterne.
Non inventare attestazioni, etimologie, riferimenti o dati.
Se il senso non è sufficientemente determinabile, usa STATUS: needs_review.
Rispondi soltanto nei quattro campi richiesti."""

DEFINITION_SYSTEM_WITHOUT = """Sei un lessicografo esperto di lingua italiana e di espressioni polirematiche.

Formula una definizione lessicografica breve e accurata usando soltanto:
1. le informazioni linguistiche presenti nell'input;
2. la tua conoscenza linguistica interna.

Non consultare o citare fonti esterne.
Non inventare attestazioni, etimologie, riferimenti o dati.
Se il senso non è sufficientemente determinabile, usa STATUS: needs_review.
Rispondi soltanto nei quattro campi richiesti."""

DEFINITION_PROMPT = """FORMA: {canonical_form}
POS: {part_of_speech}
TIPO_MWE: {mwe_type}
FONTI: {dataset_sources}

COMPONENTI:
{components}

ATTESTAZIONI:
{attestations}

Compila esattamente questi quattro campi:

DEFINITION:
STATUS:
CONFIDENCE:
NOTES:

Regole:
- DEFINITION: una definizione breve, autonoma e non circolare in italiano.
- STATUS: generated oppure needs_review.
- CONFIDENCE: numero decimale tra 0.00 e 1.00.
- NOTES: breve motivazione; usa "nessuna" se non serve.
- Non aggiungere introduzioni, conclusioni, XML, JSON o markdown.
"""

DEFINITION_PROMPT_WITHOUT = """FORMA: {canonical_form}
POS: {part_of_speech}
TIPO_MWE: {mwe_type}
FONTI: {dataset_sources}

COMPONENTI:
{components}

Compila esattamente questi quattro campi:

DEFINITION:
STATUS:
CONFIDENCE:
NOTES:

Regole:
- DEFINITION: una definizione breve, autonoma e non circolare in italiano.
- STATUS: generated oppure needs_review.
- CONFIDENCE: numero decimale tra 0.00 e 1.00.
- NOTES: breve motivazione; usa "nessuna" se non serve.
- Non aggiungere introduzioni, conclusioni, XML, JSON o markdown.
"""

JUDGE_SYSTEM = """Sei un valutatore lessicografico indipendente.

Valuta una sola definizione rispetto alla forma e alle attestazioni fornite.

Assegna un intero da 0 a 3 a:
SEMANTIC: correttezza semantica.
ATTESTATION: coerenza con le attestazioni.
LEXICOGRAPHIC: chiarezza, autonomia e precisione.
SUPPORTED: assenza di informazioni non supportate.

Per OPERATIONAL usa:
A = utilizzabile senza modifiche;
R = utilizzabile dopo revisione;
N = non utilizzabile.

Non confrontare altre candidate.
Non citare fonti esterne.
Rispondi soltanto nei sei campi richiesti."""

JUDGE_PROMPT = """FORMA: {canonical_form}

ATTESTAZIONI:
{attestations}

DEFINIZIONE:
{definition}

Compila esattamente questi sei campi:

SEMANTIC:
ATTESTATION:
LEXICOGRAPHIC:
SUPPORTED:
OPERATIONAL:
REASON:

Regole:
- I primi quattro campi devono contenere un solo intero da 0 a 3.
- OPERATIONAL deve contenere una sola lettera: A, R oppure N.
- REASON deve contenere una motivazione breve, massimo 40 parole.
- Non aggiungere introduzioni, conclusioni, XML, JSON o markdown.
"""


class OllamaUnavailableError(RuntimeError):
    """Il server Ollama non risponde e non è tornato disponibile dopo i retry."""


def unload_model(base_url: str, model: str) -> None:
    """Scarica il modello dalla memoria (keep_alive=0) per liberare VRAM/RAM."""
    try:
        requests.post(
            base_url.rstrip("/") + "/api/generate",
            json={"model": model, "keep_alive": 0},
            timeout=30,
        )
    except requests.exceptions.RequestException:
        pass


@dataclass
class EntryResult:
    lex_id: str
    condition: str
    canonical_form: str
    entry_uri: str
    sense_uri: str
    dataset_sources: str
    definition: str
    status: str
    confidence: float
    notes: str
    model: str
    elapsed_seconds: float
    prompt_file: str
    response_file: str
    response_hash: str
    error: str = ""


class OllamaClient:
    # Impostati da main() tramite argomenti CLI.
    max_retries: int = 4          # tentativi per singola richiesta
    server_wait: int = 180        # secondi di attesa del ritorno del server
    keep_alive: str = "30m"       # il modello resta caricato tra una voce e l'altra
    connect_timeout: int = 10

    def __init__(
        self,
        base_url: str,
        model: str,
        timeout: int,
        temperature: float,
        seed: int | None,
        num_ctx: int,
        num_predict: int,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout = timeout
        self.temperature = temperature
        self.seed = seed
        self.num_ctx = num_ctx
        self.num_predict = num_predict
        self.session = requests.Session()

    def installed_models(self) -> set[str]:
        response = self.session.get(self.base_url + "/api/tags", timeout=min(self.timeout, 20))
        response.raise_for_status()
        return {item.get("name", "") for item in response.json().get("models", [])}

    def healthcheck(self) -> None:
        installed = self.installed_models()
        if self.model not in installed:
            raise RuntimeError(
                f"Modello Ollama non installato con il nome esatto '{self.model}'. "
                f"Modelli disponibili: {', '.join(sorted(installed)) or 'nessuno'}"
            )

    def _server_alive(self) -> bool:
        try:
            return self.session.get(self.base_url + "/api/tags", timeout=5).status_code == 200
        except requests.exceptions.RequestException:
            return False

    def _wait_for_server(self) -> bool:
        deadline = time.monotonic() + self.server_wait
        while time.monotonic() < deadline:
            if self._server_alive():
                return True
            time.sleep(5)
        return False

    def _post_chat(self, payload: dict[str, Any]) -> dict[str, Any]:
        """POST a /api/chat con retry, backoff e attesa del ritorno del server."""
        last_error: Exception | None = None

        for attempt in range(1, self.max_retries + 1):
            try:
                response = self.session.post(
                    self.base_url + "/api/chat",
                    json=payload,
                    timeout=(self.connect_timeout, self.timeout),
                )
                if response.status_code == 404:
                    raise RuntimeError(
                        f"Ollama non trova il modello '{self.model}'. "
                        "Controlla il nome con `ollama list`."
                    )
                if response.status_code >= 500:
                    # tipico quando il runner del modello va in crash (OOM, CUDA, ecc.)
                    raise requests.exceptions.ConnectionError(
                        f"HTTP {response.status_code} da Ollama: {response.text[:200]}"
                    )
                response.raise_for_status()
                return response.json()

            except (
                requests.exceptions.ConnectionError,
                requests.exceptions.Timeout,
                requests.exceptions.ChunkedEncodingError,
            ) as exc:
                last_error = exc
                logging.warning(
                    "Ollama non ha risposto (tentativo %d/%d): %s",
                    attempt, self.max_retries, exc,
                )
                if attempt == self.max_retries:
                    break
                # Se il server è caduto, aspetta che torni su (es. riavvio systemd).
                if not self._wait_for_server():
                    raise OllamaUnavailableError(
                        f"Ollama non è tornato raggiungibile su {self.base_url} "
                        f"entro {self.server_wait}s. Riavvialo e rilancia lo script: "
                        "le voci già completate vengono saltate (resume)."
                    ) from exc
                time.sleep(min(5 * 2 ** (attempt - 1), 60))

        if not self._server_alive():
            raise OllamaUnavailableError(
                f"Ollama non raggiungibile su {self.base_url} dopo "
                f"{self.max_retries} tentativi: {last_error}"
            ) from last_error
        raise RuntimeError(
            f"Richiesta fallita dopo {self.max_retries} tentativi "
            f"(server attivo, probabile crash del runner per questa voce): {last_error}"
        ) from last_error

    def chat_text(
        self,
        *,
        system: str,
        prompt: str,
        single_user: bool = False,
    ) -> str:

        num_predict = self.num_predict

        for attempt in range(2):
            options: dict[str, Any] = {
                "temperature": self.temperature,
                "num_ctx": self.num_ctx,
                "num_predict": num_predict,
            }

            if self.seed is not None:
                options["seed"] = self.seed

            if single_user:
                combined_prompt = (
                    f"ISTRUZIONI\n{system.strip()}\n\n"
                    f"COMPITO\n{prompt.strip()}\n"
                )
                if attempt == 1:
                    combined_prompt += (
                        "\nRispondi ora. La prima riga deve iniziare "
                        "esattamente con SEMANTIC:\n"
                    )
                messages = [{"role": "user", "content": combined_prompt}]
            else:
                messages = [
                    {"role": "system", "content": system},
                    {"role": "user", "content": prompt},
                ]

            data = self._post_chat({
                "model": self.model,
                "stream": False,
                "think": False,
                "keep_alive": self.keep_alive,
                "messages": messages,
                "options": options,
            })

            #print("=" * 80)
            #print(data)
            #print("=" * 80)

            message = data.get("message") or {}
            content = normalize_space_preserving_lines(
                message.get("content", "")
            )
            thinking = str(message.get("thinking", "") or "")
            done_reason = data.get("done_reason")

            if content:
                return content

            if attempt == 0:
                if done_reason == "length":
                    num_predict *= 2
                    print(
                        f"WARNING: il modello ha esaurito {self.num_predict} token. "
                        f"Nuovo tentativo con num_predict={num_predict}."
                    )
                else:
                    print(
                        "WARNING: Ollama ha restituito contenuto vuoto. "
                        "Nuovo tentativo con istruzione finale esplicita."
                    )
                continue

            raise RuntimeError(
                "Ollama non ha restituito testo finale. "
                f"done_reason={done_reason!r}; "
                f"thinking_chars={len(thinking)}; "
                f"num_predict={num_predict}."
            )

        raise RuntimeError("Ollama non ha restituito una risposta finale.")


def bind_namespaces(graph: Graph, fo: Namespace, res: Namespace, enrichment_ns: Namespace) -> None:
    for prefix, ns in (
        ("formulait", res), ("formulait-ont", fo), ("formulait-enr", enrichment_ns),
        ("ontolex", ONTOLEX), ("decomp", DECOMP), ("frac", FRAC),
        ("lexinfo", LEXINFO), ("rdf", RDF), ("rdfs", RDFS),
        ("skos", SKOS), ("dcterms", DCTERMS), ("prov", PROV), ("xsd", XSD),
    ):
        graph.bind(prefix, ns)


def normalize_space_preserving_lines(value: Any) -> str:

    lines = [
        re.sub(r"[ \t]+", " ", line).strip()
        for line in str(value or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    ]
    return "\n".join(line for line in lines if line).strip()


def normalize_space(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def local_name(uri: str) -> str:
    return uri.rstrip("/#").rsplit("/", 1)[-1].rsplit("#", 1)[-1]


def safe_filename(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", value).strip("._") or "unnamed"


def literal_text(graph: Graph, subject: URIRef, predicate: URIRef) -> str | None:
    values = list(graph.objects(subject, predicate))
    literals = [v for v in values if isinstance(v, Literal)]
    for lang in ("it", None):
        for value in literals:
            if value.language == lang:
                return str(value)
    return str(literals[0]) if literals else (str(values[0]) if values else None)


def compact_uri(uri: URIRef | None) -> str | None:
    if uri is None:
        return None
    text = str(uri)
    return "lexinfo:" + text[len(str(LEXINFO)):] if text.startswith(str(LEXINFO)) else text


def extract_plain_field(
    response: str,
    label: str,
    next_labels: Sequence[str],
) -> str:

    if next_labels:
        alternatives = "|".join(re.escape(item) for item in next_labels)
        pattern = rf"(?ims)^\s*{re.escape(label)}\s*:\s*(.*?)(?=^\s*(?:{alternatives})\s*:|\Z)"
    else:
        pattern = rf"(?ims)^\s*{re.escape(label)}\s*:\s*(.*?)\Z"
    match = re.search(pattern, response)
    return match.group(1).strip() if match else ""


def extract_tag(text: str, tag: str) -> str:
    match = re.search(rf"<{tag}>(.*?)</{tag}>", text, flags=re.DOTALL | re.IGNORECASE)
    return match.group(1).strip() if match else ""


def parse_definition_response(response: str) -> dict[str, Any]:
    labels = ("DEFINITION", "STATUS", "CONFIDENCE", "NOTES")

    definition = normalize_space(
        extract_plain_field(response, "DEFINITION", labels[1:])
    )
    status = normalize_space(
        extract_plain_field(response, "STATUS", labels[2:])
    ).casefold()
    confidence_text = normalize_space(
        extract_plain_field(response, "CONFIDENCE", labels[3:])
    )
    notes = normalize_space(
        extract_plain_field(response, "NOTES", ())
    )

    try:
        confidence = float(confidence_text.replace(",", "."))
    except (TypeError, ValueError):
        confidence = 0.0

    if status not in {"generated", "needs_review"}:
        status = "needs_review"

    if not definition:
        status = "needs_review"
        notes = normalize_space(
            "Definizione assente o risposta non conforme. " + notes
        )

    if not notes:
        notes = "nessuna"

    return {
        "definition": definition,
        "status": status,
        "confidence": max(0.0, min(confidence, 1.0)),
        "notes": notes,
    }

def response_digest(response: str) -> str:
    return hashlib.sha256(response.encode("utf-8")).hexdigest()


def select_attestations(attestations: list[dict[str, str]], maximum: int) -> list[dict[str, str]]:
    unique: dict[str, dict[str, str]] = {}
    for att in attestations:
        text = normalize_space(att.get("text"))
        if text and text not in unique:
            unique[text] = att
    candidates = sorted(
        unique.values(),
        key=lambda x: (abs(len(x["text"]) - 220), len(x["text"]), x.get("id", "")),
    )
    return candidates[:maximum]


SOURCE_ALIASES = {
    "parseme": "PARSEME",
    "mwe_annotation_ita": "MWE_Annotation_ITA",
    "mwe-annotation-ita": "MWE_Annotation_ITA",
    "annotation_ita": "MWE_Annotation_ITA",
    "combinet": "CombiNet",
    "mglf": "MGLF",
    "m-glf": "MGLF",
    "icw": "ICW",
}


def source_name_from_value(value: Any) -> str | None:
    text = str(value).casefold()
    for marker, canonical in SOURCE_ALIASES.items():
        if marker in text:
            return canonical
    return None


def infer_entry_sources(graph: Graph, entry: URIRef, fo: Namespace) -> set[str]:
    sources: set[str] = set()

    for source in graph.objects(entry, DCTERMS.source):
        detected = source_name_from_value(source)
        if detected:
            sources.add(detected)

    for att in graph.objects(entry, FRAC.attestation):
        uid = (literal_text(graph, URIRef(att), fo.mweUid) or "").casefold()
        if uid.startswith("mwe_annotation_ita__"):
            sources.add("MWE_Annotation_ITA")
        elif uid.startswith("mglf__"):
            sources.add("MGLF")
        elif uid.startswith("combinet__"):
            sources.add("CombiNet")
        elif uid.startswith("icw__"):
            sources.add("ICW")
        elif uid:
            sources.add("PARSEME")

        for predicate in (FRAC.observedIn, DCTERMS.source):
            for value in graph.objects(att, predicate):
                detected = source_name_from_value(value)
                if detected:
                    sources.add(detected)

    return sources


def has_real_attestation(graph: Graph, entry: URIRef) -> bool:
    return any(
        normalize_space(text) not in {"", "_"}
        for att in graph.objects(entry, FRAC.attestation)
        for text in graph.objects(att, FRAC.quotedText)
    )


def all_eligible_entries(graph: Graph) -> list[URIRef]:
    return sorted(
        {
            URIRef(e)
            for e in graph.subjects(RDF.type, ONTOLEX.LexicalEntry)
            if has_real_attestation(graph, URIRef(e))
        },
        key=str,
    )


def read_entry_file(path: Path) -> list[str]:
    if not path.exists():
        raise SystemExit(f"File di selezione non trovato: {path}")

    ids: list[str] = []
    if path.suffix.casefold() == ".csv":
        with path.open(encoding="utf-8-sig", newline="") as stream:
            reader = csv.DictReader(stream)
            if reader.fieldnames:
                preferred = next(
                    (name for name in reader.fieldnames if name.casefold() in {"lex_id", "id", "entry_id"}),
                    reader.fieldnames[0],
                )
                for row in reader:
                    value = normalize_space(row.get(preferred))
                    if value:
                        ids.append(value)
    else:
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            value = normalize_space(line.split("#", 1)[0])
            if value:
                ids.append(value)

    return list(dict.fromkeys(ids))


def select_entries_random(
    graph: Graph,
    limit: int,
    seed: int,
) -> list[URIRef]:
    """Estrae casualmente solo voci dotate di almeno un'attestazione reale."""
    entries = all_eligible_entries(graph)
    rng = random.Random(seed)
    rng.shuffle(entries)
    return entries[:limit]


def select_entries_stratified_random(
    graph: Graph,
    fo: Namespace,
    limit: int,
    source_order: Sequence[str],
    per_source: int,
    seed: int,
) -> list[URIRef]:

    entries = all_eligible_entries(graph)
    buckets = {source: [] for source in source_order}
    fallback: list[URIRef] = []

    for entry in entries:
        detected = infer_entry_sources(graph, entry, fo)
        matched = False
        for source in source_order:
            if source in detected:
                buckets[source].append(entry)
                matched = True
        if not matched:
            fallback.append(entry)

    rng = random.Random(seed)
    for source in source_order:
        rng.shuffle(buckets[source])
    rng.shuffle(fallback)

    selected: list[URIRef] = []
    used: set[URIRef] = set()

    # Prima passata: quota casuale per ciascuna fonte.
    for source in source_order:
        count = 0
        for entry in buckets[source]:
            if entry in used:
                continue
            selected.append(entry)
            used.add(entry)
            count += 1
            if len(selected) >= limit:
                return selected
            if count >= per_source:
                break


    remainder: list[URIRef] = []
    for source in source_order:
        remainder.extend(entry for entry in buckets[source] if entry not in used)
    remainder.extend(entry for entry in fallback if entry not in used)
    remainder = list(dict.fromkeys(remainder))
    rng.shuffle(remainder)

    for entry in remainder:
        selected.append(entry)
        if len(selected) >= limit:
            break

    return selected


def select_entries(
    graph: Graph,
    fo: Namespace,
    mode: str,
    limit: int,
    explicit_ids: Sequence[str],
    entry_file: Path | None,
    selection: str,
    source_order: Sequence[str],
    per_source: int,
    selection_seed: int,
) -> list[URIRef]:
    entries = all_eligible_entries(graph)
    available = {local_name(str(entry)): entry for entry in entries}

    requested = list(explicit_ids)
    if entry_file is not None:
        requested.extend(read_entry_file(entry_file))

    if requested:
        requested = list(dict.fromkeys(requested))
        missing = [entry_id for entry_id in requested if entry_id not in available]
        if missing:
            raise SystemExit(
                "Le seguenti voci non sono disponibili o non hanno attestazioni reali:\n  "
                + "\n  ".join(missing)
            )

        return [available[entry_id] for entry_id in requested]

    if mode == "full":
        return entries
    if selection == "diverse-random":
        return select_entries_stratified_random(
            graph, fo, limit, source_order, per_source, selection_seed
        )
    if selection == "random":
        return select_entries_random(graph, limit, selection_seed)
    return entries[:limit]


def build_lexical_package(
    graph: Graph,
    entry_uri: URIRef,
    fo: Namespace,
    max_attestations: int,
    max_attestation_chars: int,
) -> dict[str, Any]:
    sense_uri = next(graph.objects(entry_uri, ONTOLEX.sense), None)
    if sense_uri is None:
        raise ValueError(f"{entry_uri} non ha ontolex:sense")

    form_node = next(graph.objects(entry_uri, ONTOLEX.canonicalForm), None)
    canonical_form = literal_text(graph, URIRef(form_node), ONTOLEX.writtenRep) if form_node else None
    canonical_form = canonical_form or literal_text(graph, entry_uri, RDFS.label) or ""

    pos = next(graph.objects(entry_uri, LEXINFO.partOfSpeech), None)
    mwe_type = next(graph.objects(entry_uri, fo.mweType), None)

    components = []
    for component in graph.objects(entry_uri, DECOMP.constituent):
        pos_value = next(graph.objects(component, fo.componentPosition), None)
        try:
            position = int(pos_value) if pos_value is not None else 9999
        except (TypeError, ValueError):
            position = 9999

        components.append({
            "position": position,
            "label": literal_text(graph, URIRef(component), RDFS.label),
            "lemma": literal_text(graph, URIRef(component), fo.lemma),
            "part_of_speech": compact_uri(next(graph.objects(component, LEXINFO.partOfSpeech), None)),
        })

    components.sort(key=lambda x: (x["position"], x.get("label") or ""))

    attestations = []
    for att in graph.objects(entry_uri, FRAC.attestation):
        text = literal_text(graph, URIRef(att), FRAC.quotedText)
        if text and normalize_space(text) not in {"", "_"}:
            attestations.append({
                "id": literal_text(graph, URIRef(att), fo.mweUid) or local_name(str(att)),
                "text": normalize_space(text)[:max_attestation_chars],
            })

    return {
        "entry_uri": str(entry_uri),
        "sense_uri": str(sense_uri),
        "lex_id": local_name(str(entry_uri)),
        "canonical_form": canonical_form,
        "part_of_speech": compact_uri(URIRef(pos) if isinstance(pos, URIRef) else None),
        "mwe_type": str(mwe_type) if mwe_type else None,
        "components": components,
        "attestations": select_attestations(attestations, max_attestations),
        "dataset_sources": sorted(infer_entry_sources(graph, entry_uri, fo)),
    }


def render_components(package: Mapping[str, Any]) -> str:
    return "\n".join(
        f"{c['position']}. lemma={c.get('lemma') or 'non disponibile'}; "
        f"forma={c.get('label') or 'non disponibile'}; "
        f"POS={c.get('part_of_speech') or 'non disponibile'}"
        for c in package["components"]
    ) or "Nessun componente disponibile."


def render_attestations(package: Mapping[str, Any]) -> str:
    return "\n".join(
        f"- [{a['id']}] {a['text']}" for a in package["attestations"]
    ) or "Nessuna attestazione disponibile."


def render_prompt(
    package: Mapping[str, Any],
    condition: str,
) -> tuple[str, str]:
    if condition == "with_attestations":
        system = DEFINITION_SYSTEM
        template = DEFINITION_PROMPT
    elif condition == "without_attestations":
        system = DEFINITION_SYSTEM_WITHOUT
        template = DEFINITION_PROMPT_WITHOUT
    else:
        raise ValueError(f"Condizione non riconosciuta: {condition}")

    prompt = template.format(
        canonical_form=package["canonical_form"],
        part_of_speech=package["part_of_speech"] or "non specificata",
        mwe_type=package["mwe_type"] or "non specificato",
        dataset_sources=", ".join(package["dataset_sources"]) or "non determinate",
        components=render_components(package),
        attestations=render_attestations(package),
    )
    return system, prompt


def save_prompt_templates(prompt_dir: Path) -> None:
    prompt_dir.mkdir(parents=True, exist_ok=True)
    (prompt_dir / "system_prompt.txt").write_text(DEFINITION_SYSTEM + "\n", encoding="utf-8")
    (prompt_dir / "definition_prompt_template.txt").write_text(DEFINITION_PROMPT + "\n", encoding="utf-8")
    (prompt_dir / "system_prompt_without_attestations.txt").write_text(DEFINITION_SYSTEM_WITHOUT + "\n", encoding="utf-8")
    (prompt_dir / "definition_prompt_template_without_attestations.txt").write_text(DEFINITION_PROMPT_WITHOUT + "\n", encoding="utf-8")
    (prompt_dir / "judge_system_prompt.txt").write_text(JUDGE_SYSTEM + "\n", encoding="utf-8")
    (prompt_dir / "judge_prompt_template.txt").write_text(JUDGE_PROMPT + "\n", encoding="utf-8")


def add_custom_vocabulary(graph: Graph, fo: Namespace) -> None:
    for name in (
        "definitionConfidence", "definitionStatus", "definitionNotes", "modelName",
        "promptVersion", "responseHash", "temperature", "seed", "executionMode",
    ):
        graph.add((fo[name], RDF.type, RDF.Property))
    for name in ("generatedDefinition", "needsReview"):
        graph.add((fo[name], RDF.type, SKOS.Concept))


def add_definition(
    graph: Graph,
    package: Mapping[str, Any],
    result: Mapping[str, Any],
    fo: Namespace,
    activity: URIRef,
) -> None:
    sense = URIRef(package["sense_uri"])
    status_uri = fo.generatedDefinition if result["status"] == "generated" else fo.needsReview

    graph.add((sense, fo.definitionStatus, status_uri))
    graph.add((sense, fo.definitionConfidence, Literal(str(result["confidence"]), datatype=XSD.decimal)))
    graph.add((sense, PROV.wasGeneratedBy, activity))

    if result.get("notes"):
        graph.add((sense, fo.definitionNotes, Literal(result["notes"], lang="it")))
    if result.get("response_hash"):
        graph.add((sense, fo.responseHash, Literal(result["response_hash"])))
    if result["status"] == "generated" and result.get("definition"):
        graph.add((sense, SKOS.definition, Literal(result["definition"], lang="it")))


REVIEW_FIELDS = [
    "condition", "lex_id", "canonical_form", "entry_uri", "sense_uri", "dataset_sources",
    "definition", "status", "confidence", "notes", "model", "elapsed_seconds",
    "prompt_file", "response_file", "response_hash", "error",
]


def write_review(path: Path, rows: Sequence[EntryResult]) -> None:
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=REVIEW_FIELDS)
        writer.writeheader()
        for row in rows:
            writer.writerow({field: getattr(row, field) for field in REVIEW_FIELDS})


def write_report(
    path: Path,
    *,
    model: str,
    mode: str,
    condition: str,
    temperature: float,
    seed: int | None,
    selected_entries: Sequence[URIRef],
    rows: Sequence[EntryResult],
    started_at: datetime,
    ended_at: datetime,
) -> None:
    source_counts: Counter[str] = Counter()
    status_by_source: dict[str, Counter[str]] = defaultdict(Counter)

    for row in rows:
        sources = [s.strip() for s in row.dataset_sources.split("|") if s.strip()] or ["UNKNOWN"]
        for source in sources:
            source_counts[source] += 1
            status_by_source[source][row.status] += 1

    definition_lengths = [len(row.definition.split()) for row in rows if row.definition]
    lines = [
        "FormulaIT — LLM definition generation report",
        "=" * 58,
        "",
        f"Model:                     {model}",
        f"Condition:                 {condition}",
        f"Mode:                      {mode}",
        f"Prompt version:            {PROMPT_VERSION}",
        f"Temperature:               {temperature}",
        f"Seed:                      {seed if seed is not None else 'not set'}",
        f"Started (UTC):             {started_at.isoformat()}",
        f"Ended (UTC):               {ended_at.isoformat()}",
        f"Total execution time:      {(ended_at - started_at).total_seconds():.2f} s",
        "",
        "PROCESSING",
        f"  Entries selected:        {len(selected_entries)}",
        f"  Entries processed:       {len(rows)}",
        f"  Generated:               {sum(r.status == 'generated' for r in rows)}",
        f"  Needs review:            {sum(r.status == 'needs_review' for r in rows)}",
        f"  Errors:                  {sum(bool(r.error) for r in rows)}",
        "",
        "AGGREGATE METRICS",
        f"  Mean confidence:         {mean([r.confidence for r in rows]):.4f}" if rows else "  Mean confidence:         n/a",
        f"  Mean definition length:  {mean(definition_lengths):.2f} words" if definition_lengths else "  Mean definition length:  n/a",
        f"  Mean time per entry:     {mean([r.elapsed_seconds for r in rows]):.2f} s" if rows else "  Mean time per entry:     n/a",
        "",
        "SOURCE DISTRIBUTION",
    ]

    for source, count in sorted(source_counts.items(), key=lambda x: (-x[1], x[0])):
        lines.append(
            f"  {source:<24} {count:>4} total | "
            f"{status_by_source[source]['generated']:>4} generated | "
            f"{status_by_source[source]['needs_review']:>4} review"
        )

    lines.extend(["", "ENTRIES"])
    for row in rows:
        lines.append(
            f"  {row.lex_id:<12} {row.status:<12} confidence={row.confidence:.2f} "
            f"time={row.elapsed_seconds:.2f}s sources={row.dataset_sources or 'UNKNOWN'} "
            f"form={row.canonical_form}"
        )
        if row.error:
            lines.append(f"      ERROR: {row.error}")

    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def write_benchmark_summary(path: Path, summaries: Sequence[Mapping[str, Any]]) -> None:
    fields = [
        "model", "condition", "mode", "entries_processed", "generated", "needs_review",
        "errors", "mean_confidence", "mean_definition_words",
        "mean_seconds_per_entry", "total_seconds",
    ]
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(summaries)


def process_model(
    *,
    source_graph: Graph,
    entries: Sequence[URIRef],
    model: str,
    mode: str,
    condition: str,
    resume: bool,
    output_dir: Path,
    fo: Namespace,
    res: Namespace,
    enrichment_ns: Namespace,
    ollama_url: str,
    ollama_timeout: int,
    temperature: float,
    seed: int | None,
    num_ctx: int,
    num_predict: int,
    max_attestations: int,
    max_attestation_chars: int,
) -> tuple[dict[str, Any], list[EntryResult]]:
    model_dir = output_dir / safe_filename(model) / condition
    prompts_dir = model_dir / "prompts"
    responses_dir = model_dir / "responses"
    prompts_dir.mkdir(parents=True, exist_ok=True)
    responses_dir.mkdir(parents=True, exist_ok=True)
    checkpoints_dir = model_dir / "checkpoints"
    checkpoints_dir.mkdir(parents=True, exist_ok=True)

    client = OllamaClient(
        ollama_url, model, ollama_timeout, temperature, seed, num_ctx, num_predict
    )
    client.healthcheck()

    enrichment = Graph()
    bind_namespaces(enrichment, fo, res, enrichment_ns)
    add_custom_vocabulary(enrichment, fo)

    activity = enrichment_ns[
        f"definition-generation-{safe_filename(model)}-{condition}"
    ]
    started_at = datetime.now(timezone.utc)

    enrichment.add((activity, RDF.type, PROV.Activity))
    enrichment.add((activity, fo.modelName, Literal(model)))
    enrichment.add((activity, fo.promptVersion, Literal(PROMPT_VERSION)))
    enrichment.add((activity, fo.temperature, Literal(str(temperature), datatype=XSD.decimal)))
    enrichment.add((activity, fo.executionMode, Literal(mode)))
    enrichment.add((activity, PROV.startedAtTime, Literal(started_at, datatype=XSD.dateTime)))
    if seed is not None:
        enrichment.add((activity, fo.seed, Literal(seed, datatype=XSD.integer)))

    rows: list[EntryResult] = []
    consecutive_errors = 0
    max_consecutive_errors = 5

    for index, entry in enumerate(entries, 1):
        package = build_lexical_package(
            source_graph, entry, fo, max_attestations, max_attestation_chars
        )
        logging.info(
            "[%s | %d/%d] %s — %s — fonti: %s",
            model, index, len(entries), package["lex_id"], package["canonical_form"],
            ", ".join(package["dataset_sources"]) or "non determinate",
        )

        system_prompt, prompt = render_prompt(package, condition)
        slug = safe_filename(package["lex_id"])
        prompt_path = prompts_dir / f"{slug}.txt"
        response_path = responses_dir / f"{slug}.txt"

        checkpoint_path = checkpoints_dir / f"{slug}.json"
        checkpoint = None
        if resume and checkpoint_path.exists():
            try:
                loaded = json.loads(checkpoint_path.read_text(encoding="utf-8"))
                if not loaded.get("error"):
                    checkpoint = loaded
            except (json.JSONDecodeError, OSError):
                checkpoint = None

        if checkpoint is not None:
            logging.info("Ripresa: %s già completata, salto la generazione.", package["lex_id"])
            parsed = checkpoint["parsed"]
            elapsed = checkpoint["elapsed"]
            error_message = ""
            digest = parsed.get("response_hash", "")
        else:
            prompt_path.write_text(
                f"SYSTEM PROMPT\n=============\n{system_prompt}\n\n"
                f"USER PROMPT\n===========\n{prompt}\n",
                encoding="utf-8",
            )

            start = time.perf_counter()
            raw_response = ""
            error_message = ""

            try:
                raw_response = client.chat_text(
                    system=system_prompt,
                    prompt=prompt,
                )
                parsed = parse_definition_response(raw_response)
                consecutive_errors = 0
            except OllamaUnavailableError:
                # Server giù: inutile proseguire. Nessun checkpoint d'errore scritto,
                # al rilancio con resume si riparte da questa voce.
                logging.error(
                    "Ollama non disponibile alla voce %s (%d/%d). Interrompo: "
                    "rilancia lo script per riprendere dai checkpoint.",
                    package["lex_id"], index, len(entries),
                )
                raise
            except Exception as exc:
                logging.error("Errore per %s con il modello %s: %s", package["lex_id"], model, exc)
                error_message = str(exc)
                consecutive_errors += 1
                parsed = {
                    "definition": "",
                    "status": "needs_review",
                    "confidence": 0.0,
                    "notes": str(exc),
                }
                if consecutive_errors >= max_consecutive_errors:
                    raise OllamaUnavailableError(
                        f"{consecutive_errors} errori consecutivi con {model}: "
                        "interrompo per non generare errori a raffica."
                    ) from exc

            elapsed = time.perf_counter() - start
            response_path.write_text(
                raw_response or f"ERROR: {error_message}\n",
                encoding="utf-8",
            )

            digest = response_digest(raw_response) if raw_response else ""
            parsed["response_hash"] = digest
            checkpoint_path.write_text(
                json.dumps(
                    {
                        "lex_id": package["lex_id"],
                        "condition": condition,
                        "model": model,
                        "parsed": parsed,
                        "elapsed": elapsed,
                        "error": error_message,
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )

        add_definition(enrichment, package, parsed, fo, activity)

        rows.append(EntryResult(
            lex_id=package["lex_id"],
            condition=condition,
            canonical_form=package["canonical_form"],
            entry_uri=package["entry_uri"],
            sense_uri=package["sense_uri"],
            dataset_sources=" | ".join(package["dataset_sources"]),
            definition=parsed["definition"],
            status=parsed["status"],
            confidence=parsed["confidence"],
            notes=parsed["notes"],
            model=model,
            elapsed_seconds=round(elapsed, 4),
            prompt_file=str(prompt_path),
            response_file=str(response_path),
            response_hash=digest,
            error=error_message,
        ))

    ended_at = datetime.now(timezone.utc)
    enrichment.add((activity, PROV.endedAtTime, Literal(ended_at, datatype=XSD.dateTime)))
    enrichment.serialize(model_dir / "definitions.ttl", format="turtle", encoding="utf-8")
    write_review(model_dir / "review.csv", rows)
    write_report(
        model_dir / "report.txt",
        model=model,
        mode=mode,
        condition=condition,
        temperature=temperature,
        seed=seed,
        selected_entries=entries,
        rows=rows,
        started_at=started_at,
        ended_at=ended_at,
    )

    definition_lengths = [len(r.definition.split()) for r in rows if r.definition]
    summary = {
        "model": model,
        "condition": condition,
        "mode": mode,
        "entries_processed": len(rows),
        "generated": sum(r.status == "generated" for r in rows),
        "needs_review": sum(r.status == "needs_review" for r in rows),
        "errors": sum(bool(r.error) for r in rows),
        "mean_confidence": round(mean([r.confidence for r in rows]), 4) if rows else 0.0,
        "mean_definition_words": round(mean(definition_lengths), 2) if definition_lengths else 0.0,
        "mean_seconds_per_entry": round(mean([r.elapsed_seconds for r in rows]), 2) if rows else 0.0,
        "total_seconds": round((ended_at - started_at).total_seconds(), 2),
    }
    return summary, rows


def make_blind_assignments(
    results_by_model: Mapping[str, Sequence[EntryResult]],
    model_order: Sequence[str],
    seed: int,
) -> tuple[dict[str, dict[str, EntryResult]], list[dict[str, str]]]:
    by_model_and_id = {
        model: {row.lex_id: row for row in rows}
        for model, rows in results_by_model.items()
    }

    common_ids = set.intersection(
        *(set(rows.keys()) for rows in by_model_and_id.values())
    )
    assignments: dict[str, dict[str, EntryResult]] = {}
    key_rows: list[dict[str, str]] = []

    for lex_id in sorted(common_ids):
        rng = random.Random(f"{seed}:{lex_id}")
        shuffled_models = list(model_order)
        rng.shuffle(shuffled_models)

        mapping: dict[str, EntryResult] = {}
        for candidate, model in zip(("A", "B", "C", "D"), shuffled_models):
            row = by_model_and_id[model][lex_id]
            mapping[candidate] = row
            key_rows.append({
                "lex_id": lex_id,
                "candidate": candidate,
                "model": model,
            })
        assignments[lex_id] = mapping

    return assignments, key_rows


def write_blind_key(path: Path, rows: Sequence[Mapping[str, str]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=["lex_id", "candidate", "model"])
        writer.writeheader()
        writer.writerows(rows)


def package_lookup(
    graph: Graph,
    entries: Sequence[URIRef],
    fo: Namespace,
    max_attestations: int,
    max_attestation_chars: int,
) -> dict[str, dict[str, Any]]:
    return {
        local_name(str(entry)): build_lexical_package(
            graph, entry, fo, max_attestations, max_attestation_chars
        )
        for entry in entries
    }


def create_human_evaluation_workbook(
    path: Path,
    assignments: Mapping[str, Mapping[str, EntryResult]],
    packages: Mapping[str, Mapping[str, Any]],
) -> None:
    wb = Workbook()
    ws_info = wb.active
    ws_info.title = "Istruzioni"

    info_rows = [
        ["FormulaIT — valutazione umana cieca"],
        [""],
        ["Scala dei criteri"],
        ["semantic", "0 = errata; 1 = parzialmente corretta; 2 = sostanzialmente corretta; 3 = corretta"],
        ["attestation", "0 = contraddice i contesti; 1 = aderenza debole; 2 = coerente; 3 = pienamente coerente"],
        ["lexicographic", "0 = inutilizzabile; 1 = debole; 2 = adeguata; 3 = chiara, autonoma e non circolare"],
        ["supported", "0 = aggiunte gravi; 1 = aggiunte problematiche; 2 = minime; 3 = nessuna informazione non supportata"],
        ["operational", "A = utilizzabile senza modifica; R = utilizzabile con revisione; N = non utilizzabile"],
        ["rank", "1 = migliore; 4 = peggiore; gli ex aequo sono ammessi"],
        [""],
        ["Procedura"],
        ["1", "Non aprire blind_key.csv durante la valutazione."],
        ["2", "Valutare le quattro candidate della stessa voce confrontandole con le stesse attestazioni."],
        ["3", "Compilare soltanto le colonne con intestazione gialla."],
    ]
    for row in info_rows:
        ws_info.append(row)
    ws_info["A1"].font = Font(size=16, bold=True)
    ws_info.column_dimensions["A"].width = 18
    ws_info.column_dimensions["B"].width = 95
    for row in ws_info.iter_rows():
        for cell in row:
            cell.alignment = Alignment(vertical="top", wrap_text=True)

    ws = wb.create_sheet("Valutazione")
    headers = [
        "lex_id", "forma_canonica", "fonti", "POS", "tipo_MWE",
        "attestazioni", "candidata", "definizione",
        "semantic_0_3", "attestation_0_3", "lexicographic_0_3",
        "supported_0_3", "operational_A_R_N", "rank_1_4", "note",
    ]
    ws.append(headers)

    for lex_id, mapping in assignments.items():
        package = packages[lex_id]
        att_text = "\n".join(
            f"[{a['id']}] {a['text']}" for a in package["attestations"]
        )
        for candidate in ("A", "B", "C", "D"):
            row = mapping[candidate]
            ws.append([
                lex_id,
                package["canonical_form"],
                " | ".join(package["dataset_sources"]),
                package["part_of_speech"] or "",
                package["mwe_type"] or "",
                att_text,
                candidate,
                row.definition,
                "", "", "", "", "", "", "",
            ])

    header_fill = PatternFill("solid", fgColor="1F4E78")
    edit_fill = PatternFill("solid", fgColor="FFF2CC")
    for cell in ws[1]:
        cell.font = Font(color="FFFFFF", bold=True)
        cell.fill = header_fill
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    for col in range(9, 16):
        ws.cell(1, col).fill = edit_fill
        ws.cell(1, col).font = Font(color="000000", bold=True)

    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions

    widths = {
        "A": 14, "B": 24, "C": 26, "D": 18, "E": 18,
        "F": 70, "G": 10, "H": 70,
        "I": 14, "J": 16, "K": 18, "L": 15,
        "M": 18, "N": 12, "O": 42,
    }
    for col, width in widths.items():
        ws.column_dimensions[col].width = width

    for row in ws.iter_rows(min_row=2):
        for cell in row:
            cell.alignment = Alignment(vertical="top", wrap_text=True)

    score_validation = DataValidation(type="whole", operator="between", formula1="0", formula2="3")
    op_validation = DataValidation(type="list", formula1='"A,R,N"')
    rank_validation = DataValidation(type="whole", operator="between", formula1="1", formula2="4")
    ws.add_data_validation(score_validation)
    ws.add_data_validation(op_validation)
    ws.add_data_validation(rank_validation)

    last_row = ws.max_row
    score_validation.add(f"I2:L{last_row}")
    op_validation.add(f"M2:M{last_row}")
    rank_validation.add(f"N2:N{last_row}")

    red_fill = PatternFill("solid", fgColor="F4CCCC")
    green_fill = PatternFill("solid", fgColor="D9EAD3")
    ws.conditional_formatting.add(
        f"I2:L{last_row}",
        CellIsRule(operator="equal", formula=["0"], fill=red_fill),
    )
    ws.conditional_formatting.add(
        f"I2:L{last_row}",
        CellIsRule(operator="equal", formula=["3"], fill=green_fill),
    )

    ws_side = wb.create_sheet("Confronto")
    side_headers = [
        "lex_id", "forma_canonica", "attestazioni",
        "definizione_A", "definizione_B", "definizione_C", "definizione_D",
        "ranking_libero", "commento_generale",
    ]
    ws_side.append(side_headers)
    for lex_id, mapping in assignments.items():
        package = packages[lex_id]
        att_text = "\n".join(
            f"[{a['id']}] {a['text']}" for a in package["attestations"]
        )
        ws_side.append([
            lex_id,
            package["canonical_form"],
            att_text,
            mapping["A"].definition,
            mapping["B"].definition,
            mapping["C"].definition,
            mapping["D"].definition,
            "",
            "",
        ])

    for cell in ws_side[1]:
        cell.font = Font(color="FFFFFF", bold=True)
        cell.fill = header_fill
        cell.alignment = Alignment(horizontal="center", wrap_text=True)
    ws_side["H1"].fill = edit_fill
    ws_side["I1"].fill = edit_fill
    ws_side["H1"].font = Font(color="000000", bold=True)
    ws_side["I1"].font = Font(color="000000", bold=True)
    ws_side.freeze_panes = "A2"
    ws_side.auto_filter.ref = ws_side.dimensions

    for col, width in {
        "A": 14, "B": 24, "C": 65, "D": 55, "E": 55,
        "F": 55, "G": 55, "H": 18, "I": 45,
    }.items():
        ws_side.column_dimensions[col].width = width

    for row in ws_side.iter_rows(min_row=2):
        for cell in row:
            cell.alignment = Alignment(vertical="top", wrap_text=True)

    wb.save(path)


def parse_judge_response(response: str) -> dict[str, Any]:
    def extract_score(label: str) -> int:
        match = re.search(
            rf"(?im)^\s*{re.escape(label)}\s*:\s*([0-3])\b",
            response,
        )
        if not match:
            raise ValueError(f"Campo {label} assente o non valido.")
        return int(match.group(1))

    operational_match = re.search(
        r"(?im)^\s*OPERATIONAL\s*:\s*([ARN])\b",
        response,
    )
    if not operational_match:
        raise ValueError("Campo OPERATIONAL assente o non valido.")

    reason_match = re.search(
        r"(?im)^\s*REASON\s*:\s*(.+?)\s*$",
        response,
    )
    reason = normalize_space(reason_match.group(1)) if reason_match else ""

    return {
        "semantic": extract_score("SEMANTIC"),
        "attestation": extract_score("ATTESTATION"),
        "lexicographic": extract_score("LEXICOGRAPHIC"),
        "supported": extract_score("SUPPORTED"),
        "operational": operational_match.group(1).upper(),
        "reason": reason,
    }

def render_judge_prompt(
    package: Mapping[str, Any],
    definition: str,
) -> str:
    return JUDGE_PROMPT.format(
        canonical_form=package["canonical_form"],
        attestations=render_attestations(package),
        definition=definition or "[definizione assente]",
    )

def run_llm_judge(
    *,
    judge_model: str,
    assignments: Mapping[str, Mapping[str, EntryResult]],
    packages: Mapping[str, Mapping[str, Any]],
    output_dir: Path,
    ollama_url: str,
    ollama_timeout: int,
    temperature: float,
    seed: int | None,
    num_ctx: int,
    num_predict: int,
) -> None:
   

    judge_dir = output_dir / f"judge-{safe_filename(judge_model)}"
    prompts_dir = judge_dir / "prompts"
    responses_dir = judge_dir / "responses"

    prompts_dir.mkdir(parents=True, exist_ok=True)
    responses_dir.mkdir(parents=True, exist_ok=True)

    client = OllamaClient(
        ollama_url,
        judge_model,
        ollama_timeout,
        temperature,
        seed,
        num_ctx,
        num_predict,
    )
    client.healthcheck()

    output_rows: list[dict[str, Any]] = []

    total_entries = len(assignments)
    total_candidates = total_entries * 4
    candidate_counter = 0

    for entry_index, lex_id in enumerate(sorted(assignments), start=1):
        package = packages[lex_id]
        candidates = assignments[lex_id]

        logging.info(
            "[JUDGE %s | voce %d/%d] %s — %s",
            judge_model,
            entry_index,
            total_entries,
            lex_id,
            package["canonical_form"],
        )

        for candidate in ("A", "B", "C", "D"):
            candidate_counter += 1

            candidate_result = candidates[candidate]
            definition = candidate_result.definition or "[definizione assente]"

            logging.info(
                "[JUDGE %s | candidata %d/%d] %s — candidata %s",
                judge_model,
                candidate_counter,
                total_candidates,
                lex_id,
                candidate,
            )

            prompt = render_judge_prompt(
                package=package,
                definition=definition,
            )

            file_stem = (
                f"{safe_filename(lex_id)}_"
                f"candidate-{candidate}"
            )

            prompt_path = prompts_dir / f"{file_stem}.txt"
            response_path = responses_dir / f"{file_stem}.txt"

            prompt_path.write_text(
                f"SYSTEM PROMPT\n"
                f"=============\n"
                f"{JUDGE_SYSTEM}\n\n"
                f"USER PROMPT\n"
                f"===========\n"
                f"{prompt}\n",
                encoding="utf-8",
            )

            start = time.perf_counter()
            raw_response = ""
            error_message = ""

            evaluation: dict[str, Any] = {}

            try:
                raw_prompt = (
                        JUDGE_SYSTEM.strip()
                        + "\n\n"
                        + prompt.strip()
                        + "\n\nRisposta:\n"
                )

                raw_response = client.chat_text(
                    system=JUDGE_SYSTEM,
                    prompt=prompt,
                )
                print("=" * 80)
                print(raw_response)
                print("=" * 80)

                evaluation = parse_judge_response(raw_response)

            except OllamaUnavailableError:
                logging.error("Ollama non disponibile durante il giudizio di %s.", lex_id)
                raise
            except Exception as exc:
                logging.error(
                    "Errore del giudice per %s, candidata %s: %s",
                    lex_id,
                    candidate,
                    exc,
                )
                error_message = str(exc)

            elapsed = time.perf_counter() - start

            response_path.write_text(
                raw_response or f"ERROR: {error_message}\n",
                encoding="utf-8",
            )

            semantic = evaluation.get("semantic")
            attestation = evaluation.get("attestation")
            lexicographic = evaluation.get("lexicographic")
            supported = evaluation.get("supported")

            # Calcolo deterministico del punteggio aggregato.
            if all(
                isinstance(value, int)
                for value in (
                    semantic,
                    attestation,
                    lexicographic,
                    supported,
                )
            ):
                total_score = (
                    semantic
                    + attestation
                    + lexicographic
                    + supported
                )
            else:
                total_score = None

            output_rows.append({
                "lex_id": lex_id,
                "canonical_form": package["canonical_form"],
                "candidate": candidate,
                "definition": definition,
                "semantic_0_3": semantic,
                "attestation_0_3": attestation,
                "lexicographic_0_3": lexicographic,
                "supported_0_3": supported,
                "total_score_0_12": total_score,
                "operational_A_R_N": evaluation.get(
                    "operational",
                    "",
                ),
                "reason": evaluation.get("reason", ""),
                "source_model": candidate_result.model,
                "judge_model": judge_model,
                "judge_prompt_version": JUDGE_PROMPT_VERSION,
                "elapsed_seconds_candidate": round(elapsed, 4),
                "prompt_file": str(prompt_path),
                "response_file": str(response_path),
                "error": error_message,
            })

    fields = [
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
        "judge_model",
        "judge_prompt_version",
        "elapsed_seconds_candidate",
        "prompt_file",
        "response_file",
        "error",
    ]

    output_path = judge_dir / "judge_evaluation.csv"

    with output_path.open(
        "w",
        encoding="utf-8",
        newline="",
    ) as stream:
        writer = csv.DictWriter(
            stream,
            fieldnames=fields,
        )
        writer.writeheader()
        writer.writerows(output_rows)

    successful = sum(
        not row["error"]
        and row["total_score_0_12"] is not None
        for row in output_rows
    )
    failed = len(output_rows) - successful

    logging.info(
        "Valutazione del judge completata: "
        "%d candidate valide, %d fallite. File: %s",
        successful,
        failed,
        output_path,
    )
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description=(
            "Genera definizioni FormulaIT con modelli Ollama, prepara una "
            "valutazione umana cieca e, facoltativamente, esegue un quinto LLM judge."
        )
    )
    p.add_argument("--input-ttl", required=True, type=Path)
    p.add_argument("--mode", choices=["test", "full"], default="test")
    p.add_argument("--models", nargs="+", default=["qwen3:8b"])
    p.add_argument("--output-dir", type=Path, default=Path("llm_definition_output"))
    p.add_argument("--run-name", default=None)
    p.add_argument(
        "--no-resume",
        action="store_true",
        help="Rigenera tutte le voci ignorando i checkpoint esistenti.",
    )
    p.add_argument("--prompt-dir", type=Path, default=Path("llm_prompts"))

    p.add_argument("--limit", type=int, default=15)
    p.add_argument(
        "--selection",
        choices=["random", "diverse-random", "first"],
        default="diverse-random",
        help=(
            "Metodo di selezione in modalità test. 'diverse-random' estrae casualmente "
            "voci con attestazioni reali mantenendo una quota per fonte."
        ),
    )
    p.add_argument(
        "--selection-seed",
        type=int,
        default=2026,
        help="Seed riproducibile per il campionamento casuale delle voci.",
    )
    p.add_argument("--per-source", type=int, default=3)
    p.add_argument(
        "--source-order",
        nargs="+",
        default=["PARSEME", "MWE_Annotation_ITA", "CombiNet", "MGLF", "ICW"],
    )
    p.add_argument("--entry-id", dest="entry_ids", action="append", default=[])
    p.add_argument(
        "--entry-file",
        type=Path,
        default=None,
        help="TXT con un lex_id per riga oppure CSV con colonna lex_id. Sovrascrive la selezione automatica.",
    )

    p.add_argument("--max-attestations", type=int, default=6)
    p.add_argument("--max-attestation-chars", type=int, default=600)

    p.add_argument("--ollama-url", default="http://localhost:11434")
    p.add_argument("--ollama-timeout", type=int, default=900)
    p.add_argument("--ollama-retries", type=int, default=4,
                   help="Tentativi per richiesta in caso di disconnessione/5xx.")
    p.add_argument("--ollama-server-wait", type=int, default=180,
                   help="Secondi di attesa del ritorno del server dopo un crash.")
    p.add_argument("--ollama-keep-alive", default="30m",
                   help="Quanto tenere il modello caricato (es. 30m, 1h).")
    p.add_argument("--temperature", type=float, default=0.1)
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--num-ctx", type=int, default=4096)
    p.add_argument("--num-predict", type=int, default=220)

    p.add_argument(
        "--prepare-evaluation",
        action="store_true",
        help="Produce human_evaluation.xlsx e blind_key.csv.",
    )
    p.add_argument("--evaluation-seed", type=int, default=2026)
    p.add_argument(
        "--judge-model",
        default=None,
        help="Quinto modello Ollama usato come giudice cieco, es. deepseek-r1:14b.",
    )
    p.add_argument("--judge-temperature", type=float, default=0.0)
    p.add_argument("--judge-num-predict", type=int, default=250)

    p.add_argument("--ontology-base", default=str(DEFAULT_FO))
    p.add_argument("--resource-base", default=str(DEFAULT_RES))
    p.add_argument("--enrichment-base", default=str(DEFAULT_ENRICHMENT))
    p.add_argument("--log-level", default="INFO")
    return p


def main() -> None:
    args = build_parser().parse_args()
    logging.basicConfig(
        level=getattr(logging, args.log_level.upper(), logging.INFO),
        format="%(levelname)s: %(message)s",
    )

    if args.limit <= 0 or args.per_source <= 0:
        raise SystemExit("--limit e --per-source devono essere maggiori di zero.")
    if args.max_attestations <= 0 or args.max_attestation_chars <= 0:
        raise SystemExit("--max-attestations e --max-attestation-chars devono essere maggiori di zero.")
    if args.num_ctx <= 0 or args.num_predict <= 0:
        raise SystemExit("--num-ctx e --num-predict devono essere maggiori di zero.")
    if not args.input_ttl.exists():
        raise SystemExit(f"File di input non trovato: {args.input_ttl}")

    if args.prepare_evaluation or args.judge_model:
        raise SystemExit(
            "In questo esperimento --prepare-evaluation e --judge-model non vanno "
            "usati: la valutazione cieca è impostata per quattro generatori, "
            "non per otto combinazioni modello-condizione."
        )
    if (args.prepare_evaluation or args.judge_model) and len(args.models) != 4:
        raise SystemExit(
            "Per la valutazione cieca servono esattamente quattro modelli in --models."
        )
    if args.judge_model and args.judge_model in args.models:
        raise SystemExit(
            "Il modello giudice deve essere esterno ai quattro modelli valutati."
        )

    seed = None if args.seed < 0 else args.seed
    fo = Namespace(args.ontology_base)
    res = Namespace(args.resource_base)
    enrichment_ns = Namespace(args.enrichment_base)

    source_graph = Graph()
    source_graph.parse(args.input_ttl, format="turtle")
    bind_namespaces(source_graph, fo, res, enrichment_ns)

    entries = select_entries(
        source_graph,
        fo,
        args.mode,
        args.limit,
        args.entry_ids,
        args.entry_file,
        args.selection,
        args.source_order,
        args.per_source,
        args.selection_seed,
    )
    if not entries:
        raise SystemExit("Nessuna entrata con attestazioni reali è stata selezionata.")
    if len(entries) != 125:
        raise SystemExit(
            f"Campione errato: attese 125 voci, trovate {len(entries)}."
        )

    save_prompt_templates(args.prompt_dir)

    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    run_name = safe_filename(args.run_name) if args.run_name else f"{args.mode}-{timestamp}"
    run_dir = args.output_dir / run_name
    run_dir.mkdir(parents=True, exist_ok=True)

    (run_dir / "selected_entries.txt").write_text(
        "\n".join(local_name(str(entry)) for entry in entries) + "\n",
        encoding="utf-8",
    )

    logging.info("Modalità %s: selezionate %d voci.", args.mode, len(entries))
    try:
        _run(args, entries, source_graph, fo, res, enrichment_ns, seed, run_dir)
    except OllamaUnavailableError as exc:
        raise SystemExit(f"\nINTERROTTO: {exc}")


def _run(args, entries, source_graph, fo, res, enrichment_ns, seed, run_dir) -> None:

    summaries: list[dict[str, Any]] = []
    results_by_model: dict[str, list[EntryResult]] = {}

    OllamaClient.max_retries = max(1, args.ollama_retries)
    OllamaClient.server_wait = max(5, args.ollama_server_wait)
    OllamaClient.keep_alive = args.ollama_keep_alive

    for model in args.models:
        for condition in ("with_attestations", "without_attestations"):
            logging.info(
                "Avvio modello %s — condizione %s",
                model,
                condition,
            )
            summary, rows = process_model(
                source_graph=source_graph,
                entries=entries,
                model=model,
                mode=args.mode,
                condition=condition,
                resume=not args.no_resume,
                output_dir=run_dir,
                fo=fo,
                res=res,
                enrichment_ns=enrichment_ns,
                ollama_url=args.ollama_url,
                ollama_timeout=args.ollama_timeout,
                temperature=args.temperature,
                seed=seed,
                num_ctx=args.num_ctx,
                num_predict=args.num_predict,
                max_attestations=args.max_attestations,
                max_attestation_chars=args.max_attestation_chars,
            )
            summaries.append(summary)
            results_by_model[f"{model}::{condition}"] = rows
        unload_model(args.ollama_url, model)  # libera VRAM prima del modello successivo

    write_benchmark_summary(
        run_dir / "benchmark_summary.csv",
        summaries,
    )

    if args.prepare_evaluation or args.judge_model:
        assignments, key_rows = make_blind_assignments(
            results_by_model, args.models, args.evaluation_seed
        )
        packages = package_lookup(
            source_graph,
            entries,
            fo,
            args.max_attestations,
            args.max_attestation_chars,
        )
        write_blind_key(run_dir / "blind_key.csv", key_rows)

        if args.prepare_evaluation:
            create_human_evaluation_workbook(
                run_dir / "human_evaluation.xlsx",
                assignments,
                packages,
            )

        if args.judge_model:
            run_llm_judge(
                judge_model=args.judge_model,
                assignments=assignments,
                packages=packages,
                output_dir=run_dir,
                ollama_url=args.ollama_url,
                ollama_timeout=args.ollama_timeout,
                temperature=args.judge_temperature,
                seed=seed,
                num_ctx=args.num_ctx,
                num_predict=args.judge_num_predict,
            )

    logging.info("Esecuzione completata. Cartella: %s", run_dir)


if __name__ == "__main__":
    main()
