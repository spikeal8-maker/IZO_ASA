"""Fallback pricing for video models whose catalog rate is not published yet."""

from __future__ import annotations

from dataclasses import dataclass
import re
from statistics import fmean
from typing import Any, Callable, Iterable

from . import cloud_quote


STARTING_USD_PER_SECOND = {
    "480p": 0.08,
    "720p": 0.10,
    "1024p": 0.16,
    "1080p": 0.18,
    "1k": 0.16,
    "2k": 0.28,
    "4k": 0.35,
}


def video_size(model: dict[str, Any], resolution: str, aspect_ratio: str) -> tuple[int, int] | None:
    ratio_parts = [int(value) for value in aspect_ratio.split(":") if value.isdigit()]
    target_ratio = ratio_parts[0] / ratio_parts[1] if len(ratio_parts) == 2 and ratio_parts[1] else None
    sizes: list[tuple[int, int]] = []
    for raw in model.get("supportedSizes") or []:
        match = re.fullmatch(r"(\d+)x(\d+)", str(raw).lower())
        if match:
            sizes.append((int(match.group(1)), int(match.group(2))))
    resolution_key = str(resolution or "").strip().lower()
    short = {"1k": 1024, "2k": 1440, "4k": 2160}.get(resolution_key) or int(re.sub(r"\D", "", resolution_key) or 720)
    if sizes:
        def score(size: tuple[int, int]) -> tuple[float, float]:
            resolution_error = abs(min(size) - short) / max(short, 1)
            aspect_error = abs(size[0] / size[1] - target_ratio) if target_ratio else 0.0
            return resolution_error, aspect_error
        return min(sizes, key=score)
    if target_ratio and target_ratio >= 1:
        return max(short, round(short * target_ratio)), short
    if target_ratio:
        return short, max(short, round(short / target_ratio))
    return None


def allowed_models(
    catalog: list[dict[str, Any]],
    config: dict[str, Any],
    mode: str,
    plan: str,
    is_admin: bool,
) -> list[dict[str, Any]]:
    published = set(config.get("published") or [])
    enabled = set((config.get("enabled") or {}).get(mode) or []).intersection(published)
    tier = set((((config.get("access") or {}).get(mode) or {}).get(plan)) or [])
    allowed = enabled if is_admin else enabled.intersection(tier)
    return [
        model
        for model in catalog
        if model.get("id") in allowed and mode in (model.get("modes") or [])
    ]


def public_preview_models(
    catalog: list[dict[str, Any]],
    config: dict[str, Any],
    mode: str,
) -> list[dict[str, Any]]:
    """Return enabled product models for the signed-out catalogue preview."""

    published = set(config.get("published") or [])
    enabled = set((config.get("enabled") or {}).get(mode) or []).intersection(published)
    return [
        model
        for model in catalog
        if model.get("id") in enabled and mode in (model.get("modes") or [])
    ]


def visible_models(
    catalog: list[dict[str, Any]],
    config: dict[str, Any],
    mode: str,
    plan: str,
    is_admin: bool,
    *,
    public_plan_labels: dict[str, str] | None = None,
    locked_preview_supplier_ready: bool = False,
) -> list[dict[str, Any]]:
    """Separate authorized models from verified, plan-locked catalogue previews."""

    published = set(config.get("published") or [])
    enabled = set((config.get("enabled") or {}).get(mode) or []).intersection(published)
    access = (config.get("access") or {}).get(mode) or {}
    tier = set(access.get(plan) or ())
    visible: list[dict[str, Any]] = []
    for model in catalog:
        model_id = str(model.get("id") or "")
        if model_id not in enabled or mode not in (model.get("modes") or []):
            continue
        available = is_admin or model_id in tier
        required = {key: title for key, title in (public_plan_labels or {}).items() if key != "admin"
                    and isinstance(access.get(key), list) and model_id in access[key]}
        if not available and public_plan_labels is not None and (not required or not locked_preview_supplier_ready):
            continue
        visible.append({
            **model,
            "available": available,
            "unavailableReason": "" if available else "Недоступна на вашем тарифе",
            **({"requiredPlans": list(required), "requiredPlanLabels": required} if not available and required else {}),
        })
    return visible


