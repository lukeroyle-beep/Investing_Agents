"""Rehearse the manual Demo reads without opening control stores or preparing an order."""
from __future__ import annotations

import argparse
from datetime import timedelta
import json
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from execution.instruments import Instrument
from scripts.run_demo_pilot import Host, INSTRUMENT, SYMBOL, V1_RATES, NOW, emit, instant, manual_catalog


class DemoReadProbe(Host):
    rate_path = V1_RATES

    def call(self, tool, arguments):
        if tool != "etoro_execute_read" or "body" in arguments or arguments.get("path") not in {
            "/api/v1/me", "/api/v1/trading/info/demo/portfolio", "/api/v1/trading/info/demo/pnl",
            "/api/v2/market-data/instruments", "/api/v1/market-data/search", V1_RATES,
        }:
            raise ValueError("demo_probe_read_only")
        return super().call(tool, arguments)


def milliseconds(delta):
    if delta < timedelta(0):
        raise ValueError("probe_clock_reversed")
    return delta // timedelta(milliseconds=1)


def rehearse(host, expected):
    catalog = manual_catalog(host)
    start = NOW()
    account = host.account(expected)
    account_ms = milliseconds(NOW() - start)
    catalog.exposures(account)
    instrument = Instrument.create(canonical_symbol=SYMBOL, exchange="NASDAQ", asset_type="equity",
        currency="USD", sector=catalog.items[INSTRUMENT].sector)
    summary = dict(event="demo_reads_complete", activation=False, catalog_ok=True,
                   account_ms=account_ms, market_status="held", quote_age_ms=None, quote_handoff_ms=None)
    start = NOW()
    try:
        quote, state = host.market(instrument)
        # Include the last identity round trip in the quote handoff budget.
        identity = host.profile_callback({})["profile"]
        if (str(identity["demoCid"]) != expected
                or "etoro-public:trade.demo:write" not in identity["scopes"]):
            raise ValueError("demo_identity_changed")
        now = NOW()
        account.validate_fresh(now)
        receipt = instant(state["quote_received_at"], "receipt")
        summary.update(quote_age_ms=milliseconds(now - quote.observed_at),
                       quote_handoff_ms=milliseconds(now - receipt))
        if (now < account.deadline - timedelta(seconds=15)
                and now - receipt < timedelta(seconds=5) and now - quote.observed_at < timedelta(seconds=30)
                and now - instant(state["received_at"], "state") < timedelta(seconds=15)):
            summary["market_status"] = "fresh"
    except ValueError as error:
        if str(error) == "market_not_open_and_tradable":
            summary["market_status"] = str(error)
    summary["market_ms"] = milliseconds(NOW() - start)
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inception", type=Path, required=True, help="Existing pilot-inception.json")
    args = parser.parse_args(argv)
    try:
        marker = json.loads(args.inception.read_text())
        if marker["policy"] != "demo-pilot-v1" or not marker["account_id"]:
            raise ValueError("demo_marker_required")
        # Remove private probe receipts on exit. No credential, database, lock,
        # switch, usage, approval, or execution interface is needed.
        with tempfile.TemporaryDirectory(prefix="investing-demo-reads-") as directory:
            summary = rehearse(DemoReadProbe(Path(directory)), str(marker["account_id"]))
        emit(summary)
        return 0 if summary["market_status"] == "fresh" else 2
    except Exception:
        emit({"event":"stopped", "reason":"demo_read_probe_held", "activation":False})
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
