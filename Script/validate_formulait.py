#!/usr/bin/env python3
"""Validazione strutturale RDF + SHACL del grafo Turtle di Formula-IT.

Dipendenze: pip install rdflib pyshacl

Esempio:
  python validate_formulait.py formulait.ttl
  python validate_formulait.py formulait.ttl --report rdf-validation-report.csv

Il file Turtle viene letto soltanto; non viene modificato.
Exit code: 0 = nessun ERROR; 1 = errori di validazione; 2 = errore di esecuzione.
"""
from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path
from typing import Any

from rdflib import Graph, Literal, Namespace, RDF, URIRef
from rdflib.namespace import XSD

try:
    from pyshacl import validate as shacl_validate
except ImportError:
    shacl_validate = None

ONTOLEX = Namespace("http://www.w3.org/ns/lemon/ontolex#")
DECOMP = Namespace("http://www.w3.org/ns/lemon/decomp#")
FRAC = Namespace("http://www.w3.org/ns/lemon/frac#")
DEFAULT_ONTOLOGY_BASE = "https://w3id.org/formulait/ontology/"
DEFAULT_RESOURCE_BASE = "https://w3id.org/formulait/resource/"
SH = Namespace("http://www.w3.org/ns/shacl#")


def lname(node: Any) -> str:
    return str(node).rsplit("/", 1)[-1].rsplit("#", 1)[-1]


def finding(rows, level, severity, entity, code, message):
    rows.append({
        "level": level, "severity": severity, "entity": str(entity),
        "code": code, "message": message,
    })


def build_shapes(ontology_base: str) -> Graph:
    """SHACL shapes allineate alle classi/proprietà emesse dal convertitore."""
    fo = Namespace(ontology_base)
    sg = Graph()
    sg.bind("sh", SH)
    sg.bind("ontolex", ONTOLEX)
    sg.bind("decomp", DECOMP)
    sg.bind("frac", FRAC)
    sg.bind("formulait-ont", fo)
    sg.bind("xsd", XSD)

    entry = URIRef(ontology_base.rstrip("/") + "/shapes/LexicalEntryShape")
    sg.add((entry, RDF.type, SH.NodeShape))
    sg.add((entry, SH.targetClass, ONTOLEX.MultiwordExpression))

    p = URIRef(str(entry) + "/canonicalForm")
    sg.add((entry, SH.property, p))
    sg.add((p, SH.path, ONTOLEX.canonicalForm))
    sg.add((p, SH.minCount, Literal(1)))
    sg.add((p, SH.maxCount, Literal(1)))
    sg.add((p, SH.nodeKind, SH.IRI))

    p = URIRef(str(entry) + "/sense")
    sg.add((entry, SH.property, p))
    sg.add((p, SH.path, ONTOLEX.sense))
    sg.add((p, SH.minCount, Literal(1)))
    sg.add((p, SH.nodeKind, SH.IRI))

    form = URIRef(ontology_base.rstrip("/") + "/shapes/FormShape")
    sg.add((form, RDF.type, SH.NodeShape))
    sg.add((form, SH.targetClass, ONTOLEX.Form))
    p = URIRef(str(form) + "/writtenRep")
    sg.add((form, SH.property, p))
    sg.add((p, SH.path, ONTOLEX.writtenRep))
    sg.add((p, SH.minCount, Literal(1)))
    sg.add((p, SH.nodeKind, SH.Literal))

    component = URIRef(ontology_base.rstrip("/") + "/shapes/ComponentShape")
    sg.add((component, RDF.type, SH.NodeShape))
    sg.add((component, SH.targetClass, DECOMP.Component))
    p = URIRef(str(component) + "/componentPosition")
    sg.add((component, SH.property, p))
    sg.add((p, SH.path, fo.componentPosition))
    sg.add((p, SH.minCount, Literal(1)))
    sg.add((p, SH.maxCount, Literal(1)))
    sg.add((p, SH.datatype, XSD.positiveInteger))

    att = URIRef(ontology_base.rstrip("/") + "/shapes/AttestationShape")
    sg.add((att, RDF.type, SH.NodeShape))
    sg.add((att, SH.targetClass, FRAC.Attestation))
    for suffix, predicate, nodekind in (
        ("quotedText", FRAC.quotedText, SH.Literal),
        ("observedIn", FRAC.observedIn, SH.IRI),
        ("mweUid", fo.mweUid, SH.Literal),
    ):
        p = URIRef(str(att) + "/" + suffix)
        sg.add((att, SH.property, p))
        sg.add((p, SH.path, predicate))
        sg.add((p, SH.minCount, Literal(1)))
        sg.add((p, SH.nodeKind, nodekind))

    occurrence = URIRef(ontology_base.rstrip("/") + "/shapes/ComponentOccurrenceShape")
    sg.add((occurrence, RDF.type, SH.NodeShape))
    sg.add((occurrence, SH.targetClass, fo.ComponentOccurrence))
    p = URIRef(str(occurrence) + "/componentPosition")
    sg.add((occurrence, SH.property, p))
    sg.add((p, SH.path, fo.componentPosition))
    sg.add((p, SH.minCount, Literal(1)))
    sg.add((p, SH.maxCount, Literal(1)))
    sg.add((p, SH.datatype, XSD.positiveInteger))
    return sg


