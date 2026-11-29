"""Durable SQLite persistence for jobs, results, skipped checks, events and dataset versions.

Framework-neutral: nothing here imports FastAPI. See ``database`` (connections, transactions),
``migrations`` (schema versions), ``repository`` (typed queries), ``recorder`` (batched writes
for live jobs) and ``retention`` (limits and cleanup policy).
"""
