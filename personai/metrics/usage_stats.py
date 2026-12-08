"""Read-only usage reports; prices are applied at query time, by provider and model."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Mapping, Optional

from personai.metrics import model_prices, usage_store
from personai.common.log import get_logger
from personai.metrics.reporting_time import (
    DEFAULT_DAYS, MAX_DAYS, day_bounds, hour_bounds, local_hour, local_logical_day, span_labels, week_of,
)
from personai.metrics.served_model import swapped
from personai.metrics.usage_values import cost_of, nonnegative_int, normalize_pricing, price_rate_value

_log = get_logger('usage_stats')

def _provider_prices() -> tuple[dict[tuple[str, str], dict[str, float]], dict[str, float]]:
    """(provider_id, model) → 用户填的单价（元 / 百万 token），以及 provider_id → 标价倍率。"""
    try:
        from personai.common.settings_store import load_provider_settings

        providers = load_provider_settings().providers
    except Exception:  # noqa: BLE001
        _log.debug("读取模型单价失败", exc_info=True)
        return {}, {}
    table: dict[tuple[str, str], dict[str, float]] = {}
    rates: dict[str, float] = {}
    for provider in providers:
        provider_id = str(provider.get("id") or "")
        if not provider_id:
            continue
        pricing = normalize_pricing(provider.get("pricing"))
        if pricing:
            table[(provider_id, str(provider.get("model") or ""))] = pricing
        rate = price_rate_value(provider.get("priceRate"))
        if rate is not None:
            rates[provider_id] = rate
    return table, rates


class _Pricer:
    """一条记录的花费（元）。2026-11-16 起照 magpie：用户填了单价就用它，
    否则按 models.dev 上原厂的标价（美元）乘服务商的倍率，再按汇率换成元。"""

    def __init__(self, *, refresh: bool = True) -> None:
        self.typed, self.rates = _provider_prices()
        if refresh:
            model_prices.refresh_in_background()
        self.index = model_prices.price_index()
        self.cny, self.fx_learnt = model_prices.cny_per_usd()
        self._list: dict[str, Optional[dict[str, Any]]] = {}

    def __call__(self, row: Mapping[str, Any]) -> tuple[Optional[float], str]:
        """(花费, 来源)：来源为 "typed"（用户单价）、"list"（标价）或 ""（未计价）。"""
        provider_id, model = str(row["provider_id"] or ""), str(row["model"] or "")
        typed = self.typed.get((provider_id, model))
        if typed is not None:
            return cost_of(row, typed), "typed"
        # the model that answered, when the reply named another one: magpie
        # prices what was served on a real swap, as that is what was billed
        served = str(row["served_model"] or "").strip()
        name = served if served and swapped(model, served) else model
        cost = self._list_price(name) or (self._list_price(model) if name != model else None)
        if cost is None:
            return None, ""
        rate = self.rates.get(provider_id, 1.0)
        return model_prices.list_cost_usd(row, cost) * rate * self.cny, "list"

    def _list_price(self, model: str) -> Optional[dict[str, Any]]:
        if model not in self._list:
            self._list[model] = self.index.lookup(model)
        return self._list[model]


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


def session_usage(members: list[dict]) -> dict:
    """All retained calls belonging to the selected session tree."""
    def bucket():
        return {**_empty_bucket(), "unpricedCalls": 0, "unpricedTokens": 0}

    totals = bucket()
    by_member = {row["id"]: {**row, **bucket()} for row in members}
    sources = {}
    with usage_store.read_records("", session_ids=list(by_member)) as (first, rows):
        if first is not None:
            pricer = _Pricer(refresh=False)
            for row in rows:
                cost, _ = pricer(row)
                source = row["source"]
                if source not in sources:
                    sources[source] = {"source": source, **bucket()}
                for group in (totals, by_member[row["session_id"]], sources[source]):
                    _add(group, row, cost)
                    if cost is None:
                        group["unpricedCalls"] += 1
                        group["unpricedTokens"] += row["prompt_tokens"] + row["completion_tokens"]
    return {"totals": _round_costs(totals), "members": [_round_costs(b) for b in by_member.values()],
            "bySource": [_round_costs(b) for b in sources.values()], "retentionDays": usage_store.RETENTION_DAYS}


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
                     cost, estimatedCalls, unpricedCalls, listPricedCalls},
          "prices": {fetchedAt, cnyPerUsd, rateLearnt},
          "series": [{day, calls, promptTokens, completionTokens, cachedTokens, cost}],
              # day 是桶的起点：按天/按周为 YYYY-MM-DD，按小时为 YYYY-MM-DDTHH
          "byModel": [{providerId, providerName, model, priced, ...bucket}],
          "bySource": [{source, ...bucket}],
          "firstRecordAt": ISO | None,
        }

    cost 为 None 表示这部分调用都没有单价，界面显示「—」而不是 0 元。
    listPricedCalls 是按原厂标价估算的调用数（中转站实际收费可能不同）。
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
    totals = {**_empty_bucket(), "estimatedCalls": 0, "unpricedCalls": 0, "listPricedCalls": 0}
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
        pricer = _Pricer()
        result["prices"] = {"fetchedAt": pricer.index.fetched_at, "cnyPerUsd": pricer.cny,
                            "rateLearnt": pricer.fx_learnt}
        for row in rows:
            cost, priced_by = pricer(row)
            _add(totals, row, cost)
            if priced_by == "list":
                totals["listPricedCalls"] += 1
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
                "priced": False,
                # 2026-11-16, after magpie: calls whose reply named another
                # model, and those models' names with their call counts
                "servedCalls": 0, "swappedCalls": 0, "servedAs": {},
                # 2026-11-17: every name the replies gave, swapped or not, so
                # each row can say which model actually answered
                "servedNames": {},
                **_empty_bucket(),
            })
            _add(model_bucket, row, cost)
            model_bucket["priced"] = model_bucket["priced"] or cost is not None
            served = str(row["served_model"] or "").strip()
            if served:
                model_bucket["servedCalls"] += 1
                model_bucket["servedNames"][served] = model_bucket["servedNames"].get(served, 0) + 1
                if swapped(model_key[1], served):
                    model_bucket["swappedCalls"] += 1
                    model_bucket["servedAs"][served] = model_bucket["servedAs"].get(served, 0) + 1
            source = str(row["source"] or "other")
            _add(by_source.setdefault(source, {"source": source, **_empty_bucket()}), row, cost)

    def weight(item: dict[str, Any]) -> int:
        return item["promptTokens"] + item["completionTokens"]

    result["series"] = [_round_costs(bucket) for bucket in series.values()]
    for item in by_model.values():
        for key in ("servedAs", "servedNames"):
            item[key] = [{"model": name, "calls": calls} for name, calls in
                         sorted(item[key].items(), key=lambda pair: (-pair[1], pair[0]))[:5]]
    result["byModel"] = [_round_costs(item) for item in sorted(by_model.values(), key=weight, reverse=True)]
    result["bySource"] = [_round_costs(item) for item in sorted(by_source.values(), key=weight, reverse=True)]
    _round_costs(totals)
    return result