def run_shacl(graph: Graph, ontology_base: str, rows) -> None:
    conforms, report_graph, _ = shacl_validate(
        data_graph=graph,
        shacl_graph=build_shapes(ontology_base),
        inference="none",
        abort_on_first=False,
        allow_infos=True,
        allow_warnings=True,
        meta_shacl=False,
        advanced=False,
    )
    for result in report_graph.subjects(RDF.type, SH.ValidationResult):
        sev_node = report_graph.value(result, SH.resultSeverity)
        sev_name = lname(sev_node) if sev_node else "Violation"
        severity = {"Violation": "ERROR", "Warning": "WARNING", "Info": "INFO"}.get(
            sev_name, "ERROR"
        )
        focus = report_graph.value(result, SH.focusNode) or "(nodo non indicato)"
        path = report_graph.value(result, SH.resultPath)
        message = report_graph.value(result, SH.resultMessage)
        shape = report_graph.value(result, SH.sourceShape)
        finding(
            rows, "SHACL", severity, focus,
            "shacl_" + lname(shape or "constraint"),
            str(message or f"Vincolo SHACL violato; proprietà: {path or 'non specificata'}."),
        )


def check_lexicon(graph: Graph, rows):
    entries = set(graph.subjects(RDF.type, ONTOLEX.LexicalEntry))
    entries |= set(graph.subjects(RDF.type, ONTOLEX.MultiwordExpression))
    for entry in entries:
        if (entry, RDF.type, ONTOLEX.LexicalEntry) not in graph:
            finding(rows, "LEXICAL", "ERROR", entry, "mwe_not_lexical_entry",
                    "MultiwordExpression non tipizzata anche come LexicalEntry.")
        forms = list(graph.objects(entry, ONTOLEX.canonicalForm))
        if len(forms) != 1:
            finding(rows, "LEXICAL", "ERROR", entry, "canonical_form_cardinality",
                    f"Attesa una canonicalForm; trovate {len(forms)}.")
        for form in forms:
            if (form, RDF.type, ONTOLEX.Form) not in graph:
                finding(rows, "LEXICAL", "ERROR", form, "canonical_form_not_typed",
                        "La canonicalForm non è tipizzata ontolex:Form.")
            if not list(graph.objects(form, ONTOLEX.writtenRep)):
                finding(rows, "LEXICAL", "ERROR", form, "missing_written_rep",
                        "La forma non possiede ontolex:writtenRep.")
        senses = list(graph.objects(entry, ONTOLEX.sense))
        if not senses:
            finding(rows, "LEXICAL", "ERROR", entry, "missing_lexical_sense",
                    "Entrata senza collegamento ontolex:sense.")
        for sense in senses:
            if (sense, RDF.type, ONTOLEX.LexicalSense) not in graph:
                finding(rows, "LEXICAL", "ERROR", sense, "sense_not_typed",
                        "Risorsa collegata come sense non tipizzata ontolex:LexicalSense.")

    for form in graph.subjects(RDF.type, ONTOLEX.Form):
        if not list(graph.subjects(ONTOLEX.canonicalForm, form)) and not list(
            graph.subjects(ONTOLEX.otherForm, form)
        ):
            finding(rows, "LEXICAL", "WARNING", form, "orphan_form",
                    "Form non collegata come canonicalForm o otherForm.")
    for sense in graph.subjects(RDF.type, ONTOLEX.LexicalSense):
        if not list(graph.subjects(ONTOLEX.sense, sense)):
            finding(rows, "LEXICAL", "WARNING", sense, "orphan_sense",
                    "LexicalSense non collegata a un'entrata.")