@dataclass(frozen=True)
class VideoFallbackRate:
    usd_per_second: float
    source: str
    sample_count: int


@dataclass(frozen=True)
class VideoPricingRate:
    usd_rate: float
    unit: str
    source_key: str | None
    source: str
    fallback: bool
    sample_count: int


def actual_pricing_samples(
    rows: Iterable[Any],
    parse_json: Callable[[Any], Any],
) -> list[dict[str, Any]]:
    samples: list[dict[str, Any]] = []
    for row in rows:
        settings = parse_json(row["settings_json"]) or {}
        if not isinstance(settings, dict):
            continue
        billing = settings.get("openrouterBilling") if isinstance(settings.get("openrouterBilling"), dict) else {}
        actual_cost = billing.get("actualCostUsd")
        if not isinstance(actual_cost, (int, float)):
            actual_cost = settings.get("openrouterCostUsd")
        if not isinstance(actual_cost, (int, float)) or float(actual_cost) <= 0:
            continue
        samples.append({
            "modelId": settings.get("openrouterModel"),
            "mode": row["mode"],
            "duration": settings.get("duration"),
            "resolution": settings.get("resolution"),
            "aspectRatio": settings.get("aspectRatio"),
            "generateAudio": bool(settings.get("generateAudio")),
            "inputImageCount": int(billing.get("inputImageCount") or 0),
            "actualCostUsd": float(actual_cost),
        })
    return samples


def comparable_actual_costs(
    samples: Iterable[dict[str, Any]],
    *,
    model_id: str,
    mode: str,
    resolution: str,
    aspect_ratio: str,
    generate_audio: bool,
    duration: float,
    input_image_count: int,
) -> list[float]:
    """Return newest-first actual costs for the exact price-affecting shape."""

    result: list[float] = []
    for sample in samples:
        if (
            str(sample.get("modelId") or "") != model_id
            or str(sample.get("mode") or "") != mode
            or str(sample.get("resolution") or "").lower() != resolution.lower()
            or str(sample.get("aspectRatio") or "") != aspect_ratio
            or bool(sample.get("generateAudio")) != bool(generate_audio)
            or float(sample.get("duration") or 0) != float(duration)
            or int(sample.get("inputImageCount") or 0) != int(input_image_count)
        ):
            continue
        try:
            cost = float(sample.get("actualCostUsd") or 0)
        except (TypeError, ValueError):
            continue
        if cost > 0:
            result.append(cost)
    return result


def load_actual_pricing_samples(
    open_db: Callable[[], Any],
    parse_json: Callable[[Any], Any],
) -> list[dict[str, Any]]:
    with open_db() as conn:
        rows = conn.execute(
            "SELECT mode, settings_json FROM jobs "
            "WHERE provider='openrouter' AND status='completed' "
            "AND mode IN ('text_to_video','image_to_video','first_last_frame','reference_to_video') "
            "ORDER BY completed_at DESC LIMIT 500"
        ).fetchall()
    return actual_pricing_samples(rows, parse_json)


def _starting_rate(resolution: str, mode: str, generate_audio: bool) -> float:
    rate = STARTING_USD_PER_SECOND.get(str(resolution).lower(), 0.12)
    if mode == "first_last_frame":
        rate *= 1.08
    elif mode == "reference_to_video":
        rate *= 1.15
    if generate_audio:
        rate *= 1.25
    return rate


