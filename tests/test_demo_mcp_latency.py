"""Synthetic manual Demo JSONL, quote provenance and deadline regressions."""
from dataclasses import replace
from datetime import timedelta
import io
import json
from types import SimpleNamespace

import pytest

from brokers.etoro.connector import ConnectorEvidenceError
from brokers.etoro.mcp_rates import V1_RATES, instrument_quote
from execution.pilot_policy import price_move_exceeds_band
from risk.kill_switch import KillSwitch, RESET_ACKNOWLEDGEMENT
from risk.submission_gate import SubmissionBlockedError
from scripts import probe_demo_reads as probe, run_demo_pilot as pilot
from tests.test_demo_pilot_operator import (
    NOW, account_at, approve, rate_receipt, submit, workflow,
)
from tests.test_pilot_account_source import sources


def test_decimal_guard_preserves_moves_just_beyond_either_boundary():
    for price in ("100.50000000000000000000000000000001", "99.49999999999999999999999999999999"):
        assert price_move_exceeds_band("100", price, ".005")


@pytest.mark.parametrize("change", [
    {"priceRateID":None}, {"instrumentID":1002}, {"quoteType":"delayed"}, {"currency":"GBP"},
    {"date":"2026-10-26T14:00:00"}, {"date":"2026-10-26T14:00:00.0000001Z"},
    {"date":"2026-10-26T13:59:29.9999999Z"}, {"ask":"99"}, {"bid":"0"},
])
def test_v1_never_relabels_bad_or_old_data(tmp_path, change):
    quote = workflow(tmp_path).quote
    record, _ = rate_receipt(quote, NOW)
    text = record["result"]["content"][0]
    wrapper = json.loads(text["text"])
    rates = json.loads(wrapper["body"])
    rates["rates"][0].update(change)
    wrapper["body"] = json.dumps(rates)
    text["text"] = json.dumps(wrapper)
    with pytest.raises(ValueError):
        instrument_quote(record, 1001, quote.internal_instrument_id, NOW)


@pytest.mark.parametrize("mutate", [
    lambda s: s.pop("rate_receipt"),
    lambda s: s.update(quote_type="realtime", rate_path=pilot.V2_RATES),
    lambda s: s["rate_receipt"]["result"].update(resultType="partial"),
    lambda s: s["rate_receipt"]["result"].update(error="synthetic"),
    lambda s: s["rate_receipt"]["arguments"].update(path=pilot.V2_RATES),
    lambda s: s.update(quote_received_at=(NOW+timedelta(seconds=1)).isoformat()),
])
def test_projection_or_incomplete_receipt_never_authorizes(tmp_path, mutate):
    f = workflow(tmp_path)
    approve(f)
    with pytest.raises(SubmissionBlockedError):
        submit(f, mutate=mutate)
    assert not f.host.calls["place"] and not f.op.ledger.snapshot()["submissions"]


@pytest.mark.parametrize("pause", [5, -1])
def test_durable_preparation_latency_does_not_consume_attempt(tmp_path, pause):
    f = workflow(tmp_path)
    approve(f)
    original = f.adapter.bindings.authorize
    def slow_write(*args):
        original(*args)
        f.host.now += timedelta(seconds=pause)
    f.adapter.bindings.authorize = slow_write
    with pytest.raises(SubmissionBlockedError, match="before_claim"):
        submit(f)
    assert not f.host.calls["place"] and not f.op.ledger.snapshot()["submissions"]


def test_slow_dispatch_claim_stays_lookup_only(tmp_path):
    f = workflow(tmp_path)
    approve(f)
    original = f.adapter.bindings.claim
    def slow_write(*args):
        deadline = original(*args)
        f.host.now += timedelta(seconds=5)
        return deadline
    f.adapter.bindings.claim = slow_write
    with pytest.raises(ConnectorEvidenceError, match="after_claim_lookup_only"):
        submit(f)
    assert not f.host.calls["place"] and f.op.ledger.snapshot()["unresolved"]


@pytest.mark.parametrize("account_lag,rate_lag", [(9, 0), (0, 5)])
def test_account_and_rate_handoff_have_separate_expiries(tmp_path, account_lag, rate_lag):
    f = workflow(tmp_path)
    approve(f)
    with pytest.raises(SubmissionBlockedError):
        submit(f, account=account_at(NOW-timedelta(seconds=account_lag)),
               received=NOW-timedelta(seconds=rate_lag))
    assert not f.host.calls["place"] and not f.op.ledger.snapshot()["submissions"]


@pytest.mark.parametrize("lag,expected", [(0, "fresh"), (9, "held")])
def test_probe_uses_same_strict_account_deadline(tmp_path, monkeypatch, lag, expected):
    f = workflow(tmp_path)
    monkeypatch.setattr(probe, "NOW", lambda: NOW)
    monkeypatch.setattr(probe, "INSTRUMENT", 1001)
    monkeypatch.setattr(probe, "manual_catalog", lambda host: f.op.catalog)
    host = SimpleNamespace(account=lambda cid:account_at(NOW-timedelta(seconds=lag)),
        market=lambda instrument:(f.quote, {"quote_received_at":NOW.isoformat(), "received_at":NOW.isoformat()}),
        profile_callback=f.host.profile)
    summary = probe.rehearse(host, "123")
    assert summary["market_status"] == expected and summary["activation"] is False


