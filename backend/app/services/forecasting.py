"""Deterministic forecasting pipeline with stationary features and conformal bounds."""

from dataclasses import dataclass

import numpy as np
from sklearn.ensemble import RandomForestRegressor
from sklearn.linear_model import LinearRegression
from sklearn.metrics import mean_absolute_error, root_mean_squared_error

STATIONARY_FEATURES: tuple[str, ...] = (
    "last",
    "rolling_mean",
    "rolling_std",
    "delta_1",
    "local_slope",
)


@dataclass(frozen=True)
class ForecastResult:
    """One model forecast with out-of-sample error and empirical coverage."""

    prediction: float
    lower: float
    upper: float
    confidence: float
    model_name: str
    mae: float
    rmse: float = 0.0
    coverage: float = 0.0
    feature_names: tuple[str, ...] = STATIONARY_FEATURES


def _clip_value(value: float, min_value: float, max_value: float | None) -> float:
    bounded = max(min_value, value)
    if max_value is not None:
        bounded = min(max_value, bounded)
    return bounded


def _extract_features(segment: np.ndarray) -> list[float]:
    last_val = float(segment[-1])
    prev_val = float(segment[-2]) if segment.size >= 2 else last_val
    delta_1 = last_val - prev_val
    local_slope = (last_val - float(segment[0])) / max(segment.size - 1, 1)
    return [
        last_val,
        float(segment.mean()),
        float(segment.std()),
        delta_1,
        local_slope,
    ]


def forecast_series(
    values: list[float],
    horizon: int = 5,
    seed: int = 42,
    *,
    min_value: float = 0.0,
    max_value: float | None = None,
) -> ForecastResult:
    """Forecast a bounded series using stationary local features and step-delta targets."""
    clean = np.asarray(
        [float(value) for value in values if np.isfinite(value)],
        dtype=float,
    )
    if clean.size == 0:
        clean = np.asarray([0.0])

    min_floor = 0.02 if max_value == 1.0 else 0.5
    if clean.size < 6:
        prediction = _clip_value(float(clean[-1]), min_value, max_value)
        spread = max(abs(prediction) * 0.2, 0.08 if max_value == 1.0 else 1.0)
        return ForecastResult(
            prediction=round(prediction, 4),
            lower=round(_clip_value(prediction - spread, min_value, max_value), 4),
            upper=round(_clip_value(prediction + spread, min_value, max_value), 4),
            confidence=0.45,
            model_name="last_value",
            mae=round(spread, 4),
            rmse=round(spread, 4),
            coverage=0.5,
        )

    window = min(6, max(3, clean.size // 4))
    features: list[list[float]] = []
    target_deltas: list[float] = []
    target_levels: list[float] = []
    prev_levels: list[float] = []
    for index in range(window, clean.size):
        segment = clean[index - window : index]
        features.append(_extract_features(segment))
        prev_val = float(segment[-1])
        next_val = float(clean[index])
        prev_levels.append(prev_val)
        target_levels.append(next_val)
        target_deltas.append(next_val - prev_val)

    split = max(1, int(len(features) * 0.8))
    train_x = np.asarray(features[:split])
    train_deltas = np.asarray(target_deltas[:split])
    test_x = np.asarray(features[split:] or features[-1:])
    test_prev = np.asarray(prev_levels[split:] or prev_levels[-1:])
    test_y = np.asarray(target_levels[split:] or target_levels[-1:])

    use_rf = clean.size >= 24 and len(train_x) >= 8

    def _build_model() -> RandomForestRegressor | LinearRegression:
        if use_rf:
            return RandomForestRegressor(
                n_estimators=60,
                max_depth=6,
                random_state=seed,
                n_jobs=1,
            )
        return LinearRegression()

    model_name = "random_forest" if use_rf else "linear_regression"
    eval_model = _build_model()
    eval_model.fit(train_x, train_deltas)
    pred_test_deltas = eval_model.predict(test_x)
    validation = np.asarray(
        [
            _clip_value(float(base + delta), min_value, max_value)
            for base, delta in zip(test_prev, pred_test_deltas, strict=True)
        ],
        dtype=float,
    )
    mae = float(mean_absolute_error(test_y, validation))
    rmse = float(root_mean_squared_error(test_y, validation))
    abs_residuals = np.abs(test_y - validation)
    conformal_quantile = (
        float(np.quantile(abs_residuals, 0.9)) if abs_residuals.size >= 3 else mae * 1.96
    )

    # Fit on the complete stationary window for the forward multi-step rollout.
    full_model = _build_model()
    full_model.fit(np.asarray(features), np.asarray(target_deltas))

    rolling = clean[-window:].copy()
    predicted = float(rolling[-1])
    for _ in range(max(1, horizon)):
        next_features = np.asarray([_extract_features(rolling)])
        delta_pred = float(full_model.predict(next_features)[0])
        predicted = _clip_value(float(rolling[-1]) + delta_pred, min_value, max_value)
        rolling = np.append(rolling[1:], predicted)

    base_spread = max(conformal_quantile, mae * 1.96, abs(predicted) * 0.06, min_floor)
    spread = base_spread * (1.0 + 0.08 * max(0, horizon - 1))
    coverage = (
        float(np.mean(abs_residuals <= base_spread)) if abs_residuals.size else 0.0
    )
    scale = max(abs(float(clean.mean())), 0.1 if max_value == 1.0 else 1.0)
    confidence = max(0.5, min(0.96, 1.0 - mae / scale))
    return ForecastResult(
        prediction=round(predicted, 4),
        lower=round(_clip_value(predicted - spread, min_value, max_value), 4),
        upper=round(_clip_value(predicted + spread, min_value, max_value), 4),
        confidence=round(confidence, 4),
        model_name=model_name,
        mae=round(mae, 4),
        rmse=round(rmse, 4),
        coverage=round(coverage, 4),
    )
