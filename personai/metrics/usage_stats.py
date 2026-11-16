"""Read-only usage reports; prices are applied at query time, by provider and model."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Mapping, Optional

from personai.metrics import usage_store
from personai.common.log import get_logger
from personai.metrics.reporting_time import (
    DEFAULT_DAYS, MAX_DAYS, day_bounds, hour_bounds, local_hour, local_logical_day, span_labels, week_of,
)
from personai.metrics.served_model import swapped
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


# 「全部」超过这么多天就按周画柱，和 magpie 一样（internal/usage/ledger.go timeline）
WEEKLY_AFTER_DAYS = 60


def usage_overview(days: Optional[int] = DEFAULT_DAYS) -> dict[str, Any]:
    """用量页所需的全部聚合。

    days：1 = 今天（按小时 24 根柱），0 = 全部（按天，超过 60 天按周），
    其余按天，最多 MAX_DAYS 天。

    返回结构：
        {
          "generatedAt", "days", "bucket": "hour" | "day" | "week", "currency": "CNY",
          "totals": {calls, promptTokens, completionTokens, cachedTokens, reasoningTokens,
                     cost, estimatedCalls, unpricedCalls},
          "series": [{day, calls, promptTokens, completionTokens, cachedTokens, cost}],
              # day 是桶的起点：按天/按周为 YYYY-MM-DD，按小时为 YYYY-MM-DDTHH
          "byModel": [{providerId, providerName, model, priced, ...bucket}],
          "bySource": [{source, ...bucket}],
          "firstRecordAt": ISO | None,
        }

    cost 为 None 表示这部分调用都没有单价，界面显示「—」而不是 0 元。
    """
    days = DEFAULT_DAYS if days is None else int(days)
    everything = days <= 0
    unit = "day"
    if everything:
        start_iso, labels = "", []
    else:
        days = min(days, MAX_DAYS)
        if days == 1:
            unit = "hour"
            start, labels = hour_bounds()
        else:
            start, labels = day_bounds(days)
        start_iso = start.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    totals = {**_empty_bucket(), "estimatedCalls": 0, "unpricedCalls": 0}
    series = {key: {"day": key, **_empty_bucket()} for key in labels}
    result: dict[str, Any] = {
        "generatedAt": datetime.now().astimezone().isoformat(timespec="seconds"),
        "days": max(1, days),
        "bucket": unit,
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
            if everything:
                result["days"] = 1
                result["series"] = [{"day": key, **_empty_bucket()} for key in span_labels("", "day")]
            return result
        if everything:
            first_day = local_logical_day(str(first))
            span = span_labels(first_day, "day")
            result["days"] = len(span)
            if len(span) > WEEKLY_AFTER_DAYS:
                unit = result["bucket"] = "week"
                span = span_labels(first_day, "week")
            series = {key: {"day": key, **_empty_bucket()} for key in span}
        pricing = _pricing_table()
        for row in rows:
            price = pricing.get((str(row["provider_id"] or ""), str(row["model"] or "")))
            cost = cost_of(row, price)
            _add(totals, row, cost)
            if row["estimated"]:
                totals["estimatedCalls"] += 1
            if cost is None:
                totals["unpricedCalls"] += 1
            created = str(row["created_at"] or "")
            if unit == "hour":
                key = local_hour(created)
            else:
                key = local_logical_day(created)
                if unit == "week":
                    key = week_of(key)
            if key in series:
                _add(series[key], row, cost)
            model_key = (str(row["provider_id"] or ""), str(row["model"] or ""))
            model_bucket = by_model.setdefault(model_key, {
                "providerId": model_key[0],
                "providerName": str(row["provider_name"] or ""),
                "model": model_key[1],
                "priced": price is not None,
                # 2026-11-16, after magpie: calls whose reply named another
                # model, and those models' names with their call counts
                "servedCalls": 0, "swappedCalls": 0, "servedAs": {},
                **_empty_bucket(),
            })
            _add(model_bucket, row, cost)
            served = str(row["served_model"] or "").strip()
            if served:
                model_bucket["servedCalls"] += 1
                if swapped(model_key[1], served):
                    model_bucket["swappedCalls"] += 1
                    model_bucket["servedAs"][served] = model_bucket["servedAs"].get(served, 0) + 1
            source = str(row["source"] or "other")
            _add(by_source.setdefault(source, {"source": source, **_empty_bucket()}), row, cost)

    def weight(item: dict[str, Any]) -> int:
        return item["promptTokens"] + item["completionTokens"]

    result["series"] = [_round_costs(bucket) for bucket in series.values()]
    for item in by_model.values():
        item["servedAs"] = [{"model": name, "calls": calls} for name, calls in
                            sorted(item["servedAs"].items(), key=lambda pair: (-pair[1], pair[0]))[:5]]
    result["byModel"] = [_round_costs(item) for item in sorted(by_model.values(), key=weight, reverse=True)]
    result["bySource"] = [_round_costs(item) for item in sorted(by_source.values(), key=weight, reverse=True)]
    _round_costs(totals)
    return result
