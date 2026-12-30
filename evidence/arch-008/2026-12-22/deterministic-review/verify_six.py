"""Offline only, the old data collection has been discontinued."""

import gzip
import json

from audit import HERE, audit_instrument, check, read


if __name__ == "__main__":
    payload = json.loads(gzip.decompress((HERE / "first-six.json.gz").read_bytes()))
    subset = payload["summary"]
    check(len(subset) == 6 and not payload["execution_authority"], "ARCHIVE_SCOPE")
    for symbol, v in subset.items():
        summary = audit_instrument(
            symbol, v["receipts"], payload["calendar"], v["selection"], v["score"], read("costs.json")[symbol]
        )
        check(v["checks"] == summary and v["score"]["status"] == "HOLD", "INCONSISTENT_ARCHIVE")
        print(symbol, summary["dates"], summary["raw_count"], v["score"]["status"])
