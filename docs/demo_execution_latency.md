# Diagnosing Demo order latency

A missing order can mean that no worker ran, a precondition failed, a preview
expired, an outcome is unknown, or an accepted order is pending. Check the
existing command, claim and lookup evidence before considering another action.
Never clear a claim, copy a ledger or reset a switch to run a diagnostic.

## Which path is running?

| Path | What it does | What can stop it |
| --- | --- | --- |
| Advisory pipeline | Produces advice and paper observations | No order dispatch from a signal |
| Manual MCP pilot | Prepares one fixed Demo order and waits for exact confirmation | Connection, scope, account, market, approval, risk, clock or switch checks |
| Finite Demo API worker | Uses separate credentials, a reviewed revision and an explicit finite mandate | Unreconciled history, missing authority, usage, account, market, risk or timing checks |

These are separate entry points. Installing or merging the code starts none of
them. The manual pilot still supports only its existing fixed USD equity example.
Extending a catalog for exposure accounting gives no new order authority.
Keep one authenticated connection throughout preparation, approval and placement.
A second connector, even for the same account, cannot take over a sealed token.

## Read-only checks

1. Use the connection's profile and scopes operation. Compare the Demo identity
   privately to the original inception marker. Select Demo explicitly for
   positions and orders. A successful read or write scope alone cannot establish
   that a broker will accept an order.
2. In a trusted tool host, call `probeEtoroRates(executeRead, instrumentIds)`
   from [the rate comparison](../scripts/probe_etoro_rates.js). Bind
   `executeRead` to the same connection's actual MCP read tool. It uses one
   batch per route. Compare each source's age at receipt with its round trip.
   A short round trip can deliver an old price. A completed comparison can
   contain held quotes. The diagnostic neither selects a trade nor checks a session.
3. Start the following **read-only** Python process in a private JSON-lines
   session with the original marker. It uses a temporary directory and opens no
   ledger, credentials or switch. It has no prepare, approval or placement route.

   ```sh
   .venv/bin/python scripts/probe_demo_reads.py --inception "$PILOT_ROOT/pilot-inception.json"
   ```

   In the same tool host, bind the read and process APIs to
   [the read relay](../scripts/demo_mcp_reads.js). Pass the first worker
   output and live session handle as `firstCell`. The worker disables terminal
   echo and canonical input before emitting requests. Use a private pipe or
   verified private terminal. Never forward raw cells to chat or logs.

   ```js
   const relay = createDemoReadRelay({executeRead, write, echoDisabled: true}, new WeakMap())
   const report = await relay(firstCell)
   ```

   The host supplies the genuine eToro read tool and the original process's
   stdin writer. The relay validates the fixed routes, argument shapes, request
   sequence, complete envelopes and original session. The probe checks
   classification coverage, the ordered profile and portfolio/P&L/portfolio
   capture, exchange flags and, when open, a quote and final identity refresh.
   A market hold before the rate read has null quote timings. A fresh result
   measures only these reads. It excludes risk persistence, preview, human wait,
   placement, broker processing and fill. An interrupted relay can leave the
   original process waiting. Inspect it before any further action.

## Clock and approval boundaries

