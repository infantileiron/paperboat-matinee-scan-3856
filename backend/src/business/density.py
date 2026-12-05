from dataclasses import dataclass

import numpy as np
from sklearn.neighbors import LocalOutlierFactor
from sklearn.preprocessing import RobustScaler

from .windows import measurements, partition

FEATURE_NAMES = ("camera_p90_ms", "ack_p90_ms", "retry_share")


@dataclass
class Baseline:
    scaler: RobustScaler
    estimator: LocalOutlierFactor
    threshold: float
    detail: dict

    def score(self, row):
        transformed = self.scaler.transform([measurements(row)])
        return float(self.estimator.score_samples(transformed)[0]), transformed[0]


def fit_baseline(rows, tail_fraction):
    fitting, calibration = partition(rows)
    if len(fitting) < 24 or len(calibration) < 12:
        return None
    train = np.array([measurements(row) for row in fitting])
    validate = np.array([measurements(row) for row in calibration])
    scaler = RobustScaler(quantile_range=(10, 90)).fit(train)
    # Bound the scales by the scanner's practical measurement resolution.
    scaler.scale_ = np.maximum(scaler.scale_, np.array([10.0, 10.0, 0.015]))
    estimator = LocalOutlierFactor(n_neighbors=min(12, len(fitting) - 1), novelty=True, n_jobs=1)
    estimator.fit(scaler.transform(train))
    threshold = float(np.quantile(estimator.score_samples(scaler.transform(validate)), tail_fraction))
    return Baseline(scaler, estimator, threshold, {
        "fit_windows": len(fitting), "calibration_windows": len(calibration),
        "calibration_shows": len({row["performance"] for row in calibration}),
        "score_cutoff": round(threshold, 4),
        "reference_medians": {field: round(float(scaler.center_[i]), 4) for i, field in enumerate(FEATURE_NAMES)},
    })
