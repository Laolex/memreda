"""Pure evaluation domain: metrics, strata, bootstrap, comparison, rolling origins.

No I/O, no clock, no global randomness. Depends on ``memreda.forecasting.api`` and ``core`` only
(ADR 0006): it never imports ingestion or catalog and never writes forecasts.
"""
