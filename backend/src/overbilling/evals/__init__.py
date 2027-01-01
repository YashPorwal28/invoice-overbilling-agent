"""Scoring the checker variants against the planted errors."""

from decimal import Decimal

# here rather than in run.py so that the command line can state it without loading the pipeline
DEFAULT_CAP_USD = Decimal(8)