def check_components(graph: Graph, ontology_base: str, rows):
    fo = Namespace(ontology_base)
    for entry in graph.subjects(RDF.type, ONTOLEX.LexicalEntry):
        constituents = set(graph.objects(entry, DECOMP.constituent))
        numbered = {}
        for predicate, component in graph.predicate_objects(entry):
            pred = str(predicate)
            if pred.startswith(str(RDF)):
                suffix = pred[len(str(RDF)):]
                if suffix.startswith("_") and suffix[1:].isdigit():
                    numbered.setdefault(int(suffix[1:]), set()).add(component)

        positions_seen = {}
        for component in constituents:
            if (component, RDF.type, DECOMP.Component) not in graph:
                finding(rows, "COMPOSITIONAL", "ERROR", component, "constituent_not_typed",
                        "Oggetto di decomp:constituent non tipizzato decomp:Component.")
            positions = list(graph.objects(component, fo.componentPosition))
            if len(positions) != 1:
                finding(rows, "COMPOSITIONAL", "ERROR", component,
                        "component_position_cardinality",
                        f"Attesa una componentPosition; trovate {len(positions)}.")
                continue
            try:
                pos = int(str(positions[0]))
                if pos <= 0:
                    raise ValueError
            except ValueError:
                finding(rows, "COMPOSITIONAL", "ERROR", component,
                        "invalid_component_position",
                        "componentPosition deve essere un intero positivo.")
                continue
            positions_seen.setdefault(pos, []).append(component)
            if component not in numbered.get(pos, set()):
                finding(rows, "COMPOSITIONAL", "WARNING", component,
                        "rdf_membership_missing_or_inconsistent",
                        f"Manca rdf:_{pos} sull'entrata o la proprietà punta a un'altra risorsa.")

        for pos, components in positions_seen.items():
            if len(components) > 1:
                finding(rows, "COMPOSITIONAL", "ERROR", entry,
                        "duplicate_component_position",
                        f"La posizione {pos} è assegnata a {len(components)} componenti.")

        for pos, members in numbered.items():
            for component in members:
                if component not in constituents:
                    finding(rows, "COMPOSITIONAL", "ERROR", component,
                            "rdf_member_not_constituent",
                            f"rdf:_{pos} punta a una risorsa non dichiarata decomp:constituent.")
                vals = list(graph.objects(component, fo.componentPosition))
                if len(vals) == 1:
                    try:
                        actual = int(str(vals[0]))
                        if actual != pos:
                            finding(rows, "COMPOSITIONAL", "ERROR", component,
                                    "rdf_position_disagreement",
                                    f"rdf:_{pos} non coincide con componentPosition={actual}.")
                    except ValueError:
                        pass
        for component in constituents:
            for target in graph.objects(component, DECOMP.correspondsTo):
                if not isinstance(target, URIRef):
                    finding(rows, "COMPOSITIONAL", "ERROR", component,
                            "invalid_corresponds_to_target",
                            "decomp:correspondsTo deve puntare a un IRI.")