The manual worker uses eToro's [real-time instrument rates](https://api-portal.etoro.com/api-reference/market-data/get-instrument-market-rates)
as its explicit price source. It requires a complete, exact single-instrument
response with a positive price rate ID, positive uncrossed bid/ask and an
explicit UTC `Z` timestamp. V1 normally omits `quoteType`. A contrary type
blocks the read. The operator reparses the original receipt and compares the
derived quote and receipt times. There is no fallback after a stale read.
The separate direct workers retain [v2 rates](https://api-portal.etoro.com/api-reference/market-data/retrieve-bidask-rates-for-one-or-more-instruments)
and require the realtime flag and a fresh source timestamp. Only v2's
documented UTC field permits an offset-free date.

The manual bridge checks existing switch state, catalog, account and market
before requesting a sealed preview. If successful screening observations expire
during preparation, it refreshes the affected observations once. The preview's
own quote and actual expiry must still pass. The relay pauses at preparation,
exact approval and placement. It cannot approve an order or call a broker write.
Use the original worker and connection. Across a host yield at approval, the
read cursor contains only the session and sequence. It conveys no authority.
First-ever switch setup requires a separate interactive operator step. Existing
engaged switches remain engaged.

After approval, fresh usage precedes account and market reads. At dispatch the
manual pilot enforces 15 seconds for account and market state, 30 seconds from
the quote source and five seconds from quote receipt. The earliest deadline,
including intent, usage, approval, preview and London midnight, is exclusive.
The worker checks again before reservation and after the durable dispatch claim.
It rechecks the switch after the final identity read. The host must check
`dispatch_before` immediately at handoff. The relay's private placement accessor
expires and can be taken only once. Only the token belongs in broker arguments.
The local callback and request times cannot establish broker receipt.

The finite API worker performs its second quota read before the short-lived
cost, account and quote captures and still rechecks quota at dispatch. Its
last rate must be a distinct complete receipt with a non-regressing source
time. Neither the fresh rate nor an identity read restarts an existing deadline.
A timeout or late failure after a claim remains lookup-only. Follow the
[manual recovery procedure](demo_pilot_v1.md) or the
[finite recovery procedure](finite_demo_v2.md) for the original path.

## Manual post-placement checks

The first relay stops at placement. After the trusted host delivers the
placement reply exactly once to the original worker, pass its next cell to a
new read-only relay. Use the same eToro connection and process. Keep the
context private. Bind `sequence` to the consumed placement request and
`commandId` to the exact approval event. Set `lookup` to the broker order ID as
`{orderId: "42"}` (illustrative), or to `{referenceId: verifiedReference}` only
when no order ID is available. Preserve decimal digits exactly. Never substitute
a local command or request ID. A reference-only lookup relies on the authenticated
response to that exact query. The broker may omit the reference in the reply.
A conflicting echo fails the check. If delivery is uncertain or no broker handle is
available, stop for separate recovery. Never send another order.

```js
const finish = createDemoReconciliationRelay(
  {executeRead, write, echoDisabled: true}, {sessionId, sequence, commandId, lookup})
const report = await finish(firstCellAfterReply)
```

This single-use relay accepts the optional acknowledgement, the post-order
profile and portfolio/P&L/portfolio reads, a fresh identity check and one Demo
order lookup matching the supplied handle. It reports completion only after
the full-fill lookup, a matching reconciliation event from the worker and a
successful process exit. Partial or pending outcomes, an interrupted worker
and uncertain delivery remain on hold. This continuation cannot resume a
restarted worker or handle a separate `--recover` invocation.

For a previously imported account, the manual pilot records the refreshed
pre-submit account once. Under the claim lock the Fill Agent compares the
latest mark, its time and the complete capture with the one that passed
admission. A capture can take several seconds. Comparing its start against
its own completion would reject every such observation. Another observation
cannot reuse this exception, even with the same balances.

The broker's order status alone cannot establish the amount invested.
For a full opening, sum the reported position principals exactly and check
against the approved amount. A prior partial response or contradictory
filled status blocks automatic reconciliation. Never substitute the order
size, reserved funds, margin or an estimate from a rounded execution price.
The pilot separately checks the full account, including principal, costs
and the actual cash movement. Preserve any discrepancy for lookup and
review. The [historical import](composite_demo_import.md) is specific to its
reviewed evidence. It sets no default interpretation for a future fill.

## Learning boundary

The paper signal log scores forward returns. The backtest and Signal Agent
currently implement different entry rules. The pilot does not record a link
to an originating strategy experiment. Speed, approval and fill success are
execution measurements, not evidence of investment performance.

Before using fills to evaluate a strategy, bind an immutable signal ID,
strategy version, input snapshot and decision time to the reviewed intent.
Keep rejected, held, missed and partial orders in that population. Join fills
by command and broker identities after reconciliation, never by symbol alone.
Separate quote age, decision delay, human wait, slippage, fees and net returns.
Replay the same signal rules on point-in-time data, compare against an unchanged
benchmark on held-out periods and review drawdown and cost sensitivity. Keep
candidate promotion outside the execution process. No part of this diagnostic
authorizes trading, parameter changes or deployment.
