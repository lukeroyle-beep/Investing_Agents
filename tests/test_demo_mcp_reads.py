"""Offline relay tests. No process, credentials, broker callbacks or runtime state."""
import json
from pathlib import Path
import subprocess

import pytest

from scripts.run_demo_pilot import CLASSIFICATIONS, MANUAL_CATALOG_EXTENSIONS, V1_RATES, V2_RATES

ROOT = Path(__file__).resolve().parents[1]
HARNESS = r"""
const {createDemoReadRelay, createDemoReconciliationRelay} = require('./scripts/demo_mcp_reads.js');
const input = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
const inbox = new WeakMap(), calls = [], writes = [], reports = [], boundaries = [];
let sent, exact = true;
function read(args) {
  calls.push(args.path || 'usage');
  if (input.readFailure) throw Error('PRIVATE');
  const data = args.path ? {
    xRequestId: 'PRIVATE-' + calls.length, statusCode:200, bodyTruncated:false,
    isSuccess:true, body:'{"private":123.45678901234567890123456}', ...input.envelope
  } : {rateLimits:{primary:{usedPercent:4}}, private:'PRIVATE'};
  if (args.path?.endsWith('orders:lookup') && input.lookupBody) data.body = input.lookupBody;
  sent = {content:[{type:'text', text:JSON.stringify(data)}], isError:false, ...input.reply};
  return sent;
}
async function write(arg) {
  if (arg.chars !== '' && arg.chars !== JSON.stringify(sent)+'\n') exact = false;
  writes.push([arg.session_id, arg.yield_time_ms, !!arg.chars]);
  if (input.writeFailure) throw Error('PRIVATE');
  return input.cells.shift();
}
const api = {
  echoDisabled: !input.echo, executeRead:read, readUsage:read, write,
  clock: () => Date.parse("2026-12-18T12:00:00Z") + (input.times?.shift() ?? 0)
};
(async () => {
  let relay;
  try {
    relay = input.context ? createDemoReconciliationRelay(api, input.context)
                          : createDemoReadRelay(api, inbox, input.cursor);
  } catch (err) {
    if (err.message !== "invalid_reconciliation_context") throw err;
    reports.push({status:"held", reason:err.message});
  }
  while (relay && input.cells.length) {
    const result = await relay(input.cells.shift());
    reports.push(result);
    if (input.replay) reports.push(await relay(input.cells.shift()));
    if (result.status !== 'paused') break;
    const entry = inbox.get(result);
    const event = result.boundary === 'place' ? entry() : entry;
    if (result.boundary === 'place' && entry() !== null) throw Error();
    if (!event) { boundaries.push('expired'); break; }
    boundaries.push(event.tool || event.event);
    if (result.boundary === 'place' && event.arguments.token !== 'PRIVATE') throw Error();
    if (!input.leavePending) inbox.delete(result);
    // Only synthetic next cells representing the trusted host's resume.
  }
  console.log(JSON.stringify({reports, calls, boundaries, writes, exact}));
})();
"""


def run(*cells, **options):
    r = subprocess.run(["node", "-e", HARNESS], cwd=ROOT, text=True, capture_output=True,
                       timeout=10, check=True, input=json.dumps({"cells": cells, **options}))
    assert "PRIVATE" not in r.stdout + r.stderr
    result = json.loads(r.stdout)
    assert result["exact"]
    return result


def cell(event, session=7):
    line = event if isinstance(event, str) else json.dumps(event) + "\r\n"
    return {"output": line, "session_id": session}


def request(sequence, tool="etoro_execute_read", **args):
    return cell(dict(event="tool_request", sequence=sequence, tool=tool, arguments=args))


def done(**changes):
    event = dict(event="demo_reads_complete", account_ms=800, market_ms=250, catalog_ok=True,
                 quote_age_ms=2000, quote_handoff_ms=11, market_status="fresh", activation=False)
    return {"exit_code": 0, "output": json.dumps({**event, **changes}) + "\n"}


ME = "/api/v1/me"
PORTFOLIO = "/api/v1/trading/info/demo/portfolio"
PNL = "/api/v1/trading/info/demo/pnl"
SEARCH = "/api/v1/market-data/search"
ELIGIBILITY = "/api/v2/trading/info/demo/eligibility"
METADATA = "/api/v2/market-data/instruments"
IDS = ",".join(str(row[0]) for row in CLASSIFICATIONS + MANUAL_CATALOG_EXTENSIONS)
QUERY = dict(instrumentId="1142", pageNumber="1", pageSize="100", fields=(
    "internalSymbolFull,isCurrentlyTradable,isExchangeOpen,isActiveInPlatform,isBuyEnabled,isDelisted"))


