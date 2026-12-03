"""Deep-learning built-in models ported from usfds-experiments (ISS-068).

Artifacts use the `frame_model_joblib` contract: `model.joblib` holds a `FrameScoringModel` that
receives the full FEATURE_ENGINEERED frame (identifiers kept) and owns its own preprocessing.
Torch is imported lazily; nothing here is imported by the catalog or the trainer factory.
"""
