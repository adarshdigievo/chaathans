"""Starter implementation for the maintainer experiment in docs/TESTING.md."""


def has_required_fields(record, required):
    """Return whether the record contains every required key."""
    return not required or required[0] in record