def test_probe_rejects_every_non_read_tool_before_any_io(tmp_path):
    host = probe.DemoReadProbe(tmp_path)
    for tool in ("etoro_prepare_trade", "etoro_place_trade", "etoro_execute_write", "usage"):
        with pytest.raises(ValueError, match="read_only"):
            host.call(tool, {})
    with pytest.raises(ValueError, match="read_only"):
        host.read("/api/v1/trading/info/real/portfolio")
    assert not list(host.directory.iterdir())


@pytest.mark.parametrize("mode", ["success", "switch_revoked", "slow_identity", "expired_preview", "closed"])
def test_manual_jsonl_from_screening_through_lookup(tmp_path, monkeypatch, mode):
    # A synthetic host replies through the real stdin/stdout protocol. It never
    # receives a broker callback or credential. Only the worker owns its token.
    synthetic = workflow(tmp_path / "fixture")
    identity = tmp_path / "identity.json"
    identity.write_text(json.dumps(sources()[0]))
    runtime = tmp_path / "runtime"
    clock = [NOW]
    monkeypatch.setattr(pilot, "NOW", lambda:clock[0])
    monkeypatch.setattr(pilot, "INSTRUMENT", 1001)
    monkeypatch.setattr(pilot, "SYMBOL", "AAPL")
    monkeypatch.setattr(pilot, "CLASSIFICATIONS", (
        (1001, "AAPL", "Apple", "technology", "equity"), (1002, "MSFT", "Microsoft", "technology", "equity")))
    monkeypatch.setattr(pilot, "MANUAL_CATALOG_EXTENSIONS", ())
    events, calls = [], []
    switch = KillSwitch(state_path=runtime/"kill-switch.json", audit_path=runtime/"kill-switch.jsonl")
    def emit(event):
        events.append(event)
        if event["event"] == "awaiting_approval":
            assert calls[-1] == "etoro_prepare_trade"
            approval = {"approve_confirmation_hash":event["confirmation_hash"], "approver":"Luke"}
            monkeypatch.setattr(pilot.sys, "stdin", io.StringIO(json.dumps(approval)+"\n"+RESET_ACKNOWLEDGEMENT+"\n"))
            clock[0] += timedelta(seconds=20)
            return
        if event["event"] != "tool_request":
            return
        tool, args = event["tool"], event["arguments"]
        path = args.get("path")
        calls.append(path or tool)
        if tool == "usage":
            response = {"rateLimits":{"primary":{"usedPercent":20}}}
        elif tool == "etoro_prepare_trade":
            assert calls[-3:-1] == [V1_RATES, "/api/v1/me"]
            response = synthetic.host.prepare(args)
            if mode == "expired_preview":
                response["expiresAt"] = clock[0].isoformat()
        elif tool == "etoro_place_trade":
            assert mode == "success" and args == {"token":"SYNTHETIC-NONSECRET-TOKEN-2"}
            assert pilot.instant(event["dispatch_before"], "deadline") == clock[0]+timedelta(seconds=5)
            response = synthetic.host.place(args)
            clock[0] += timedelta(seconds=2)
        elif path == "/api/v2/market-data/instruments":
            response = synthetic.op.catalog.evidence["metadata"]
        elif path == "/api/v2/trading/info/demo/eligibility":
            response = synthetic.eligibility
        elif path == "/api/v1/market-data/search":
            assert "instrumentId" not in args["query"]["fields"].split(",")
            response = {"totalItems":1, "items":[{"instrumentId":1001, "internalSymbolFull":"AAPL",
                "isCurrentlyTradable":True, "isExchangeOpen":mode != "closed", "isActiveInPlatform":True,
                "isBuyEnabled":True, "isDelisted":False}]}
        elif path == V1_RATES:
            response = rate_receipt(replace(synthetic.quote, observed_at=clock[0]), clock[0])[0]["result"]
        elif path == "/api/v2/trading/info/demo/orders:lookup":
            response = synthetic.host.lookup(args["query"])
            response["positionExecutions"][0]["openingData"]["executionTime"] = (clock[0]-timedelta(seconds=1)).isoformat()
        else:
            key = {"/api/v1/me":"profile", "/api/v1/trading/info/demo/portfolio":"first",
                   "/api/v1/trading/info/demo/pnl":"pnl"}[path]
            if key == "profile" and calls.count(V1_RATES) == 2 and "etoro_place_trade" not in calls:
                if mode == "switch_revoked":
                    switch.engage(operator_id="test", reason="synthetic", now=clock[0])
                elif mode == "slow_identity":
                    clock[0] += timedelta(seconds=6)
            response = account_at(clock[0], post="etoro_place_trade" in calls).raw_sources[key]["result"]
        monkeypatch.setattr(pilot.sys, "stdin", io.StringIO(json.dumps(response)+"\n"))
    monkeypatch.setattr(pilot, "emit", emit)
    args = SimpleNamespace(runtime=runtime, identity_receipt=identity, recover=None, initialize=True)
    if mode == "success":
        pilot.run(args)
        assert events[-1]["event"] == "reconciled"
        assert calls.count("etoro_place_trade") == calls.count("/api/v2/trading/info/demo/orders:lookup") == 1
    else:
        with pytest.raises(ValueError, match={"closed":"market_not_open", "expired_preview":"preview_expired",
                "switch_revoked":"kill_switch_engaged", "slow_identity":"authorization_expired"}[mode]):
            pilot.run(args)
        assert "etoro_place_trade" not in calls
        if mode == "closed":
            assert "etoro_prepare_trade" not in calls
    assert "SYNTHETIC-NONSECRET-TOKEN" not in "".join(f.read_text() for f in runtime.glob("captures/*/*.json"))
