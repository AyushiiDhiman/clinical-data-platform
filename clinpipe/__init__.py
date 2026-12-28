"""clinpipe: a small, privacy-first clinical data pipeline.

raw CSVs -> staging -> normalization (with reject ledger) -> pseudonymization +
date shifting -> one DuckDB store -> a small-cell-suppressing, differencing-aware
counting API.
"""
__version__ = "1.0.0"
