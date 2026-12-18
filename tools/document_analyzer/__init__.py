"""Offline, standard-library-only local document analyzer (stage 5).

The analyzer discovers documents read-only, draws a reproducible stratified
sample, parses supported formats without executing macros/scripts or loading
external resources, runs a fixed trial chunking measurement, extrapolates to
the enterprise-provided full corpus range and emits a versioned
``DocumentProfile`` JSON document.

Public entry points:
    ``config.resolve_config`` -> validated ``AnalyzerConfig``
    ``profile_builder.analyze`` -> ``(profile_dict, summary_dict)``
"""

from .profile_builder import analyze

__all__ = ["analyze"]