def prepare(sequence):
    return request(sequence, "etoro_prepare_trade", account="demo", instrumentId=1142,
                   orderType="mkt", leverage=1, direction="buy", amount=10.0)


def placement(seq):
    return cell(dict(event="tool_request", sequence=seq, tool="etoro_place_trade",
                     arguments={"token":"PRIVATE"}, dispatch_before="2026-12-18T12:00:04.500000+00:00"))


@pytest.mark.parametrize("times,expected", [([4500], []), ([0, 4500], ["expired"]), ([10, 9], ["expired"]),
                                            ([0, 4499], ["etoro_place_trade"])])
def test_same_worker_resume_is_read_only_and_delayed_handoff_expires(times, expected):
    cursor = {"sessionId":7, "sequence":11}
    result = run(request(12,"usage"), placement(13), cursor=cursor, times=times)
    assert result["calls"] == ["usage"] and result["boundaries"] == expected
    assert run(request(12,"usage"), cursor={**cursor,"sessionId":8})["calls"] == []


def test_reads_stop_at_each_private_handoff_without_generating_any_approval_or_write():
    result = run(
        request(1, "usage"), request(2, path=METADATA, query={"instrumentsIds": IDS}),
        request(3, path=ELIGIBILITY, body=json.dumps({"instrumentIds": [1142], "currency": "USD"})),
        request(4, path=ME), prepare(5),
        request(6, path=ME), request(7, path=PORTFOLIO), request(8, path=PNL),
        request(9, path=PORTFOLIO), request(10, path=SEARCH, query=QUERY),
        request(11, path=V1_RATES, query={"instrumentIds": "1142"}),
        cell(dict(event="awaiting_approval", status="AWAITING EXACT-ORDER APPROVAL",
                  confirmation_hash="a" * 64, confirmation={"terms": "PRIVATE"},
                  expires_at="2026-12-18T12:00:00Z")),
        request(12, "usage"), request(13, path=ME),
        request(14, path=V2_RATES, query={"instrumentIds": "1142"}),
        placement(15),
    )
    assert result["calls"] == ["usage", METADATA, ELIGIBILITY, ME, ME, PORTFOLIO, PNL,
                               PORTFOLIO, SEARCH, V1_RATES, "usage", ME, V2_RATES]
    assert result["writes"] == [[7, 100, True]] * 13
    assert result["boundaries"] == ["etoro_prepare_trade", "awaiting_approval", "etoro_place_trade"]
    assert [r["boundary"] for r in result["reports"]] == ["prepare", "approval", "place"]
    assert all(r["status"] == "paused" for r in result["reports"])


def probe_reads():
    return [request(1, path=METADATA, query={"instrumentsIds": IDS}),
            request(2, path=ME), request(3, path=PORTFOLIO), request(4, path=PNL),
            request(5, path=PORTFOLIO), request(6, path=SEARCH, query=QUERY),
            request(7, path=V1_RATES, query={"instrumentIds": "1142"}), request(8, path=ME)]


def test_rehearsal_summary_and_empty_poll_do_not_trigger_extra_reads():
    final = done()
    result = run(cell(""), *probe_reads(), cell(final["output"]), {"exit_code": 0, "output": ""})
    assert result["writes"] == [[7, 100, False]] + [[7, 100, True]] * 8 + [[7, 100, False]]
    assert result["reports"] == [dict(status="complete", readCalls=8, usageCalls=0, sessionId=7,
                                     summary=json.loads(final["output"]))]


@pytest.mark.parametrize("change", [
    {"quote_age_ms": 30000}, {"quote_handoff_ms": 5000},
    {"market_status": "held"}, {"market_status": "PRIVATE"}, {"activation": True},
    {"quote_age_ms": -1}, {"quote_handoff_ms": True}, {"token": "PRIVATE"},
])
def test_rehearsal_held_or_malformed(change):
    assert run(*probe_reads(), done(**change))["reports"][0]["status"] == "held"


def test_closed_market_needs_no_rate_but_fresh_summary_does():
    reads = probe_reads()[:-2]
    closed = done(market_status="market_not_open_and_tradable", quote_age_ms=None, quote_handoff_ms=None)
    closed["exit_code"] = 2
    result = run(*reads, closed)["reports"][0]
    assert result["status"] == "held" and result["summary"] == json.loads(closed["output"])
    assert run(*reads, done())["reports"][0]["reason"] == "invalid_summary"
    assert run(request(1, path=ME), done())["reports"][0]["reason"] == "invalid_summary"


