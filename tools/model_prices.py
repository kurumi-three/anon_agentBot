"""Generate or check the bundled model price list, personai/metrics/model-prices.json.

The prices come from models.dev (https://github.com/anomalyco/models.dev, MIT),
the catalog magpie prices calls from (internal/catalog). Only what pricing
needs is kept: for each models.dev provider that is a model maker's own API
(its id is the maker's, or the maker's and a region: alibaba-cn), each priced
model's id, canonical_model_id and cost in USD per million tokens, with
context tiers. A relay's own price list is not kept; a call to a relay is
priced at the maker's list price, as magpie's "≈ list price" is.

The app refreshes the same data from models.dev at run time (at most once a
day); this file is what it starts from offline.

    python tools/model_prices.py                 # fetch models.dev and rewrite the file
    python tools/model_prices.py --from api.json # rewrite it from a saved api.json
    python tools/model_prices.py --check         # exit 1 if the file is malformed
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from personai.metrics.model_prices import BUNDLED, SOURCE_URL, fetch_catalog, slim_catalog, validate  # noqa: E402


def main(argv: list[str]) -> int:
    if "--check" in argv:
        try:
            data = json.loads(BUNDLED.read_text(encoding="utf-8"))
            validate(data)
        except (OSError, ValueError) as exc:
            print(f"model-prices.json is invalid: {exc}")
            return 1
        print(f"model-prices.json is valid ({sum(len(p['models']) for p in data['providers'].values())} models, "
              f"fetched {data['fetchedAt']})")
        return 0
    if "--from" in argv:
        raw = json.loads(Path(argv[argv.index("--from") + 1]).read_text(encoding="utf-8"))
    else:
        raw = fetch_catalog(timeout=60)
    data = slim_catalog(raw, datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
    validate(data)
    BUNDLED.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":"), sort_keys=True) + "\n",
                       encoding="utf-8", newline="\n")
    print(f"wrote {BUNDLED.relative_to(ROOT)} from {SOURCE_URL}: "
          f"{len(data['providers'])} providers, {sum(len(p['models']) for p in data['providers'].values())} models")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