def _sample_rates(
    samples: Iterable[dict[str, Any]],
    *,
    model_id: str | None,
    mode: str,
    resolution: str,
    aspect_ratio: str,
    generate_audio: bool,
) -> list[float]:
    exact: list[float] = []
    compatible: list[float] = []
    for sample in samples:
        if model_id is not None and str(sample.get("modelId") or "") != model_id:
            continue
        if str(sample.get("mode") or "") != mode:
            continue
        if str(sample.get("resolution") or "").lower() != resolution.lower():
            continue
        if bool(sample.get("generateAudio")) != generate_audio:
            continue
        try:
            duration = float(sample.get("duration") or 0)
            cost_usd = float(sample.get("actualCostUsd") or 0)
        except (TypeError, ValueError):
            continue
        if duration <= 0 or cost_usd <= 0:
            continue
        rate = cost_usd / duration
        compatible.append(rate)
        if str(sample.get("aspectRatio") or "") == aspect_ratio:
            exact.append(rate)
    return exact or compatible


def estimate_fallback_video_rate(
    *,
    model_id: str,
    mode: str,
    resolution: str,
    aspect_ratio: str,
    generate_audio: bool,
    samples: Iterable[dict[str, Any]],
) -> VideoFallbackRate:
    """Prefer actual model history, then comparable jobs, then a safe baseline."""

    sample_rows = list(samples)
    baseline = _starting_rate(resolution, mode, generate_audio)
    model_rates = _sample_rates(
        sample_rows,
        model_id=model_id,
        mode=mode,
        resolution=resolution,
        aspect_ratio=aspect_ratio,
        generate_audio=generate_audio,
    )
    if model_rates:
        reserve = 1.15 if len(model_rates) >= 3 else 1.25
        floor = baseline * (0.25 if len(model_rates) >= 3 else 0.75)
        return VideoFallbackRate(
            usd_per_second=round(max(fmean(model_rates) * reserve, floor), 8),
            source="model_history",
            sample_count=len(model_rates),
        )

    cohort_rates = _sample_rates(
        sample_rows,
        model_id=None,
        mode=mode,
        resolution=resolution,
        aspect_ratio=aspect_ratio,
        generate_audio=generate_audio,
    )
    if cohort_rates:
        return VideoFallbackRate(
            usd_per_second=round(max(fmean(cohort_rates) * 1.25, baseline), 8),
            source="cohort_history",
            sample_count=len(cohort_rates),
        )

    return VideoFallbackRate(
        usd_per_second=round(baseline, 8),
        source="startup_baseline",
        sample_count=0,
    )


def resolve_video_rate(
    model: dict[str, Any],
    *,
    model_id: str,
    mode: str,
    resolution: str,
    aspect_ratio: str,
    generate_audio: bool,
    samples: Iterable[dict[str, Any]],
) -> VideoPricingRate:
    pricing = model.get("pricingSkus") if isinstance(model.get("pricingSkus"), dict) else {}
    resolution_key = resolution.lower()
    prefix = "text_to_video_duration_seconds" if mode == "text_to_video" else "image_to_video_duration_seconds"
    preferred = [
        f"{prefix}_{resolution_key}",
        f"duration_seconds_{'with' if generate_audio else 'without'}_audio_{resolution_key}",
        f"duration_seconds_{resolution_key}",
        prefix,
        f"duration_seconds_{'with' if generate_audio else 'without'}_audio",
        "duration_seconds",
    ]
    for key in preferred:
        if isinstance(pricing.get(key), (int, float)):
            return VideoPricingRate(float(pricing[key]), "second", key, "catalog", False, 0)
    for key in (
        f"cents_per_video_output_second_{resolution_key}",
        f"cents_per_second_output_{resolution_key}",
        "cents_per_video_output_second",
        "cents_per_second_output",
    ):
        if isinstance(pricing.get(key), (int, float)):
            return VideoPricingRate(float(pricing[key]) / 100, "second", key, "catalog", False, 0)
    token_keys = []
    if not generate_audio:
        token_keys.extend([f"video_tokens_without_audio_{resolution_key}", "video_tokens_without_audio"])
    token_keys.extend([f"video_tokens_{resolution_key}", "video_tokens"])
    for token_key in token_keys:
        if isinstance(pricing.get(token_key), (int, float)):
            return VideoPricingRate(float(pricing[token_key]), "video_token", token_key, "catalog", False, 0)
    generic = next(((str(key), float(value)) for key, value in pricing.items() if isinstance(value, (int, float)) and "duration" in str(key)), None)
    if generic:
        return VideoPricingRate(generic[1], "second", generic[0], "catalog", False, 0)
    fallback = estimate_fallback_video_rate(
        model_id=model_id,
        mode=mode,
        resolution=resolution,
        aspect_ratio=aspect_ratio,
        generate_audio=generate_audio,
        samples=samples,
    )
    return VideoPricingRate(
        fallback.usd_per_second,
        "second",
        f"fallback:{fallback.source}:{fallback.sample_count}",
        fallback.source,
        True,
        fallback.sample_count,
    )


