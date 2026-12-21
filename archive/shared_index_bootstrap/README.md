# Archived Shared-Index Bootstrap Summaries

This directory preserves the derived analysis outputs produced before switching `analyze.py`'s canonical `paired_bootstrap_geomean_ci` method from shared-index resampling (one repetition index drawn across all workloads simultaneously) to workload-stratified paired bootstrap resampling (repetition indices drawn independently within each workload while preserving `(numerator, denominator)` pairing).

No raw benchmark measurements (`results/raw/`, `validation/session_a/raw/`, `validation/session_b/raw/`, `validation/baseline/`, `validation/telemetry/`) were altered. Point estimates are identical before and after the change; only aggregate geometric mean confidence interval endpoints changed.
