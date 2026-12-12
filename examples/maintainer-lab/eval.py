"""Measure the example project's required-field check without network access."""

import json

from required_fields import has_required_fields

cases = [
    ({}, [], True),
    ({"name": "catalog"}, ["name"], True),
    ({}, ["name"], False),
    ({"name": "catalog"}, ["name", "version"], False),
]
correct = sum(has_required_fields(record, keys) == expected for record, keys, expected in cases)
print(json.dumps({"correct": correct, "cases": len(cases)}))
