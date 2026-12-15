"""Optionele offline ontwikkelproef met de officiële EU- en NL-vormen."""

import argparse
import json
import socket
from pathlib import Path
from unittest.mock import patch

from waterlagen._filesystem import sha256_file
from wswo_lagen.publication_metadata import _CONTEXT
from wswo_lagen.publication_provenance import read_publication_json

SHAPES = {
    "dcat-ap-nl-SHACL.ttl": "bde0965ce8c0a97be3cf236dbe55b174d7d9b3646d08575edd6310a397c4e655",
    "dcat-ap-nl-SHACL-klassebereik.ttl": "76c468806b18287a3fd153902f3c9fab6979b1698ea7fd9f1ae0a7ae17fc9974",
    "dcat-ap-nl-SHACL-klassebereik-codelijsten.ttl": "55729a634d00820debee78f60d5ff6e4beb5cff99fa1544b2de2add38caa6a4d",
    "shapes.ttl": "1a033f9936fc3ba3eae1107c398ff8664f4475046bf185132b8097b45aaf7715",
    "range.ttl": "24d3bfd0fa17a3d0e877c9ebb91c8174124e5038538e1bf081b2cb679ad0f1b2",
    "mdr-vocabularies.shape.ttl": "5e9a0969bfc18e142dfd2884a61c394022dea7f26e986740cee58fc98d150467",
}


def _reject_nested_contexts(value: object) -> None:
    if isinstance(value, dict):
        if "@context" in value or "@import" in value:
            raise ValueError("Het record bevat een geneste of externe context.")
        for child in value.values():
            _reject_nested_contexts(child)
    elif isinstance(value, list):
        for child in value:
            _reject_nested_contexts(child)


def main() -> None:
    from pyshacl import validate
    from rdflib import RDF, Graph, Namespace

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--shapes", required=True, type=Path)
    parser.add_argument("records", nargs="+", type=Path)
    args = parser.parse_args()
    dct = Namespace("http://purl.org/dc/terms/")
    dcat = Namespace("http://www.w3.org/ns/dcat#")
    sh = Namespace("http://www.w3.org/ns/shacl#")
    with patch.object(
        socket.socket, "connect", side_effect=AssertionError("Geen netwerk")
    ):
        shapes = Graph()
        for name, digest in SHAPES.items():
            path = args.shapes / name
            if sha256_file(path) != digest:
                raise ValueError(f"SHA-256 van {name} wijkt af.")
            shapes.parse(path, format="turtle")
        for path in args.records:
            payload = read_publication_json(path)
            if not isinstance(payload, dict) or payload.get("@context") != _CONTEXT:
                raise ValueError(f"Onbekende context: {path.name}")
            _reject_nested_contexts(
                {key: value for key, value in payload.items() if key != "@context"}
            )
            graph = Graph().parse(data=json.dumps(payload), format="json-ld")

            def conforms(graph):
                return validate(
                    graph,
                    shacl_graph=shapes,
                    inference="none",
                    do_owl_imports=False,
                    allow_warnings=True,
                )

            valid, report, detail = conforms(graph)
            if not valid:
                raise ValueError(detail)
            datasets = set(graph.subjects(RDF.type, dcat.Dataset))
            if len(datasets) != 1:
                raise ValueError("Er wordt precies één dataset verwacht.")
            dataset = next(iter(datasets))
            for predicate in (
                dct.identifier,
                dct.title,
                dct.description,
                dct.accessRights,
                dct.creator,
                dct.publisher,
                dcat.contactPoint,
                dcat.theme,
            ):
                removed = tuple(graph.triples((dataset, predicate, None)))
                graph.remove((dataset, predicate, None))
                if not removed or conforms(graph)[0]:
                    raise ValueError(f"Verwijderen van {predicate} is niet afgekeurd.")
                for triple in removed:
                    graph.add(triple)
            warnings = len(set(report.subjects(sh.resultSeverity, sh.Warning)))
            print(
                f"{path}: conform, {warnings} waarschuwing(en), 8 negatieve proeven geslaagd"
            )


if __name__ == "__main__":
    main()
