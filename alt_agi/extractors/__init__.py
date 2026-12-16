"""LLM extractor layer — schema-constrained classification of point-in-time text.

Outputs are research FEATURES with full provenance (extractor_runs table), shadow
only until promoted per docs/concepts/extractors.md. Never on the order path.

Modules:
  schemas        typed inputs/outputs (extra=forbid)
  sanitize       untrusted-text handling, credibility tiers, citation checks
  tasks          versioned prompt templates + output schemas, point-in-time input builder
  backends       OpenAI-compatible, Nemotron Decision, recorded-replay backends
  extractor      validated, repair-once, recorded runs
  recorder/store provenance persistence (migration 6)
  pipeline_hook  shadow annotation of deterministic catalyst items
  evaluation     labelled-dataset harness (accuracy, calibration, injection rate)
"""