@pytest.mark.parametrize("first", [
    request(2, path=ME), request(1, "usage", remaining=100), request(1, "etoro_place_trade", token="PRIVATE"),
    request(1, "etoro_execute_write", path=ME), request(1, path=ME, query={}),
    request(1, path=ME, body="{}"), request(1, path=ME+"?fields=PRIVATE"),
    request(1, path="/api/v1/trading/info/real/portfolio"),
    request(1, path=METADATA, query={"instrumentsIds": "123"}),
    request(1, path=SEARCH, query={**QUERY, "other": "PRIVATE"}),
    request(1, path=V1_RATES, query={"instrumentIds": "1142,2039"}),
    request(1, path=V2_RATES, query={"instrumentIds": 1142}),
    request(1, path=ELIGIBILITY, body='{"currency":"USD","instrumentIds":[1142],"extra":1}'),
    request(1, path=ELIGIBILITY, body='{"currency":"GBP","currency":"USD","instrumentIds":[1142]}'),
    cell('{"event":"PRIVATE","ev\\u0065nt":"tool_request","tool":"usage","sequence":1,"arguments":{}}\n'),
    cell(request(1, path=ME)["output"] + "PRIVATE\n"), cell(request(1, path=ME)["output"].strip()),
    cell({"event": "stopped", "reason": "PRIVATE"}), cell("[]\n"), done(),
])
def test_unsupported_replayed_or_malformed_never_invokes_tools(first):
    result = run(first)
    assert result["reports"][0]["status"] == "held"
    assert not result["calls"] and not result["writes"]


@pytest.mark.parametrize("options", [
    {"echo": True}, {"readFailure": True}, {"reply": {"isError": True}},
    {"reply": {"resultType": "partial"}}, {"reply": {"content": []}},
    {"envelope": {"bodyTruncated": True}}, {"envelope": {"isSuccess": False}},
    {"envelope": {"body": "PRIVATE"}}, {"envelope": {"body": '{"id":1,"id":2}'}},
    {"envelope": {"statusCode": 429}}, {"envelope": {"statusCode": 206}},
])
def test_bad_read_or_unsafe_terminal_never_forwards(options):
    result = run(request(1, path=ME), **options)
    assert len(result["calls"]) == (0 if options.get("echo") else 1)
    assert not result["writes"] and result["reports"][0]["status"] == "held"


def test_unknown_delivery_and_duplicate_result_do_not_resend():
    first = request(1, path=ME)
    for result in (run(first, writeFailure=True), run(first, first),
                   run(first, {**request(2, path=ME), "session_id": 8}),
                   run(first, request(2, path=ME), envelope={"xRequestId": "PRIVATE"})):
        assert len(result["writes"]) == 1 and result["reports"][0]["status"] == "held"


def test_retained_handoff_blocks_continuation():
    result = run(prepare(1), request(2, path=ME), leavePending=True)
    assert not result["calls"] and not result["writes"]
    assert result["reports"][-1]["status"] == "held"


LOOKUP = "/api/v2/trading/info/demo/orders:lookup"
COMMAND = "00000000-0000-4000-8000-000000000007"
REFERENCE = "00000000-0000-4000-8000-000000000008"
CONTEXT = dict(sessionId=7, sequence=20, commandId=COMMAND, lookup={"orderId": "42"})
ACK = dict(event="submitted_once", command_id=COMMAND, state="acknowledged")
RECONCILED = dict(event="reconciled", command_id=COMMAND, pilot_pnl="-0.01",
                  committed_capital="10.01", position_count=1)
FILLED = dict(orderId=42, status={"id": 3}, positionExecutions=[{"private": "PRIVATE"}])


def post_reads(query=None):
    account = [request(i, path=path) for i, path in enumerate((ME, PORTFOLIO, PNL, PORTFOLIO, ME), 21)]
    return [*account, request(26, path=LOOKUP, query=query if query is not None else CONTEXT["lookup"])]


def worker_exit(event=RECONCILED, code=0):
    return {"output": json.dumps(event) + "\n" if event else "", "exit_code": code}


def finish(*cells, context=CONTEXT, lookup=FILLED, **options):
    result = run(*cells, context=context, lookupBody=json.dumps(lookup), **options)
    assert COMMAND not in json.dumps(result) and REFERENCE not in json.dumps(result)
    return result


@pytest.mark.parametrize("ack", ["split", "together", "absent"])
def test_post_placement_requires_worker_reconciliation_and_zero_exit(ack):
    reads = post_reads()
    if ack == "split":
        reads.insert(0, cell(ACK))
    if ack == "together":
        reads[0] = cell(cell(ACK)["output"] + reads[0]["output"])
    result = finish(*reads, cell(RECONCILED), worker_exit(None), reads[0], replay=True)
    assert result["calls"] == [ME, PORTFOLIO, PNL, PORTFOLIO, ME, LOOKUP]
    assert result["reports"][0] == dict(status="complete", sessionId=7, readCalls=6, reconciled=True)
    assert result["reports"][1]["status"] == "held"
    assert sum(w[2] for w in result["writes"]) == 6


