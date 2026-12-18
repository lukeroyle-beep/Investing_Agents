"""Offline Node harness with synthetic MCP replies and a fixed UTC clock."""
import json
from pathlib import Path
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]
HARNESS = """
const {probeEtoroRates} = require('./scripts/probe_etoro_rates.js');
const {ids, replies, times} = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
const calls = [];
async function read(args) {
  calls.push(args);
  const response = replies.shift();
  if (!response) throw Error('PRIVATE');
  return response;
}
const base = Date.parse('2026-12-18T12:00:00Z');
probeEtoroRates(read, ids, () => base + times.shift()).then(report => {
  console.log(JSON.stringify({calls, report}));
});
"""


def probe(*replies, ids=(101, 202), times=(0, 250, 300, 800)):
    result = subprocess.run(
        ["node", "-e", HARNESS], cwd=ROOT, capture_output=True, text=True, check=True,
        input=json.dumps(dict(ids=ids, replies=replies, times=times)), timeout=10,
    )
    assert "PRIVATE" not in result.stdout + result.stderr
    output = json.loads(result.stdout)
    return output["calls"], output["report"]


def v2(**changes):
    rows = [
        dict(instrumentId=202, date="2026-12-18T11:59:30.2499999", quoteType="realtime"),
        dict(instrumentId=101, date="2026-12-18T11:59:30.25", quoteType="realtime", bid=999),
    ]
    envelope = dict(statusCode=200, isSuccess=True, bodyTruncated=False,
                    body={"results": rows}, account="PRIVATE")
    return {"structuredContent": {**envelope, **changes}}


def v1(date="2026-12-18T12:00:00Z"):
    rows = [{"instrumentID": key, "date": date, "ask": 1000} for key in (101, 202)]
    envelope = dict(statusCode=200, isSuccess=True, bodyTruncated=False,
                    body=json.dumps({"rates": rows}), xRequestId="PRIVATE")
    return {"isError": False, "content": [{"type": "text", "text": json.dumps(envelope)}]}


def test_two_fixed_batch_gets_independent_clocks_and_no_raw_data():
    calls, report = probe(v2(), v1())
    assert calls == [{"path": path, "query": {"instrumentIds": "101,202"}} for path in (
        "/api/v2/market-data/rates", "/api/v1/market-data/instruments/rates")]
    assert report == {"status": "complete", "sources": [
        {"source": "v2", "rttMs": 250, "rates": [
            {"instrumentId": 101, "sourceAgeMs": 30000, "status": "within_30s"},
            {"instrumentId": 202, "sourceAgeMs": 30000.0001, "status": "held"}]},
        {"source": "v1", "rttMs": 500, "rates": [
            {"instrumentId": key, "sourceAgeMs": 800, "status": "within_30s"} for key in (101, 202)]},
    ]}


def test_delayed_and_future_times_cannot_pass():
    response = v2()
    first, second = response["structuredContent"]["body"]["results"]
    first["date"] = "2026-12-18T12:00:00.2500001"
    second["quoteType"] = "delayed"
    _, report = probe(response, v1())
    assert [row["status"] for row in report["sources"][0]["rates"]] == ["held", "held"]


@pytest.mark.parametrize("response", [
    None, {"isError": True, **v2()}, v2(error="PRIVATE"), v2(statusCode=206), v2(statusCode=429),
    v2(bodyTruncated=True), v2(isSuccess=False), v2(body="PRIVATE"), v2(rateLimitRemaining=0),
    v2(retryAfterSeconds=20), v2(body={"results": []}),
    v2(body={"results": [dict(instrumentId=101, quoteType="realtime",
                              date="2026-12-18T12:00:00")] * 2}),
])
def test_error_incomplete_duplicate_or_quota_stop_without_retry(response):
    calls, report = probe(response, v1())
    assert len(calls) == 1
    assert report["status"] == "held"


@pytest.mark.parametrize("date", ["2026-12-18T12:00:00", "2026-02-31T10:00:00Z", None])
def test_v1_needs_a_valid_explicit_utc_timestamp(date):
    calls, report = probe(v2(), v1(date))
    assert len(calls) == 2 and report["status"] == "held"
    assert [row["source"] for row in report["sources"]] == ["v2"]


@pytest.mark.parametrize("ids", [[], [1, 1], [1, 0], ["1"], [True], [1.5], list(range(1, 102))])
def test_invalid_ids_never_call_mcp(ids):
    assert probe(ids=ids) == ([], {"status": "held", "sources": []})


def test_clock_regression_stops_the_probe():
    calls, report = probe(v2(), v1(), times=(100, 50, 200, 300))
    assert len(calls) == 1
    assert report == {"status": "held", "sources": []}