def check_attestations(graph: Graph, ontology_base: str, rows):
    fo = Namespace(ontology_base)
    uid_entries = {}
    for entry, att in graph.subject_objects(FRAC.attestation):
        if (att, RDF.type, FRAC.Attestation) not in graph:
            finding(rows, "ATTESTATION", "ERROR", att, "attestation_not_typed",
                    "Risorsa collegata con frac:attestation non tipizzata frac:Attestation.")
        for uid in graph.objects(att, fo.mweUid):
            uid_entries.setdefault(str(uid), set()).add(entry)

    for uid, entries in uid_entries.items():
        if len(entries) > 1:
            finding(rows, "INTEGRITY", "ERROR", uid, "attestation_uid_multiple_entries",
                    f"Lo stesso mwe_uid è associato a {len(entries)} entrate.")

    for att in graph.subjects(RDF.type, FRAC.Attestation):
        if not list(graph.subjects(FRAC.attestation, att)):
            finding(rows, "ATTESTATION", "WARNING", att, "orphan_attestation",
                    "Attestazione non collegata a un'entrata.")
        for occ in graph.objects(att, fo.componentOccurrence):
            if (occ, RDF.type, fo.ComponentOccurrence) not in graph:
                finding(rows, "ATTESTATION", "ERROR", occ, "occurrence_not_typed",
                        "ComponentOccurrence non tipizzata.")
            realized = list(graph.objects(occ, fo.realizesComponent))
            if len(realized) > 1:
                finding(rows, "ATTESTATION", "WARNING", occ,
                        "occurrence_multiple_realized_components",
                        f"L'occorrenza realizza {len(realized)} componenti.")
            for comp in realized:
                if (comp, RDF.type, DECOMP.Component) not in graph:
                    finding(rows, "ATTESTATION", "ERROR", comp,
                            "realized_component_not_typed",
                            "La componente realizzata non è tipizzata decomp:Component.")


def check_internal_references(graph: Graph, resource_base: str, rows):
    for subject, predicate, obj in graph:
        if isinstance(obj, URIRef) and str(obj).startswith(resource_base):
            if (obj, None, None) not in graph:
                finding(rows, "INTEGRITY", "WARNING", subject,
                        "dangling_internal_reference",
                        f"{predicate} punta a una risorsa interna senza triple descrittive: {obj}.")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Controlli RDFLib e SHACL sul file Turtle Formula-IT."
    )
    parser.add_argument("ttl", type=Path, help="Percorso di formulait.ttl")
    parser.add_argument("--report", type=Path, default=None)
    parser.add_argument("--ontology-base", default=DEFAULT_ONTOLOGY_BASE)
    parser.add_argument("--resource-base", default=DEFAULT_RESOURCE_BASE)
    parser.add_argument("--no-shacl", action="store_true",
                        help="Disabilita SHACL (non consigliato per il controllo completo).")
    args = parser.parse_args()

    if not args.ttl.is_file():
        print(f"ERRORE: file non trovato: {args.ttl}", file=sys.stderr)
        return 2
    if not args.no_shacl and shacl_validate is None:
        print("ERRORE: pySHACL non installato. Eseguire: pip install pyshacl",
              file=sys.stderr)
        return 2

    graph = Graph()
    try:
        graph.parse(args.ttl, format="turtle")
    except Exception as exc:
        print(f"ERRORE di parsing Turtle: {exc}", file=sys.stderr)
        return 2

    rows = []
    check_lexicon(graph, rows)
    check_components(graph, args.ontology_base, rows)
    check_attestations(graph, args.ontology_base, rows)
    check_internal_references(graph, args.resource_base, rows)

    if not args.no_shacl:
        try:
            run_shacl(graph, args.ontology_base, rows)
        except Exception as exc:
            print(f"ERRORE durante SHACL: {exc}", file=sys.stderr)
            return 2

    report = args.report or args.ttl.parent / "rdf-validation-report.csv"
    try:
        with report.open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.DictWriter(
                stream, fieldnames=["level", "severity", "entity", "code", "message"]
            )
            writer.writeheader()
            writer.writerows(rows)
    except OSError as exc:
        print(f"ERRORE scrittura rapporto: {exc}", file=sys.stderr)
        return 2

    counts = {s: sum(r["severity"] == s for r in rows)
              for s in ("ERROR", "WARNING", "INFO")}
    print(f"Grafo: {args.ttl} — {len(graph):,} triple")
    print(f"Esito: {counts['ERROR']} ERROR; {counts['WARNING']} WARNING; {counts['INFO']} INFO")
    print(f"Rapporto: {report}")
    return 1 if counts["ERROR"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