def test_only_verified_reference_can_substitute_for_missing_order_id():
    query = {"referenceId": REFERENCE}
    ctx = {**CONTEXT, "lookup": query}
    assert finish(*post_reads(query), worker_exit(), context=ctx,
                  lookup={**FILLED, **query})["reports"][0]["status"] == "complete"
    assert "referenceId" not in FILLED
    assert finish(*post_reads(query), worker_exit(), context=ctx,
                  lookup=FILLED)["reports"][0]["status"] == "complete"
    assert finish(*post_reads(query), worker_exit(), context=ctx,
                  lookup={**FILLED, "referenceId": COMMAND})["reports"][0]["status"] == "held"


@pytest.mark.parametrize("changes", [
    {"sessionId": None}, {"sequence": 0}, {"sequence": 33}, {"commandId": "PRIVATE"},
    {"lookup": None}, {"lookup": {"orderId": 42}}, {"lookup": {"orderId": "042"}},
    {"lookup": {"referenceId": COMMAND}}, {"lookup": {"referenceId": "PRIVATE"}},
    {"lookup": {"orderId": "42", "referenceId": REFERENCE}}, {"token": "PRIVATE"},
])
def test_bad_reconciliation_context_makes_no_reads(changes):
    result = finish(*post_reads(), context={**CONTEXT, **changes})
    assert not result["calls"] and not result["writes"]
    assert result["reports"][0]["reason"] == "invalid_reconciliation_context"


@pytest.mark.parametrize("first", [
    prepare(21), placement(21), request(21, "usage"), request(21, "etoro_execute_write", path=ME),
    request(21, path=PORTFOLIO), request(21, path=ME, body="{}"), request(22, path=ME),
    cell({"event":"awaiting_approval"}), cell({**ACK, "command_id": REFERENCE}),
    cell({**ACK, "token":"PRIVATE"}), cell(cell(ACK)["output"] * 2),
    cell(request(21, path=ME)["output"] * 2), cell('{"event":"PRIVATE","event":"reconciled"}\n'),
    cell(request(21, path=ME)["output"].strip()), {**request(21, path=ME), "session_id": 8},
    worker_exit(), worker_exit(None),
])
def test_post_reply_rejects_non_sequence_or_private_output(first):
    result = finish(first)
    assert not result["calls"] and not result["writes"] and result["reports"][0]["status"] == "held"


@pytest.mark.parametrize("query", [{}, {"orderId": "43"}, {"referenceId": REFERENCE},
                                   {"orderId": 42}, {"orderId": "42", "extra": "PRIVATE"}])
def test_mismatched_lookup_never_reaches_broker(query):
    result = finish(*post_reads(query), worker_exit())
    assert len(result["calls"]) == 5 and LOOKUP not in result["calls"]
    assert result["reports"][0]["status"] == "held"


@pytest.mark.parametrize("lookup", [
    {"status": {"id": 5}}, {"status": {"id": 7}}, {"positionExecutions": []},
    {"orderId": 43}, {"orderId": None}, {"orderId": 2**55},
])
def test_no_success_from_partial_unfilled_or_mismatched_order(lookup):
    result = finish(*post_reads(), worker_exit(), lookup={**FILLED, **lookup})
    assert result["calls"].count(LOOKUP) == 1 and result["reports"][0]["status"] == "held"
    assert len(result["writes"]) == (5 if "orderId" in lookup else 6)


@pytest.mark.parametrize("end", [
    worker_exit(code=2), worker_exit(None), worker_exit({**RECONCILED, "command_id":REFERENCE}),
    worker_exit({**RECONCILED, "other":"PRIVATE"}), worker_exit({**RECONCILED, "position_count":True}),
    worker_exit({"event":"stopped", "reason":"PRIVATE"}), worker_exit(ACK), request(27, path=ME),
])
def test_lookup_alone_cannot_report_success(end):
    result = finish(*post_reads(), end)
    assert result["reports"][0]["status"] == "held" and len(result["writes"]) == 6


def test_reconciliation_never_retries_unavailable_or_uncertain_reply():
    assert finish(*post_reads(), echo=True)["calls"] == []
    for options, count in [({"writeFailure": True}, 1), ({"readFailure": True}, 0),
                           ({"envelope": {"bodyTruncated": True}}, 0),
                           ({"envelope": {"xRequestId": "PRIVATE"}}, 1)]:
        result = finish(*post_reads(), **options)
        assert result["reports"][0]["status"] == "held" and len(result["writes"]) == count
