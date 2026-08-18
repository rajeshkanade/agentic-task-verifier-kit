"""Helpers for reading WAL-1 containers and emitting the canonical answer.

This package handles the mechanical parts of the format described in
``/app/spec/wal_spec.md`` — framing, CRC validation and canonical serialisation —
so that solving the task is about the visibility rules rather than about byte
wrangling. The visibility rules themselves are deliberately not implemented here.
"""

from .reader import Record, canonical_bytes, canonical_digest, read_log

__all__ = ["Record", "canonical_bytes", "canonical_digest", "read_log"]
