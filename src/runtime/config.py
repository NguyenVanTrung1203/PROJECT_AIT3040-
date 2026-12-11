"""Fail-closed configuration for the approved S5 academic prototype.

This module resolves operating points only. It does not score risk, decide an
alert, validate runtime inputs, or authorize maritime/production alerts.
"""
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Mapping


AUTHORITY = "S5-D10-TRUNG-ACADEMIC-PROTOTYPE"
FINAL_LOCK_ID = "demo-v1-yanglei-final-20261210"
FINAL_PIN_SHA = "e77a47845a61027ecb38e2b8f870186dd473ddae3a96fff2dcb26db47b371032"
FINAL_THRESHOLDS = {"M5a": Decimal("0.495"), "CV": Decimal("0.555")}


class RuntimeConfigurationError(ValueError):
    """Configuration is invalid; runtime must remain unavailable."""


@dataclass(frozen=True)
class RuntimeConfig:
    package_path: Path
    pin_path: Path
    device: str
    authority: str
    max_vessels: int
    max_concurrency: int
    lock_id: str
    m5a_threshold: Decimal
    cv_threshold: Decimal
    scope: str = "ACADEMIC_PROTOTYPE"
    official_alerts: bool = False


@dataclass(frozen=True)
class ThresholdResult:
    available: bool
    threshold: Decimal | None
    reason: str | None
    authority: str | None = None
    comparator: str | None = None


def _decimal(value: str, name: str) -> Decimal:
    try:
        result = Decimal(value)
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise RuntimeConfigurationError(f"invalid {name}") from exc
    if not result.is_finite():
        raise RuntimeConfigurationError(f"invalid {name}")
    return result


def load_config(env: Mapping[str, str]) -> RuntimeConfig:
    """Read explicit settings; absence is an error, never implicit authority."""
    required = ("AIT3040_MODEL_PACKAGE", "AIT3040_MODEL_MANIFEST_PIN",
                "AIT3040_RUNTIME_DEVICE", "AIT3040_RUNTIME_AUTHORITY",
                "AIT3040_DEMO_MAX_VESSELS", "AIT3040_MAX_CONCURRENCY")
    if any(not env.get(key, "").strip() for key in required):
        raise RuntimeConfigurationError("missing required runtime configuration")
    if env["AIT3040_RUNTIME_AUTHORITY"] != AUTHORITY:
        raise RuntimeConfigurationError("missing or invalid prototype authority")
    if env["AIT3040_RUNTIME_DEVICE"] not in ("cpu", "cuda"):
        raise RuntimeConfigurationError("explicit cpu or cuda device required")
    if env.get("AIT3040_OFFICIAL_ALERTS", "false") != "false":
        raise RuntimeConfigurationError("official alerts are not authorized")
    if env.get("AIT3040_RUNTIME_SCOPE", "ACADEMIC_PROTOTYPE") != "ACADEMIC_PROTOTYPE":
        raise RuntimeConfigurationError("invalid runtime scope")
    lock_id = env.get("AIT3040_MODEL_LOCK_ID", FINAL_LOCK_ID)
    if lock_id != FINAL_LOCK_ID:
        raise RuntimeConfigurationError("invalid lock identity")
    points = FINAL_THRESHOLDS
    try:
        vessel_text = env["AIT3040_DEMO_MAX_VESSELS"]
        concurrency_text = env["AIT3040_MAX_CONCURRENCY"]
        if not vessel_text.isascii() or not vessel_text.isdecimal() or not concurrency_text.isascii() or not concurrency_text.isdecimal():
            raise ValueError("expected positive integers")
        vessels, concurrency = int(vessel_text), int(concurrency_text)
    except (ValueError, TypeError) as exc:
        raise RuntimeConfigurationError("invalid resource bounds") from exc
    if vessels < 2 or concurrency < 1:
        raise RuntimeConfigurationError("resource bounds outside allowed limits")
    m5a = _decimal(env.get("AIT3040_M5A_THRESHOLD", str(points['M5a'])), "M5a threshold")
    cv = _decimal(env.get("AIT3040_CV_THRESHOLD", str(points['CV'])), "CV threshold")
    if m5a != points["M5a"] or cv != points["CV"]:
        raise RuntimeConfigurationError("threshold does not match approved operating point")
    root = Path(__file__).resolve().parents[2]
    package = Path(env["AIT3040_MODEL_PACKAGE"]).expanduser()
    pin = Path(env["AIT3040_MODEL_MANIFEST_PIN"]).expanduser()
    package = (package if package.is_absolute() else root / package).resolve()
    pin = (pin if pin.is_absolute() else root / pin).resolve()
    if not package.is_dir() or not pin.is_file() or pin.is_relative_to(package):
        raise RuntimeConfigurationError("external package or pin path is missing or invalid")
    return RuntimeConfig(package, pin, env["AIT3040_RUNTIME_DEVICE"], AUTHORITY,
                         vessels, concurrency, lock_id, m5a, cv)


def resolve_threshold(config: RuntimeConfig | None, active_models: tuple[str, str],
                      *, official_alert: bool = False) -> ThresholdResult:
    """Verify independent pin and immutable package before resolving a threshold.

    Returning a threshold is not a risk decision. The later trusted runtime
    boundary must validate source, pair, input and identity and recheck before
    publication. Any error yields an unavailable threshold.
    """
    if config is None:
        return ThresholdResult(False, None, "AUTHORITY_UNAVAILABLE")
    if config.lock_id != FINAL_LOCK_ID:
        return ThresholdResult(False, None, "AUTHORITY_UNAVAILABLE")
    try:
        from src.runtime.verified_context import _load_final_package, resolve_final_threshold
        metadata, _, _, _ = _load_final_package(config)
        return resolve_final_threshold(config, metadata['manifest'], active_models, official_alert=official_alert)
    except Exception:
        return ThresholdResult(False, None, "RELEASE_UNAVAILABLE")
