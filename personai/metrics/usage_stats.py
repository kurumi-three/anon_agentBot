"""Read-only usage reports; prices are applied at query time, by provider and model."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Mapping, Optional

from personai.metrics import usage_store
from personai.common.log import get_logger
from personai.metrics.reporting_time import DEFAULT_DAYS, MAX_DAYS, day_bounds, local_logical_day
from personai.metrics.usage_values import cost_of, nonnegative_int, normalize_pricing

_log = get_logger('usage_stats')

def _pricing_table() -> dict[tuple[str, str], dict[str, float]]:
    """(provider_id, model) → 单价（元 / 百万 token）。未填写的 provider 不在表里。"""
    try:
        from personai.common.settings_store import load_provider_settings

        providers = load_provider_settings().providers
    except Exception:  # noqa: BLE001
        _log.debug("读取模型单价失败", exc_info=True)
        return {}
    table: dict[tuple[str, str], dict[str, float]] = {}
    for provider in providers:
        pricing = normalize_pricing(provider.get("pricing"))
        provider_id = str(provider.get("id") or "")
        if provider_id and pricing:
            table[(provider_id, str(provider.get("model") or ""))] = pricing
    return table


def _cache_inclusive_providers() -> set[str]:
    """Anthropic-protocol services whose input_tokens already include cache reads.

    The official Anthropic API excludes them, so parse_usage adds them back; a
    relay that includes them is then counted twice (seen 2026-11-16). The user
    marks such a service, and the report subtracts the cache at read time. The
    stored records are never rewritten, so unticking restores the old figures.
    """
    try:
        from personai.common.settings_store import load_provider_settings

        providers = load_provider_settings().providers
    except Exception:  # noqa: BLE001
        _log.debug("读取用量口径失败", exc_info=True)
        return set()
    return {str(p.get("id") or "") for p in providers
            if p.get("usageInputIncludesCache") is True and p.get("protocol") == "anthropic" and p.get("id")}


def _corrected(row: Mapping[str, Any], inclusive: set[str]) -> Mapping[str, Any]:
    """The row as the service meant it: prompt minus the cache added back on record."""
    if str(row["provider_id"] or "") not in inclusive:
        return row
    cached = nonnegative_int(row["cached_tokens"])
    if not cached:
        return row
    fixed = {key: row[key] for key in row.keys()}
    fixed["prompt_tokens"] = max(cached, nonnegative_int(row["prompt_tokens"]) - cached)
    return fixed


def _empty_bucket() -> dict[str, Any]:
    return {"calls": 0, "promptTokens": 0, "completionTokens": 0, "cachedTokens": 0,
            "reasoningTokens": 0, "cost": None, "cacheReportedCalls": 0, "cacheInputTokens": 0, "cacheMissTokens": 0}


def _add(bucket: dict[str, Any], row: Mapping[str, Any], cost: Optional[float]) -> None:
    bucket["calls"] += 1
    bucket["promptTokens"] += nonnegative_int(row["prompt_tokens"])
    bucket["completionTokens"] += nonnegative_int(row["completion_tokens"])
    bucket["cachedTokens"] += nonnegative_int(row["cached_tokens"])
    bucket["reasoningTokens"] += nonnegative_int(row["reasoning_tokens"])
    if row['cache_reported'] or nonnegative_int(row['cached_tokens']) > 0:
        known_input = nonnegative_int(row['prompt_tokens'])
        bucket['cacheReportedCalls'] += 1
        bucket['cacheInputTokens'] += known_input
        bucket['cacheMissTokens'] += max(0, known_input - nonnegative_int(row['cached_tokens']))
    if cost is not None:
        bucket["cost"] = (bucket["cost"] or 0.0) + cost


def _round_costs(bucket: dict[str, Any]) -> dict[str, Any]:
    if bucket.get("cost") is not None:
        bucket["cost"] = round(bucket["cost"], 6)
    return bucket


def usage_overview(days: int = DEFAULT_DAYS) -> dict[str, Any]:
    """用量页所需的全部聚合。

    返回结构：
        {
          "generatedAt", "days", "currency": "CNY",
          "totals": {calls, promptTokens, completionTokens, cachedTokens, reasoningTokens,
                     cost, estimatedCalls, unpricedCalls},
          "series": [{day, calls, promptTokens, completionTokens, cachedTokens, cost}],
          "byModel": [{providerId, providerName, model, priced, ...bucket}],
          "bySource": [{source, ...bucket}],
          "firstRecordAt": ISO | None,
        }

    cost 为 None 表示这部分调用都没有单价，界面显示「—」而不是 0 元。
    """
    days = max(1, min(int(days or DEFAULT_DAYS), MAX_DAYS))
    start, labels = day_bounds(days)
    start_iso = start.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    totals = {**_empty_bucket(), "estimatedCalls": 0, "unpricedCalls": 0}
    series = {day: {"day": day, **_empty_bucket()} for day in labels}
    result: dict[str, Any] = {
        "generatedAt": datetime.now().astimezone().isoformat(timespec="seconds"),
        "days": days,
        "currency": "CNY",
        "totals": totals,
        "series": list(series.values()),
        "byModel": [],
        "bySource": [],
        "firstRecordAt": None,
    }

    by_model: dict[tuple[str, str], dict[str, Any]] = {}
    by_source: dict[str, dict[str, Any]] = {}
    with usage_store.read_records(start_iso) as (first, rows):
        result["firstRecordAt"] = first
        if first is None:
            return result
        pricing = _pricing_table()
        inclusive = _cache_inclusive_providers()
        for raw_row in rows:
            row = _corrected(raw_row, inclusive)
            price = pricing.get((str(row["provider_id"] or ""), str(row["model"] or "")))
            cost = cost_of(row, price)
            _add(totals, row, cost)
            if row["estimated"]:
                totals["estimatedCalls"] += 1
            if cost is None:
                totals["unpricedCalls"] += 1
            day = local_logical_day(str(row["created_at"] or ""))
            if day in series:
                _add(series[day], row, cost)
            model_key = (str(row["provider_id"] or ""), str(row["model"] or ""))
            model_bucket = by_model.setdefault(model_key, {
                "providerId": model_key[0],
                "providerName": str(row["provider_name"] or ""),
                "model": model_key[1],
                "priced": price is not None,
                **_empty_bucket(),
            })
            _add(model_bucket, row, cost)
            source = str(row["source"] or "other")
            _add(by_source.setdefault(source, {"source": source, **_empty_bucket()}), row, cost)

    def weight(item: dict[str, Any]) -> int:
        return item["promptTokens"] + item["completionTokens"]

    result["series"] = [_round_costs(bucket) for bucket in series.values()]
    result["byModel"] = [_round_costs(item) for item in sorted(by_model.values(), key=weight, reverse=True)]
    result["bySource"] = [_round_costs(item) for item in sorted(by_source.values(), key=weight, reverse=True)]
    _round_costs(totals)
    return result