def openrouter_video_usage_stats(
    open_db: Callable[[], Any],
    parse_json: Callable[[Any], Any],
) -> dict[str, Any]:
    """Summarize completed OpenRouter video jobs with recorded actual costs."""

    with open_db() as conn:
        rows = conn.execute(
            "SELECT mode, settings_json FROM jobs "
            "WHERE provider = 'openrouter' AND status = 'completed' "
            "AND mode IN ('text_to_video', 'image_to_video', 'first_last_frame', 'reference_to_video') "
            "ORDER BY completed_at DESC LIMIT 500"
        ).fetchall()
    models: dict[str, dict[str, Any]] = {}
    modes: dict[str, dict[str, Any]] = {}
    total_count = total_priced = 0
    total_cost_usd = 0.0
    shadow_quotes: list[dict[str, Any]] = []
    for row in rows:
        settings = parse_json(row["settings_json"]) or {}
        if not isinstance(settings, dict):
            settings = {}
        billing = settings.get("openrouterBilling") if isinstance(settings.get("openrouterBilling"), dict) else {}
        if isinstance(billing.get("shadowQuote"), dict):
            shadow_quotes.append(billing["shadowQuote"])
        mode = str(row["mode"] or "unknown")
        model = str(settings.get("openrouterModel") or settings.get("modelProfile") or "unknown")
        try:
            cost_usd: float | None = float(settings.get("openrouterCostUsd"))
        except (TypeError, ValueError):
            cost_usd = None
        total_count += 1
        mode_bucket = modes.setdefault(mode, {"count": 0, "priced": 0, "costUsd": 0.0})
        model_bucket = models.setdefault(model, {"count": 0, "priced": 0, "costUsd": 0.0})
        mode_bucket["count"] += 1
        model_bucket["count"] += 1
        if cost_usd is not None:
            total_priced += 1
            total_cost_usd += cost_usd
            for bucket in (mode_bucket, model_bucket):
                bucket["priced"] += 1
                bucket["costUsd"] += cost_usd

    def rows_for(source: dict[str, dict[str, Any]], key_name: str) -> list[dict[str, Any]]:
        result = []
        for key, item in source.items():
            count = int(item["count"] or 0)
            priced = int(item["priced"] or 0)
            cost = float(item["costUsd"] or 0)
            result.append({
                key_name: key,
                "count": count,
                "priced": priced,
                "costUsd": round(cost, 6),
                "avgCostUsd": round(cost / priced, 6) if priced else None,
            })
        result.sort(key=lambda item: int(item["count"]), reverse=True)
        return result

    return {
        "count": total_count,
        "priced": total_priced,
        "costUsd": round(total_cost_usd, 6),
        "avgCostUsd": round(total_cost_usd / total_priced, 6) if total_priced else None,
        "shadowEconomics": cloud_quote.summarize_shadow_quotes(shadow_quotes),
        "models": rows_for(models, "model"),
        "modes": rows_for(modes, "mode"),
    }
